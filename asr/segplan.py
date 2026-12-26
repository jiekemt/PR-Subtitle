# -*- coding: utf-8 -*-
"""PR 字幕助手 · 识别前的自适应切分

为什么需要它
------------
crispasr 对长音频会在内部按固定窗口（实测 120s）硬切，切点落在哪里完全
不看语音内容；一句完整的话被从中间切开后，模型只听到半句，识别结果就会
出错，切点前后的时间戳也会错位。所以这里在**送进模型之前**先自己切一遍：
切点一律落在句子之间的静音里，并且每段长度都远小于那个硬上限。

算法
----
1. 10ms 帧能量包络 → 静音阈值同时看两个东西：
   * 绝对阈值：用户设的「默认音频底噪」+10dB（与时间戳吸附同一套口径），
     没给就按这段音频的能量分布估（10 分位 +12dB，夹在 -55..-38）；
   * 自适应阈值：局部语音电平（约 3s 中位能量）往下 14dB——录音底噪偏大、
     绝对阈值失效时靠它照样能找到气口。
   两者取高：只会把「相对安静」的地方算静音，不会把整段判成静音。
2. 找出所有不短于 ``min_silence`` 的静音段（气口），40ms 以内的能量凹坑
   先闭合掉，避免把音节之间的换气当成边界。
3. 从当前位置往后看 ``max_sec`` 秒，在这一窗口里挑一个气口当切点：
   气口越长越像句子边界（加权），越靠近理想长度越不浪费窗口（加权）。
4. 窗口里没有气口就把窗口放宽到 ``max_sec * 1.4`` 找下一个气口；再没有
   就退到窗口端点附近能量最低的一帧（最安静的地方）切，并记一次 soft_cut。
5. 每段至少 ``min_sec`` 秒；切点贴着气口后段，保证下一段自带句头静音，
   不会把句首的辅音吃掉。

对外只有 :func:`plan`。
"""
from __future__ import annotations

import math

NOISE_TO_SEG = 10.0   # 用户「默认音频底噪」→ 静音阈值的偏移（与 snap.py 一致）
ADAPT_DROP = 12.0     # 自适应阈值：局部语音电平往下多少 dB 算静音
BRIDGE = 0.04         # 能量凹坑短于这个时长就闭合（音节之间的换气，不是边界）


def _frames(pcm, sr: int, hop: float = 0.01):
    """10ms 帧能量（dBFS）。返回 (db 数组, 帧长秒)。"""
    import numpy as np

    n_frame = max(1, int(round(hop * sr)))
    arr = np.asarray(pcm, dtype=np.float32).reshape(-1)
    n = len(arr) // n_frame
    if n < 2:
        return np.array([-120.0], dtype=np.float32), hop
    x = arr[: n * n_frame].reshape(n, n_frame)
    rms = np.sqrt(np.mean(x * x, axis=1) + 1e-12)
    db = 20.0 * np.log10(rms + 1e-9)
    return db.astype(np.float32), float(n_frame) / float(sr)


def _abs_threshold(db, noise_db):
    """绝对静音阈值：与 snap.pick_threshold 同一口径。"""
    import numpy as np

    nf = None
    try:
        if noise_db is not None:
            nf = float(noise_db)
            if not (nf == nf and nf < 0):
                nf = None
    except (TypeError, ValueError):
        nf = None
    if nf is not None:
        return min(max(nf + NOISE_TO_SEG, -80.0), -20.0)
    floor = float(np.percentile(db, 10))
    # 上界比吸附那套（-38）放松一点：噪声大的录音，气口本身就在 -30 上下
    return min(max(floor + 12.0, -55.0), -25.0)


