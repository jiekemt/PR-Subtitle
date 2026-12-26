# -*- coding: utf-8 -*-
"""PR 字幕助手 · 命令行入口（面板调用 / 也可手动跑）。

用法：
  python pr_run.py info
  python pr_run.py asr   --audio a.wav --json out.json --srt out.srt [--lang zh] [--max-chars 20]
  python pr_run.py align --audio a.wav --script script.txt --json out.json --srt out.srt [--mode auto|line]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import pr_common as pc
import script_align as sa


def _ns(a) -> argparse.Namespace:
    """transcribe.py 参数命名空间：统一 crispasr + 外置模型包 + SPX 对齐。

    个性化模型分工：识别音频(asr) = qwen3-asr-0.6b-q8_0；文稿匹配(align) = sensevoice-small-q8_0。
    """
    pack = pc.resolve_pack_root(getattr(a, "model_pack", "") or "")
    kind = "sensevoice" if getattr(a, "cmd", "") == "align" else "qwen3"
    mdl = str(getattr(a, "model", "") or "") or str(pc.pack_asr_model(pack, kind))
    return argparse.Namespace(
        cmd=getattr(a, "cmd", ""),
        model_pack=str(pack),
        spx_root=str(pack),
        asr_model=kind,
        spx_quality=str(getattr(a, "spx_quality", "fast") or "fast"),
        spx_device="auto",
        no_spx_service=False,
        audio=a.audio,
        lang=a.lang,
        device="auto",
        offset=0.0,
        pad=0.0,
        max_chars=a.max_chars,
        chars_tol=4,
        hard_max=a.hard_max,
        max_gap=a.max_gap,
        max_dur=a.max_dur,
        engine="crispasr",
        crispa_model=mdl,
        crispa_aligner="",
        no_gpu=a.no_gpu,
        crispa_whole=False,
        hotwords=a.hotwords,
        script="",
        segment="off",
        silence_db=None,
        noise_db=a.noise_db,
        min_silence=a.min_silence,
        split_max=a.split_max,
        split_min=a.split_min,
        no_split=a.no_split,
        dedupe=False,
        no_snap=True,
        snap_window=a.snap_window,
    )


def _snap(sentences: list[dict], audio: str, window: float, noise_db: float | None) -> int:
    try:
        from snap import snap_sentences
        before = [(s["start"], s["end"]) for s in sentences]
        snap_sentences(sentences, audio, window=max(0.05, min(2.0, window)),
                       log=pc.log, noise_floor=noise_db)
        return sum(1 for (a, b), s in zip(before, sentences)
                   if abs(a - s["start"]) > 0.001 or abs(b - s["end"]) > 0.001)
    except Exception as exc:  # noqa: BLE001
        pc.log("[!] 时间戳吸附跳过：%s" % exc)
        return 0


def _finalize(sentences: list[dict], offset: float, strip: bool = True) -> None:
    for s in sentences:
        s["start"] = round(s["start"] + offset, 3)
        s["end"] = round(s["end"] + offset, 3)
    pc.non_overlap(sentences)
    for i, s in enumerate(sentences):
        s["index"] = i + 1
        if strip:
            s["text"] = pc.clean_caption(s["text"])
        s.pop("words", None)


def _write(sentences: list[dict], meta: dict, json_path: str, srt_path: str,
           keep_unmatched: bool) -> None:
    for s in sentences:
        s["include_unmatched"] = bool(keep_unmatched)
    pc.write_srt(sentences, srt_path)
    obj = {"ok": True, "sentences": sentences,
           "stats": {
               "count": len(sentences),
               "unmatched": sum(1 for s in sentences if s.get("unmatched")),
               "duration": max([s["end"] for s in sentences], default=0.0),
           }}
    obj.update(meta)
    pc.write_json(obj, json_path)


def cmd_info(a) -> int:
    pack = pc.resolve_pack_root(getattr(a, "model_pack", "") or "")
    pc.prepare_pack_env(pack)
    qwen_gguf = pc.pack_asr_model(pack, "qwen3")
    sv_gguf = pc.pack_asr_model(pack, "sensevoice")
    spx_dir = pc.pack_spx_model(pack)
    spx_ok = (spx_dir / "model.json").exists() and (spx_dir / "weights.safetensors").exists()
    py = pc.pack_python(pack)
    pack_ok = py.exists() and qwen_gguf.exists() and sv_gguf.exists() and spx_ok
    info = {"ok": pack_ok, "root": str(ROOT), "pack": str(pack),
            "python": sys.version.split()[0],
            "pack_python": py.exists(),
            "model": qwen_gguf.exists(), "model_sv": sv_gguf.exists(),
            "spx": spx_ok, "aligner": spx_ok,
            "model_path": str(qwen_gguf), "spx_path": str(spx_dir)}
    try:
        import crispasr
        info["crispasr"] = getattr(crispasr, "__version__", "?")
    except Exception as exc:  # noqa: BLE001
        info["crispasr"] = None
        info["error"] = str(exc)
    print(json.dumps(info, ensure_ascii=False))
    return 0 if pack_ok else 2


def _mute_ranges(a) -> list:
    raw = getattr(a, "mute_outside", "") or ""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        pc.log('[!] --mute-outside 不是合法 JSON：%s' % raw[:120])
        return []
    out = []
    for r in data if isinstance(data, list) else []:
        try:
            span = [float(r[0]), float(r[1])]
        except Exception:  # noqa: BLE001
            continue
        if span[1] > span[0]:
            out.append(span)
    return out


def _audio_for_run(a) -> str:
    """Silence everything outside the selected ranges, keep timeline offset."""
    spans = _mute_ranges(a)
    if not spans:
        return a.audio
    try:
        return pc.mask_audio(a.audio, spans, a.offset)
    except Exception as exc:  # noqa: BLE001
        pc.log("[!] 选中范围静音失败，改为整段识别：%s" % exc)
        pc.log("[!] 若反复出现，多半是安全软件（火绒/Defender）拦住了写盘，"
               "重试一次或把插件目录加入白名单。")
        return a.audio


def cmd_asr(a) -> int:
    t0 = time.time()
    pc.progress(0.03, "读取音频")
    audio_in = _audio_for_run(a)
    ns = _ns(a)
    ns.audio = audio_in
    import transcribe as tr

    pc.progress(0.10, "识别语音")
    words, meta = tr.transcribe(ns)
    if not words:
        raise RuntimeError("没有识别到语音内容（音频可能没有人声）")
    pc.progress(0.62, "断句")
    sentences = tr.to_sentences(words, ns)
    if not sentences:
        raise RuntimeError("断句结果为空")
    snapped = 0
    if not a.no_snap:
        pc.progress(0.80, "吸附静音边界")
        snapped = _snap(sentences, audio_in, a.snap_window, a.noise_db)
    _finalize(sentences, a.offset, not a.no_strip)
    meta = {"mode": "asr", "engine": meta.get("engine"),
            "engine_mode": "qwen3-asr-0.6b" if a.cmd == "asr" else "sensevoice-small", "device": meta.get("device"),
            "language": meta.get("language"), "audio": a.audio,
            "elapsed": round(time.time() - t0, 2), "snapped": snapped,
            "split": meta.get("split"), "offset": a.offset}
    _write(sentences, meta, a.json, a.srt, True)
    pc.progress(1.0, "完成")
    pc.log("")
    pc.log("共 %d 句，用时 %.1fs → %s" % (len(sentences), time.time() - t0, a.srt))
    return 0


def cmd_align(a) -> int:
    t0 = time.time()
    text = pc.read_script(a.script)
    chunks = pc.build_chunks(text, mode=a.mode, max_chars=a.max_chars,
                             hard_max=a.hard_max, strip_punct=not a.keep_punct)
    if not chunks:
        raise RuntimeError("文稿为空或没有可识别的文字")
    pc.log("文稿 %d 行 / %d 字" % (len(chunks), sum(len(c["norm"]) for c in chunks)))
    pc.progress(0.05, "识别音频")
    audio_in = _audio_for_run(a)
    ns = _ns(a)
    ns.audio = audio_in
    import transcribe as tr

    words, meta = tr.transcribe(ns)

    # 识别后按标准文稿逐字校正同音错字（AU 字幕助手同款）：
    # 只把读错的字改回文稿写法，时间戳一个字都不动。校正过的文本再去对齐，
    # 锚点更密、逐字匹配率更高，也不会因为同音错字把整行误判成未匹配。
    pc.progress(0.58, "按文稿校正错字")
    fixed = tr.apply_script_correction(words, text)
    if fixed:
        pc.log("文稿校正：替换 %d 字（文稿 %d 字符，只改字不动时间）" % (fixed, len(text)))
    else:
        pc.log("文稿校正：没有需要替换的字（识别结果与文稿一致或相差太多）")
    method = "asr-anchor"
    stats = {"match_rate": 0.0, "unmatched": 0}
    warnings = []
    if not words:
        raise RuntimeError("音频里没有识别到语音，无法定位文稿（请确认音频与文稿是否对得上）")
    pc.progress(0.60, "匹配文稿")
    res = sa.align_chunks(chunks, words, offset=0.0)
    sentences = res["sentences"]
    stats.update({"match_rate": res["match_rate"], "unmatched": res["unmatched"]})
    if res["match_rate"] < 0.35:
        warnings.append("文稿与音频疑似对不上（逐字匹配仅 %.0f%%）：未匹配的行不会写入字幕，"
                        "请检查文稿是否属于这段音频" % (res["match_rate"] * 100))

    if a.no_snap:
        pass
    else:
        pc.progress(0.82, "吸附静音边界")
        matched = [s for s in sentences if not s.get("unmatched")]
        if matched:
            _snap(matched, audio_in, a.snap_window, a.noise_db)
    sa.interpolate_unmatched(sentences)
    _finalize(sentences, a.offset, not a.no_strip)
    meta = {"mode": "script", "method": method, "engine": meta.get("engine"),
            "hotwords": ns.hotwords, "split": meta.get("split"),
            "script_fix": fixed,
            "engine_mode": "qwen3-asr-0.6b" if a.cmd == "asr" else "sensevoice-small",
            "language": meta.get("language"), "audio": a.audio, "script": a.script,
            "match_rate": round(res["match_rate"], 4),
            "algo": "standard",
            "elapsed": round(time.time() - t0, 2), "warnings": warnings, "offset": a.offset}
    _write(sentences, meta, a.json, a.srt, a.keep_unmatched)
    pc.progress(1.0, "完成")
    unmatched = sum(1 for s in sentences if s.get("unmatched"))
    pc.log("")
    pc.log("对齐完成：%d 行，未匹配 %d 行，逐字匹配率 %.1f%%，用时 %.1fs" %
           (len(sentences), unmatched, stats.get("match_rate", 0) * 100, time.time() - t0))
    if unmatched:
        pc.log("[!] 未匹配行默认不写入 SRT；可在列表里修改或勾选「包含未匹配」")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="PR 字幕助手")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--audio", required=True)
        p.add_argument("--json", required=True)
        p.add_argument("--srt", required=True)
        p.add_argument("--lang", default="zh")
        p.add_argument("--model", default="", help="显式指定识别 GGUF（默认按模式从模型包取）")
        p.add_argument("--aligner", default="", help=argparse.SUPPRESS)
        p.add_argument("--no-gpu", action="store_true")
        p.add_argument("--max-chars", type=int, default=20)
        p.add_argument("--hard-max", type=int, default=34)
        p.add_argument("--max-gap", type=float, default=0.45)
        p.add_argument("--max-dur", type=float, default=8.0)
        p.add_argument("--noise-db", type=float, default=-48.0)
        p.add_argument("--split-max", type=float, default=60.0, dest="split_max")
        p.add_argument("--split-min", type=float, default=8.0, dest="split_min")
        p.add_argument("--no-split", action="store_true")
        p.add_argument("--min-silence", type=float, default=0.15)
        p.add_argument("--snap-window", type=float, default=0.45)
        p.add_argument("--no-snap", action="store_true")
        p.add_argument("--offset", type=float, default=0.0)
        p.add_argument("--no-strip", action="store_true")
        p.add_argument("--hotwords", default="")
        p.add_argument("--mute-outside", default="", dest="mute_outside")
        p.add_argument("--model-pack", default="", dest="model_pack", help="「语音识别模型包」根目录")
        p.add_argument("--spx-quality", default="fast", dest="spx_quality", choices=["fast", "balanced", "pro"])

    p_info = sub.add_parser("info")
    p_info.add_argument("--model-pack", default="", dest="model_pack")

    p_asr = sub.add_parser("asr")
    common(p_asr)

    p_al = sub.add_parser("align")
    common(p_al)
    p_al.add_argument("--script", required=True)
    p_al.add_argument("--mode", default="auto", choices=["auto", "line"])
    p_al.add_argument("--keep-punct", action="store_true")
    p_al.add_argument("--keep-unmatched", action="store_true")
    return ap


def release_gpu(quiet=False) -> None:
    """Drop the GGML/CUDA allocations before the process goes away.

    Windows only reclaims VRAM when the last CUDA context dies; the interpreter
    would normally do that on its own, but ggml teardown can be slow, so ask
    CrispASR to drop its cached aligner, collect garbage and leave at once.
    """
    gc = None
    try:
        import gc as _gc
        gc = _gc
        gc.collect()
    except Exception:  # noqa: BLE001
        pass
    try:
        import crispasr as c
        if hasattr(c, "free_aligner_cache"):
            c.free_aligner_cache()
    except Exception:  # noqa: BLE001
        pass
    try:
        if gc is not None:
            gc.collect()
    except Exception:  # noqa: BLE001
        pass
    if not quiet:
        try:
            pc.log("已释放显存与模型缓存")
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    a = build_parser().parse_args()
    pack = pc.resolve_pack_root(getattr(a, "model_pack", "") or "")
    pc.prepare_pack_env(pack)
    pack_py = pc.pack_python(pack)
    try:
        same_py = pack_py.exists() and Path(sys.executable).resolve() == pack_py.resolve()
    except OSError:
        same_py = False
    if not same_py and pack_py.exists() and os.environ.get("PR_PACK_REEXEC") != "1":
        import subprocess
        argv = list(sys.argv[1:])
        if "--model-pack" not in argv:
            argv += ["--model-pack", str(pack)]
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PR_PACK_REEXEC="1")
        rc = subprocess.call([str(pack_py), "-X", "utf8", str(Path(__file__).resolve())] + argv, env=env)
        sys.stdout.flush()
        sys.stderr.flush()
        return int(rc)
    code = 3
    try:
        if a.cmd == "info":
            code = cmd_info(a)
        elif a.cmd == "asr":
            code = cmd_asr(a)
        elif a.cmd == "align":
            code = cmd_align(a)
        else:
            code = 2
    except Exception as exc:  # noqa: BLE001
        pc.log("[x] " + str(exc))
        pc.log(traceback.format_exc())
        try:
            payload = {"ok": False, "error": str(exc)}
            json_path = getattr(a, "json", "")
            if json_path:
                pc.write_json(payload, json_path)
        except Exception:  # noqa: BLE001
            pass
        code = 3
    release_gpu(quiet=(a.cmd == "info"))
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass
    # 直接退出：CUDA 上下文随进程消失，显存在任务结束的那一刻归还，
    # 不用等解释器把线程和缓存慢慢收干净。
    os._exit(0 if code == 0 else code)


if __name__ == "__main__":
    main()
