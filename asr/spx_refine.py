"""SPX Aligner 外部整合包脚本（在「语音识别模型包」自带 python 下运行）。

三种模式：
1. 单次子进程模式（默认，兜底用）：传 --pcm --tasks --out
2. 常驻服务模式：--serve [--port 17893] [--idle-timeout 600]
   在 127.0.0.1 上提供 HTTP 接口（/health、/align、/shutdown），模型只加载一次；
   超过 --idle-timeout 秒没有任何 /align 请求会自动退出（探活 /health 不会续命）。
3. 预热/确保就绪模式：--warm
   若服务已在运行/加载中则直接等待其就绪；否则拉起常驻服务并等它就绪，输出一行 JSON。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DEFAULT_PORT_GPU = 17893
DEFAULT_PORT_CPU = 17894
DEFAULT_IDLE_TIMEOUT = 600.0


def default_port(device: str) -> int:
    return DEFAULT_PORT_CPU if str(device) == "cpu" else DEFAULT_PORT_GPU


def align_segments(aligner, pcm, sr: int, tasks: list[dict], lang: str):
    """逐段对齐并把英文词均摊成逐字母区间，返回 (results, errors)。"""
    import numpy as np
    results: list[list[dict]] = []
    errors: list[str] = []
    lang_ok = lang if lang in ("auto", "zh", "en", "mixed") else "auto"
    for t in tasks:
        txt = str(t.get("text") or "").strip()
        st = float(t.get("start") or 0.0)
        en = float(t.get("end") or st)
        i0 = max(0, int(round(st * sr)))
        i1 = min(len(pcm), int(round(en * sr)))
        seg = pcm[i0:i1]
        items: list[dict] = []
        if txt and i1 - i0 >= int(0.05 * sr):
            try:
                res = aligner.align((np.ascontiguousarray(seg, dtype=np.float32), sr), txt, language=lang_ok)
                dur = (i1 - i0) / float(sr)
                for u in res.get("words") or []:
                    w = str(u.get("word") or "").strip()
                    if not w:
                        continue
                    ws = max(0.0, min(dur, float(u.get("start") or 0.0)))
                    we = max(ws, min(dur, float(u.get("end") or ws)))
                    letters = [c for c in w if not c.isspace()]
                    n = len(letters)
                    if n == 1:
                        items.append({"ch": letters[0], "start": round(st + ws, 4), "end": round(st + we, 4)})
                    elif n > 1:
                        step = (we - ws) / n
                        for k, c in enumerate(letters):
                            items.append({"ch": c, "start": round(st + ws + k * step, 4),
                                          "end": round(st + ws + (k + 1) * step, 4)})
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{st:.1f}s: {exc}")
                items = []
        results.append(items)
    return results, errors


def http_json(port: int, method: str, path: str, obj: dict | None = None, timeout: float = 5.0):
    data = None
    headers = {"Connection": "close"}
    if obj is not None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"http://127.0.0.1:{int(port)}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def run_batch(a) -> int:
    t0 = time.time()
    out_p = Path(a.out)
    try:
        import numpy as np
        from spxalign import ForcedAligner

        pcm = np.fromfile(a.pcm, dtype=np.float32)
        lang = a.lang if a.lang in ("auto", "zh", "en", "mixed") else "auto"
        aligner = ForcedAligner(a.model, device=a.device, quality=a.quality)
        used_dev = ("cuda: " + __import__("torch").cuda.get_device_name(0)) if aligner.device.type == "cuda" else "cpu"
        tasks = json.loads(Path(a.tasks).read_text(encoding="utf-8"))
        results, errors = align_segments(aligner, pcm, a.sr, tasks, lang)
        out_p.write_text(json.dumps({"ok": True, "elapsed": round(time.time() - t0, 2), "device": used_dev,
                                     "results": results, "errors": errors}, ensure_ascii=False),
                         encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        out_p.write_text(json.dumps({"ok": False, "error": f"SPX 初始化失败: {exc}"}, ensure_ascii=False),
                         encoding="utf-8")
    return 0


class _SpxHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True


def run_server(a) -> int:
    import numpy as np
    if os.name == "nt":
        # 无控制台模式：把 fd 1/2 重定向到日志文件，供 GUI 子系统 pythonw 直接输出
        try:
            lp = open(str(Path(tempfile.gettempdir()) / f"au_spx_service_{int(a.port or default_port(a.device))}.log"), "ab", buffering=0)
            os.dup2(lp.fileno(), 1)
            os.dup2(lp.fileno(), 2)
            sys.stdout = open(1, "w", encoding="utf-8", closefd=False, buffering=1)
            sys.stderr = open(2, "w", encoding="utf-8", closefd=False, buffering=1)
        except Exception:
            pass

    port = int(a.port or default_port(a.device))
    idle_timeout = float(a.idle_timeout or DEFAULT_IDLE_TIMEOUT)
    state = {
        "ready": False,
        "error": "",
        "last_used": time.time(),
        "aligner": None,
        "used_dev": a.device,
    }
    lock = threading.Lock()

    owners = {}  # pid -> {"handle": 内核句柄, "last_seen": 心跳时间}
    owners_guard = threading.Lock()
    owners_meta = {"had": False}

    def _add_owner(pid):
        pid = int(pid)
        if pid <= 0:
            return
        h = 0
        if os.name == "nt":
            try:
                import ctypes
                h = int(ctypes.windll.kernel32.OpenProcess(0x100000, False, pid) or 0)  # SYNCHRONIZE
            except Exception:
                h = 0
        with owners_guard:
            if pid in owners:
                owners[pid]["last_seen"] = time.time()
            else:
                owners[pid] = {"handle": h, "last_seen": time.time()}
            owners_meta["had"] = True

    def _prune_owners():
        now = time.time()
        with owners_guard:
            dead = []
            for pid, ent in owners.items():
                gone = now - ent["last_seen"] > 15.0  # 15秒无面板心跳视为面板已退出
                if not gone and os.name == "nt" and ent["handle"]:
                    try:
                        import ctypes
                        gone = ctypes.windll.kernel32.WaitForSingleObject(ent["handle"], 0) == 0  # 宿主进程已终止
                    except Exception:
                        pass
                if gone:
                    dead.append(pid)
            for pid in dead:
                ent = owners.pop(pid)
                if os.name == "nt" and ent.get("handle"):
                    try:
                        import ctypes
                        ctypes.windll.kernel32.CloseHandle(ent["handle"])
                    except Exception:
                        pass
            return len(owners)

    if int(getattr(a, "owner_pid", 0) or 0):
        _add_owner(a.owner_pid)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, fmt, *args):  # 静默，避免刷日志
            pass

        def _send(self, code: int, obj: dict):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(body)
            self.wfile.flush()

        def do_OPTIONS(self):
            self._send(200, {"ok": True})

        def do_GET(self):
            if self.path.split("?")[0] == "/health":
                self._send(200, {
                    "ok": True,
                    "ready": bool(state["ready"]),
                    "loading": (not state["ready"]) and (not state["error"]),
                    "error": state["error"],
                    "device": state["used_dev"] if state["ready"] else a.device,
                    "device_pref": a.device,
                    "quality": a.quality,
                    "model": str(Path(a.model).resolve()),
                    "pid": os.getpid(),
                    "idle_timeout": idle_timeout,
                })
            else:
                self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            if self.client_address[0] != "127.0.0.1":
                self._send(403, {"ok": False, "error": "forbidden"})
                return
            route = self.path.split("?")[0]
            if route == "/owner":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                    _add_owner(int(body.get("pid") or 0))
                    self._send(200, {"ok": True})
                except Exception as exc:  # noqa: BLE001
                    self._send(400, {"ok": False, "error": f"{exc}"})
                return
            if route == "/shutdown":
                self._send(200, {"ok": True})
                threading.Thread(target=httpd.shutdown, daemon=True).start()
                return
            if route != "/align":
                self._send(404, {"ok": False, "error": "not found"})
                return
            if not state["ready"] or state["aligner"] is None:
                self._send(503, {"ok": False, "error": state["error"] or "模型仍在加载中"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                raw = base64.b64decode(payload.get("pcm_b64") or "")
                pcm = np.frombuffer(raw, dtype=np.float32)
                sr = int(payload.get("sr") or 16000)
                tasks = payload.get("tasks") or []
                lang = str(payload.get("lang") or "auto")
                with lock:
                    state["last_used"] = time.time()
                    t0 = time.perf_counter()
                    results, errors = align_segments(state["aligner"], pcm, sr, tasks, lang)
                    dt = time.perf_counter() - t0
                    state["last_used"] = time.time()
                self._send(200, {"ok": True, "results": results, "errors": errors,
                                 "device": state["used_dev"], "elapsed": round(dt, 4)})
            except Exception as exc:  # noqa: BLE001
                self._send(500, {"ok": False, "error": f"{exc}"})

    try:
        httpd = _SpxHTTPServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        sys.stderr.write(f"SPX 服务端口 {port} 已被占用: {exc}\n")
        sys.stderr.flush()
        return 3

    server_thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    server_thread.start()

    def watchdog():
        while True:
            time.sleep(1.5)
            remaining = _prune_owners()
            if owners_meta["had"] and remaining == 0:
                sys.stderr.write("所属面板/宿主(AU或PR)已全部关闭，自动释放 SPX 常驻服务\n")
                sys.stderr.flush()
                try:
                    httpd.shutdown()
                except Exception:  # noqa: BLE001
                    pass
                return
            if time.time() - state["last_used"] > idle_timeout:
                try:
                    httpd.shutdown()
                except Exception:  # noqa: BLE001
                    pass
                return

    threading.Thread(target=watchdog, daemon=True).start()

    try:
        from spxalign import ForcedAligner
        aligner = ForcedAligner(a.model, device=a.device, quality=a.quality)
        # 先跑一次小片段把 CUDA kernel 初始化做掉，不计入后续用户请求耗时
        try:
            t = np.arange(int(16000 * 1.5), dtype=np.float32) * 0.002
            align_segments(aligner, np.sin(t).astype(np.float32), 16000,
                           [{"text": "预热测试。", "start": 0.0, "end": 1.5}], "auto")
        except Exception:  # noqa: BLE001
            pass
        used_dev = ("cuda: " + __import__("torch").cuda.get_device_name(0)) if aligner.device.type == "cuda" else "cpu"
        state["aligner"] = aligner
        state["used_dev"] = used_dev
        state["last_used"] = time.time()
        state["ready"] = True
        sys.stderr.write(f"SPX 常驻服务就绪 port={port} dev={used_dev} idle_timeout={idle_timeout}\n")
        sys.stderr.flush()
    except Exception as exc:  # noqa: BLE001
        state["error"] = str(exc)
        sys.stderr.write(f"SPX 常驻服务模型加载失败: {exc}\n")
        sys.stderr.flush()

    server_thread.join()
    # torch/CUDA 后台线程有时会让解释器退出卡住，这里直接结束进程
    os._exit(0)
    return 0


def spawn_detached_server(model: str, device: str, quality: str, port: int, idle_timeout: float, owner_pid: int = 0) -> None:
    helper = str(Path(__file__).resolve())
    py = sys.executable
    pyw = str(Path(py).with_name("pythonw.exe"))
    if os.path.exists(pyw):
        py = pyw  # GUI 子系统解释器，不分配控制台窗口
    log_path = Path(tempfile.gettempdir()) / f"au_spx_service_{int(port)}.log"
    cmd = [py, "-X", "utf8", helper, "--serve",
           "--model", model, "--device", device, "--quality", quality,
           "--port", str(int(port)), "--idle-timeout", str(float(idle_timeout)), "--owner-pid", str(int(owner_pid))]
    env = dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1",
               TRANSFORMERS_OFFLINE="1", TOKENIZERS_PARALLELISM="false")
    inner = subprocess.list2cmdline(cmd)
    cmdline = inner  # pythonw 为 GUI 子系统且无 cmd /c 包装，不创建控制台窗口
    ps = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
          "-Arguments @{ CommandLine = '" + cmdline.replace("'", "''") + "' }; "
          "if ($null -eq $r -or $r.ReturnValue -ne 0) { exit 1 }; exit 0")
    enc = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
    ps_exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if os.name == "nt":
        try:
            rc = subprocess.run([str(ps_exe), "-NoProfile", "-EncodedCommand", enc],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=25, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
            if rc == 0:
                return
        except Exception:
            pass
    log_f = open(log_path, "ab", buffering=0)
    base_flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                  | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    for fl in (base_flags, getattr(subprocess, "DETACHED_PROCESS", 0)):  # 注意 DETACHED_PROCESS 不与 CREATE_NO_WINDOW 混用
        try:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log_f, stderr=log_f,
                             close_fds=True, creationflags=fl, env=env)
            break
        except OSError:
            continue
    log_f.close()


def _wait_port_free(port: int, seconds: float = 5.0) -> None:
    end = time.time() + seconds
    while time.time() < end:
        try:
            http_json(port, "GET", "/health", timeout=0.5)
        except Exception:  # noqa: BLE001
            return
        time.sleep(0.2)


def run_warm(a) -> int:
    model_abs = str(Path(a.model).resolve())
    port = int(a.port or default_port(a.device))
    idle_timeout = float(a.idle_timeout or DEFAULT_IDLE_TIMEOUT)
    timeout = float(a.timeout or 90.0)
    deadline = time.time() + timeout

    try:
        h = http_json(port, "GET", "/health", timeout=0.8)
    except Exception:  # noqa: BLE001
        h = None

    # 已有服务在跑但配置不匹配或已报错：礼貌关掉再起新的
    if h and (h.get("error") or str(h.get("model") or "") != model_abs
              or str(h.get("quality")) != str(a.quality) or str(h.get("device_pref")) != str(a.device)):
        try:
            http_json(port, "POST", "/shutdown", obj={}, timeout=2.0)
        except Exception:  # noqa: BLE001
            pass
        _wait_port_free(port, 6.0)
        h = None

    if h is None:
        spawn_detached_server(model_abs, a.device, a.quality, port, idle_timeout, int(getattr(a, "owner_pid", 0) or 0))

    last_err = ""
    while time.time() < deadline:
        try:
            hh = http_json(port, "GET", "/health", timeout=2.0)
            if hh.get("ready"):
                print(json.dumps({"ok": True, "port": port, "device": hh.get("device"), "quality": hh.get("quality")},
                                 ensure_ascii=False), flush=True)
                return 0
            if hh.get("error"):
                last_err = str(hh.get("error"))
                break
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
        time.sleep(0.25)
    print(json.dumps({"ok": False, "error": last_err or "预热超时"}, ensure_ascii=False), flush=True)
    return 1


def main() -> None:
    ap = argparse.ArgumentParser(description="SPX 外部对齐工具（单次 / 常驻服务 / 预热）")
    ap.add_argument("--model", required=True)
    ap.add_argument("--quality", default="fast", choices=["fast", "balanced", "pro"])
    ap.add_argument("--device", default="auto")
    ap.add_argument("--lang", default="auto")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--warm", action="store_true")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT)
    ap.add_argument("--timeout", type=float, default=90.0)
    ap.add_argument("--owner-pid", type=int, default=0)
    ap.add_argument("--pcm")
    ap.add_argument("--sr", type=int, default=16000)
    ap.add_argument("--tasks")
    ap.add_argument("--out")
    a = ap.parse_args()

    if a.serve:
        rc = run_server(a)
    elif a.warm:
        rc = run_warm(a)
    else:
        if not (a.pcm and a.tasks and a.out):
            ap.error("单次模式需要 --pcm --tasks --out")
        rc = run_batch(a)
    sys.exit(rc)


if __name__ == "__main__":
    main()