def _local_level(db, hop: float, block: float = 0.5, smooth: float = 3.0):
    """局部语音电平（块中位数 + 滑动平均，约 smooth 秒窗口）。"""
    import numpy as np

    n = len(db)
    b = max(1, int(round(block / hop)))
    nb = (n + b - 1) // b
    buf = np.full(nb * b, -120.0, dtype=np.float32)
    buf[:n] = db
    med = np.median(buf.reshape(nb, b), axis=1).astype(np.float32)
    k = max(1, int(round(smooth / block)) | 1)
    pad = np.pad(med, (k // 2, k // 2), mode="edge")
    smooth_med = np.convolve(pad, np.ones(k, dtype=np.float32) / float(k), mode="valid")
    return np.repeat(smooth_med, b)[:n]


def _speech_mask(db, thr_map, bridge: float, hop: float):
    """有声掩码，顺带把很短的凹坑闭合成有声。"""
    import numpy as np

    m = db >= thr_map
    for _ in range(max(0, int(round(bridge / hop)))):
        if len(m) < 3:
            break
        holes = (~m[1:-1]) & m[:-2] & m[2:]
        if not holes.any():
            break
        m[1:-1] |= holes
    return m


def _gaps_from_mask(mask, hop: float, min_sil: float):
    """静音段 [(起, 止)]（秒），只留不短于 min_sil 的。"""
    out = []
    need = max(1, int(round(min_sil / hop)))
    n = len(mask)
    i = 0
    quiet = ~mask
    while i < n:
        if quiet[i]:
            j = i
            while j < n and quiet[j]:
                j += 1
            if j - i >= need:
                out.append((i * hop, j * hop))
            i = j
        else:
            i += 1
    return out


def _quietest(db, hop: float, lo: float, hi: float):
    """[lo, hi] 里最安静的一帧中心时刻；越界返回 None。"""
    import numpy as np

    n = len(db)
    i0 = max(0, int(math.floor(lo / hop)))
    i1 = min(n, int(math.ceil(hi / hop)))
    if i1 - i0 < 1:
        return None
    k = i0 + int(np.argmin(db[i0:i1]))
    return (k + 0.5) * hop


def _cut_in_gap(gap, pad: float = 0.12) -> float:
    """气口里的切点：贴着气口后段切，让下一段自带一点句头静音。"""
    g0, g1 = gap
    glen = g1 - g0
    if glen <= 0:
        return g0
    return g1 - min(pad, 0.4 * glen)


def plan(pcm, sr: int, max_sec: float = 60.0, min_sec: float = 8.0,
         min_silence: float = 0.15, noise_db: float | None = None,
         threshold_db: float | None = None, stretch: float = 1.4):
    """把音频规划成若干识别段。

    ``noise_db`` 是「底噪」（真机上比它高 10dB 才算说话，PR 面板的「默认音频底噪」）；
    ``threshold_db`` 是**绝对静音阈值**（低于它就算静音）——AU 面板的「静音」直接是
    这个值，所以 AU 走这个参数、不再加 10dB。两者都给时 ``threshold_db`` 优先。

    返回 ``(segs, info)``：``segs`` 是 ``[(起, 止)]``（秒，首尾相接、覆盖全片），
    ``info`` 里有底噪 / 阈值 / 气口数 / 没找到气口而切在最安静处的次数。
    """
    import numpy as np

    arr = np.asarray(pcm, dtype=np.float32).reshape(-1)
    total = float(len(arr)) / float(sr) if sr else 0.0
    info = {
        "total": round(total, 3),
        "floor_db": None,
        "threshold_db": None,
        "gaps": 0,
        "soft_cuts": 0,
        "max_sec": float(max_sec),
        "min_sec": float(min_sec),
    }
    if total <= 0.2:
        return [(0.0, max(total, 0.0))], info
    max_sec = max(4.0, float(max_sec))
    min_sec = max(1.0, min(float(min_sec), max_sec * 0.8))
    slack = min(3.0, 0.1 * max_sec)
    if total <= max_sec + slack:
        return [(0.0, total)], info

    db, hop = _frames(arr, sr)
    info["floor_db"] = round(float(np.percentile(db, 10)), 1)
    if threshold_db is not None:
        # AU 口径：面板「静音」给的就是绝对阈值，完全按它来——不加自适应，
        # 否则自适应会把用户设的 -58 抬到 -34，用户调了等于没调。
        thr_val = min(max(float(threshold_db), -99.0), -10.0)
        thr_map = np.full(db.shape, thr_val, dtype=np.float32)
        info["threshold_db"] = round(float(thr_val), 1)
    else:
        # PR 口径：给的是底噪，阈值 = 底噪 + 10，再用「局部语音电平 -12dB」自适应抬高
        thr_abs = _abs_threshold(db, noise_db)
        local = _local_level(db, hop)
        thr_map = np.maximum(thr_abs, local - ADAPT_DROP)
        # 阈值不能高到把（相对）连续的语音也判成静音：最多到局部电平下 6 dB
        thr_map = np.minimum(thr_map, local - 6.0)
        info["threshold_db"] = round(float(np.median(thr_map)), 1)

    mask = _speech_mask(db, thr_map, BRIDGE, hop)
    gaps = _gaps_from_mask(mask, hop, max(0.08, float(min_silence)))
    info["gaps"] = len(gaps)

    segs = []
    pos = 0.0
    guard = 0
    while total - pos > max_sec + slack:
        guard += 1
        if guard > 100000:
            break
        lo = pos + max(min_sec, max_sec * 0.40)
        hi = pos + max_sec
        cut = None

        # 1) 窗口内（或跨越窗口）的气口：长气口优先，其次靠后
        cand = [g for g in gaps if g[0] < hi and g[1] > lo]

        def score(g) -> float:
            glen = min(g[1] - g[0], 1.5)
            center = 0.5 * (g[0] + g[1])
            late = max(0.0, (hi - center) / max_sec)
            return glen - 1.2 * late

        if cand:
            cut = min(max(_cut_in_gap(max(cand, key=score)), lo), hi)

        # 2) 放宽窗口，找窗口后面的第一个气口
        if cut is None:
            hard = pos + max_sec * max(1.05, float(stretch))
            nxt = [g for g in gaps if hi <= g[0] <= hard]
            if nxt:
                cut = min(_cut_in_gap(nxt[0]), hard)

        # 3) 实在没有气口：切在端点附近最安静的一帧
        if cut is None:
            cut = _quietest(db, hop, hi - 1.5, hi + 1.5)
            if cut is not None:
                info["soft_cuts"] += 1

        if cut is None or cut <= pos + 0.5:
            cut = hi
        cut = min(max(cut, pos + 0.5), total - 0.05)
        segs.append((pos, cut))
        pos = cut

    segs.append((pos, total))
    segs = [(a, b) for a, b in segs if b - a > 0.02]
    return segs, info


def describe(info: dict, segs) -> str:
    """给日志用的一行说明。"""
    if len(segs) <= 1:
        return "整段识别（%.1fs）" % float(info.get("total") or 0.0)
    parts = ["按静音切成 %d 段" % len(segs)]
    if info.get("threshold_db") is not None:
        parts.append("底噪 %.0f dB / 阈值 %.0f dB" %
                     (float(info.get("floor_db") or 0), float(info["threshold_db"])))
    parts.append("气口 %d 处" % int(info.get("gaps") or 0))
    if info.get("soft_cuts"):
        parts.append("%d 处无气口，切在最安静处" % int(info["soft_cuts"]))
    parts.append("单段最长 %.0fs" % float(info.get("max_sec") or 0))
    return "，".join(parts)


# ---------------------------------------------------------------------------
# 自测：合成音频，检查切点确实落在安静处
# ---------------------------------------------------------------------------
def _selftest() -> int:
    import numpy as np

    sr = 16000
    rng = np.random.default_rng(0)
    ok = True

    def speech(dur, amp=0.18):
        n = int(dur * sr)
        t = np.arange(n) / float(sr)
        # 音节级起伏（约 4Hz），不会掉到静音
        env = 0.70 + 0.30 * np.sin(2 * np.pi * 4.0 * t)
        return (amp * env * np.sin(2 * np.pi * 220 * t) +
                amp * 0.15 * rng.standard_normal(n)).astype(np.float32)

    def silence(dur):
        return (0.0004 * rng.standard_normal(int(dur * sr))).astype(np.float32)

    def check(name, pcm, max_sec, case):
        nonlocal ok
        segs, info = plan(pcm, sr, max_sec=max_sec)
        total = len(pcm) / float(sr)
        assert segs[0][0] == 0.0 and abs(segs[-1][1] - total) < 1e-6, segs
        assert all(b > a for a, b in segs), segs
        if case == "continuous":
            assert max_sec * 1.4 + 1e-6 >= max(b - a for a, b in segs), segs
        db, hop = _frames(np.asarray(pcm, np.float32), sr)
        quiet_level = float(np.percentile(db, 10))
        speech_level = float(np.percentile(db, 75))
        for a, _b in segs[1:]:
            k = min(len(db) - 1, max(0, int(a / hop)))
            level = float(np.min(db[max(0, k - 3):k + 4]))
            # 切点附近必须明显低于语音电平
            if level > speech_level - 6.0:
                ok = False
                print("  [x] %s max=%.0f 切点 %.2fs 电平 %.1f dB 太高" %
                      (name, max_sec, a, level))
        print("  %-11s max=%2.0fs → %2d 段（安静处 %d dB / 语音 %.0f dB）%s" %
              (name, max_sec, len(segs), quiet_level, speech_level,
               describe(info, segs)))
        if not (segs[1:] and len(segs) > 1):
            print("  [x] %s 没有切开" % name)
            ok = False

    # A：语音块 + 长短交替的气口（模拟正常口播）
    pieces, t = [], 0.0
    for i in range(40):
        d = 2.0 + (i % 3) * 0.7
        pieces.append(speech(d))
        t += d
        g = 0.14 if i % 4 else 0.60
        pieces.append(silence(g))
        t += g
    a_pcm = np.concatenate(pieces)

    # B：连续说话、几乎没有气口（最坏情况）
    b_pcm = np.concatenate([speech(2.6) for _ in range(40)])

    for max_sec in (10.0, 20.0, 60.0):
        check("正常口播", a_pcm, max_sec, "normal")
    for max_sec in (10.0, 60.0):
        check("连续无气口", b_pcm, max_sec, "continuous")

    # C：底噪很大（-30dB 环境噪声），气口只比语音低 12dB
    noisy = []
    for i in range(30):
        noisy.append(speech(2.2, amp=0.25))
        noisy.append((0.03 * rng.standard_normal(int(0.5 * sr))).astype(np.float32))
    c_pcm = np.concatenate(noisy)
    check("强底噪", c_pcm, 20.0, "normal")

    print("自测%s" % ("通过" if ok else "失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys

    sys.exit(_selftest())
