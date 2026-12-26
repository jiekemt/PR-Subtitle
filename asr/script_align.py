# -*- coding: utf-8 -*-
"""把标准文稿精确对齐到音频（对齐 NextSub 的「标准 / 精确」两种模式）。

标准模式：字符级 SequenceMatcher 在「文稿字」和「识别字」之间建锚点，
        把每行文稿映射到 ASR 的逐字时间（词内按字数均分的时间）。
精确模式：在锚点基础上，把文稿按 ASR 时间切成段，用 wav2vec2 CTC
        对每段做逐字重对齐（NextSub 的做法），时间粒度到字。

两种模式都不会把整篇文稿硬拉伸铺满音频：找不到锚点的行保持「未匹配」。
"""
from __future__ import annotations

import difflib
import time

from pr_common import CONTENT_RE
from zh_num import expand_key

# 单行字幕允许的最长跨度（秒）；超过说明锚点错位，按未匹配处理
MAX_LINE_SPAN = 30.0


def expand_words(words):
    """ASR 词 → 逐字符时间（同一词内按字数均分）。"""
    chars = []
    for w in words:
        txt = str(w.get("word", ""))
        try:
            st = float(w.get("start", 0.0))
            en = float(w.get("end", st))
        except (TypeError, ValueError):
            continue
        cs = [ch for ch in txt if CONTENT_RE.match(ch)]
        n = len(cs)
        if not n:
            continue
        if en < st:
            en = st
        for k, ch in enumerate(cs):
            chars.append({
                "ch": ch.lower(),
                "start": st + (en - st) * k / n,
                "end": st + (en - st) * (k + 1) / n,
            })
    return chars


def _flatten(chunks):
    """文稿 → 逐字符扁平表（只留内容字），记录所属行。"""
    raw, norm, owner = [], [], []
    for ci, ch in enumerate(chunks):
        for c in ch["text"]:
            if CONTENT_RE.match(c):
                raw.append(c)
                norm.append(c.lower())
                owner.append(ci)
    return raw, norm, owner


def _map_key(a_owner, s_owner, a_key, s_key):
    """按匹配键对齐，返回 (flat -> asr 下标, 是否精确, 精确比例)。"""
    n_s = len(s_owner)
    mapping = [-1] * n_s
    exact = [False] * n_s
    n_a = len(a_owner)
    if not n_s or not n_a:
        return mapping, exact, 0.0

    sm = difflib.SequenceMatcher(None, a_key, s_key, autojunk=False)
    anchors = []
    for i, j, n in sm.get_matching_blocks():
        if n <= 0:
            continue
        for k in range(n):
            si = s_owner[j + k]
            ai = a_owner[i + k]
            if 0 <= si < n_s and 0 <= ai < n_a:
                mapping[si] = ai
                exact[si] = True
        anchors.append((a_owner[i], s_owner[j], n))

    if not anchors:
        for j in range(n_s):
            mapping[j] = min(n_a - 1, int(j * n_a / max(1, n_s)))
        return mapping, exact, 0.0

    # 锚点之间 / 首尾的未匹配字：按比例插值到 ASR 字符上
    first_ai, first_si, _ = anchors[0]
    for j in range(0, first_si):
        mapping[j] = max(0, first_ai - (first_si - j))
    last_ai, last_si, last_n = anchors[-1]
    for j in range(last_si + last_n, n_s):
        mapping[j] = min(n_a - 1, last_ai + last_n - 1 + (j - (last_si + last_n - 1)))
    for (ai1, si1, n1), (ai2, si2, _n2) in zip(anchors, anchors[1:]):
        sj = si1 + n1
        if si2 <= sj:
            continue
        sa = ai1 + n1
        ea = ai2
        span = si2 - sj
        if ea <= sa:
            for j in range(sj, si2):
                mapping[j] = max(0, sa - 1)
        else:
            for k in range(span):
                mapping[j := sj + k] = sa + int(round(k * (ea - sa - 1) / max(1, span - 1)))

    for j in range(n_s):
        if not (0 <= mapping[j] < n_a):
            mapping[j] = 0
    ratio = sum(exact) / float(n_s)
    return mapping, exact, ratio


def prepare(chunks, words, offset=0.0):
    """建好「文稿字 → ASR 字」映射，供标准 / 精确两种模式共用。"""
    achars = expand_words(words)
    a_key, a_owner = expand_key([c["ch"] for c in achars])
    raw, norm, owner = _flatten(chunks)
    s_key, s_owner = expand_key(norm)
    mapping, exact, ratio = _map_key(a_owner, s_owner, a_key, s_key)
    return {
        "achars": achars, "mapping": mapping, "exact": exact, "ratio": ratio,
        "raw": raw, "norm": norm, "owner": owner, "chunks": chunks, "offset": offset,
    }


