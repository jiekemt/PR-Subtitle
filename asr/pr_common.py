# -*- coding: utf-8 -*-
"""PR 字幕助手 · 公共工具：文本、断行、SRT、工程路径。"""
from __future__ import annotations

import io
import json
import os
import re
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASR_DIR = ROOT / "asr"
OUT_DIR = ROOT / "out"
_TMP_DIR = None
MODELS_DIR = ROOT / "models"   # 仅历史常量；模型已全部外置到「语音识别模型包」
QWEN3_ASR_FILE = "qwen3-asr-0.6b-q8_0.gguf"
SENSEVOICE_FILE = "sensevoice-small-q8_0.gguf"
DEFAULT_MODEL_PACK = (
    os.environ.get("PR_MODEL_PACK")
    or os.environ.get("AU_MODEL_PACK")
    or r"C:\Adobe\Speech-Model-Pack"
)


def resolve_pack_root(raw: str = "") -> Path:
    """把用户选的目录 / python.exe / models 子目录统一归一到模型包根目录。"""
    s = str(raw or "").strip().strip('"')
    p = Path(s) if s else Path(DEFAULT_MODEL_PACK)
    if p.name.lower().endswith(".exe"):
        p = p.parent.parent if p.parent.name.lower() == "python" else p.parent
    elif p.name.lower() == "models" or p.parent.name.lower() == "models":
        p = p.parent if p.name.lower() == "models" else p.parent.parent
    return p


def pack_python(root) -> Path:
    return Path(root) / "python" / "python.exe"


def pack_asr_model(root, kind: str = "qwen3") -> Path:
    fn = SENSEVOICE_FILE if kind == "sensevoice" else QWEN3_ASR_FILE
    return Path(root) / "models" / fn


def pack_spx_model(root) -> Path:
    return Path(root) / "models" / "spx-aligner"


def prepare_pack_env(root) -> Path:
    """补齐共享 CUDA DLL 硬链接，并把 crispasr.dll 位置指到模型包（须在 import crispasr 前调用）。"""
    import shutil as _sh
    pack = Path(root)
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
                _sh.copy2(src, dst)
    dll = eng / "crispasr.dll"
    if dll.exists():
        os.environ["CRISPASR_LIB_PATH"] = str(dll)
    os.environ["PR_MODEL_PACK"] = str(pack)
    os.environ["AU_MODEL_PACK"] = str(pack)
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    if hasattr(os, "add_dll_directory") and eng.is_dir():
        try:
            os.add_dll_directory(str(eng))
        except OSError:
            pass
    return pack


def temp_dir() -> Path:
    """找一个确定可写的临时目录。

    不走系统 %TEMP% 优先：杀毒软件 / 安全软件会偶发拦截 python 往 Temp 写字
    （表现为 tempfile 直接抛 "No usable temporary directory found"），
    所以先用插件自己的 out/_tmp，再退到 out、系统临时目录、当前目录。
    """
    global _TMP_DIR
    if _TMP_DIR is not None:
        return _TMP_DIR
    for d in _tmp_candidates():
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        probe = d / ("_w_%d_%d.tmp" % (os.getpid(), int(time.time() * 1000) % 100000))
        for i in range(3):
            try:
                probe.write_bytes(b"x")
                probe.unlink()
                _TMP_DIR = d
                return d
            except OSError:
                time.sleep(0.15 * (i + 1))
    _TMP_DIR = Path.cwd()
    return _TMP_DIR


def _tmp_candidates() -> list:
    cands = []
    env = os.environ.get("PR_SUB_TMP")
    if env:
        cands.append(Path(env))
    cands.append(OUT_DIR / "_tmp")
    cands.append(OUT_DIR)
    try:
        import tempfile
        cands.append(Path(tempfile.gettempdir()))
    except Exception:  # noqa: BLE001
        pass
    cands.append(Path.cwd())
    return cands


def probe_writable() -> tuple:
    """探测当前解释器有没有可写目录。

    返回 (ok, 目录或错误说明)。安全软件拦写时 python 连临时目录都建不出来，
    提前探测能把「跑一半报 tempfile 错误」变成一句清楚的中文提示。
    """
    last = ""
    for d in _tmp_candidates():
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            last = "%s: %s" % (d, exc)
            continue
        probe = d / ("_w_%d_%d.tmp" % (os.getpid(), int(time.time() * 1000) % 100000))
        for i in range(3):
            try:
                probe.write_bytes(b"x")
                probe.unlink()
                return True, str(d)
            except OSError as exc:
                last = "%s: %s" % (d, exc)
                time.sleep(0.15 * (i + 1))
    return False, last or "没有可用目录"


def write_bytes_retry(path, data, tries: int = 5) -> bool:
    """写文件，遇到临时占用 / 杀毒拦截时重试几次（Windows 上偶发 EACCES）。"""
    last = None
    for i in range(max(1, tries)):
        try:
            with open(str(path), "wb") as f:
                f.write(data)
            return True
        except OSError as exc:
            last = exc
            time.sleep(0.2 * (i + 1))
    raise last if last else OSError("write failed")


