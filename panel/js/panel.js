// panel.js - PR Subtitle Assistant CEP panel
// Flow: Premiere timeline -> export WAV -> local CrispASR -> editable captions -> SRT -> caption track.
(function () {
"use strict";

// ---------------------------------------------------------------- node bridge
var cs = new CSInterface();
var node = { fs: null, path: null, cp: null };
try {
  if (typeof require === "function") {
    node.fs = require("fs");
    node.path = require("path");
    node.cp = require("child_process");
  }
} catch (e) { /* no node: read-only mode */ }

// ---- 安装目录定位 ----
// 注意：部分 CEP 版本的 getSystemPath 返回的是 file:///C:/... 形式的 URL，
// location.href/pathname 也可能带 file:// 前缀，必须先归一化再校验文件是否存在。
function normPath(p) {
  if (!p) { return ""; }
  p = String(p);
  try { p = decodeURIComponent(p); } catch (e) {}
  p = p.replace(/\\/g, "/").replace(/^\s+|\s+$/g, "");
  if (/^file:/i.test(p)) {
    p = p.replace(/^file:\/*/i, "");
    if (/^\/[A-Za-z]:\//.test(p)) { p = p.slice(1); }
    else if (!/^[A-Za-z]:\//.test(p)) { p = "//" + p.replace(/^\/+/, ""); }
  }
  if (/^\/[A-Za-z]:\//.test(p)) { p = p.slice(1); }
  return p.replace(/\/+$/, "");
}

function isRoot(p) {
  if (!p || !node.fs) { return false; }
  try { return node.fs.existsSync(p + "/asr/pr_run.py"); } catch (e) { return false; }
}

var ROOT = (function () {
  var cands = [];
  function add(p) {
    p = normPath(p);
    if (p && cands.indexOf(p) < 0) { cands.push(p); }
    // Junction 直接指向 panel/ 时，扩展路径的 realpath 父目录才是含 asr/ 的项目根
    if (p && node.fs) {
      try {
        var rp = node.fs.realpathSync(p).split(String.fromCharCode(92)).join("/");
        var par = rp.slice(0, rp.lastIndexOf("/"));
        if (par && cands.indexOf(par) < 0) { cands.push(par); }
      } catch (e) {}
    }
  }
  function addLoc(v) {
    try { add(String(v).replace(/\/panel\/index\.html.*$/i, "")); } catch (e) {}
  }
  try { add(cs.getSystemPath(SystemPath.EXTENSION)); } catch (e) {}
  try { addLoc(window.location.href); } catch (e) {}
  try { addLoc(window.location.pathname); } catch (e) {}
  // CEP 扩展目录里挨个找：安装包换过目录名、用了 Junction 也能定位
  try {
    var extDir = "";
    if (typeof process !== "undefined" && process.env && process.env.APPDATA) {
      extDir = normPath(process.env.APPDATA) + "/Adobe/CEP/extensions";
    }
    if (extDir && node.fs && node.fs.existsSync(extDir)) {
      var names = node.fs.readdirSync(extDir);
      for (var i = 0; i < names.length; i++) { add(extDir + "/" + names[i]); }
    }
  } catch (e) {}
  for (var c = 0; c < cands.length; c++) {
    if (isRoot(cands[c])) {
      var p = cands[c];
      try { p = node.fs.realpathSync(p).replace(/\\/g, "/"); } catch (e2) {}
      return p;
    }
  }
  return cands.length ? cands[0] : "";
})();
var ROOT_ASCII = /^[\x20-\x7E]+$/.test(ROOT);

var OUT = ROOT + "/out";
var DEFAULT_MODEL_PACK = "C:/Adobe/Speech-Model-Pack";
var PY = DEFAULT_MODEL_PACK + "/python/python.exe";

function exists(p) {
  try { return !!(node.fs && p && node.fs.existsSync(p)); } catch (e) { return false; }
}
function dirOf(p) { var i = String(p || "").lastIndexOf("/"); return i > 0 ? p.slice(0, i) : ""; }
function currentPackRoot() {
  var raw = String((typeof CFG !== "undefined" && CFG && CFG.packDir) || "").replace(/^\s+|\s+$/g, "");
  return packRootOf(raw || DEFAULT_MODEL_PACK);
}
// 用户可能选到包根目录、python.exe、models 目录或模型子目录：统一归一到包根
function packRootOf(raw) {
  var p = normPath(raw);
  if (!p) { return ""; }
  if (/\.exe$/i.test(p)) {
    var d = dirOf(p);
    return /\/python$/i.test(d) ? dirOf(d) : d;
  }
  if (/\/models$/i.test(p)) { return dirOf(p); }
  if (/\/models\/[^/]+$/i.test(p)) { return dirOf(dirOf(p)); }
  return p;
}
function packInfo(rawRoot) {
  var root = packRootOf(rawRoot || currentPackRoot());
  var py = root + "/python/python.exe";
  var qwen = root + "/models/qwen3-asr-0.6b-q8_0.gguf";
  var sv = root + "/models/sensevoice-small-q8_0.gguf";
  var spx = root + "/models/spx-aligner/model.json";
  var ascii = /^[\x20-\x7E]+$/.test(root);
  var ok = exists(py) && exists(qwen) && exists(sv) && exists(spx);
  return { root: root, py: py, qwen: qwen, sv: sv, spx: spx,
           okPy: exists(py), okQwen: exists(qwen), okSv: exists(sv),
           okSpx: exists(spx), ascii: ascii, ok: ok };
}
function currentPy() { return currentPackRoot() + "/python/python.exe"; }

function refreshPackHint() {
  var el = $("packHint");
  if (!el) { return; }
  var inf = packInfo();
  PY = inf.py;
  if (inf.ok && inf.ascii) {
    el.textContent = "✓ 模型包就绪：" + inf.root + "（识别音频 Qwen3 0.6B + SPX；匹配文稿 SenseVoice + SPX）";
    el.style.color = "#8fe0b8";
  } else if (inf.ok && !inf.ascii) {
    el.textContent = "✗ 模型包路径含中文或非 ASCII 字符，请移动到纯英文路径（如 C:\\Adobe\\Speech-Model-Pack）";
    el.style.color = "#ff9d9d";
  } else {
    el.textContent = "✗ 模型包不完整（需 python\\python.exe、models\\ 下两个识别 GGUF 与 spx-aligner\\model.json）：" + inf.root;
    el.style.color = "#e8c07a";
  }
}

function checkPack(verbose) {
  var inf = packInfo();
  refreshPackHint();
  if (!verbose) { return inf.ok && inf.ascii; }
  log("script",
      "[模型包] " + ((inf.ok && inf.ascii) ? "✓ 可用" : "✗ 不可用") +
      "\n  根目录：" + (inf.root || "(未设置)") +
      "\n  python：" + (inf.okPy ? "✓ " : "✗ ") + inf.py +
      "\n  Qwen3 识别：" + (inf.okQwen ? "✓ " : "✗ ") + inf.qwen +
      "\n  SenseVoice 识别：" + (inf.okSv ? "✓ " : "✗ ") + inf.sv +
      "\n  SPX 对齐：" + (inf.okSpx ? "✓ " : "✗ ") + inf.spx +
      (inf.ascii ? "" : "\n  ✗ 路径含非 ASCII 字符，crispasr 无法加载"),
      (inf.ok && inf.ascii) ? "ok" : "err");
  toast((inf.ok && inf.ascii) ? "语音识别模型包可用" : "模型包不完整或路径含中文，详情见日志", !(inf.ok && inf.ascii));
  return inf.ok && inf.ascii;
}

function pickPackDir() {
  var start = CFG.packDir || DEFAULT_MODEL_PACK;
  var picked = "";
  try {
    if (window.cep && window.cep.fs && window.cep.fs.showOpenDialogEx) {
      var r = window.cep.fs.showOpenDialogEx(false, true, "选择语音识别模型包目录", start, []);
      if (r && r.data && r.data.length) { picked = r.data[0]; }
      else if (r && typeof r.data === "string") { picked = r.data; }
    }
  } catch (e) { picked = ""; }
  if (!picked) { toast("没有选择目录"); return; }
  CFG.packDir = packRootOf(picked);
  if ($("setPackDir")) { $("setPackDir").value = CFG.packDir; }
  saveCfg();
  refreshPackHint();
  checkPack(true);
  checkEnv();
}

var PRESET = ROOT + "/presets/WAV_48kHz_16bit.epr";

if (node.fs) { try { if (!node.fs.existsSync(OUT)) { node.fs.mkdirSync(OUT, { recursive: true }); } } catch (e) {} }

// ---------------------------------------------------------------- config
var DEF = {
  lang: "zh", maxChars: 20, hardMax: 34, gpu: true, snap: true,
  mode: "auto", keepPunct: false, strip: true, hotwords: "",
  splitMax: 60,
  autoGap: true, gapMs: 300, rangeMode: "auto",
  packDir: "C:/Adobe/Speech-Model-Pack",
  clean: true, cleanDays: 7
};
var CFG = (function () {
  var c = {};
  try { c = JSON.parse(localStorage.getItem("prsub.cfg.v1") || "{}"); } catch (e) { c = {}; }
  for (var k in DEF) { if (c[k] === undefined) { c[k] = DEF[k]; } }
  c.maxChars = Math.max(8, Math.min(40, Number(c.maxChars) || 20));
  c.hardMax = Math.max(8, Math.min(60, Number(c.hardMax) || 34));
  if (c.hardMax < c.maxChars) { c.hardMax = c.maxChars; }
  delete c.algo; delete c.chunkSec; delete c.threads;
  c.splitMax = Math.max(15, Math.min(300, Number(c.splitMax) || 60));
  c.gpu = !!c.gpu; c.snap = !!c.snap; c.strip = !!c.strip; c.keepPunct = !!c.keepPunct;
  c.autoGap = !!c.autoGap;
  c.gapMs = Math.max(0, Math.min(5000, Number(c.gapMs) || 300));
  if (["auto", "entire", "inout", "select"].indexOf(c.rangeMode) < 0) { c.rangeMode = "auto"; }
  delete c.engine; delete c.fullDir;
  c.packDir = packRootOf(String(c.packDir || DEF.packDir).replace(/^\s+|\s+$/g, ""));
  c.clean = !!c.clean;
  c.cleanDays = Math.max(1, Math.min(90, Number(c.cleanDays) || 7));
  // 1.3.1：默认阈值 200ms -> 300ms，老配置里正好是 200 的跟着迁移一次
  try {
    if (!localStorage.getItem("prsub.mig.gap300")) {
      if (Number(c.gapMs) === 200) { c.gapMs = 300; }
      localStorage.setItem("prsub.mig.gap300", "1");
      localStorage.setItem("prsub.cfg.v1", JSON.stringify(c));
    }
  } catch (e) {}
  return c;
})();

function saveCfg() {
  try { localStorage.setItem("prsub.cfg.v1", JSON.stringify(CFG)); } catch (e) {}
}

// ---------------------------------------------------------------- state
var S = {
  busy: false, child: null, timer: null, runStart: 0, which: "asr",
  info: null, sentences: [], kind: "asr", meta: null,
  range: { mode: "entire", start: 0, end: 0, ranges: null },
  audioPath: "", scriptPath: "", warnings: [],
  lastBridge: (function () {
    try { return localStorage.getItem("prsub.bridge.last") || 0; } catch (e) { return 0; }
  })()
};

// ---------------------------------------------------------------- helpers
function $(id) { return document.getElementById(id); }

function fmtT(sec) {
  sec = Math.max(0, Number(sec) || 0);
  var ms = Math.round(sec * 1000);
  var h = Math.floor(ms / 3600000); ms -= h * 3600000;
  var m = Math.floor(ms / 60000); ms -= m * 60000;
  var s = Math.floor(ms / 1000); ms -= s * 1000;
  function p2(n) { return (n < 10 ? "0" : "") + n; }
  return p2(h) + ":" + p2(m) + ":" + p2(s) + "," + ("00" + ms).slice(-3);
}

function fmtClock(sec) {
  sec = Math.max(0, Number(sec) || 0);
  var m = Math.floor(sec / 60), s = Math.floor(sec % 60);
  return (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s;
}

function stamp() {
  var d = new Date();
  function p2(n) { return (n < 10 ? "0" : "") + n; }
  return d.getFullYear() + p2(d.getMonth() + 1) + p2(d.getDate()) + "_" +
         p2(d.getHours()) + p2(d.getMinutes()) + p2(d.getSeconds());
}

var toastTimer = null;
function toast(msg, isErr) {
  var t = $("toast");
  t.textContent = msg;
  t.className = "show" + (isErr ? " err" : "");
  if (toastTimer) { clearTimeout(toastTimer); }
  toastTimer = setTimeout(function () { t.className = ""; }, 3200);
}

function log(which, msg, cls) {
  if (!which) { return; }
  var box = $(which === "asr" ? "logAsr" : "logScript");
  if (!box) { return; }
  box.style.display = "block";
  var line = document.createElement("div");
  if (cls) { line.className = cls; }
  line.textContent = msg;
  box.appendChild(line);
  while (box.childNodes.length > 800) { box.removeChild(box.firstChild); }
  box.scrollTop = box.scrollHeight;
}

function clearLog(which) {
  var box = $(which === "asr" ? "logAsr" : "logScript");
  if (box) { box.innerHTML = ""; }
}

function setProgress(which, frac, msg) {
  var box = $(which === "asr" ? "progressAsr" : "progressScript");
  if (!box) { return; }
  box.classList.add("show");
  var bar = box.querySelector(".pbar > i");
  if (bar) { bar.style.width = Math.round(Math.max(0, Math.min(1, frac)) * 100) + "%"; }
  if (msg) { box.querySelector(".pmsg").textContent = msg; }
}

function setElapsed(which, start) {
  var box = $(which === "asr" ? "progressAsr" : "progressScript");
  if (!box) { return; }
  var e = box.querySelector(".elapsed");
  if (e) { e.textContent = ((Date.now() - start) / 1000).toFixed(1) + "s"; }
}

function setBusy(on, which) {
  S.busy = !!on;
  S.which = which || S.which;
  ["btnAsrSeq", "btnPickAudio", "btnAlign", "btnAlignAudio", "btnWriteCaptions", "btnMarkers", "btnExportSrt"].forEach(function (id) {
    var b = $(id);
    if (b) { b.disabled = !!on; }
  });
  $("asrRunRow").style.display = (on && S.which === "asr") ? "flex" : "none";
  $("scriptRunRow").style.display = (on && S.which === "script") ? "flex" : "none";
}

function errText(e) {
  if (!e) { return "未知错误"; }
  var s = String(e);
  if (s.indexOf("no_sequence") >= 0) { return "当前没有活动序列，请先在时间线打开一个序列。"; }
  if (s.indexOf("no_project") >= 0) { return "没有打开 Premiere 项目。"; }
  if (s.indexOf("qe_unavailable") >= 0) { return "QE 接口不可用，无法导出音频。"; }
  if (s.indexOf("no_preset") >= 0) { return "找不到 WAV 导出预设（presets/WAV_48kHz_16bit.epr）。"; }
  if (s.indexOf("export_failed") >= 0) { return "导出音频失败：" + s.replace("export_failed:", "").trim(); }
  if (s.indexOf("caption_track_failed") >= 0) { return "创建字幕轨失败：" + s.replace("caption_track_failed:", "").trim(); }
  if (s.indexOf("srt_import_failed") >= 0) { return "SRT 文件导入 Premiere 失败。"; }
  if (s.indexOf("jsx_eval_failed") >= 0) { return "无法调用 Premiere 脚本，请重启面板或 Premiere。"; }
  return s;
}

function confirmBox(title, msg) {
  return new Promise(function (resolve) {
    $("confirmTitle").textContent = title;
    $("confirmMsg").textContent = msg;
    $("confirmOverlay").classList.add("show");
    function done(v) {
      $("confirmOverlay").classList.remove("show");
      $("confirmOk").onclick = null;
      $("confirmCancel").onclick = null;
      resolve(v);
    }
    $("confirmOk").onclick = function () { done(true); };
    $("confirmCancel").onclick = function () { done(false); };
  });
}

function readJSON(p) {
  try {
    var t = node.fs.readFileSync(p, "utf8");
    return JSON.parse(t.replace(/^\uFEFF/, ""));
  } catch (e) { return null; }
}

function cepOpen(types, title) {
  try {
    var arr = String(types || "").split(";").filter(function (x) { return !!x; });
    var r = window.cep.fs.showOpenDialogEx(false, false, title || "选择文件", "", arr.length ? arr : ["*"]);
    if (r && r.err === 0 && r.data && r.data.length) { return r.data[0]; }
    if (r && r.err !== 0 && r.err !== 2) { console.log("showOpenDialogEx err", r.err); }
  } catch (e) { console.log("showOpenDialogEx threw", e); }
  return "";
}

function cepSave(title, defaultName, ext) {
  try {
    var init = OUT.replace(/\//g, "\\") + "\\";
    var name = defaultName || ("subtitle_" + stamp() + "." + ext);
    var r = window.cep.fs.showSaveDialogEx(title || "保存", init, [ext || "srt"], name);
    if (r && r.err === 0 && r.data) { return r.data; }
    if (r && (r.err === 2 || r.err === 0)) { return null; } // user cancelled
    if (r) { console.log("showSaveDialogEx err", r.err); }
  } catch (e) { console.log("showSaveDialogEx threw", e); }
  return "";
}

// ---------------------------------------------------------------- jsx
function jsxEval(fn, args) {
  return new Promise(function (resolve) {
    var list = (args || []).map(function (a) { return JSON.stringify(a); });
    var script = fn + "(" + list.join(",") + ")";
    cs.evalScript(script, function (res) {
      if (res === undefined || res === null || res === "" || res === "EvalScript error.") {
        resolve({ ok: 0, error: "jsx_eval_failed" });
        return;
      }
      try { resolve(JSON.parse(res)); }
      catch (e) { resolve({ ok: 0, error: "bad_jsx_json: " + String(res).slice(0, 200) }); }
    });
  });
}

function loadJSX() {
  return new Promise(function (resolve) {
    var p = ROOT + "/panel/jsx/ppro.jsx";
    cs.evalScript('$.evalFile(' + JSON.stringify(p) + ')', function () { resolve(); });
  });
}

async function refreshInfo() {
  if (S.busy) { return; }
  var r = await jsxEval("getInfo", []);
  if (r && r.ok && r.sequence) {
    S.info = r;
    $("seqDot").className = "dot ok";
    $("seqName").textContent = r.sequence.name || "未命名序列";
    $("seqName").title = (r.project ? r.project.path : "") + " / " + (r.sequence.name || "");
    var n = (r.sequence.audioTracks || []).length;
    $("seqMeta").textContent = fmtClock(r.sequence.duration || 0) + " · " + n + " 音轨";
  } else {
    S.info = null;
    $("seqDot").className = "dot bad";
    $("seqName").textContent = "未连接 Premiere 序列";
    $("seqMeta").textContent = "";
  }
}

// ---------------------------------------------------------------- python
// 这行是不是真的错误（stderr 里也混着大量正常日志）
function looksLikeError(line) {
  var s = String(line || "");
  if (!s) { return false; }
  if (s.indexOf("[x]") === 0 || s.indexOf("[!]") === 0) { return true; }
  if (s.indexOf("Traceback (most recent call last)") === 0) { return true; }
  if (/^\s*File "/.test(s)) { return true; }
  if (/(^|\s)\w*Error\b/.test(s) || /(^|\s)\w*Exception\b/.test(s)) { return true; }
  if (/(^|\s)error:/i.test(s) || /(^|\s)ERROR\b/.test(s)) { return true; }
  if (s.indexOf("错误") >= 0 || s.indexOf("失败") >= 0) { return true; }
  return false;
}

function runPy(args, which, silent, pyPath) {
  return new Promise(function (resolve) {
    if (!node.cp || !node.fs) {
      if (!silent) { log(which, "Node 不可用，无法运行识别程序。", "err"); }
      resolve({ code: -1, lines: [] });
      return;
    }
    var env = {};
    for (var k in process.env) { env[k] = process.env[k]; }
    env.PYTHONIOENCODING = "utf-8";
    env.PYTHONUTF8 = "1";
    env.PYTHONUNBUFFERED = "1";
    var child;
    try {
      child = node.cp.spawn(pyPath || currentPy(), args, { cwd: ROOT, windowsHide: true, env: env });
    } catch (e) {
      if (!silent) { log(which, "启动 Python 失败：" + e, "err"); }
      resolve({ code: -1, lines: [] });
      return;
    }
    S.child = child;
    var bufO = "", bufE = "", all = [];
    S.runStart = Date.now();
    if (which && !silent) { setElapsed(which, S.runStart); }
    if (S.timer) { clearInterval(S.timer); }
    S.timer = setInterval(function () {
      if (which) { setElapsed(which, S.runStart); }
    }, 400);

    function handleLine(line, isErr) {
      if (!line) { return; }
      all.push(line);
      if (line.indexOf("@@PROGRESS") === 0) {
        var m = line.match(/^@@PROGRESS\s+([0-9.]+)\s*(.*)$/);
        if (m && which) { setProgress(which, parseFloat(m[1]), m[2] || ""); }
        return;
      }
      if (silent || !which) { return; }
      if (looksLikeError(line)) {
        log(which, line, "err");
      } else if (isErr) {
        // 很多库（ggml / CUDA / 进度提示）往 stderr 写正常信息，别一律标红
        log(which, line, "dim");
      } else {
        log(which, line);
      }
    }

    child.stdout.on("data", function (d) {
      var text = d.toString("utf8");
      var parts = (bufO + text).split(/\r?\n/);
      bufO = parts.pop();
      parts.forEach(function (ln) { handleLine(ln, false); });
    });
    child.stderr.on("data", function (d) {
      var text = d.toString("utf8");
      var parts = (bufE + text).split(/\r?\n/);
      bufE = parts.pop();
      parts.forEach(function (ln) { handleLine(ln, true); });
    });
    child.on("error", function (e) {
      if (!silent) { log(which, "进程错误：" + e, "err"); }
    });
    child.on("close", function (code) {
      if (bufO) { handleLine(bufO, false); bufO = ""; }
      if (bufE) { handleLine(bufE, true); bufE = ""; }
      if (S.timer) { clearInterval(S.timer); S.timer = null; }
      S.child = null;
      resolve({ code: code, lines: all });
    });
  });
}

async function checkEnv() {
  var box = $("envInfo");
  if (!box) { return; }
  box.textContent = "运行环境：检查中…";
  if (!node.fs) {
    box.textContent = "运行环境：面板没有 Node.js 权限（manifest 需 --enable-nodejs）。";
    box.style.color = "#ff9d9d";
    return;
  }
  PY = currentPy();
  if (!node.fs.existsSync(PY)) {
    box.textContent = "运行环境：找不到模型包 python（" + PY + "），请在右上设置里指定「模型包目录」。";
    box.style.color = "#ff9d9d";
    return;
  }
  var r = await runPy(["-u", ROOT + "/asr/pr_run.py", "info", "--model-pack", currentPackRoot()], null, true, PY);
  var info = null;
  for (var i = r.lines.length - 1; i >= 0; i--) {
    if (r.lines[i].charAt(0) === "{") {
      try { info = JSON.parse(r.lines[i]); } catch (e) {}
      break;
    }
  }
  if (info && info.ok) {
    var ok = info.model && info.model_sv && info.spx && info.crispasr;
    if (ok) {
      box.textContent = (ROOT_ASCII ? "" : "⚠ 安装路径含中文，导出音频可能受影响；") +
        "运行环境：CrispASR " + info.crispasr + " · 三模型已就绪（识别音频 Qwen3+SPX / 匹配文稿 SenseVoice+SPX）";
      box.style.color = ROOT_ASCII ? "#e8c07a" : "#8fe0b8";
    } else {
      box.textContent = "运行环境异常：Qwen3 " + (info.model ? "✓" : "✗") +
                        " · SenseVoice " + (info.model_sv ? "✓" : "✗") +
                        " · SPX " + (info.spx ? "✓" : "✗") +
                        " · CrispASR " + (info.crispasr || "✗");
      box.style.color = "#ff9d9d";
    }
  } else {
    box.textContent = "运行环境：检查失败，请确认模型包目录与 asr_engine\\crispasr.dll 正常。" + (info && info.error ? ("（" + info.error + "）") : "");
    box.style.color = "#ff9d9d";
  }
}

function packArgs() { return ["--model-pack", currentPackRoot()]; }
function ensurePack(which, silent) {
  var inf = packInfo();
  if (inf.ok && inf.ascii) { return true; }
  if (!silent && which) {
    log(which, inf.ok && !inf.ascii
      ? "模型包路径含非 ASCII 字符，crispasr 无法加载：" + inf.root
      : "「语音识别模型包」不完整或未指定：请在右上「⚙ 设置 → 模型包目录」选择整合包目录（当前：" + (inf.root || "未设置") + "）。", "err");
  }
  if (!silent) { toast("请先在设置里选好「模型包目录」", true); }
  return false;
}

function commonArgs() {
  var a = [];
  if (!CFG.gpu) { a.push("--no-gpu"); }
  if (!CFG.snap) { a.push("--no-snap"); }
  if (!CFG.strip) { a.push("--no-strip"); }
  if (CFG.hotwords) { a.push("--hotwords", CFG.hotwords); }
  // 识别前按静音切分：单段最长多少秒（用户可调）
  a.push("--split-max", String(CFG.splitMax));
  return a;
}

async function runASRCore(audio, base, which, silent) {
  if (!ensurePack(which, silent)) { return null; }
  var args = ["-u", ROOT + "/asr/pr_run.py", "asr",
              "--audio", audio, "--json", base + ".json", "--srt", base + ".srt",
              "--lang", CFG.lang, "--max-chars", String(CFG.maxChars),
              "--hard-max", String(CFG.hardMax)].concat(packArgs(), commonArgs(), rangeArgs());
  if (!silent && which) { log(which, "识别引擎：Qwen3-ASR 0.6B Q8 + SPX 对齐（识别音频模式）"); }
  var res = await runPy(args, which, silent, currentPy());
  setTimeout(refreshSpxWarmUI, 800);
  var obj = readJSON(base + ".json");
  if (!obj) {
    if (!silent) { log(which, "没有生成结果文件（Python 退出码 " + res.code + "）。", "err"); }
    return null;
  }
  if (obj.ok === false) {
    if (!silent) { log(which, "识别失败：" + (obj.error || "未知错误"), "err"); }
    return null;
  }
  if (!obj.sentences || !obj.sentences.length) {
    if (!silent) { log(which, "没有识别到可用的字幕。", "err"); }
    return null;
  }
  obj._jsonPath = base + ".json";
  return obj;
}

async function runAlignCore(audio, script, base, which, silent) {
  if (!ensurePack(which, silent)) { return null; }
  var args = ["-u", ROOT + "/asr/pr_run.py", "align",
              "--audio", audio, "--script", script,
              "--json", base + ".json", "--srt", base + ".srt",
              "--mode", CFG.mode, "--max-chars", String(CFG.maxChars),
              "--hard-max", String(CFG.hardMax),
              ].concat(packArgs(), commonArgs(), rangeArgs());
  if (CFG.keepPunct) { args.push("--keep-punct"); }
  if (!silent && which) { log(which, "识别引擎：SenseVoice Small Q8 + SPX 对齐（匹配文稿模式）"); }
  var res = await runPy(args, which, silent, currentPy());
  setTimeout(refreshSpxWarmUI, 800);
  var obj = readJSON(base + ".json");
  if (!obj) {
    if (!silent) { log(which, "没有生成结果文件（Python 退出码 " + res.code + "）。", "err"); }
    return null;
  }
  if (obj.ok === false) {
    if (!silent) { log(which, "对齐失败：" + (obj.error || "未知错误"), "err"); }
    return null;
  }
  if (!obj.sentences || !obj.sentences.length) {
    if (!silent) { log(which, "没有生成字幕。", "err"); }
    return null;
  }
  obj._jsonPath = base + ".json";
  return obj;
}

// bridge callers may pass "out.srt"/"out.json"; the Python side appends its own
// extension, so strip a known one to avoid "out.srt.srt".
function baseOf(p) {
  if (!p) { return ""; }
  return String(p).replace(/\.(srt|json|txt)$/i, "");
}

function rangeLabel(mode) {
  if (mode === "inout") { return "入点–出点"; }
  if (mode === "select") { return "选中片段"; }
  if (mode === "entire") { return "整段序列"; }
  return "自动（有入出点用入出点，否则整段）";
}

function resetRange() {
  S.range = { mode: "entire", start: 0, end: 0, ranges: null };
}

// Timeline offset + selected-range masking handed to the Python side, so
// captions keep absolute timeline positions instead of restarting at 0.
function rangeArgs() {
  var out = [];
  var rg = S.range || {};
  var st = Number(rg.start) || 0;
  if (st > 0.001) { out.push("--offset", st.toFixed(3)); }
  if (rg.mode === "select" && rg.ranges && rg.ranges.length) {
    out.push("--mute-outside", JSON.stringify(rg.ranges));
  }
  return out;
}

async function exportTimeline(which, modeOverride) {
  var mode = modeOverride || CFG.rangeMode || "auto";
  setProgress(which, 0.01, "导出时间线音频…");
  log(which, "正在导出序列音频（" + rangeLabel(mode) + "）…");
  var p = OUT + "/audio_" + stamp() + ".wav";
  var r = await jsxEval("exportAudio", [p, PRESET, mode]);
  if (!r) {
    log(which, "导出失败：无法调用 PR（jsx_eval_failed）", "err");
    return "";
  }
  if (!r.ok) {
    var why = String(r.error || "");
    if (why === "no_inout") {
      log(which, "序列没有入点/出点：先在时间线按 I / O 设范围，或把「范围」改成整段序列。", "err");
    } else if (why === "no_selection") {
      log(which, "时间线没有选中片段：先选中音频素材，或把「范围」改成整段/入点–出点。", "err");
    } else if (why === "range_too_short") {
      log(which, "导出范围太短（不足 0.2 秒）。", "err");
    } else if (why === "set_inout_failed") {
      log(which, "无法设置序列入点/出点：" + ((r.diag && r.diag.ioErr) || ""), "err");
    } else {
      log(which, "导出失败：" + errText(why), "err");
    }
    return "";
  }
  if (!node.fs.existsSync(p)) {
    log(which, "导出完成但找不到文件：" + p, "err");
    return "";
  }
  var st = Number(r.start) || 0;
  var en = Number(r.end) || 0;
  S.range = { mode: String(r.mode || mode), start: st, end: en,
              ranges: (r.ranges && r.ranges.length) ? r.ranges : null };
  var mb = (node.fs.statSync(p).size / 1048576).toFixed(1);
  log(which, "音频已导出（" + mb + " MB）：" + fmtT(st) + " – " + fmtT(en) +
      "（" + rangeLabel(r.mode) + "）", "ok");
  if (r.mode === "select" && r.ranges) {
    var mt = r.mutedTracks || [];
    if (mt.length) {
      var names = mt.map(function (i) { return "A" + (i + 1); }).join("、");
      log(which, "只导出选中片段所在音轨（已临时静音 " + names + "，导出后恢复）。");
    } else {
      log(which, "没能判断选中片段在哪条音轨，按整条混音导出。", "warn");
    }
    log(which, "只识别选中片段：" + r.ranges.length + " 段；区间外静音，时间码仍按时间线位置。");
  } else if (st > 0.05) {
    log(which, "时间码从 " + fmtT(st) + " 起算（不再从 0 开始）。");
  }
  if (r.clearedInOut) {
    log(which, "已自动取消入点/出点（时间线回到无范围状态）。");
  }
  setProgress(which, 0.08, "识别语音…");
  return p;
}

// ---------------------------------------------------------------- results
function applyResult(obj, kind) {
  S.sentences = (obj.sentences || []).map(function (s, i) {
    var st = Number(s.start) || 0;
    var en = Number(s.end) || (st + 0.3);
    if (en <= st) { en = st + 0.3; }
    return {
      start: st, end: en, text: String(s.text || ""),
      confidence: (s.confidence === undefined || s.confidence === null) ? 1 : Number(s.confidence),
      unmatched: !!s.unmatched,
      selected: kind === "asr" ? true : !s.unmatched
    };
  });
  S.kind = kind;
  S.meta = obj;
  S.warnings = obj.warnings || [];
  renderWarnings();
  // 自动封闭短间隙：识别/对齐完成后直接生效，省掉手动点「封闭」。
  if (CFG.autoGap && S.sentences.length > 1) {
    var gp = closeGaps(CFG.gapMs, true);
    if (gp && gp.closed) {
      log(kind, "自动封闭间隙：" + gp.closed + " 处 / " + gp.seconds.toFixed(2) + "s（阈值 " + gp.ms + "ms，可在设置里关掉）");
    }
  }
  renderResults();
}

function renderWarnings() {
  var box = $("warnings");
  box.innerHTML = "";
  (S.warnings || []).forEach(function (w) {
    var d = document.createElement("div");
    d.className = "warnitem";
    d.textContent = w;
    box.appendChild(d);
  });
}

// Textarea is border-box: scrollHeight counts the padding but not the 1px
// border, so height = scrollHeight clips the last line's descenders. +3 gives
// the border plus a little rounding slack.
var TEXT_SLACK = 3;

function autoGrow(ta) {
  ta.style.height = "auto";
  ta.style.height = Math.max(18, ta.scrollHeight + TEXT_SLACK) + "px";
}

function makeRow(s, i) {
  var row = document.createElement("div");
  row.className = "rrow" + (s.selected ? "" : " off") + (s.unmatched ? " unmatched" : "");
  row.dataset.i = String(i);

  var cb = document.createElement("input");
  cb.type = "checkbox";
  cb.checked = !!s.selected;
  cb.title = "是否写入";
  row.appendChild(cb);

  var time = document.createElement("div");
  time.className = "rtime";
  time.title = "点击跳到播放头";
  var t1 = document.createElement("span");
  t1.textContent = fmtT(s.start);
  var t2 = document.createElement("span");
  t2.className = "dur";
  t2.textContent = (s.end - s.start).toFixed(2) + "s";
  time.appendChild(t1);
  time.appendChild(t2);
  row.appendChild(time);

  var body = document.createElement("div");
  body.className = "rbody";
  var ta = document.createElement("textarea");
  ta.className = "rtext";
  ta.rows = 1;
  ta.value = s.text;
  ta.spellcheck = false;
  body.appendChild(ta);

  var meta = document.createElement("div");
  meta.className = "rmeta";
  var idx = document.createElement("span");
  idx.textContent = "#" + (i + 1);
  meta.appendChild(idx);
  if (s.unmatched) {
    var un = document.createElement("span");
    un.className = "flag";
    un.textContent = "未匹配（未读到）";
    meta.appendChild(un);
  } else if (s.confidence < 0.999) {
    var cf = document.createElement("span");
    cf.className = (s.confidence < 0.8 ? "warn" : "");
    cf.textContent = "匹配 " + Math.round(s.confidence * 100) + "%";
    meta.appendChild(cf);
  }
  var ch = document.createElement("span");
  ch.textContent = s.text.length + " 字";
  meta.appendChild(ch);
  body.appendChild(meta);
  row.appendChild(body);

  var btns = document.createElement("div");
  btns.className = "rbtns";
  var bj = document.createElement("button");
  bj.textContent = "↦";
  bj.title = "跳到播放头";
  bj.dataset.act = "jump";
  var bd = document.createElement("button");
  bd.textContent = "✕";
  bd.title = "删除这一条";
  bd.dataset.act = "del";
  btns.appendChild(bj);
  btns.appendChild(bd);
  row.appendChild(btns);
  return row;
}

var RENDER_SEQ = 0, RENDER_DONE = 0;

// 一次性把整页 textarea 自适应高度：先把所有高度置 auto 再统一读 scrollHeight，
// 最后统一写回，避免「读-写-读-写」逐行触发布局（几百行时会卡成秒级）。
function autoGrowAll(root) {
  var tas = root.querySelectorAll(".rtext");
  var n = tas.length, hs = new Array(n), k;
  for (k = 0; k < n; k++) { tas[k].style.height = "auto"; hs[k] = tas[k].scrollHeight; }
  for (k = 0; k < n; k++) {
    if (hs[k] > 0) { tas[k].style.height = Math.max(18, hs[k] + TEXT_SLACK) + "px"; }
  }
}

function renderResults() {
  var list = $("resultList");
  var seq = ++RENDER_SEQ;
  list.innerHTML = "";
  var n = S.sentences.length;
  updateBadge();
  if (!n) {
    var empty = document.createElement("div");
    empty.className = "empty";
    empty.innerHTML = '<div class="big">🎬</div>还没有字幕结果<br>先在“识别音频”或“匹配文稿”里生成';
    list.appendChild(empty);
    return;
  }
  // 分帧批量插入：几百上千条也不会把面板卡死；新的 render 会顶掉旧的。
  var i = 0, CHUNK = 120;
  (function step() {
    if (seq !== RENDER_SEQ) { return; }
    var frag = document.createDocumentFragment();
    var end = Math.min(n, i + CHUNK);
    for (; i < end; i++) { frag.appendChild(makeRow(S.sentences[i], i)); }
    list.appendChild(frag);
    if (i < n) { requestAnimationFrame(step); }
    else { autoGrowAll(list); RENDER_DONE = performance.now(); }
  })();
}

// 只把勾选状态刷到已经渲染出来的行上（不重建 DOM）——全选/反选用它
function syncSelectionUI() {
  var rows = $("resultList").children;
  for (var k = 0; k < rows.length; k++) {
    var r = rows[k];
    if (!r.classList || !r.classList.contains("rrow")) { continue; }
    var s = S.sentences[Number(r.dataset.i)];
    if (!s) { continue; }
    var cb = r.firstChild;
    if (cb && cb.type === "checkbox") { cb.checked = !!s.selected; }
    r.classList.toggle("off", !s.selected);
  }
}

// 只刷新时间列（封闭间隙 / 整体平移用它）；only 为空则全部刷新
function refreshRowTimes(only) {
  var rows = $("resultList").children;
  for (var k = 0; k < rows.length; k++) {
    var r = rows[k];
    if (!r.classList || !r.classList.contains("rrow")) { continue; }
    var i = Number(r.dataset.i);
    if (only && !only[i]) { continue; }
    var s = S.sentences[i];
    if (!s) { continue; }
    var t = r.querySelector(".rtime");
    if (!t || t.children.length < 2) { continue; }
    t.children[0].textContent = fmtT(s.start);
    t.children[1].textContent = (s.end - s.start).toFixed(2) + "s";
  }
}

function selectedRows() {
  return S.sentences.filter(function (s) { return s.selected; });
}

function updateBadge() {
  var sel = selectedRows().length;
  $("tabBadge").textContent = String(sel);
  $("resCount").textContent = "共 " + S.sentences.length + " 条 · 选中 " + sel + " 条";
}

function buildSrt(rows) {
  rows = rows.slice().sort(function (a, b) { return a.start - b.start; });
  var out = [], idx = 0, prevEnd = -1;
  rows.forEach(function (r) {
    var st = Math.max(0, Number(r.start) || 0);
    var en = Math.max(st + 0.2, Number(r.end) || 0);
    if (st < prevEnd) { st = prevEnd + 0.001; }
    if (en <= st) { en = st + 0.2; }
    prevEnd = en;
    var text = String(r.text || "").replace(/\r/g, "").trim();
    if (!text) { return; }
    idx++;
    out.push(String(idx));
    out.push(fmtT(st) + " --> " + fmtT(en));
    text.split("\n").forEach(function (ln) { out.push(ln.trim()); });
    out.push("");
  });
  return out.join("\r\n") + (out.length ? "\r\n" : "");
}

function applyShift(delta) {
  var rows = selectedRows();
  var target = rows.length ? rows : S.sentences;
  if (!target.length) { toast("没有可平移的字幕"); return; }
  target.forEach(function (s) {
    s.start = Math.max(0, s.start + delta);
    s.end = Math.max(s.start + 0.2, s.end + delta);
  });
  refreshRowTimes(null);
  toast((rows.length ? "已平移选中 " : "已平移全部 ") + target.length + " 条：" + (delta > 0 ? "+" : "") + delta.toFixed(2) + "s");
}

// Fill gaps shorter than maxMs by extending the previous subtitle's tail.
// The tail never passes the next subtitle's start, so captions stay disjoint.
function closeGaps(maxMs, silent) {
  var thr = Math.max(0, Number(maxMs) || 0) / 1000;
  if (!thr) { if (!silent) { toast("请输入大于 0 的间隙时长（毫秒）"); } return; }
  var sel = selectedRows();
  var rows = S.sentences.slice();          // full list = overlap barrier
  if (rows.length < 2) {
    if (!silent) { toast("至少需要两条字幕"); }
    return { ok: 0, error: "too_few_rows", rows: rows.length };
  }
  rows.sort(function (a, b) { return a.start - b.start; });
  var only = sel.length ? sel : null;      // touch only checked rows when a subset is checked
  var posOf = new Map();
  S.sentences.forEach(function (s, i) { posOf.set(s, i); });
  var changed = {};
  var n = 0, total = 0;
  for (var i = 0; i < rows.length - 1; i++) {
    var a = rows[i], b = rows[i + 1];
    if (only && only.indexOf(a) < 0) { continue; }
    var gap = Number(b.start) - Number(a.end);
    if (gap > 0.0005 && gap < thr && (Number(b.start) - Number(a.start)) >= 0.2) {
      var newEnd = Number(b.start);          // never past the next start
      if (newEnd > Number(a.end)) {
        total += newEnd - Number(a.end);
        a.end = newEnd;
        changed[posOf.get(a)] = true;
        n++;
      }
    }
  }
  if (n) {
    if (!silent) { refreshRowTimes(changed); }
    if (!silent) { toast("已封闭 " + n + " 处间隙（共 " + total.toFixed(2) + "s）"); }
  } else if (!silent) {
    toast("没有短于 " + Math.round(thr * 1000) + "ms 的间隙");
  }
  var rest = 0;
  var sorted = S.sentences.slice().sort(function (a, b) { return a.start - b.start; });
  for (var k = 0; k < sorted.length - 1; k++) {
    var g = Number(sorted[k + 1].start) - Number(sorted[k].end);
    if (g > 0.0005 && g < thr) { rest++; }
  }
  return { ok: 1, ms: Math.round(thr * 1000), closed: n, seconds: Number(total.toFixed(3)), remaining: rest, rows: S.sentences.length };
}

// ---------------------------------------------------------------- actions
function startRun(which) {
  S.which = which;
  clearLog(which);
  setProgress(which, 0, which === "asr" ? "准备识别…" : "准备对齐…");
  setBusy(true, which);
  S.runStart = Date.now();
  setElapsed(which, S.runStart);
  toast("开始处理，请稍候…");
}

function finishRun(which, ok) {
  setBusy(false, which);
  setProgress(which, ok ? 1 : 0, ok ? "完成" : "已停止");
  if (!ok) { log(which, "任务没有完成，请查看上面的日志。", "err"); }
  setElapsed(which, S.runStart);
}

async function doASRFromTimeline() {
  if (S.busy) { return; }
  startRun("asr");
  var audio = await exportTimeline("asr");
  if (!audio) { finishRun("asr", false); return; }
  var base = OUT + "/asr_" + stamp() + "_" + Math.floor(Math.random() * 1000);
  var obj = await runASRCore(audio, base, "asr", false);
  finishRun("asr", !!obj);
  if (!obj) { toast("识别失败，请看日志", true); return; }
  applyResult(obj, "asr");
  showTab("result");
  toast("识别完成：" + obj.sentences.length + " 条");
}

async function doASRAudioFile() {
  if (S.busy) { return; }
  if (!S.audioPath) { toast("请先选择音频文件"); return; }
  resetRange();
  startRun("asr");
  var base = OUT + "/asr_" + stamp() + "_" + Math.floor(Math.random() * 1000);
  var obj = await runASRCore(S.audioPath, base, "asr", false);
  finishRun("asr", !!obj);
  if (!obj) { toast("识别失败，请看日志", true); return; }
  obj.offsetNote = "audio-file";
  applyResult(obj, "asr");
  showTab("result");
  toast("识别完成：" + obj.sentences.length + " 条");
}

async function doAlign(useTimeline) {
  if (S.busy) { return; }
  if (!S.scriptPath) { toast("请先选择文稿文件"); return; }
  var audio = "";
  startRun("script");
  if (useTimeline) {
    audio = await exportTimeline("script");
    if (!audio) { finishRun("script", false); return; }
  } else {
    resetRange();
    audio = S.audioPath;
    if (!audio) { finishRun("script", false); toast("请先选择音频文件"); return; }
  }
  var base = OUT + "/align_" + stamp() + "_" + Math.floor(Math.random() * 1000);
  var obj = await runAlignCore(audio, S.scriptPath, base, "script", false);
  finishRun("script", !!obj);
  if (!obj) { toast("对齐失败，请看日志", true); return; }
  applyResult(obj, "script");
  showTab("result");
  var un = (obj.stats && obj.stats.unmatched) || 0;
  toast("对齐完成：" + obj.sentences.length + " 条" + (un ? "，未匹配 " + un + " 条" : ""));
}

function setScriptFile(p, displayName) {
  S.scriptPath = p;
  $("scriptFileRow").style.display = "flex";
  $("scriptFileName").textContent = displayName || String(p).replace(/^.*[\\\/]/, "");
  $("scriptFileName").title = p;
  $("scriptDrop").querySelector(".big").textContent = "已选择文稿，点击可重新选择";
  $("btnAlignAudio").style.display = S.audioPath ? "inline-block" : "none";
  var ext = String(p).toLowerCase().split(".").pop();
  var prev = $("scriptPreview");
  if (ext === "docx") {
    prev.style.display = "block";
    prev.textContent = "Word 文档，将在对齐时解析正文。";
    return;
  }
  try {
    var t = node.fs.readFileSync(p, "utf8").replace(/^\uFEFF/, "");
    if (ext === "srt") {
      t = t.split(/\r?\n/).filter(function (ln) {
        return ln.trim() && !/^\d+$/.test(ln.trim()) && ln.indexOf("-->") < 0;
      }).join("\n");
    }
    var lines = t.split(/\r?\n/).filter(function (x) { return x.trim(); });
    prev.style.display = "block";
    prev.textContent = lines.slice(0, 6).join("\n") + (lines.length > 6 ? "\n…… 共 " + lines.length + " 行 / " + t.replace(/\s/g, "").length + " 字" : "");
  } catch (e) {
    prev.style.display = "block";
    prev.textContent = "无法预览（" + e + "）";
  }
}

function setAudioFile(p) {
  S.audioPath = p;
  $("audioFileRow").style.display = "flex";
  $("audioFileName").textContent = String(p).replace(/^.*[\\\/]/, "");
  $("audioFileName").title = p;
  $("audioOnlyHint").style.display = "block";
  $("btnAlignAudio").style.display = S.scriptPath ? "inline-block" : "none";
  $("btnAsrSeq").textContent = "识别所选音频";
  toast("已选择音频：" + String(p).replace(/^.*[\\\/]/, ""));
}

function showTab(name) {
  Array.prototype.forEach.call(document.querySelectorAll("nav.tabs button"), function (b) {
    b.classList.toggle("active", b.dataset.tab === name);
  });
  Array.prototype.forEach.call(document.querySelectorAll(".tabpage"), function (p) {
    p.classList.toggle("active", p.id === "tab-" + name);
  });
  if (name === "result") {
    var list = $("resultList");
    if (list) {
      list.scrollTop = 0;
      // Rows rendered while the tab was hidden have no layout, so their
      // textarea height was measured as 0 and text got clipped. Re-run the
      // sizing once the page is actually visible.
      requestAnimationFrame(function () { autoGrowAll(list); });
    }
  }
}

async function writeCaptions() {
  if (S.busy) { return; }
  var rows = selectedRows();
  if (!rows.length) { toast("没有勾选任何字幕"); return; }
  if (CFG.autoGap) { closeGaps(CFG.gapMs, true); }

  await refreshInfo();
  if (!S.info || !S.info.sequence) { toast("没有活动序列，无法写入", true); return; }
  var key = "prsub.written." + encodeURIComponent((S.info.project ? S.info.project.path : "") + "|" + (S.info.sequence.name || ""));
  var prev = "";
  try { prev = localStorage.getItem(key) || ""; } catch (e) {}
  if (prev) {
    var ok = await confirmBox("该序列已写入过字幕",
      "上次写入：" + prev + "\n\nPremiere 的字幕轨无法被脚本读取或删除，再次写入会新增一条字幕轨。\n" +
      "如果上次写错了，请先按 Ctrl+Z 撤销，或改用“写标记”预览。\n\n仍要继续写入吗？");
    if (!ok) { return; }
  }
  var srt = buildSrt(rows);
  if (!srt) { toast("选中的字幕内容为空"); return; }
  var srtPath = OUT + "/captions_" + stamp() + ".srt";
  try { node.fs.writeFileSync(srtPath, "\uFEFF" + srt, "utf8"); }
  catch (e) { toast("写入临时 SRT 失败：" + e, true); return; }
  toast("正在导入字幕…");
  var r = await jsxEval("importCaptions", [srtPath, rows.length, 0]);
  if (r && r.ok) {
    try { localStorage.setItem(key, new Date().toLocaleString() + " · " + rows.length + " 条"); } catch (e) {}
    toast("已写入 " + rows.length + " 条字幕。写错了请立即 Ctrl+Z。");
  } else {
    var msg = errText(r ? r.error : "jsx_eval_failed");
    if (r && r.imported) {
      toast("SRT 已导入素材箱，但字幕轨创建失败：" + msg, true);
    } else {
      toast("写入失败：" + msg, true);
    }
  }
}

function exportSrt() {
  var rows = selectedRows();
  if (!rows.length) { toast("没有勾选任何字幕"); return; }
  if (CFG.autoGap) { closeGaps(CFG.gapMs, true); }

  var srt = buildSrt(rows);
  var p = cepSave("导出 SRT", "字幕_" + stamp() + ".srt", "srt");
  if (p === null) { toast("已取消导出"); return; }
  if (!p) { p = OUT + "/字幕_" + stamp() + ".srt"; }
  try {
    node.fs.writeFileSync(p, srt, "utf8");
    toast("已导出：" + p);
  } catch (e) { toast("导出失败：" + e, true); }
}

async function writeMarkers() {
  if (S.busy) { return; }
  var rows = selectedRows();
  if (!rows.length) { toast("没有勾选任何字幕"); return; }
  var items = rows.map(function (s, i) {
    return {
      start: s.start,
      name: "SUB" + ("000" + (i + 1)).slice(-3),
      text: s.text.slice(0, 120)
    };
  });
  var r = await jsxEval("addMarkers", [JSON.stringify(items)]);
  if (r && r.ok) { toast("已写入 " + r.count + " 个标记（可在结果页“清标记”）"); }
  else { toast("写标记失败：" + errText(r ? r.error : "jsx_eval_failed"), true); }
}

async function clearMarkers() {
  var r = await jsxEval("clearMarkers", ["SUB"]);
  if (r && r.ok) { toast("已清除 " + r.count + " 个标记"); }
  else { toast("清除失败：" + errText(r ? r.error : "jsx_eval_failed"), true); }
}

// ---------------------------------------------------------------- settings UI
// Remember every static input / select value (id -> value).
var UIMEM = (function () {
  try { return JSON.parse(localStorage.getItem("prsub.ui.v1") || "{}") || {}; } catch (e) { return {}; }
})();

function uiMemBind() {
  var els = document.querySelectorAll("input[id], select[id], textarea[id]");
  Array.prototype.forEach.call(els, function (el) {
    var id = el.id;
    if (!id) { return; }
    var v = UIMEM[id];
    if (v !== undefined && v !== null) {
      if (el.type === "checkbox" || el.type === "radio") { el.checked = !!v; }
      else if (el.tagName === "SELECT") { if (String(v) !== "") { el.value = String(v); } }
      else { el.value = v; }
    }
    var evt = (el.tagName === "SELECT" || el.type === "checkbox" || el.type === "radio") ? "change" : "input";
    el.addEventListener(evt, function () {
      UIMEM[id] = (el.type === "checkbox" || el.type === "radio") ? el.checked : el.value;
      uiMemSave();
    });
  });
}

var UIMEM_READY = false;

function uiMemSave() {
  try { localStorage.setItem("prsub.ui.v1", JSON.stringify(UIMEM)); } catch (e) {}
}

// Snapshot current DOM values into memory (used after programmatic syncs such as
// applyCfgToUI, so the stored value is always what the user last saw).
function uiMemSnapshot() {
  if (!UIMEM_READY) { return; }
  var els = document.querySelectorAll("input[id], select[id], textarea[id]");
  Array.prototype.forEach.call(els, function (el) {
    if (!el.id) { return; }
    UIMEM[el.id] = (el.type === "checkbox" || el.type === "radio") ? el.checked : el.value;
  });
  uiMemSave();
}

function applyCfgToUI() {
  $("asrLang").value = CFG.lang;
  $("asrMaxChars").value = CFG.maxChars;
  $("asrGpu").checked = CFG.gpu;
  $("asrSnap").checked = CFG.snap;
  $("alignMode").value = CFG.mode;
  $("alignKeepPunct").checked = CFG.keepPunct;
  $("alignGpu").checked = CFG.gpu;
  $("setLang").value = CFG.lang;
  $("setMaxChars").value = CFG.maxChars;
  $("setHardMax").value = CFG.hardMax;
  $("setHotwords").value = CFG.hotwords || "";
  $("setGpu").checked = CFG.gpu;
  $("setSnap").checked = CFG.snap;
  $("setStrip").checked = CFG.strip;
  $("setMode").value = CFG.mode;
  if ($("setSplitMax")) { $("setSplitMax").value = CFG.splitMax; }
  if ($("setAutoGap")) { $("setAutoGap").checked = CFG.autoGap; }
  if ($("setGapMs")) { $("setGapMs").value = CFG.gapMs; }
  if ($("setRange")) { $("setRange").value = CFG.rangeMode; }
  if ($("setPackDir")) { $("setPackDir").value = CFG.packDir || ""; }
  if ($("setClean")) { $("setClean").checked = !!CFG.clean; }
  if ($("setCleanDays")) { $("setCleanDays").value = CFG.cleanDays; }
  refreshPackHint();
  $("envRoot").textContent = ROOT + (isRoot(ROOT) ? "" : "（无效：缺少 asr/pr_run.py）");
  uiMemSnapshot();
}

function syncQuick() {
  $("asrLang").value = CFG.lang;
  $("asrMaxChars").value = CFG.maxChars;
  $("asrGpu").checked = CFG.gpu;
  $("asrSnap").checked = CFG.snap;
  $("alignMode").value = CFG.mode;
  $("alignKeepPunct").checked = CFG.keepPunct;
  $("alignGpu").checked = CFG.gpu;
  if ($("asrRange")) { $("asrRange").value = CFG.rangeMode; }
  if ($("alignRange")) { $("alignRange").value = CFG.rangeMode; }

}


// ---- SPX 常驻服务预热（仅「匹配文稿」页有此按钮）----
var _spxWarmBusy = false;
function probeSpxPort(port, cb) {
  try {
    var xhr = new XMLHttpRequest();
    xhr.open("GET", "http://127.0.0.1:" + port + "/health", true);
    xhr.timeout = 900;
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) { return; }
      if (xhr.status === 200) {
        try { cb(JSON.parse(xhr.responseText)); } catch (e) { cb(null); }
      } else { cb(null); }
    };
    xhr.ontimeout = function () { cb(null); };
    xhr.onerror = function () { cb(null); };
    xhr.send();
  } catch (e) { cb(null); }
}
function applySpxBtnState(mode, info) {
  var btn = $("btnWarmSpx");
  if (!btn || !btn.classList) { return; }
  if (mode === "ready") {
    btn.classList.remove("spx-warming"); btn.classList.add("spx-warm-on");
    btn.textContent = "● 对齐已就绪";
    btn.title = "SPX 对齐模型正在后台常驻（" + ((info && info.device) || "ready") + "）。10 分钟无对齐任务自动退出。";
  } else if (mode === "loading") {
    btn.classList.remove("spx-warm-on"); btn.classList.add("spx-warming");
    btn.textContent = "预热中…";
    btn.title = "SPX 对齐模型正在后台加载中，就绪后按钮会变成绿色「● 对齐已就绪」。";
  } else {
    btn.classList.remove("spx-warm-on"); btn.classList.remove("spx-warming");
    btn.textContent = "预热对齐模型";
    btn.title = "提前把 SPX 对齐模型加载进后台常驻服务（10 分钟无任务自动退出）";
  }
}
  function touchSpxOwner() {
    try {
      if (typeof process === "undefined" || !process.pid) { return; }
      var ports = [17893, 17894];
      for (var i = 0; i < ports.length; i++) {
        var x = new XMLHttpRequest();
        x.open("POST", "http://127.0.0.1:" + ports[i] + "/owner", true);
        x.timeout = 1200;
        x.setRequestHeader("Content-Type", "application/json");
        x.send(JSON.stringify({ pid: process.pid }));
      }
    } catch (eT) { }
  }
function refreshSpxWarmUI() {
  touchSpxOwner();
  if (!$("btnWarmSpx")) { return; }
  var got = { a: null, b: null, n: 0 };
  function done() {
    got.n++;
    if (got.n < 2) { return; }
    var list = CFG.gpu === false ? [got.b, got.a] : [got.a, got.b];
    var pick = null, mode = "off";
    for (var i = 0; i < 2; i++) { if (list[i] && list[i].ready) { pick = list[i]; mode = "ready"; break; } }
    if (mode !== "ready") {
      for (var k = 0; k < 2; k++) { if (list[k] && list[k].loading) { pick = list[k]; mode = "loading"; break; } }
    }
    if (mode === "off" && _spxWarmBusy) { return; }
    applySpxBtnState(mode, pick);
  }
  probeSpxPort(17893, function (d) { got.a = d; done(); });
  probeSpxPort(17894, function (d) { got.b = d; done(); });
}
function warmSpxModel() {
  if (_spxWarmBusy) { return; }
  var btn = $("btnWarmSpx");
  var inf = packInfo();
  if (!inf.okPy || !inf.okSpx || !inf.ascii) {
    var msg = "模型包未就绪（或路径含中文），请先在右上设置里选好「模型包目录」";
    log("script", "[预热 SPX] " + msg + "：" + (inf.root || "(空)"), "err");
    toast(msg, true);
    return;
  }
  if (!node.cp) { toast("当前环境不支持启动子进程", true); return; }
  _spxWarmBusy = true;
  if (btn) { btn.disabled = true; applySpxBtnState("loading"); }
  log("script", "[预热 SPX] 正在加载 SPX Aligner 到常驻后台（device=" + (CFG.gpu === false ? "cpu" : "auto") + "）…");
  var helper = ROOT + "/asr/spx_refine.py";
  var dev = CFG.gpu === false ? "cpu" : "auto";
  var args = ["-X", "utf8", helper, "--warm", "--model", inf.root + "/models/spx-aligner",
              "--device", dev, "--quality", "fast", "--owner-pid", String(typeof process !== "undefined" && process.pid || 0)];
  var outBuf = "", errBuf = "", done = false;
  var child;
  try {
    var warmPy = inf.py;
    try { var wpy = inf.py.replace(/python\.exe$/i, "pythonw.exe"); if (wpy !== inf.py && node.fs && node.fs.existsSync(wpy)) { warmPy = wpy; } } catch (eP) { }
    child = node.cp.spawn(warmPy, args, { cwd: ROOT, windowsHide: true });
  } catch (e) {
    _spxWarmBusy = false;
    if (btn) { btn.disabled = false; }
    refreshSpxWarmUI();
    log("script", "[预热 SPX] 启动预热进程失败：" + e, "err");
    return;
  }
  var timer = setTimeout(function () {
    if (done) { return; }
    try { child.kill(); } catch (e2) { }
    finish(-9, "预热超时（90秒）");
  }, 90000);
  function finish(code, extraMsg) {
    if (done) { return; }
    done = true;
    clearTimeout(timer);
    _spxWarmBusy = false;
    if (btn) { btn.disabled = false; }
    var okInfo = null;
    var lines = (outBuf || "").split("\n");
    for (var i = lines.length - 1; i >= 0; i--) {
      var t = lines[i].replace(/^\s+|\s+$/g, "");
      if (t.indexOf("{") === 0) { try { okInfo = JSON.parse(t); break; } catch (e3) { } }
    }
    if (okInfo && okInfo.ok) {
      log("script", "[预热 SPX] 已就绪：" + (okInfo.device || dev) + "（端口 " + okInfo.port + "，10 分钟无任务自动退出）", "ok");
      toast("SPX 对齐模型已就绪");
    } else {
      var why = (okInfo && okInfo.error) || extraMsg || (errBuf || outBuf || ("退出码 " + code)).slice(-240);
      log("script", "[预热 SPX] 失败：" + why, "err");
      toast("SPX 预热失败（详情见文稿日志）", true);
    }
    refreshSpxWarmUI();
  }
  if (child.stdout) { child.stdout.on("data", function (d) { outBuf += String(d); }); }
  if (child.stderr) { child.stderr.on("data", function (d) { errBuf += String(d); }); }
  child.on("error", function (err) { finish(-1, String(err)); });
  child.on("close", function (code) { finish(code, ""); });
}

// ---------------------------------------------------------------- bridge (automation)
async function runBridge(cmd) {
  var c = String(cmd.cmd || "");
  if (c === "info") {
    var jsx = await jsxEval("getInfo", []);
    return { ok: 1, jsx: jsx, state: { root: ROOT, sentences: S.sentences.length } };
  }
  if (c === "export") {
    var p = cmd.path || (OUT + "/export_" + stamp() + ".wav");
    var r = await jsxEval("exportAudio", [p, PRESET, cmd.mode || CFG.rangeMode]);
    if (r && r.ok) {
      S.range = { mode: r.mode, start: Number(r.start) || 0, end: Number(r.end) || 0,
                  ranges: r.ranges || null };
    }
    return r;
  }
  if (c === "rangeinfo") {
    return await jsxEval("getRangeInfo", []);
  }
  if (c === "jsx") {
    var code = String(cmd.code || "");
    if (!code) { return { ok: 0, error: "empty_code" }; }
    return await new Promise(function (resolve) {
      cs.evalScript(code, function (res) {
        var out = { ok: 1, raw: String(res === undefined || res === null ? "" : res) };
        try { out.value = JSON.parse(out.raw); } catch (e) {}
        resolve(out);
      });
    });
  }
  if (c === "reload") {
    await loadJSX();
    var rl = await jsxEval("ping", []);
    return { ok: rl && rl.ok ? 1 : 0, ping: rl };
  }
  // 自动化：检查安装目录识别与运行环境
  if (c === "env") {
    var pyNow = currentPy();
    var hasPy = exists(pyNow);
    try { await checkEnv(); } catch (e) {}
    var pinf = packInfo();
    return { ok: hasPy ? 1 : 0, root: ROOT, py: pyNow, ascii: ROOT_ASCII,
             hasPy: hasPy, packDir: pinf.root, packOk: pinf.ok && pinf.ascii,
             info: $("envInfo") ? $("envInfo").textContent : "" };
  }
  // 自动化：改配置项
  if (c === "setcfg") {
    var patch = cmd.patch || {};
    for (var k in patch) { if (Object.prototype.hasOwnProperty.call(patch, k)) CFG[k] = patch[k]; }
    CFG.packDir = packRootOf(CFG.packDir || DEFAULT_MODEL_PACK);
    saveCfg();
    try { applyCfgToUI(); } catch (e) {}
    try { syncQuick(); } catch (e) {}
    var p2 = packInfo();
    try { refreshPackHint(); } catch (e) {}
    return { ok: 1, cfg: CFG, packOk: p2.ok && p2.ascii, packRoot: p2.root, py: p2.py };
  }
  // 自动化：点某个按钮并返回耗时（用来量全选/反选这类交互的卡顿）
  if (c === "click") {
    var target = String(cmd.el || cmd.id || "");
    var el = $(target) || document.querySelector(target);
    if (!el) { return { ok: 0, error: "no_such_element:" + target }; }
    var t0 = performance.now();
    el.click();
    var ms = Math.round((performance.now() - t0) * 10) / 10;
    if (cmd.wait) { await new Promise(function (r) { setTimeout(r, cmd.wait); }); }
    return {
      ok: 1, id: target, ms: ms,
      rows: S.sentences.length,
      selected: S.sentences.filter(function (s) { return s.selected; }).length,
      checked: (el.checked === undefined) ? null : !!el.checked,
      engine: CFG.engine
    };
  }
  // 自动化：整体平移（秒），用来验证只刷时间列的效果
  if (c === "shift") {
    var sec = Number(cmd.sec || 0);
    if (!sec) { return { ok: 0, error: "need_sec" }; }
    var t2 = performance.now();
    applyShift(sec);
    return { ok: 1, ms: Math.round((performance.now() - t2) * 10) / 10,
             rows: S.sentences.length,
             first: S.sentences.length ? S.sentences[0].start : null };
  }
  // 自动化：核对 DOM 勾选框与数据是否一致
  if (c === "uicheck") {
    var rowsD = $("resultList").querySelectorAll(".rrow");
    var checked = 0, off = 0;
    for (var q = 0; q < rowsD.length; q++) {
      var cbq = rowsD[q].firstChild;
      if (cbq && cbq.checked) { checked++; }
      if (rowsD[q].classList.contains("off")) { off++; }
    }
    return {
      ok: 1, dom_rows: rowsD.length, dom_checked: checked, dom_off: off,
      model_rows: S.sentences.length,
      model_sel: S.sentences.filter(function (s) { return s.selected; }).length,
      badge: $("tabBadge") ? $("tabBadge").textContent : "",
      count: $("resCount") ? $("resCount").textContent : "",
      gap: $("gapInput") ? $("gapInput").value : "",
      cfg_gap: CFG.gapMs, cfg_autoGap: !!CFG.autoGap,
      packDir: currentPackRoot(),
      envInfo: $("envInfo") ? $("envInfo").textContent : ""
    };
  }
  // 自动化：检查行内 textarea 是否被裁切（scrollHeight > clientHeight 即丢字）
  if (c === "measure") {
    var lim = Math.max(1, Math.min(200, Number(cmd.n) || 5));
    var rowsM = $("resultList").querySelectorAll(".rrow");
    var bad = 0, list = [];
    for (var m = 0; m < rowsM.length && m < lim; m++) {
      var ta = rowsM[m].querySelector(".rtext");
      if (!ta) { continue; }
      var sh = ta.scrollHeight, ch = ta.clientHeight, hh = ta.offsetHeight;
      var linesN = String(ta.value || "").split("\n").length;
      var clipped = sh - ch > 1;
      if (clipped) { bad++; }
      list.push({ i: m, sh: sh, ch: ch, h: hh, lines: linesN, clipped: clipped ? 1 : 0, text: String(ta.value || "").slice(0, 24) });
    }
    return { ok: 1, total: rowsM.length, bad: bad, rows: list };
  }
  // 自动化：重新渲染结果列表并返回首帧耗时
  // 自动化：读出日志框每行的 class 与实际颜色（验证“正常信息不标红”）
  if (c === "logcolors") {
    var boxL = $(cmd.which === "script" ? "logScript" : "logAsr");
    if (!boxL) { return { ok: 0, error: "no_logbox" }; }
    var arrL = [];
    for (var li = 0; li < boxL.children.length; li++) {
      var elL = boxL.children[li];
      arrL.push({ cls: elL.className || "", color: getComputedStyle(elL).color,
                  text: String(elL.textContent || "").slice(0, 56) });
    }
    return { ok: 1, count: arrL.length, top: boxL.scrollTop, h: boxL.clientHeight,
             lines: arrL.slice(Math.max(0, arrL.length - 14)) };
  }
  if (c === "render") {
    var t1 = performance.now();
    RENDER_DONE = 0;
    renderResults();
    var ms1 = Math.round((performance.now() - t1) * 10) / 10;
    if (cmd.wait) { await new Promise(function (r) { setTimeout(r, cmd.wait); }); }
    return { ok: 1, first_ms: ms1,
             total_ms: RENDER_DONE ? Math.round((RENDER_DONE - t1) * 10) / 10 : null,
             rows: S.sentences.length, dom: $("resultList").children.length };
  }
  if (c === "asr") {
    var savedRange = CFG.rangeMode;
    if (cmd.range) { CFG.rangeMode = String(cmd.range); }
    try {
      var audio = cmd.audio && cmd.audio !== "timeline" ? cmd.audio : "";
      if (audio) { resetRange(); } else {
        audio = await exportTimeline("asr");
        if (!audio) { return { ok: 0, error: "export_failed", range: S.range }; }
      }
      var base = baseOf(cmd.out) || (OUT + "/bridge_asr_" + stamp());
      var obj = await runASRCore(audio, base, "asr", !cmd.verbose);
      if (!obj) { return { ok: 0, error: "asr_failed" }; }
      applyResult(obj, "asr");
      showTab("result");
      return { ok: 1, json: base + ".json", srt: base + ".srt", range: S.range,
               engine: obj.engine_mode || "qwen3-asr-0.6b",
               offset: (obj.offset || 0), mode: obj.mode || obj._mode || "",
               count: obj.sentences.length, stats: obj.stats,
               sentences: obj.sentences };
    } finally {
      CFG.rangeMode = savedRange;
    }
  }
  if (c === "align") {
    var savedRange2 = CFG.rangeMode;
    if (cmd.range) { CFG.rangeMode = String(cmd.range); }
    try {
      var a2 = cmd.audio && cmd.audio !== "timeline" ? cmd.audio : "";
      if (a2) { resetRange(); } else {
        a2 = await exportTimeline("script");
        if (!a2) { return { ok: 0, error: "export_failed", range: S.range }; }
      }
      var b2 = baseOf(cmd.out) || (OUT + "/bridge_align_" + stamp());
      var o2 = await runAlignCore(a2, cmd.script, b2, "script", true);
      if (!o2) { return { ok: 0, error: "align_failed" }; }
      applyResult(o2, "script");
      showTab("result");
      return { ok: 1, json: b2 + ".json", srt: b2 + ".srt",
               engine: o2.engine_mode || "sensevoice-small",
               count: o2.sentences.length, stats: o2.stats, warnings: o2.warnings,
               algo: "standard",
               range: S.range, offset: (o2.offset || 0),
               method: o2.method,
               sentences: o2.sentences };
    } finally {
      CFG.rangeMode = savedRange2;
    }
  }
  if (c === "dump") {
    return { ok: 1, count: S.sentences.length, sentences: S.sentences.map(function (s) {
      return { i: s.index, start: s.start, end: s.end, sel: !!s.selected, text: s.text };
    }) };
  }
  if (c === "gap") {
    return closeGaps(cmd.ms === undefined ? $("gapInput").value : cmd.ms);
  }
  if (c === "write") {
    var r3 = await jsxEval("importCaptions", [cmd.srt, cmd.count || 0, 0]);
    return r3;
  }
  if (c === "markers") {
    return await jsxEval("addMarkers", [JSON.stringify(cmd.items || [])]);
  }
  if (c === "clear") {
    return await jsxEval("clearMarkers", ["SUB"]);
  }
  if (c === "jump") {
    return await jsxEval("jumpTo", [Number(cmd.sec) || 0]);
  }
  if (c === "write_current") {
    var rows = selectedRows();
    if (!rows.length) { return { ok: 0, error: "empty_selection" }; }
    var srt3 = buildSrt(rows);
    var sp = OUT + "/bridge_write_" + stamp() + ".srt";
    node.fs.writeFileSync(sp, "\uFEFF" + srt3, "utf8");
    var r4 = await jsxEval("importCaptions", [sp, rows.length, 0]);
    r4.srt = sp;
    return r4;
  }
  return { ok: 0, error: "unknown_command" };
}

async function pollBridge() {
  if (!node.fs || S.busy) { return; }
  var p = OUT + "/bridge_cmd.json";
  var txt;
  try { txt = node.fs.readFileSync(p, "utf8"); } catch (e) { return; }
  var cmd;
  try { cmd = JSON.parse(txt); } catch (e) { return; }
  if (!cmd || !cmd.id || cmd.id === S.lastBridge) { return; }
  S.lastBridge = cmd.id;
  try { localStorage.setItem("prsub.bridge.last", cmd.id); } catch (e2) {}
  var res = { ok: 0, error: "no_result" };
  try { res = await runBridge(cmd); }
  catch (e) { res = { ok: 0, error: String(e) }; }
  try {
    node.fs.writeFileSync(OUT + "/bridge_result.json",
      JSON.stringify({ id: cmd.id, ts: Date.now(), cmd: cmd.cmd, result: res }, null, 1), "utf8");
  } catch (e) {}
}

// ---------------------------------------------------------------- bindings
function bindUI() {
  Array.prototype.forEach.call(document.querySelectorAll("nav.tabs button"), function (b) {
    b.addEventListener("click", function () { showTab(b.dataset.tab); });
  });

  $("btnAsrSeq").addEventListener("click", function () {
    if (S.audioPath) { doASRAudioFile(); } else { doASRFromTimeline(); }
  });
  $("btnPickAudio").addEventListener("click", function () {
    var p = cepOpen("wav;mp3;m4a;aac;flac;aif;aiff", "选择音频文件");
    if (p) { setAudioFile(p); } else { toast("没有选择文件"); }
  });
  $("btnClearAudio").addEventListener("click", function () {
    S.audioPath = "";
    $("audioFileRow").style.display = "none";
    $("audioOnlyHint").style.display = "none";
    $("btnAsrSeq").textContent = "识别当前序列";
    $("btnAlignAudio").style.display = "none";
  });
  $("btnAlign").addEventListener("click", function () { doAlign(true); });
  $("btnAlignAudio").addEventListener("click", function () { doAlign(false); });

  $("btnAsrStop").addEventListener("click", function () {
    if (S.child) { log("asr", "已请求停止…", "err"); try { S.child.kill(); } catch (e) {} }
  });
  $("btnScriptStop").addEventListener("click", function () {
    if (S.child) { log("script", "已请求停止…", "err"); try { S.child.kill(); } catch (e) {} }
  });

  // quick options
  $("asrLang").addEventListener("change", function () { CFG.lang = this.value; saveCfg(); });
  function setRangeMode(v) {
    CFG.rangeMode = (["auto", "entire", "inout", "select"].indexOf(v) >= 0) ? v : "auto";
    saveCfg();
    if ($("asrRange")) { $("asrRange").value = CFG.rangeMode; }
    if ($("alignRange")) { $("alignRange").value = CFG.rangeMode; }
    if ($("setRange")) { $("setRange").value = CFG.rangeMode; }
  }
  if ($("asrRange")) { $("asrRange").addEventListener("change", function () { setRangeMode(this.value); }); }
  if ($("alignRange")) { $("alignRange").addEventListener("change", function () { setRangeMode(this.value); }); }
  if ($("setRange")) { $("setRange").addEventListener("change", function () { setRangeMode(this.value); }); }
  $("asrMaxChars").addEventListener("change", function () {
    CFG.maxChars = Math.max(8, Math.min(40, Number(this.value) || 20));
    if (CFG.hardMax < CFG.maxChars) { CFG.hardMax = CFG.maxChars; }
    this.value = CFG.maxChars; saveCfg(); applyCfgToUI();
  });
  if ($("btnPickPackDir")) { $("btnPickPackDir").addEventListener("click", pickPackDir); }
  if ($("btnCheckPack")) { $("btnCheckPack").addEventListener("click", function () { checkPack(true); }); }
  if ($("setPackDir")) {
    $("setPackDir").addEventListener("change", function () {
      CFG.packDir = packRootOf(normPath(this.value));
      this.value = CFG.packDir;
      saveCfg();
      refreshPackHint();
      checkPack(false);
      checkEnv();
    });
  }
  if ($("btnWarmSpx")) { $("btnWarmSpx").addEventListener("click", warmSpxModel); }
  $("asrGpu").addEventListener("change", function () { CFG.gpu = this.checked; saveCfg(); syncQuick(); });
  $("asrSnap").addEventListener("change", function () { CFG.snap = this.checked; saveCfg(); syncQuick(); });
  $("alignMode").addEventListener("change", function () { CFG.mode = this.value; saveCfg(); });
  $("alignKeepPunct").addEventListener("change", function () { CFG.keepPunct = this.checked; saveCfg(); });
  $("alignGpu").addEventListener("change", function () { CFG.gpu = this.checked; saveCfg(); syncQuick(); });

  // script pick / drop
  $("scriptDrop").addEventListener("click", function () {
    var p = cepOpen("txt;md;srt;docx", "选择文稿");
    if (p) { setScriptFile(p); } else { toast("没有选择文稿"); }
  });
  ["dragenter", "dragover"].forEach(function (ev) {
    $("scriptDrop").addEventListener(ev, function (e) {
      e.preventDefault(); e.stopPropagation();
      $("scriptDrop").classList.add("over");
    });
  });
  ["dragleave", "drop"].forEach(function (ev) {
    $("scriptDrop").addEventListener(ev, function (e) {
      e.preventDefault(); e.stopPropagation();
      $("scriptDrop").classList.remove("over");
    });
  });
  $("scriptDrop").addEventListener("drop", async function (e) {
    var f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (!f) { return; }
    var p = f.path || "";
    if (!p) {
      try {
        var ab = await f.arrayBuffer();
        var ext = (f.name.split(".").pop() || "txt").toLowerCase();
        p = OUT + "/script_" + stamp() + "." + ext;
        node.fs.writeFileSync(p, Buffer.from(ab));
      } catch (err) { toast("读取拖入文件失败：" + err, true); return; }
    }
    setScriptFile(p, f.name);
  });
  $("btnClearScript").addEventListener("click", function () {
    S.scriptPath = "";
    $("scriptFileRow").style.display = "none";
    $("scriptPreview").style.display = "none";
    $("btnAlignAudio").style.display = "none";
    $("scriptDrop").querySelector(".big").textContent = "点击选择文稿，或拖到这里";
  });

  // result toolbar
  // 全选/全不选/反选只改数据和勾选框，不重建列表（几百上千行时原来会卡）
  $("btnSelectAll").addEventListener("click", function () {
    S.sentences.forEach(function (s) { s.selected = true; });
    syncSelectionUI();
    updateBadge();
  });
  $("btnSelectNone").addEventListener("click", function () {
    S.sentences.forEach(function (s) { s.selected = false; });
    syncSelectionUI();
    updateBadge();
  });
  $("btnInvert").addEventListener("click", function () {
    S.sentences.forEach(function (s) { s.selected = !s.selected; });
    syncSelectionUI();
    updateBadge();
  });
  $("btnDelete").addEventListener("click", function () {
    var keep = S.sentences.filter(function (s) { return !s.selected; });
    if (keep.length === S.sentences.length) { toast("没有选中任何字幕"); return; }
    S.sentences = keep;
    renderResults();
    toast("已删除选中行");
  });
  $("btnMerge").addEventListener("click", function () {
    var idx = [];
    S.sentences.forEach(function (s, i) { if (s.selected) { idx.push(i); } });
    if (idx.length < 2) { toast("至少选中两行才能合并"); return; }
    var first = S.sentences[idx[0]];
    var text = "", minS = first.start, maxE = first.end, conf = first.confidence, unm = first.unmatched;
    idx.forEach(function (i, k) {
      var s = S.sentences[i];
      if (k > 0) {
        text += (/[A-Za-z0-9]$/.test(text) && /^[A-Za-z0-9]/.test(s.text)) ? " " : "";
      }
      text += s.text;
      minS = Math.min(minS, s.start);
      maxE = Math.max(maxE, s.end);
      conf = Math.min(conf, s.confidence);
      unm = unm && s.unmatched;
    });
    var merged = { start: minS, end: maxE, text: text, confidence: conf, unmatched: unm, selected: true };
    var out = [], inserted = false;
    S.sentences.forEach(function (s, i) {
      if (i === idx[0]) { out.push(merged); inserted = true; return; }
      if (idx.indexOf(i) >= 0) { return; }
      out.push(s);
    });
    S.sentences = out;
    renderResults();
    toast("已合并 " + idx.length + " 行");
  });
  $("btnShift").addEventListener("click", function () {
    var d = Number($("offsetInput").value) || 0;
    applyShift(d);
  });

  $("btnCloseGaps").addEventListener("click", function () {
    closeGaps($("gapInput").value);
  });
  // 结果页的「间隙」框就是自动封闭用的阈值：改它就等于改设置里的那个数，
  // 免得输入框显示 300、自动封闭却按 200 跑。
  $("gapInput").addEventListener("change", function () {
    CFG.gapMs = Math.max(0, Math.min(5000, Number(this.value) || 600));
    this.value = CFG.gapMs;
    saveCfg();
    if ($("setGapMs")) { $("setGapMs").value = CFG.gapMs; }
  });

  // result list delegation
  $("resultList").addEventListener("click", function (e) {
    var row = e.target.closest ? e.target.closest(".rrow") : null;
    if (!row) { return; }
    var i = Number(row.dataset.i);
    var s = S.sentences[i];
    if (!s) { return; }
    if (e.target.tagName === "INPUT" && e.target.type === "checkbox") {
      s.selected = e.target.checked;
      row.classList.toggle("off", !s.selected);
      updateBadge();
      return;
    }
    if (e.target.dataset && e.target.dataset.act === "del") {
      S.sentences.splice(i, 1);
      renderResults();
      return;
    }
    if (e.target.dataset && e.target.dataset.act === "jump") {
      jsxEval("jumpTo", [s.start]);
      return;
    }
    if (e.target.closest(".rtime")) {
      jsxEval("jumpTo", [s.start]);
      Array.prototype.forEach.call(document.querySelectorAll(".rrow.focus"), function (r) { r.classList.remove("focus"); });
      row.classList.add("focus");
    }
  });
  $("resultList").addEventListener("input", function (e) {
    if (!e.target.classList || !e.target.classList.contains("rtext")) { return; }
    var row = e.target.closest(".rrow");
    if (!row) { return; }
    var s = S.sentences[Number(row.dataset.i)];
    if (!s) { return; }
    s.text = e.target.value;
    autoGrow(e.target);
    var ch = row.querySelector(".rmeta span:last-child");
    if (ch) { ch.textContent = s.text.length + " 字"; }
  });

  $("btnWriteCaptions").addEventListener("click", writeCaptions);
  $("btnExportSrt").addEventListener("click", exportSrt);
  $("btnMarkers").addEventListener("click", writeMarkers);
  $("btnClearMarkers").addEventListener("click", clearMarkers);

  // settings
  $("btnSettings").addEventListener("click", function () {
    $("settingsOverlay").classList.add("show");
    checkEnv();
  });
  $("btnSettingsClose").addEventListener("click", function () { $("settingsOverlay").classList.remove("show"); });
  $("settingsOverlay").addEventListener("click", function (e) {
    if (e.target === this) { this.classList.remove("show"); }
  });
  $("btnHelp").addEventListener("click", function () { $("helpOverlay").classList.add("show"); });
  $("btnHelpClose").addEventListener("click", function () { $("helpOverlay").classList.remove("show"); });
  $("helpOverlay").addEventListener("click", function (e) {
    if (e.target === this) { this.classList.remove("show"); }
  });
  $("btnCheckEnv").addEventListener("click", checkEnv);

  $("setLang").addEventListener("change", function () { CFG.lang = this.value; saveCfg(); syncQuick(); });
  $("setMaxChars").addEventListener("change", function () {
    CFG.maxChars = Math.max(8, Math.min(40, Number(this.value) || 20));
    if (CFG.hardMax < CFG.maxChars) { CFG.hardMax = CFG.maxChars; }
    saveCfg(); applyCfgToUI();
  });
  $("setHardMax").addEventListener("change", function () {
    CFG.hardMax = Math.max(CFG.maxChars, Math.min(60, Number(this.value) || 34));
    saveCfg(); applyCfgToUI();
  });
  $("setHotwords").addEventListener("input", function () { CFG.hotwords = this.value.trim(); saveCfg(); });
  $("setGpu").addEventListener("change", function () { CFG.gpu = this.checked; saveCfg(); syncQuick(); });
  $("setSnap").addEventListener("change", function () { CFG.snap = this.checked; saveCfg(); syncQuick(); });
  $("setStrip").addEventListener("change", function () { CFG.strip = this.checked; saveCfg(); });
  $("setMode").addEventListener("change", function () { CFG.mode = this.value; saveCfg(); syncQuick(); });
  $("setSplitMax").addEventListener("change", function () {
    CFG.splitMax = Math.max(15, Math.min(300, Number(this.value) || 60));
    this.value = CFG.splitMax; saveCfg(); syncQuick();
  });
  $("setAutoGap").addEventListener("change", function () { CFG.autoGap = this.checked; saveCfg(); });
  $("setGapMs").addEventListener("change", function () {
    CFG.gapMs = Math.max(0, Math.min(5000, Number(this.value) || 600));
    this.value = CFG.gapMs; saveCfg();
    if ($("gapInput")) { $("gapInput").value = CFG.gapMs; }
  });
  if ($("setClean")) {
    $("setClean").addEventListener("change", function () { CFG.clean = this.checked; saveCfg(); });
  }
  if ($("setCleanDays")) {
    $("setCleanDays").addEventListener("change", function () {
      CFG.cleanDays = Math.max(1, Math.min(90, Number(this.value) || 7));
      this.value = CFG.cleanDays; saveCfg();
    });
  }
  if ($("btnCleanNow")) {
    $("btnCleanNow").addEventListener("click", function () { runCleanup(true); });
  }

  // 面板被关掉时别把 Python 留在后台：它会一直占着显存。
  window.addEventListener("beforeunload", function () {
    try { if (S.child) { S.child.kill(); } } catch (e) {}
  });

  window.addEventListener("keydown", function (e) {
    if (e.key === "Escape") {
      ["settingsOverlay", "helpOverlay", "confirmOverlay"].forEach(function (id) {
        var el = $(id);
        if (el && el.classList.contains("show")) { el.classList.remove("show"); }
      });
    }
  });
}

// ---------------------------------------------------------------- out/ 缓存清理
// 只清可再生的产物：导出音频、中间 json/srt、日志、空目录。
// 运行态文件（bridge_cmd.json 等）和 backup/ 不删；最近一小时动过的文件也不删。
var CLEAN_TIMER = null;

function cleanOptions() {
  return {
    fs: node.fs,
    outDir: OUT,
    days: function () { return CFG.cleanDays; },
    skipDirs: ["backup"],
    skipPaths: []
  };
}

function reportClean(r, manual) {
  var hint = $("cleanHint");
  if (!r || !r.ok) {
    if (manual) { log("asr", "[!] 缓存清理失败" + (r && r.err ? "：" + r.err : ""), "err"); }
    return;
  }
  var msg = "删除 " + r.files + " 个文件 / " + r.dirs + " 个空目录，释放 " + window.CacheClean.human(r.bytes);
  if (manual) {
    log("asr", "缓存清理：" + msg + "（保留最近 " + CFG.cleanDays + " 天）", "ok");
    toast("缓存清理完成，释放 " + window.CacheClean.human(r.bytes));
  }
  if (hint) {
    hint.textContent = "上次清理" + (manual ? "" : "（自动）") + "：" +
      window.CacheClean.human(r.bytes) + " · 保留 " + CFG.cleanDays + " 天";
  }
}

function runCleanup(manual) {
  if (!node.fs || !window.CacheClean) { return null; }
  if (!manual && !CFG.clean) { return null; }
  var o = cleanOptions();
  var r = null;
  try {
    r = window.CacheClean.clean({ fs: o.fs, outDir: o.outDir, days: o.days,
      skipDirs: o.skipDirs, skipPaths: o.skipPaths });
  } catch (e) { r = { ok: false, err: String(e && e.message ? e.message : e) }; }
  reportClean(r, !!manual);
  return r;
}

function scheduleCleanup() {
  if (!node.fs || !window.CacheClean || CLEAN_TIMER) { return; }
  var o = cleanOptions();
  o.delayMs = 25000;                    // 开场先别抢识别的 IO
  o.intervalMs = 6 * 3600 * 1000;
  o.onDone = function (r) { if (CFG.clean) { reportClean(r, false); } };
  CLEAN_TIMER = window.CacheClean.schedule(o);
}

// ---------------------------------------------------------------- init
async function init() {
  bindUI();
  applyCfgToUI();
  uiMemBind();
  UIMEM_READY = true;
  // 间隙框代表自动封闭阈值，以配置为准（UIMEM 里可能还存着旧值）
  if ($("gapInput")) { $("gapInput").value = CFG.gapMs; }
  syncQuick();
  if ($("setPackDir")) { $("setPackDir").value = CFG.packDir || ""; }
  refreshPackHint();
  refreshSpxWarmUI();
  setInterval(refreshSpxWarmUI, 2500);
  uiMemSnapshot();
  if (!node.fs) {
    toast("Node 未启用：无法运行识别，只能查看界面", true);
  }
  await loadJSX();
  await refreshInfo();
  checkEnv();
  scheduleCleanup();
  setInterval(refreshInfo, 5000);
  setInterval(pollBridge, 800);
}

document.addEventListener("DOMContentLoaded", init);
})();