def _sentences(ctx, times=None):
    """按行汇总时间。times 为逐字 (start, end) 或 None（用 ASR 时间）。"""
    achars = ctx["achars"]
    mapping = ctx["mapping"]
    exact = ctx["exact"]
    owner = ctx["owner"]
    chunks = ctx["chunks"]
    offset = ctx["offset"]

    by_chunk = {}
    for j, ci in enumerate(owner):
        by_chunk.setdefault(ci, []).append(j)

    sentences = []
    low = 0
    for idx, ch in enumerate(chunks):
        span = by_chunk.get(idx, [])
        conf = sum(1 for j in span if exact[j]) / max(1, len(span))
        # 逐字时间有两个来源：CTC 重对齐（准）和 ASR 锚点（粗）。
        # 以前两者混着算 min/max：只要这一行里有几个字没拿到 CTC 时间，
        # 就会退回到锚点位置，而锚点可能落在 0.08s（音频开头），
        # 一行的跨度被算成几百秒，撞上「跨度 > 30s = 未匹配」的兜底规则，
        # 逐字匹配 90% 的行也会被误判成未匹配。这里改成：
        #   1) CTC 覆盖够多就只用 CTC 时间；
        #   2) CTC 覆盖不足才退回锚点，并且先剔除明显跑飞的锚点。
        ctc: list[tuple[float, float]] = []
        anchor: list[tuple[float, float]] = []
        for j in span:
            t = times.get(j) if times is not None else None
            if t is not None:
                ctc.append(t)
            elif 0 <= mapping[j] < len(achars):
                a = achars[mapping[j]]
                anchor.append((a["start"], a["end"]))
        if not span or not (ctc or anchor):
            sentences.append(_blank_sentence(idx + 1, ch, conf))
            low += 1
            continue
        use = ctc if len(ctc) * 3 >= len(span) else []
        if not use:
            use = anchor
            if len(use) >= 3:
                # 锚点里偶尔有个别跑飞的（映射到很远的 ASR 位置），先按中位数剔掉
                mid = sorted(t[0] for t in use)[len(use) // 2]
                near = [t for t in use if abs(t[0] - mid) <= 15.0]
                if near:
                    use = near
        st = min(t[0] for t in use)
        en = max(t[1] for t in use)
        # 一行字幕不可能横跨几十秒：锚点错位时按未匹配处理，避免伪时间
        un = conf < 0.45 or (en - st) < 0.12 or (en - st) > MAX_LINE_SPAN
        if un:
            low += 1
        sentences.append({
            "index": idx + 1,
            "start": round(st + offset, 3),
            "end": round(max(en, st + 0.08) + offset, 3),
            "text": ch["text"],
            "chars": len(ch["text"]),
            "confidence": round(conf, 3),
            "unmatched": bool(un),
            "source": "asr-anchor" if times is None else "ctc",
            "words": [],
        })
    return sentences, low


def align_chunks(chunks, words, offset=0.0):
    """标准模式：ASR 锚点 + 词内均分时间。"""
    ctx = prepare(chunks, words, offset)
    sentences, low = _sentences(ctx)
    return {"sentences": sentences, "match_rate": round(ctx["ratio"], 4), "unmatched": low}


def _blank_sentence(index, chunk, conf):
    return {
        "index": index,
        "start": 0.0,
        "end": 0.08,
        "text": chunk["text"],
        "chars": len(chunk["text"]),
        "confidence": round(conf, 3),
        "unmatched": True,
        "source": "asr-anchor",
        "words": [],
    }


def _aligned_chars(aligned):
    out = []
    for x in aligned:
        txt = str(getattr(x, "text", ""))
        try:
            st = float(getattr(x, "start"))
            en = float(getattr(x, "end"))
        except (TypeError, ValueError):
            continue
        cs = [ch for ch in txt if CONTENT_RE.match(ch)]
        n = len(cs)
        for k, ch in enumerate(cs):
            out.append({
                "ch": ch.lower(),
                "start": st + (en - st) * k / n,
                "end": st + (en - st) * (k + 1) / n,
            })
    return out


def interpolate_unmatched(sentences):
    """给未匹配行一个落在相邻已匹配行之间的时间，只为界面好看；不会进 SRT。"""
    n = len(sentences)
    for i, s in enumerate(sentences):
        if not s.get("unmatched"):
            continue
        prev_end = sentences[i - 1]["end"] if i > 0 else 0.0
        nxt = None
        for j in range(i + 1, n):
            if not sentences[j].get("unmatched"):
                nxt = sentences[j]["start"]
                break
        if nxt is None:
            nxt = prev_end + 3.0
        if nxt <= prev_end + 0.2:
            nxt = prev_end + max(1.0, s["chars"] / 6.0)
        dur = max(0.6, min(nxt - prev_end - 0.05, s["chars"] / 4.5))
        s["start"] = round(prev_end + 0.02, 3)
        s["end"] = round(min(nxt - 0.02, s["start"] + dur), 3)
        if s["end"] <= s["start"]:
            s["end"] = round(s["start"] + 0.5, 3)