def audio_duration(path: str) -> float:
    """WAV 时长（秒）；读不出来返回 0。"""
    import wave

    try:
        with wave.open(str(path), "rb") as f:
            rate = f.getframerate() or 1
            return float(f.getnframes()) / float(rate)
    except Exception:  # noqa: BLE001
        return 0.0


CONTENT_RE = re.compile(r"[0-9A-Za-z\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
SENT_END = "。！？!?…"
SOFT_END = "，,；;"          # 与识别断句同一口径：顿号/冒号不当断点
OPENERS = "（《【“‘「『〔"
CLOSERS = "）》】”’」』〕"
TRAIL_PUNCT = "，,。.；;：:、 "


def log(msg: str) -> None:
    print(msg, flush=True)


def progress(frac: float, text: str) -> None:
    print("@@PROGRESS %.3f %s" % (max(0.0, min(1.0, frac)), text), flush=True)


def clean_for_match(text: str) -> str:
    """Normalize a line for character matching: drop punctuation/spaces, lowercase ASCII."""
    out = []
    for ch in text:
        if ch.isspace():
            continue
        if CONTENT_RE.match(ch):
            out.append(ch.lower())
    return "".join(out)


def plen(text: str) -> int:
    """字数：只数内容字（标点、空格不算），和「每行最多 N 字」的口径一致。"""
    return sum(1 for ch in text if CONTENT_RE.match(ch))


def read_script(path: str) -> str:
    """Read .txt/.md/.srt/.docx script into plain text, preserving line breaks."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    ext = p.suffix.lower()
    if ext == ".docx":
        return _read_docx(p)
    if ext == ".srt":
        return _read_srt(p)
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _read_docx(p: Path) -> str:
    with zipfile.ZipFile(str(p)) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:br[^>]*/>", "\n", xml)
    xml = re.sub(r"<[^>]+>", "", xml)
    text = (xml.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
               .replace("&quot;", '"').replace("&apos;", "'"))
    lines = [ln.strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _read_srt(p: Path) -> str:
    raw = p.read_text(encoding="utf-8-sig", errors="replace")
    lines = []
    for ln in raw.replace("\r\n", "\n").split("\n"):
        if re.match(r"^\s*\d+\s*$", ln):
            continue
        if re.match(r"^\s*\d{1,2}:\d{2}:\d{2}[,.]\d{3}\s*-->", ln):
            continue
        if ln.strip():
            lines.append(ln.strip())
    return "\n".join(lines)


CAPTION_TRAIL = "，,。.、；;：: \t"


def clean_caption(text: str) -> str:
    """Caption text: drop trailing comma/period (Chinese subtitles usually omit them)."""
    t = (text or "").strip()
    while t and t[-1] in CAPTION_TRAIL:
        t = t[:-1].rstrip()
    return t


def strip_tail_punct(text: str) -> str:
    t = text.strip()
    while t and t[-1] in TRAIL_PUNCT:
        t = t[:-1]
    return t.strip()


def split_text_line(text: str, max_chars: int = 20, hard_max: int = 34) -> list[str]:
    """Split one long script line at punctuation / natural gaps near max_chars."""
    text = text.strip()
    if not text:
        return []
    if plen(text) <= hard_max:
        return [text]
    out, buf = [], ""
    for ch in text:
        buf += ch
        if plen(buf) >= max_chars and (ch in SOFT_END or ch in SENT_END or ch == " "):
            out.append(buf.strip())
            buf = ""
        elif plen(buf) >= hard_max:
            # hard cut at the last punctuation-ish position, else here
            cut = -1
            for k in range(len(buf) - 1, max(0, len(buf) - 10), -1):
                if buf[k] in SOFT_END or buf[k] in SENT_END or buf[k] == " ":
                    cut = k
                    break
            if cut > 0:
                out.append(buf[:cut + 1].strip())
                buf = buf[cut + 1:]
            else:
                out.append(buf.strip())
                buf = ""
    if buf.strip():
        out.append(buf.strip())
    return [t for t in out if t]


def build_chunks(text: str, mode: str = "auto", max_chars: int = 20,
                 hard_max: int = 34, strip_punct: bool = True) -> list[dict]:
    """Turn a script into caption units: [{text, norm, line_no}]."""
    lines = [ln.strip() for ln in text.replace("\r\n", "\n").split("\n")]
    lines = [ln for ln in lines if ln]
    chunks: list[str] = []

    if mode == "line":
        for ln in lines:
            parts = split_text_line(ln, max_chars, hard_max)
            chunks.extend(parts)
    else:
        # auto: split at sentence punctuation, then merge short pieces up to max_chars
        pieces: list[str] = []
        for ln in lines:
            buf = ""
            for ch in ln:
                buf += ch
                if ch in SENT_END:
                    pieces.append(buf.strip())
                    buf = ""
            if buf.strip():
                pieces.append(buf.strip())
        merged: list[str] = []
        for piece in pieces:
            if plen(piece) > hard_max:
                merged.extend(split_text_line(piece, max_chars, hard_max))
                continue
            if merged and plen(merged[-1]) < max_chars - 4 and plen(merged[-1]) + plen(piece) <= max_chars:
                merged[-1] = merged[-1] + piece
            else:
                merged.append(piece)
        chunks = merged
        # a merged unit may still exceed hard_max after punctuation joins
        final: list[str] = []
        for c in chunks:
            final.extend(split_text_line(c, max_chars, hard_max))
        chunks = final

    out = []
    for i, c in enumerate(chunks):
        disp = strip_tail_punct(c) if strip_punct else c
        norm = clean_for_match(c)
        if not norm:
            continue
        out.append({"text": disp, "norm": norm, "line_no": i + 1, "raw": c})
    return out


def fmt_ts(seconds: float, sep: str = ",") -> str:
    seconds = max(0.0, float(seconds))
    ms = int(round(seconds * 1000.0))
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return "%02d:%02d:%02d%s%03d" % (h, m, s, sep, ms)


def write_srt(sentences: list[dict], path: str) -> None:
    lines = []
    idx = 0
    for s in sentences:
        if s.get("unmatched") and not s.get("include_unmatched"):
            continue
        idx += 1
        lines.append(str(idx))
        lines.append("%s --> %s" % (fmt_ts(s["start"]), fmt_ts(s["end"])))
        for part in str(s["text"]).split("\n"):
            lines.append(part.strip())
        lines.append("")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\r\n") as fh:
        fh.write("\n".join(lines).rstrip() + "\n")


def write_json(obj: dict, path: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with io.open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)


def non_overlap(sentences: list[dict], gap: float = 0.005, min_dur: float = 0.08) -> None:
    """Clamp neighbouring captions so they never overlap; keep ordering."""
    prev_end = -1.0
    for s in sentences:
        if s["start"] < prev_end + gap:
            s["start"] = prev_end + gap
        if s["end"] <= s["start"] + min_dur:
            s["end"] = s["start"] + min_dur
        prev_end = s["end"]


def mask_audio(src: str, ranges: list, offset: float = 0.0,
               dest_dir: str | None = None) -> str:
    """Silence every sample outside ``ranges`` (timeline seconds).

    ``offset`` is the timeline position of the first sample, so ranges can be
    absolute timeline values while the WAV itself starts at ``offset``.
    Returns the path of the temporary WAV (same path when nothing to do).
    """
    import wave

    try:
        import numpy as np
    except Exception as exc:  # noqa: BLE001
        log("[!] 未安装 numpy，跳过选中范围静音：%s" % exc)
        return src

    spans = []
    for r in ranges or []:
        try:
            a, b = float(r[0]), float(r[1])
        except Exception:  # noqa: BLE001
            continue
        if b > a:
            spans.append((a, b))
    if not spans:
        return src

    with wave.open(src, "rb") as w:
        nch, sw, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    dtype = {1: np.uint8, 2: np.int16, 4: np.int32}.get(sw)
    if dtype is None or n <= 0:
        log("[!] 采样位宽 %d 不支持，跳过选中范围静音" % sw)
        return src

    data = np.frombuffer(raw, dtype=dtype).copy()
    frames = data.reshape(-1, nch)
    total = frames.shape[0]
    t = np.arange(total, dtype=np.float64) / float(sr) + float(offset)
    keep = np.zeros(total, dtype=bool)
    for a, b in spans:
        keep |= (t >= a - 1e-6) & (t < b - 1e-6)
    # Keep one extra sample past the last kept one so the final word holds.
    if keep.any():
        last = int(np.nonzero(keep)[0][-1]) + 1
        keep[min(last, total - 1)] = True
    frames[~keep] = 0

    out_dir = Path(dest_dir or OUT_DIR)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        out_dir = temp_dir()
    name = "mask_%s.wav" % time.strftime("%H%M%S")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wo:
        wo.setnchannels(nch)
        wo.setsampwidth(sw)
        wo.setframerate(sr)
        wo.writeframes(frames.tobytes())
    blob = buf.getvalue()
    out = out_dir / name
    try:
        write_bytes_retry(out, blob)
    except OSError as exc:
        # 被杀毒软件 / 占用拦住了：换到临时目录再写一次
        out = temp_dir() / name
        log("[!] 写 %s 失败（%s），改写到 %s" % (out_dir, exc, out.parent))
        write_bytes_retry(out, blob, tries=8)
    kept = float(keep.sum()) / float(sr)
    log("只识别选中片段：%.2fs / %.2fs 保留，其余静音" % (kept, total / float(sr)))
    return str(out)
