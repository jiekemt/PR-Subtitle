#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AU 字幕助手 · 音频转句级字幕

输入任意音频（wav/mp3/m4a/flac…），输出精确到句的时间戳，格式：
  .json（1.2.0 起这里只写识别结果；.markers.csv 由面板按列表生成，气口也在里面）

用法:
    python transcribe.py --audio "D:\\素材\\a.wav" --lang zh
    python transcribe.py --audio a.wav --model medium --max-chars 18
"""
from __future__ import annotations

import argparse
import base64
import csv
import difflib
import html
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Iterable

# ---------------------------------------------------------------------------
# 模型下载走国内镜像（qwen 引擎用 huggingface_hub，必须在 import 之前设置）
# ---------------------------------------------------------------------------
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

# 模型统一放在插件目录下的 models\，便于整个目录拷走迁移
_SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_MODEL_DIR = str(_SCRIPT_DIR.parent / "models")
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

# 断句只认这几种标点：句末（。！？…）+ 逗号/分号；
# 顿号（、）、冒号（：）、括号引号（《》“”（）【】）一律不当断点，
# 它们经常夹在一句话中间，当断点会把一句话劈两半。
SENT_END = "。！？!?…"
SOFT_END = "，,；;"
OPENERS = "（《【“‘「『〔"
CLOSERS = "）》】”’」』〕"
TAIL_SKIP = OPENERS + CLOSERS      # 贴在词尾时，穿透它们看真正的标点
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

DEFAULT_PROMPT = "以下是普通话的句子，请使用简体中文并加上标点符号。"


def log(*args) -> None:
    print(*args, flush=True)


# ---------------------------------------------------------------------------
# 文本整理
# ---------------------------------------------------------------------------
def normalize(text: str) -> str:
    """去掉中文之间的空格、标点前后的空格，保留英文单词之间的空格。"""
    # 汉字之间；汉字标点之后（否则「道友， 请留步。」里的空格删不掉）。
    # 英文词间的空格必须留着，所以只处理「两侧是汉字 / 汉字标点」的位置。
    text = re.sub(r"(?<=[\u4e00-\u9fff，。！？；：、）》】”’…—])\s+(?=[\u4e00-\u9fff])", "", text)
    text = re.sub(r"\s+([，。！？；：、）》】”’%,.!?;:)\]])", r"\1", text)
    text = re.sub(r"([（《【“‘(\[])\s+", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()


# 英文词边界。逐字时间戳那套 token 会把原文里的空格丢掉（对齐器只给有效字），
# 于是 "hello world" 一路粘成 "helloworld"。这里记住「这个字后面原本有空格」，
# glue 时就不会把两个词粘成一个。
_LATIN_JOIN = "'’-/"


def _latin_open(tok: str) -> bool:
    """这个 token 的结尾还能接拉丁字母/数字吗（词中的撇号、连字符也算）。"""
    t = (tok or "").rstrip()
    if not t:
        return False
    last = t[-1]
    if last.isascii() and last.isalnum():
        return True
    if last in _LATIN_JOIN:
        return len(t) >= 2 and t[-2].isascii() and t[-2].isalnum()
    return False


def _word_gap_flags(raw: str) -> list[bool]:
    """每个字后面原本有没有空白（与去掉空白后的文本一一对应）。"""
    flags: list[bool] = []
    gap = False
    for ch in (raw or ""):
        if ch.isspace():
            gap = True
            continue
        if flags and gap:
            flags[-1] = True
        gap = False
        flags.append(False)
    return flags


def _plen(text: str) -> int:
    """字数：只数内容字（汉字/字母/数字），标点和空格都不算。

    这样「每行最多 14 字」就是 14 个中文字，而不是「14 个字符（含标点）」；
    也让「七 A」按 2 个字算，不会因为 join_words 插的空格多算。
    """
    return sum(1 for ch in text if CONTENT_RE.match(ch))


def _tail_char(word: str) -> str:
    """词尾真正的标点：跳过贴在后头的括号/引号（《“》）再看。

    crispasr 会把这些符号并进前一个词（"信，《"），直接取最后一个字符
    会把逗号当成书名号，断句判断就跟着错。
    """
    t = (word or "").rstrip()
    while t and t[-1] in TAIL_SKIP:
        t = t[:-1].rstrip()
    return t[-1:] if t else ""


def join_words(words: list[dict]) -> str:
    return normalize(" ".join(w["word"] for w in words if w["word"].strip()))


# ---------------------------------------------------------------------------
# 断句
# ---------------------------------------------------------------------------
def _glue_ascii(words: list[dict]) -> list[dict]:
    """把连续的单个拉丁字母/数字 token 并成一个词（P r o -> Pro）。

    qwen 引擎输出的是逐字 token，英文缩写会被拆成一串单字母，
    既会把 "Pro" 显示成 "P r o"，也会让断句从中间切开。
    """
    out: list[dict] = []
    for w in words:
        ch = w["word"]
        single = len(ch) == 1 and ch.isascii() and ch.isalnum()
        joiner = len(ch) == 1 and ch in _LATIN_JOIN      # 词中的撇号 / 连字符 / 斜杠
        if out:
            prev = out[-1]
            # 词与词之间有空格的（英文）不粘：那是两个词，不是一个词被拆成一串单字母
            if not prev.get("sp") and _latin_open(prev["word"]):
                if single:
                    prev["word"] += ch
                    prev["sp"] = bool(w.get("sp"))
                    if w["end"] > prev["end"]:
                        prev["end"] = w["end"]
                    continue
                if joiner:                    # don + ' + t -> don't
                    prev["word"] += ch
                    continue
        out.append(dict(w))
    return out


def _clauses(words: list[dict], max_gap: float) -> list[list[dict]]:
    """先把词按标点/长停顿切成"小句"，小句是断句的原子单位。"""
    clauses: list[list[dict]] = []
    cur: list[dict] = []
    pending_brk = False
    for w in words:
        if w.get("brk"):
            # 分段识别的段边界：强制断句，避免把两次重录合并成一句
            if cur:
                clauses.append(cur)
                cur = []
            pending_brk = True
            continue
        token = w["word"].strip()
        if not token:
            continue
        if pending_brk:
            w = dict(w)
            w["after_brk"] = True
            pending_brk = False
        if cur:
            gap = w["start"] - cur[-1]["end"]
            if gap >= max_gap:
                clauses.append(cur)
                cur = []
        cur.append(w)
        tail = _tail_char(cur[-1]["word"])
        if tail and tail in SENT_END:
            clauses.append(cur)
            cur = []
        elif tail and tail in SOFT_END and _plen(join_words(cur)) >= 4:
            clauses.append(cur)
            cur = []
    if cur:
        clauses.append(cur)
    return clauses


def _best_cut(words: list[dict], target: int) -> int:
    """在已经超长的句子里挑一个"最像停顿"的位置切。

    评分看三件事：词间空档最大的地方最像换气；切点前一个字是逗号/顿号再加分；
    是句末标点加更多分。同时保证切完的前半段不会太短。
    """
    n = len(words)
    floor = max(6, target - 10)
    best_k = None
    best_score = None
    for k in range(n - 1, 1, -1):
        ln = _plen(join_words(words[:k]))
        if ln < floor:
            break
        gap = words[k]["start"] - words[k - 1]["end"]
        tail = _tail_char(words[k - 1]["word"])
        score = gap
        if tail and tail in SENT_END:
            score += 0.80
        elif tail and tail in SOFT_END:
            score += 0.35
        if best_score is None or score > best_score:
            best_score, best_k = score, k
    if best_k is None:
        return max(1, n - 1)
    return best_k


# 这些字挂在句首基本是"上一句被切坏了"：的/了/地/得/着 + 虚词/连接词
LEAD_BAD = set("的了地得着吗吧呢啊呀嘛而但并或和与把被就才也都还又再却")


def _fix_cut(cur: list[dict], k: int) -> int:
    """把切点往前挪，别让下一句以「的/了/就…」这种挂件开头。

    例：\"喜欢道友赶紧去选，|喜欢的道友…\" 会被回退成
        \"喜欢道友赶紧去选，\" + \"喜欢的道友…\"，而不是 \"…，喜欢\" + \"的道友…\"。
    """
    guard = 0
    while 0 < k < len(cur) and guard < 3:
        nxt = (cur[k].get("word") or "").lstrip()
        if nxt and nxt[0] in LEAD_BAD and _plen(join_words(cur[:k])) > 4:
            k -= 1
            guard += 1
        else:
            break
    return k


def _has_pause(words: list[dict], k: int) -> bool:
    """切点 k 处是不是「像样的停顿」：前面踩在标点上，或者两个字之间真有空档。"""
    if k <= 0 or k >= len(words):
        return False
    tail = _tail_char(words[k - 1].get("word") or "")
    if tail and (tail in SENT_END or tail in SOFT_END):
        return True
    try:
        gap = float(words[k]["start"]) - float(words[k - 1]["end"])
    except (TypeError, ValueError, KeyError):
        return False
    return gap >= 0.12


def _split_long(clause: list[dict], soft_max: int, hard_max: int) -> list[list[dict]]:
    """把小句切成行：到 soft_max 就挑停顿/标点断；实在没有停顿，最长可以长到 hard_max。

    soft_max = 每行最多 + 浮动（能断就断），hard_max = 硬上限（到了必须强切）。
    """
    soft_max = max(2, int(soft_max))
    hard_max = max(soft_max, int(hard_max))
    out: list[list[dict]] = []
    cur: list[dict] = []
    for w in clause:
        cur.append(w)
        while len(cur) > 2:
            ln = _plen(join_words(cur))
            if ln <= soft_max:
                break
            if ln <= hard_max:
                # 还没到硬上限：只有切点真的落在停顿/标点上才断，否则让它再长一点
                k = _fix_cut(cur, _best_cut(cur, soft_max))
                if not _has_pause(cur, k):
                    break
            else:
                # 超过硬上限：强制断，挑最像停顿的地方
                k = _fix_cut(cur, _best_cut(cur, hard_max))
            if k <= 0 or k >= len(cur):
                break
            out.append(cur[:k])
            cur = cur[k:]
    if cur:
        out.append(cur)
    return out


def split_sentences(
    words: list[dict],
    max_chars: int = 20,
    hard_max: int = 42,
    max_gap: float = 0.45,
    max_dur: float = 8.0,
    tol: int = 4,
) -> list[list[dict]]:
    """按小句组句：以「每行最多」为目标，在最近的小句边界（标点/停顿）断。

    规则（与用户约定一致）：
    - 一行从某处开始时，把后面每个小句边界（标点 / 长停顿 / 硬切点）都当候选，
      挑**离「每行最多」最近**的那个切——前后一起比，不只是往后找；
    - 句号/问号/感叹号、长停顿、单句最长时长、硬上限都只是这一行的**上限**，
      行可以在到达上限之前就切（只要那个边界离目标更近）；
    - 单个小句自己超长 → 由 _split_long 按标点/停顿切，一直没标点才长到硬上限。
    """
    sentences: list[list[dict]] = []
    tol = max(0, min(20, int(tol)))
    # 两级上限（与文稿断句同一套口径）：
    #   soft = 每行最多：组行时以它为目标；
    #   hard = 硬上限：一个小句里一直没标点/停顿时，最多长到这里，再长必须强切。
    soft = max(8, min(int(max_chars), int(hard_max)))
    hard = max(soft, int(hard_max))
    pieces = []
    for clause in _clauses(words, max_gap):
        pieces.extend(_split_long(clause, soft, hard))
    if not pieces:
        return []

    # 组行：以「每行最多」为目标，在前后两个小句边界（标点/停顿）里挑**离目标最近**的那个切。
    # 只看后面会把行拖长（14 字第 13 字有逗号、第 33 字才有下一个标点时切成 33 字），
    # 只看前面又容易切出碎行；取最近的那个正好两者兼顾。
    n = len(pieces)
    i = 0
    while i < n:
        cum = 0
        dur = 0.0
        best = None                 # (离「每行最多」的距离, 切在哪个 piece 之后)
        bound = None                # 这一行最远只能切到哪（句末标点 / 长停顿 / 硬上限）
        j = i
        while j < n:
            p = pieces[j]
            ln = _plen(join_words(p))
            p_dur = p[-1]["end"] - p[0]["start"]
            if j > i and cum + ln > hard:          # 再并就超硬上限：最多切到上一个边界
                bound = j - 1
                break
            cum += ln
            dur += p_dur
            if cum >= 3:                           # 别切出 1-2 个字的行
                dist = abs(cum - max_chars)
                if best is None or dist < best[0]:
                    best = (dist, j)
            tail = _tail_char(p[-1]["word"])
            if tail in SENT_END:                   # 句末标点：这一行不能越过它
                bound = j
                break
            if j + 1 < n:
                gap = pieces[j + 1][0]["start"] - p[-1]["end"]
                nxt_dur = pieces[j + 1][-1]["end"] - pieces[j + 1][0]["start"]
                if gap > max_gap or dur + nxt_dur > max_dur:   # 长停顿 / 超时长：也不能越过
                    bound = j
                    break
            j += 1
        if bound is None:
            bound = n - 1
        # 在 [i, bound] 这些边界里挑离目标最近的；句末标点/长停顿只是上限，不强制切在它上面
        cut = best[1] if (best is not None and best[1] <= bound) else bound
        if cut < i:
            cut = i
        sentences.append([w for k in range(i, cut + 1) for w in pieces[k]])
        i = cut + 1
    return sentences


# 这些字挂在句尾通常是"词语被切断"而不是句尾
ADHESIVE_TAIL = set("的和与在把被就太更而且将对从向给让使是为有没不很均又再还地得了着过们个只件种点些")


def fix_boundaries(sentences: list[list[dict]], min_keep: int = 8) -> list[list[dict]]:
    """把"被切断"的句尾词挪给下一句，避免字幕在词中间断开。"""
    for i in range(len(sentences) - 1):
        cur, nxt = sentences[i], sentences[i + 1]
        for _ in range(3):
            if len(cur) < 2:
                break
            text = join_words(cur)
            tail = text.rstrip()[-1:]
            if tail not in ADHESIVE_TAIL:
                break
            moved = cur[-1]
            if _plen(join_words(cur[:-1])) < min_keep:
                break
            if nxt and (nxt[0]["start"] - moved["end"]) > 1.2:
                break
            cur.pop()
            nxt.insert(0, moved)
    return sentences


def merge_fragments(sentences: list[list[dict]], min_chars: int = 3, min_dur: float = 0.55,
                    max_chars: int = 0) -> list[list[dict]]:
    """把“嗯”“对”这种碎句并到相邻句，避免字幕闪一下。

    ``max_chars`` 给定时，合并后超过「每行最多」就不合并——碎句宁可自己一行，
    也不把上一句顶过长度上限。
    """
    if not sentences:
        return sentences

    merged: list[list[dict]] = [sentences[0]]
    for cur in sentences[1:]:
        prev = merged[-1]
        prev_text = join_words(prev)
        cur_text = join_words(cur)
        prev_dur = prev[-1]["end"] - prev[0]["start"]
        gap = cur[0]["start"] - prev[-1]["end"]

        too_short = _plen(cur_text) <= min_chars and (cur[-1]["end"] - cur[0]["start"]) < min_dur
        prev_short = _plen(prev_text) <= min_chars and prev_dur < min_dur
        fits = (not max_chars) or (_plen(prev_text) + _plen(cur_text) <= max_chars)
        if gap < 0.7 and (too_short or prev_short) and fits:
            merged[-1] = prev + cur
        else:
            merged.append(cur)

    return merged


def _join_fragments(sentences: list[list[dict]], max_gap: float = 0.45,
                    max_chars: int = 42, max_sim: float = 0.55) -> list[list[dict]]:
    """把分段识别时被"段边界"切开的半句接回去。

    只在两种情况下接：前一句没有句末标点（说明是被硬切的），且两句文字**不像重复**
    （像重复的说明那是重录第二遍，必须分开留着）。
    """
    if len(sentences) < 2:
        return sentences
    out = [list(sentences[0])]
    for nxt in sentences[1:]:
        cur = out[-1]
        if not cur or not nxt:
            out.append(list(nxt))
            continue
        after_cut = bool(nxt[0].get("after_brk"))
        if not after_cut:
            out.append(list(nxt))
            continue
        prev_text = join_words(cur)
        next_text = join_words(nxt)
        gap = nxt[0]["start"] - cur[-1]["end"]
        tail = prev_text.rstrip()[-1:]
        merged_len = _plen(prev_text) + _plen(next_text)
        sim = difflib.SequenceMatcher(None, prev_text, next_text).ratio()
        if (tail and tail not in SENT_END and gap <= max_gap
                and merged_len <= max_chars and sim < max_sim):
            out[-1] = cur + list(nxt)
        else:
            out.append(list(nxt))
    return out


def _split_repeats(sentences: list[list[dict]], min_len: int = 4) -> list[list[dict]]:
    """一句话开头被念了两遍时，从第二遍开始处断开。

    典型："视频最后，特视频最后，感谢…" —— 其实念了两遍起头，用户改稿时要能分别看到。
    只认「从第一个字开始又被念一遍」：句子中间重复的词（数字、口头禅）不算，
    否则 "…四百五十六跟四百五十七章" 会被从 "跟" 后面劈开。
    注意：word token 可能是多字（"视频"），所以按"字符位置"定位后还要能切开 token。
    """
    out: list[list[dict]] = []
    for ws in sentences:
        # 字符 -> token 下标（token 内部的字共享同一个下标）
        cmap: list[int] = []
        for i, w in enumerate(ws):
            for _ in w["word"]:
                cmap.append(i)
        content = "".join(w["word"] for w in ws)
        n = len(content)
        cut = None
        # 只认「这句话的开头又被念了一遍」：拿开头几个字去后面找。
        # 以前是任意位置重复 4 个字就切，导致 "起点版有两个四百五十六跟四百五十七章"
        # 因为 "四百五十" 出现两次被硬切成两句（"跟"后面断开）。
        if n >= min_len * 2:
            for j in range(min_len, n - min_len + 1):
                L = 0
                while j + L < n and content[L] == content[j + L]:
                    L += 1
                if L >= min_len:
                    cut = j
                    break
        if cut is None:
            out.append(ws)
            continue

        ti = cmap[cut]
        # 切口在 token 边界上就整段切，否则把该 token 按字符拆开
        offset_in_token = 0
        seen = 0
        for ch in ws[ti]["word"]:
            if seen + 1 == cut - (sum(len(w["word"]) for w in ws[:ti])):
                break
            offset_in_token += 1
            seen += 1

        base = sum(len(w["word"]) for w in ws[:ti])
        k = cut - base
        left = ws[:ti]
        right = ws[ti:]
        if 0 < k < len(ws[ti]["word"]):
            w = ws[ti]
            span = max(0.0, w["end"] - w["start"])
            total = max(1, len(w["word"]))
            mid = w["start"] + span * k / total
            left = ws[:ti] + [{"word": w["word"][:k], "start": w["start"], "end": mid, "prob": w.get("prob")}]
            right = [{"word": w["word"][k:], "start": mid, "end": w["end"], "prob": w.get("prob")}] + ws[ti + 1 :]

        if join_words(left) and join_words(right):
            out.append(left)
            out.append(right)
        else:
            out.append(ws)
    return out


_SCRIPT_CACHE: dict[str, str] = {}


def _read_script(path: str) -> str:
    """读标准文稿（.docx / .txt / .md），返回纯文本。"""
    p = Path(path)
    if not p.exists():
        alt = Path(__file__).resolve().parent.parent / path
        if alt.exists():
            p = alt
        else:
            log(f"[!] 找不到文稿：{path}")
            return ""
    if p.suffix.lower() == ".docx":
        import zipfile
        try:
            with zipfile.ZipFile(p) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore")
        except Exception as exc:  # noqa: BLE001
            log(f"[!] 读取 docx 失败：{exc}")
            return ""
        xml = xml.replace("</w:p>", "\n")
        text = html.unescape(re.sub(r"<[^>]+>", "", xml))
    else:
        text = p.read_text(encoding="utf-8", errors="ignore")
    text = text.replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def _load_script(path: str) -> str:
    key = str(path)
    if key not in _SCRIPT_CACHE:
        _SCRIPT_CACHE[key] = _read_script(path)
    return _SCRIPT_CACHE[key]


def _apply_script(words: list[dict], script_text: str) -> int:
    """用文稿把 ASR 读错的字改回来 —— 只改字，不动时间戳。

    把 ASR 的内容字符流与文稿的内容字符流做 difflib 对齐，只替换「一对一」的替换段；
    ASR 多出来的字（重录、语气词、幻觉插入）原样保留，所以草稿的重复仍是真实的。

    注意按「词内字符位置」改：crispasr 会把标点并进前一个词（"灵，" 是两个字），
    只认单字 token 会漏掉一大半中文，按词内偏移替换才改得全。
    """
    asr: list[str] = []
    pos: list[tuple[int, int]] = []          # (词下标, 词内字符偏移)
    for wi, w in enumerate(words):
        t = w.get("word") or ""
        for off, ch in enumerate(t):
            if CONTENT_RE.match(ch):
                asr.append(ch.lower())
                pos.append((wi, off))
    scr = [c for c in script_text if CONTENT_RE.match(c)]
    if not asr or not scr:
        return 0

    fixed: dict[tuple[int, int], str] = {}
    sm = difflib.SequenceMatcher(None, asr, [c.lower() for c in scr], autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal" or (tag == "replace" and (i2 - i1) == (j2 - j1)):
            for k in range(i2 - i1):
                fixed[pos[i1 + k]] = scr[j1 + k]
    if not fixed:
        return 0

    # 同一个词可能被改多个字：先收集，再一次性重建词组，避免互相覆盖
    by_word: dict[int, dict[int, str]] = {}
    for (wi, off), ch in fixed.items():
        by_word.setdefault(wi, {})[off] = ch
    changed = 0
    for wi, offsets in by_word.items():
        chars = list(words[wi].get("word") or "")
        for off, ch in offsets.items():
            if 0 <= off < len(chars) and chars[off] != ch:
                chars[off] = ch
                changed += 1
        words[wi]["word"] = "".join(chars)
    return changed


def apply_script_correction(words: list[dict], script_text: str) -> int:
    """对外入口：按标准文稿校正同音错字（只改字、不动时间），返回替换字数。"""
    return _apply_script(words, script_text)


def to_sentences(words: list[dict], args) -> list[dict]:
    script_path = (getattr(args, "script", "") or "").strip()
    if script_path:
        st = _load_script(script_path)
        if st:
            changed = _apply_script(words, st)
            log(f"文稿校正：替换 {changed} 字（文稿 {len(st)} 字符）")
        else:
            log("[!] 文稿为空，跳过校正")

    parts = split_sentences(
        words,
        max_chars=args.max_chars,
        hard_max=args.hard_max,
        max_gap=args.max_gap,
        max_dur=args.max_dur,
        tol=getattr(args, "chars_tol", 4),
    )
    parts = _join_fragments(parts, max_gap=args.max_gap, max_chars=args.max_chars)
    parts = _split_repeats(parts)
    parts = fix_boundaries(parts)
    parts = merge_fragments(parts, max_chars=args.max_chars)

    out = []
    for i, ws in enumerate(parts):
        text = join_words(ws)
        if not text:
            continue
        start = max(0.0, ws[0]["start"] - args.pad)
        end = max(start + 0.05, ws[-1]["end"] + args.pad)
        out.append(
            {
                "index": len(out) + 1,
                "start": round(start, 3),
                "end": round(end, 3),
                "text": text,
                "chars": _plen(text),
                "words": ws,
            }
        )
    return out


# ---------------------------------------------------------------------------
# 时间格式化 & 输出
# ---------------------------------------------------------------------------
def ts(seconds: float, sep: str = ",") -> str:
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int(seconds % 3600 // 60)
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}".replace(".", sep)


def write_json(sentences: list[dict], path: Path, meta: dict) -> None:
    payload = dict(meta)
    payload["sentences"] = sentences
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# 识别
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Qwen3-ASR 引擎（GPU，字符级时间戳）
# ---------------------------------------------------------------------------
# 全精度整合包没有内置的默认位置（这里原来写死了某台机器的路径）。
# 留空 = 未设置，由 --qwen-root 或面板「设置 → 全精度整合包目录」传入。
def _np_16k_mono(src: Path, dst: Path) -> None:
    """ffmpeg 缺席时的兜底转码：只处理 PCM wav（插件导出的音频就是 48k/16bit wav）。"""
    import wave

    import numpy as np

    with wave.open(str(src), "rb") as w:
        nch, sw, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if sw == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sw == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = np.where(v & 0x800000, v - (1 << 24), v)
        data = v.astype(np.float32) / 8388608.0
    elif sw == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise RuntimeError("无法解码的 WAV 位深：%d" % sw)
    if nch > 1:
        data = data.reshape(-1, nch).mean(axis=1)
    if sr != 16000 and len(data) > 1:
        tgt = max(1, int(round(len(data) * 16000.0 / sr)))
        data = np.interp(np.linspace(0, len(data) - 1, tgt),
                         np.arange(len(data), dtype=np.float64), data).astype(np.float32)
    pcm = (np.clip(data, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(dst), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(pcm.tobytes())


def _ffmpeg_16k_mono(src: Path, dst: Path) -> None:
    """统一转 16k 单声道 wav，避免各种容器/采样率差异。"""
    import shutil
    import subprocess

    exe = shutil.which("ffmpeg")
    if exe:
        cmd = [
            exe, "-y", "-v", "error", "-i", str(src),
            "-ac", "1", "-ar", "16000", "-f", "wav", str(dst),
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True)
            return
        except Exception:  # noqa: BLE001
            pass
    # 没装 ffmpeg 或它失败了：PCM wav 自己转
    _np_16k_mono(Path(src), Path(dst))


CONTENT_RE = re.compile(r"[0-9A-Za-z\u3400-\u4dbf\u4e00-\u9fff]")


def _dedupe_chars(words: list[dict], min_len: int = 4) -> list[dict]:
    """折叠模型自我重复：连续重复块，以及"重复起头"（视频最后特|视频最后…）。"""
    chars = [w for w in words if (w.get("word") or "").strip()]
    seq = [w["word"] for w in chars]
    n = len(seq)
    drop = [False] * n
    i = 0
    while i < n:
        hit = 0
        # 1) 整块连续重复：ABC|ABC
        for size in range(min(40, (n - i) // 2), min_len - 1, -1):
            if seq[i:i + size] == seq[i + size:i + 2 * size]:
                hit = size
                for k in range(i + size, i + 2 * size):
                    drop[k] = True
                i += 2 * size
                break
        if hit:
            continue
        # 2) 重叠重复起头：删除头一遍（如 视频最后特，视频最后感谢…）
        for d in range(1, 9):
            size = 0
            for L in range(min(30, n - i - d), 3, -1):
                if L + 2 < d:
                    continue
                if seq[i:i + L] == seq[i + d:i + d + L]:
                    size = L
                    break
            if size:
                if i == 0:
                    # 开头重复：模型把起头复述了一遍。保留后一份的文本（更干净），
                    # 但把时间戳搬回第一份（那才是真实语音起点），然后丢掉第一份。
                    for k in range(size):
                        if i + k < n and i + d + k < n:
                            chars[i + d + k]["start"] = chars[i + k]["start"]
                            chars[i + d + k]["end"] = chars[i + k]["end"]
                for k in range(i, i + d):
                    drop[k] = True
                break
        i += 1
    return [w for k, w in enumerate(chars) if not drop[k]]


def _silence_segments(
    wav_path,
    threshold_db: float = -48.0,
    min_silence: float = 0.12,
    pad: float = 0.10,
    min_seg: float = 0.35,
) -> list[tuple[float, float]]:
    """按静音把音频切成若干语音段。

    逐段识别是为了**保住每一遍重录**：整段解码时模型会把连续两次几乎相同的话
    合并成一句，切段后就各归各段、各拿各的时间戳。
    """
    import wave

    import numpy as np

    with wave.open(str(wav_path), "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        sw = w.getsampwidth()
        total = w.getnframes() / float(sr)
        raw = w.readframes(w.getnframes())
    # 支持 8/16/24/32 位 PCM（AU 导出的 24 bit 很常见）
    if sw == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = np.where(v >= (1 << 23), v - (1 << 24), v)
        audio = v.astype(np.float32) / float(1 << 23)
    elif sw == 2:
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sw == 4:
        audio = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        audio = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    if ch > 1:
        audio = audio.reshape(-1, ch).mean(axis=1)
    frame = max(1, int(0.01 * sr))
    n = len(audio) // frame
    if n < 4:
        return [(0.0, total)]
    rms = np.sqrt(np.mean(audio[: n * frame].reshape(n, frame) ** 2, axis=1))
    db = 20 * np.log10(rms + 1e-9)

    cuts: list[tuple[float, float]] = []
    i = 0
    while i < n:
        if db[i] < threshold_db:
            j = i
            while j < n and db[j] < threshold_db:
                j += 1
            if (j - i) * 0.01 >= min_silence:
                cuts.append((i * 0.01, j * 0.01))
            i = j
        else:
            i += 1

    segs: list[tuple[float, float]] = []
    cur = 0.0
    for c0, c1 in cuts:
        p = min(pad, (c1 - c0) / 2.0)
        a = max(0.0, cur - p)
        b = min(total, c0 + p)
        if b - a >= min_seg:
            segs.append((a, b))
        cur = c1
    if total - cur >= min_seg:
        segs.append((max(0.0, cur - pad), total))
    return segs or [(0.0, total)]


def hotword_items(text: str, limit: int = 200) -> list[str]:
    """把“热词/术语”字符串拆成列表（逗号、顿号、空格、分号都算分隔）。"""
    items: list[str] = []
    seen = set()
    for w in re.split(r"[,，、;；\s]+", text or ""):
        w = w.strip()
        if not w or len(w) > 24:
            continue
        key = w.lower()
        if key in seen:
            continue
        seen.add(key)
        items.append(w)
        if len(items) >= limit:
            break
    return items


def _plan_for(args, pcm, sr: int):
    """识别前的自适应切分（segplan.plan），参数全部来自命令行。

    crispasr / qwen 内部对长音频都会按固定窗口硬切（实测 120s，切点不看
    内容），一句完整的话被切开就只能听半边。这里先把音频按静音切成每段
    不超过 ``--split-max`` 秒，切点落在句子之间的气口里。
    """
    import segplan

    total = float(len(pcm)) / float(sr)
    if getattr(args, "no_split", False):
        return [(0.0, total)], {"total": total, "max_sec": 0.0, "min_sec": 0.0,
                                "gaps": 0, "soft_cuts": 0,
                                "floor_db": None, "threshold_db": None}, False

    max_sec = float(getattr(args, "split_max", 60.0) or 60.0)
    min_sec = float(getattr(args, "split_min", 8.0) or 8.0)
    min_sil = max(0.08, float(getattr(args, "min_silence", 0.15) or 0.15))
    segs, info = segplan.plan(
        pcm, sr, max_sec=max_sec, min_sec=min_sec, min_silence=min_sil,
        noise_db=getattr(args, "noise_db", None),
    )
    log("切分：" + segplan.describe(info, segs))
    return segs, info, bool(info.get("soft_cuts"))


def _tmpdir() -> Path:
    """可写临时目录：先插件 out/_tmp，再 out、系统 Temp，最后当前目录。

    安全软件会偶发拦住 python 往 %TEMP% 写文件，tempfile.gettempdir() 直接抛
    "No usable temporary directory found"；这里逐个探测，避开系统 Temp 优先。
    """
    cands = []
    env = os.environ.get("PR_SUB_TMP")
    if env:
        cands.append(Path(env))
    cands.append(_SCRIPT_DIR.parent / "out" / "_tmp")
    cands.append(_SCRIPT_DIR.parent / "out")
    try:
        import tempfile
        cands.append(Path(tempfile.gettempdir()))
    except Exception:  # noqa: BLE001
        pass
    cands.append(Path.cwd())
    for d in cands:
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        probe = d / ("_w_%d.tmp" % os.getpid())
        for i in range(3):
            try:
                probe.write_bytes(b"x")
                probe.unlink()
                return d
            except OSError:
                time.sleep(0.15 * (i + 1))
    return Path.cwd()


DEFAULT_CRISPA_MODEL = ""
DEFAULT_CRISPA_ALIGNER = ""


# ---------------------------------------------------------------------------
# 模型包定位 / SPX 字级对齐（唯一对齐器，常驻服务 + 并行冷启动）
# ---------------------------------------------------------------------------
DEFAULT_MODEL_PACK = os.environ.get("PR_MODEL_PACK") or os.environ.get("AU_MODEL_PACK") or r"C:\Adobe\Speech-Model-Pack"


def _pack_root_from(args) -> Path | None:
    cands = [getattr(args, "model_pack", ""), getattr(args, "spx_root", ""),
             os.environ.get("PR_MODEL_PACK", ""), os.environ.get("AU_MODEL_PACK", ""),
             DEFAULT_MODEL_PACK]
    exe = Path(sys.executable).resolve()
    if exe.parent.name.lower() == "python":
        cands.insert(0, str(exe.parent.parent))
    for c in cands:
        s = str(c or "").strip().strip('"')
        if not s:
            continue
        r = Path(s)
        if (r / "models" / "spx-aligner" / "model.json").exists():
            return r
    return None


def _prepare_pack_env(pack: Path) -> None:
    import shutil
    eng = pack / "asr_engine"
    tlib = pack / "python" / "Lib" / "site-packages" / "torch" / "lib"
    eng.mkdir(parents=True, exist_ok=True)
    for name in ("cublas64_12.dll", "cublasLt64_12.dll", "cudart64_12.dll"):
        dst = eng / name
        src = tlib / name
        if not dst.exists() and src.exists():
            try:
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)
    dll = eng / "crispasr.dll"
    if dll.exists():
        os.environ["CRISPASR_LIB_PATH"] = str(dll)
    os.environ["PR_MODEL_PACK"] = str(pack)
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    if hasattr(os, "add_dll_directory") and eng.is_dir():
        try:
            os.add_dll_directory(str(eng))
        except OSError:
            pass


def _spx_pack_resolve(root_s: str) -> tuple[Path, Path]:
    raw = Path(str(root_s or "").strip().strip('"'))
    if raw.suffix.lower() == ".exe":
        py = raw
        root = raw.parent.parent if raw.parent.name.lower() == "python" else raw.parent
    else:
        root = raw
        py = root / "python" / "python.exe"
    model_dir = root / "models" / "spx-aligner"
    return py, model_dir


def _spx_service_port(args) -> int:
    dev = "cpu" if (getattr(args, "no_gpu", False) or getattr(args, "spx_device", "auto") == "cpu") else "auto"
    return 17894 if dev == "cpu" else 17893


def _spx_start_warm_thread(args, spx_root: str):
    """并行冷启动：后台线程拉起/等待 SPX 常驻服务，与读取音频、ASR 推理重叠。"""
    if getattr(args, "no_spx_service", False):
        return None, None
    py, model_dir = _spx_pack_resolve(spx_root)
    helper = _SCRIPT_DIR / "spx_refine.py"
    if not (py.exists() and helper.exists()):
        return None, None
    import subprocess
    import threading
    box: list = []
    dev = "cpu" if (getattr(args, "no_gpu", False) or getattr(args, "spx_device", "auto") == "cpu") else "auto"
    env = dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1",
               TRANSFORMERS_OFFLINE="1", TOKENIZERS_PARALLELISM="false")
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if (os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW")) else {}

    def worker():
        try:
            proc = subprocess.run(
                [str(py), "-X", "utf8", str(helper), "--warm",
                 "--model", str(model_dir), "--device", dev,
                 "--quality", str(getattr(args, "spx_quality", "fast") or "fast")],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=150, env=env, **kw)
            lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip().startswith("{")]
            if lines:
                box.append(json.loads(lines[-1]))
        except Exception as exc:
            box.append({"ok": False, "error": str(exc)})

    th = threading.Thread(target=worker, daemon=True)
    th.start()
    return th, box


def _spx_results_to_chars(res: list) -> list:
    out = []
    for chars in res:
        out.append([(str(c.get("ch") or ""), float(c.get("start") or 0.0),
                     float(c.get("end") or 0.0)) for c in (chars or [])
                    if str(c.get("ch") or "")])
    return out


def _align_tasks_with_spx(tasks: list[dict], pcm, sr: int, args, warm_info=None):
    """优先 SPX 常驻服务（HTTP），失败回退单次外包子进程；返回 [[(字,起,止),...],...]。"""
    root_s = str(getattr(args, "spx_root", "") or getattr(args, "model_pack", "") or "").strip()
    if not root_s:
        return None
    import subprocess
    import tempfile
    import urllib.request
    import numpy as np

    py, model_dir = _spx_pack_resolve(root_s)
    helper = _SCRIPT_DIR / "spx_refine.py"
    if not (py.exists() and (model_dir / "model.json").exists() and helper.exists()):
        log(f"[!] SPX 模型包不完整（python: {py}，model.json: {model_dir / 'model.json'}）")
        return None
    lang = str(getattr(args, "lang", "auto") or "auto")
    quality = str(getattr(args, "spx_quality", "fast") or "fast")

    if warm_info is None and not getattr(args, "no_spx_service", False):
        warm_info = {"port": _spx_service_port(args)}
    if warm_info and warm_info.get("port") and not getattr(args, "no_spx_service", False):
        port = int(warm_info.get("port") or _spx_service_port(args))
        try:
            payload_req = {
                "pcm_b64": base64.b64encode(np.ascontiguousarray(pcm, dtype=np.float32).tobytes()).decode("ascii"),
                "sr": int(sr), "tasks": tasks, "lang": lang,
            }
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/align",
                data=json.dumps(payload_req, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json", "Connection": "close"}, method="POST")
            with urllib.request.urlopen(req, timeout=300) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            if payload.get("ok"):
                res = payload.get("results") or []
                log("SPX 字级对齐完成：%s 段 / %.2fs（SPX 常驻服务，quality=%s，%s）" % (
                    len(res), float(payload.get("elapsed") or 0), quality, payload.get("device") or "ready"))
                return _spx_results_to_chars(res)
            log(f"[!] SPX 常驻服务返回异常：{payload.get('error')}，回退单次子进程")
        except Exception as exc:
            log(f"[!] SPX 常驻服务连接失败（{exc}），回退单次子进程")

    tmpd = Path(tempfile.gettempdir())
    tag = "%d_%d" % (os.getpid(), int(time.time() * 1000) % 1000000)
    pf = tmpd / f"pr_spx_pcm_{tag}.f32"
    tf = tmpd / f"pr_spx_tasks_{tag}.json"
    of = tmpd / f"pr_spx_out_{tag}.json"
    try:
        np.ascontiguousarray(pcm, dtype=np.float32).tofile(str(pf))
        tf.write_text(json.dumps(tasks, ensure_ascii=False), encoding="utf-8")
        dev = "cpu" if (getattr(args, "no_gpu", False) or getattr(args, "spx_device", "auto") == "cpu") else "auto"
        env = dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1",
                   TRANSFORMERS_OFFLINE="1", TOKENIZERS_PARALLELISM="false")
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if (os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW")) else {}
        proc = subprocess.run(
            [str(py), "-X", "utf8", str(helper), "--model", str(model_dir),
             "--pcm", str(pf), "--sr", str(int(sr)), "--tasks", str(tf),
             "--out", str(of), "--quality", quality, "--device", dev, "--lang", lang],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=1800, env=env, **kw)
        if not of.exists():
            tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip().splitlines()[-4:]
            log(f"[!] SPX 对齐子进程失败（{proc.returncode}）：{chr(10).join(tail)}")
            return None
        payload = json.loads(of.read_text(encoding="utf-8"))
        if not payload.get("ok"):
            log(f"[!] SPX 对齐失败：{payload.get('error')}")
            return None
        res = payload.get("results") or []
        log("SPX 字级对齐完成：%s 段 / %.1fs（单次子进程，quality=%s，%s）" % (
            len(res), float(payload.get("elapsed") or 0), quality, payload.get("device", dev)))
        return _spx_results_to_chars(res)
    except Exception as exc:  # noqa: BLE001
        log(f"[!] 调用 SPX 对齐器异常（{exc}）")
        return None
    finally:
        for f in (pf, tf, of):
            try:
                if f.exists():
                    f.unlink()
            except OSError:
                pass


def _crispa_chars(text: str, aligned: list) -> list[dict]:
    """对齐器时间戳 → 逐字 token（含标点，标点沿用前一字的结束时间）。"""
    flat: list[tuple[str, float, float]] = []
    for x in aligned:
        t = str(getattr(x, "text", ""))
        try:
            st = float(getattr(x, "start"))
            en = float(getattr(x, "end"))
        except Exception:
            continue
        chars = [ch for ch in t if not ch.isspace()]
        n = max(1, len(chars))
        for k, ch in enumerate(chars):
            flat.append((ch, st + (en - st) * k / n, st + (en - st) * (k + 1) / n))

    a_pos = [i for i, (ch, _, _) in enumerate(flat) if ch and CONTENT_RE.match(ch)]
    a_content = "".join(flat[i][0] for i in a_pos)

    raw_text = text
    text = "".join(ch for ch in text if not ch.isspace())
    gap_flags = _word_gap_flags(raw_text)      # 英文词边界：空格在去字时被丢掉了
    t_pos = [i for i, ch in enumerate(text) if CONTENT_RE.match(ch)]
    t_content = "".join(text[i] for i in t_pos)

    owner: dict[int, int] = {}
    sm = difflib.SequenceMatcher(None, t_content, a_content, autojunk=False)
    for a, b, size in sm.get_matching_blocks():
        for k in range(size):
            owner[t_pos[a + k]] = a_pos[b + k]
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "replace":
            continue
        span_a = max(1, j2 - j1)
        for k in range(i2 - i1):
            j = j1 + min(span_a - 1, int(round(k * (span_a - 1) / max(1, (i2 - i1) - 1))))
            owner[t_pos[i1 + k]] = a_pos[min(j, len(a_pos) - 1)]

    out: list[dict] = []
    last = (0.0, 0.0)
    for i, ch in enumerate(text):
        if i in owner:
            _, st, en = flat[owner[i]]
            last = (st, en)
        else:
            st, en = last
        sp = gap_flags[i] if i < len(gap_flags) else False
        out.append({"word": ch, "start": st, "end": en, "prob": None, "sp": sp})
    return out


def _linear_chars(text: str, t0: float, t1: float) -> list[dict]:
    """对齐器没给出结果时的兜底：把有效字按时间均分到这一段里。"""
    span = max(0.02, float(t1) - float(t0))
    content = [ch for ch in text if not ch.isspace() and CONTENT_RE.match(ch)]
    if not content:
        return []
    step = span / float(len(content))
    gap_flags = _word_gap_flags(text)          # 英文词边界：空格在去字时被丢掉了
    out: list[dict] = []
    t = float(t0)
    idx = 0
    for ch in text:
        if ch.isspace():
            continue
        sp = gap_flags[idx] if idx < len(gap_flags) else False
        idx += 1
        if CONTENT_RE.match(ch):
            out.append({"word": ch, "start": t, "end": min(float(t1), t + step),
                        "prob": None, "sp": sp})
            t += step
        else:
            last = out[-1]["end"] if out else float(t0)
            out.append({"word": ch, "start": last, "end": last, "prob": None, "sp": sp})
    return out


def _glue_tokens(chars: list[dict]) -> list[dict]:
    """逐字 token → 词 token。

    标点并进前一个词；但**开引号/开括号（《“（【）要挂到后一个词前面**，
    否则一行会以 "《" 或 "“" 结尾，下一行从词中间开始，断句和阅读都乱。
    """
    words: list[dict] = []
    pending = ""            # 等下一个内容字的开引号/开括号
    for w in chars:
        ch = w["word"]
        if pending and CONTENT_RE.match(ch):
            w = dict(w)
            w["word"] = pending + ch
            pending = ""
        elif not CONTENT_RE.match(ch) and ch in OPENERS:
            pending += ch
            continue
        prev = words[-1] if words else None
        glue = False
        if prev is not None:
            if not CONTENT_RE.match(ch):
                glue = True
            elif (CONTENT_RE.match(ch) and ch.isascii()
                  and _latin_open(prev["word"]) and not prev.get("sp")):
                glue = True
        if glue:
            prev["word"] += ch
            prev["sp"] = bool(w.get("sp"))     # 词尾是否跟着空格，跟着最后一个字走
            if w["end"] > prev["end"]:
                prev["end"] = w["end"]
        else:
            words.append(dict(w))
    if pending and words:
        words[-1]["word"] += pending
    return words




def transcribe_crispa(args) -> tuple[list[dict], dict]:
    pack = _pack_root_from(args)
    if pack is not None:
        _prepare_pack_env(pack)
    try:
        import crispasr as c
    except ImportError:
        log("缺少依赖：crispasr（请确认已接入「语音识别模型包」，并用模型包内 python 运行）")
        sys.exit(2)

    audio = Path(args.audio)
    if not audio.exists():
        log(f"找不到音频文件：{audio}")
        sys.exit(2)

    asr_kind = str(getattr(args, "asr_model", "qwen3") or "qwen3")
    model_path = str(getattr(args, "crispa_model", "") or "").strip()
    if not model_path:
        model_path = str(pack / "models" / ("sensevoice-small-q8_0.gguf" if asr_kind == "sensevoice" else "qwen3-asr-0.6b-q8_0.gguf")) if pack else ""
    if not model_path or not Path(model_path).exists():
        log(f"找不到识别模型：{model_path}（请检查「语音识别模型包」目录）")
        sys.exit(2)
    backend = c.detect_backend_from_gguf(str(model_path)) or ("sensevoice" if asr_kind == "sensevoice" else "qwen3")
    spx_root = str(getattr(args, "spx_root", "") or (str(pack) if pack else "") or DEFAULT_MODEL_PACK).strip()

    log(f"引擎: crispasr   识别后端: {backend}   模型: {Path(model_path).name}   GPU: {not args.no_gpu}")
    log(f"字级对齐: SPX Aligner（quality={getattr(args, 'spx_quality', 'fast')}）")
    log(f"音频: {audio}")

    # 并行冷启动：SPX 常驻服务后台预热与 ASR 推理同时进行
    spx_warm_th, spx_warm_box = (_spx_start_warm_thread(args, spx_root) if spx_root else (None, None))
    t0 = time.time()
    ad = c.load_audio(str(audio), sample_rate=16000)
    pcm, sr = ad.samples, ad.sample_rate
    log(f"读取音频 {len(pcm) / float(sr):.2f}s")

    sess = c.Session(model_path, backend=backend, use_gpu=not args.no_gpu)
    log(f"模型加载完成（{time.time() - t0:.1f}s）")

    items = hotword_items(getattr(args, "hotwords", "") or "")
    if items and backend == "qwen3":
        try:
            sess.set_hotwords(",".join(items))
            log(f"热词: {len(items)} 个（已加载词典）")
        except Exception as exc:  # noqa: BLE001
            log(f"[!] 热词加载失败（{exc}），本次按无热词识别")

    t1 = time.time()
    lang = None if args.lang == "auto" else args.lang
    import numpy as np
    pcm = np.asarray(pcm, dtype=np.float32).reshape(-1)
    splits, sinfo, soft = _plan_for(args, pcm, sr)
    if soft:
        log("[!] 有切点附近没找到明显气口，退而在最安静处切开；可调低「默认音频底噪」或加大切分时长")

    pieces: list[tuple[float, float, str]] = []
    for i, (a, b) in enumerate(splits):
        i0 = max(0, min(len(pcm), int(round(a * sr))))
        i1 = max(i0, min(len(pcm), int(round(b * sr))))
        if i1 - i0 < int(0.05 * sr):
            continue
        seg = np.ascontiguousarray(pcm[i0:i1])
        res = sess.transcribe(seg, sample_rate=sr, language=lang)
        txt = "".join(str(getattr(x, "text", "")) for x in res).strip()
        if txt:
            pieces.append((a, b, txt))
        if len(splits) > 1:
            log(f"  已识别 {i + 1}/{len(splits)} 段（{a:.1f}-{b:.1f}s）")
    text = "".join(p[2] for p in pieces).strip()
    log(f"识别完成：{len(text)} 字符，用时 {time.time() - t1:.1f}s")
    if not text:
        return [], {"engine": "crispasr", "sentences": [], "text": ""}

    t2 = time.time()
    if spx_warm_th is not None:
        spx_warm_th.join(timeout=150)
    warm_info = spx_warm_box[0] if (spx_warm_box and isinstance(spx_warm_box[0], dict)) else None
    spx_aligned = _align_tasks_with_spx(
        [{"text": t, "start": a, "end": b} for a, b, t in pieces], pcm, sr, args, warm_info=warm_info)
    if spx_aligned is None:
        log("[!] SPX 对齐不可用，本次字级时间按字数均分（请检查模型包内 SPX 环境）")
    words: list[dict] = []
    for idx, (a, b, txt) in enumerate(pieces):
        aligned = None
        if spx_aligned is not None and idx < len(spx_aligned) and spx_aligned[idx]:
            from types import SimpleNamespace
            aligned = [SimpleNamespace(text=ch, start=s + args.offset, end=e + args.offset)
                       for ch, s, e in spx_aligned[idx]]
        need = sum(1 for ch in txt if CONTENT_RE.match(ch))
        got = sum(1 for x in (aligned or []) for ch in str(getattr(x, "text", "")) if CONTENT_RE.match(ch))
        if aligned is not None and need and got >= 0.8 * need:
            chars = _crispa_chars(txt, aligned)
        else:
            if aligned is not None:
                log(f"[!] 第 {a:.1f}s 段 SPX 对齐只覆盖 {got}/{need} 字，这一段按字数均分")
            chars = _linear_chars(txt, args.offset + a, args.offset + b)
        words.extend(_glue_tokens(chars))
    log(f"SPX 强制对齐：{len(words)} 词，用时 {time.time() - t2:.1f}s")

    used_spx = spx_aligned is not None
    meta = {
        "engine": "crispasr",
        "asr_backend": backend,
        "model": Path(model_path).name,
        "aligner": "SPX-Aligner" if used_spx else "按字数均分（SPX 回退）",
        "aligner_backend": "spx" if used_spx else "spread",
        "device": "cpu" if args.no_gpu else "gpu",
        "language": lang or "auto",
        "duration": round(len(pcm) / float(sr), 3),
        "text": text,
        "offset": args.offset,
        "split": {"segments": len(splits),
                  "max_sec": sinfo.get("max_sec"),
                  "min_sec": sinfo.get("min_sec"),
                  "threshold_db": sinfo.get("threshold_db"),
                  "gaps": sinfo.get("gaps"),
                  "soft_cuts": sinfo.get("soft_cuts")},
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    return words, meta


def transcribe(args) -> tuple[list[dict], dict]:
    return transcribe_crispa(args)


# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description="音频转句级字幕（SRT/VTT/CSV/JSON）")
    ap.add_argument("--audio", required=True, help="输入音频路径")
    ap.add_argument("--lang", default="zh", help="语言：zh / en / ja / auto（默认 zh）")
    ap.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    ap.add_argument("--offset", type=float, default=0.0, help="时间整体偏移（秒）")
    ap.add_argument("--pad", type=float, default=0.0, help="每句首尾额外留白（秒）")
    ap.add_argument("--max-chars", type=int, default=20, help="单句目标字数")
    ap.add_argument("--chars-tol", type=int, default=4, help="句长浮动（字）：允许比目标长/短这么多，0 表示严格按目标")
    ap.add_argument("--hard-max", type=int, default=42, help="单句绝对最大字数")
    ap.add_argument("--max-gap", type=float, default=0.45, help="停顿超过多少秒断句")
    ap.add_argument("--max-dur", type=float, default=8.0, help="单句最长秒数")
    ap.add_argument("--out", default=None, help="输出目录（默认与音频同目录）")
    ap.add_argument("--engine", default="crispasr", choices=["crispasr"],
                    help="识别引擎：crispasr（GGUF，外置模型包）")
    ap.add_argument("--model-pack", default="", help="「语音识别模型包」根目录")
    ap.add_argument("--asr-model", default="qwen3", choices=["qwen3", "sensevoice"],
                    help="GGUF 识别模型：qwen3 或 sensevoice（缺省从模型包 models/ 取）")
    ap.add_argument("--crispa-model", default="", help="显式指定 gguf 识别模型路径（可选）")
    ap.add_argument("--crispa-aligner", default="", help=argparse.SUPPRESS)
    ap.add_argument("--spx-root", default="", help="SPX 所在模型包根目录（默认同 --model-pack）")
    ap.add_argument("--spx-quality", default="fast", choices=["fast", "balanced", "pro"])
    ap.add_argument("--spx-device", default="auto", choices=["auto", "cuda", "cpu"])
    ap.add_argument("--no-spx-service", action="store_true", help="不用常驻服务，直接单次子进程跑 SPX")
    ap.add_argument("--hotwords", default="",
                    help="热词/术语，逗号分隔：两个引擎都会用（crispasr 走 set_hotwords 上下文偏置）")
    ap.add_argument("--script", default="",
                    help="标准文稿 .docx/.txt：识别后按文稿校正同音错字，并作为上下文提示")
    ap.add_argument("--segment", default="auto", choices=["auto", "off"],
                    help="按静音分段识别，保留重复重录的每一遍（默认 auto，仅 qwen 引擎）")
    ap.add_argument("--silence-db", type=float, default=None,
                    help="分段静音阈值 dBFS（默认跟 --noise-db 走，没给就是 -48）")
    ap.add_argument("--noise-db", type=float, default=None,
                    help="默认音频底噪 dBFS：低于它的算静音；同时决定分段阈值、气口与吸附阈值")
    ap.add_argument("--min-silence", type=float, default=0.12, help="判定静音的最短时长（秒）")
    ap.add_argument("--split-max", type=float, default=60.0, dest="split_max",
                    help="识别前自适应切分的单段最长秒数（切点落在句子之间的静音里，默认 60）")
    ap.add_argument("--split-min", type=float, default=8.0, dest="split_min",
                    help="切分后每段最短秒数（默认 8）")
    ap.add_argument("--no-split", action="store_true",
                    help="不做识别前切分，整段交给引擎（默认会切分）")
    ap.add_argument("--dedupe", action="store_true",
                    help="折叠模型自我重复（默认关闭：会把真实的重复重录也删掉）")
    ap.add_argument("--no-snap", action="store_true",
                    help="不做时间戳吸附（默认识别后把每句头尾吸附到有声/静音交界）")
    ap.add_argument("--snap-window", type=float, default=0.45,
                    help="时间戳吸附的搜索半径（秒，0.05-2.0，默认 0.45）")
    args = ap.parse_args()

    args.model_pack = args.model_pack or str(_pack_root_from(args) or '')
    words, meta = transcribe(args)
    pre = meta.get("sentences")
    if pre is not None:
        sentences = pre
    else:
        if not words:
            log("没有识别到语音内容。")
            sys.exit(1)
        sentences = to_sentences(words, args)
    if not sentences:
        log("断句后为空，请检查参数。")
        sys.exit(1)

    # 时间戳吸附：ASR 的字级时间戳常有几个到几十毫秒的偏差（句头漏字、
    # 句尾拖静音），这里按能量包络把它们贴到真实的有声/静音交界。
    if not getattr(args, "no_snap", False) and abs(float(getattr(args, "offset", 0.0) or 0.0)) < 1e-6:
        try:
            import os as _os
            import sys as _sys

            _here = _os.path.dirname(_os.path.abspath(__file__))
            if _here not in _sys.path:
                _sys.path.insert(0, _here)
            from snap import snap_sentences

            _win = float(getattr(args, "snap_window", 0.45) or 0.45)
            if not (_win == _win):  # NaN
                _win = 0.45
            _win = max(0.05, min(2.0, _win))
            snap_sentences(
                sentences,
                args.audio,
                window=_win,
                log=log,
                noise_floor=getattr(args, "noise_db", None),
            )
        except Exception as exc:  # noqa: BLE001
            log(f"[!] 时间戳吸附跳过（{exc}）")
    elif getattr(args, "no_snap", False):
        log("时间戳吸附：关闭")
    else:
        log("时间戳吸附：有整体偏移（--offset），跳过")

    audio = Path(args.audio)
    out_dir = Path(args.out) if args.out else audio.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = audio.stem

    p_json = out_dir / f"{stem}.json"
    meta["sentence_count"] = len(sentences)
    write_json(sentences, p_json, meta)

    log("")
    log(f"共 {len(sentences)} 句：")
    log(f"  {'#':>4}  {'开始':>10}  {'结束':>10}  文本")
    for s in sentences[:20]:
        log(f"  {s['index']:>4}  {ts(s['start'], '.'):>10}  {ts(s['end'], '.'):>10}  {s['text']}")
    if len(sentences) > 20:
        log(f"  … 其余 {len(sentences) - 20} 句见文件")

    log("")
    log("输出：")
    log(f"  {p_json}")
    log("  （打标清单 .markers.csv 由面板按当前列表生成，含气口）")


if __name__ == "__main__":
    main()
