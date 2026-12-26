/* cleanup.js - out/ 缓存定期清理（AU 字幕助手 / PR 字幕助手 共用同一份实现）
 *
 * 只清 out/ 里「可再生」的产物：导出音频、中间 json/srt、日志、临时目录。
 * 不碰：
 *   - 面板和服务正在用的 IPC / 状态文件（见 KEEP_FILES，按文件名匹配）
 *   - backup/ 下的剪前备份（按目录名跳过，那是撤销用的数据）
 *   - 最近一小时动过的文件（可能正在识别 / 导出 / 裁剪）
 *   - 调用方指定的当前文档目录（skipPaths）
 *
 * API：
 *   CacheClean.clean({ fs, outDir, days, keep:[], skipDirs:[], skipPaths:[], log })
 *     -> { ok, files, dirs, bytes, kept, err }
 *   CacheClean.schedule({ ...同上, delayMs, intervalMs, onDone })
 *     -> { runNow(), stop() }
 *   CacheClean.human(bytes)
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module && module.exports) { module.exports = api; }
  if (root) { root.CacheClean = api; }
})(typeof window !== "undefined" ? window : null, function () {
  "use strict";

  var HOUR = 3600 * 1000;
  var DAY = 24 * HOUR;

  // 面板/后台服务正在用的文件：永远不删（哪怕 mtime 很旧）
  var KEEP_FILES = [
    "state.txt", "panel_alive.txt", "panel_owner.json", "panel_state.json",
    "panel_dbg.log", "panel_error.txt", "panel.log",
    "dev_cmd.txt", "dev_result.txt", "ui_cmd.json", "ui_res.json",
    "cut_cmd.json", "cut_res.json", "recal_cmd.json", "recal_res.json",
    "doc.json", "ai.json", "settings.json",
    "bridge_cmd.json", "bridge_result.json"
  ];

  function join(dir, name) { return String(dir).replace(/[\\/]+$/, "") + "/" + name; }

  // 路径比较统一成「正斜杠 + 小写」，避免 C:\\A 与 C:/A 判成两条
  function normKey(p) { return String(p).replace(/\\/g, "/").toLowerCase(); }

  function human(bytes) {
    var b = Number(bytes) || 0;
    if (b >= 1024 * 1024 * 1024) { return (b / (1024 * 1024 * 1024)).toFixed(2) + " GB"; }
    if (b >= 1024 * 1024) { return (b / (1024 * 1024)).toFixed(1) + " MB"; }
    if (b >= 1024) { return Math.round(b / 1024) + " KB"; }
    return b + " B";
  }

  function setOf(list) {
    var set = {};
    for (var i = 0; i < list.length; i++) { set[String(list[i]).toLowerCase()] = true; }
    return set;
  }

  // 后序遍历：子目录先收，父目录后收（删除时天然是先子后父）
  function collect(fs, dir, ctx, out) {
    var names;
    try { names = fs.readdirSync(dir); } catch (e) { return; }
    for (var i = 0; i < names.length; i++) {
      var name = String(names[i]);
      var low = name.toLowerCase();
      var p = join(dir, name);
      if (ctx.skipDirs[low]) { continue; }
      if (ctx.skipPaths[normKey(p)]) { continue; }
      var st;
      try { st = fs.statSync(p); } catch (e2) { continue; }
      if (st.isDirectory()) {
        collect(fs, p, ctx, out);
        out.dirs.push(p);
        continue;
      }
      if (ctx.keepFiles[low]) { out.kept++; continue; }
      if (ctx.guard && st.mtimeMs >= ctx.guard) { continue; }
      if (st.mtimeMs >= ctx.cutoff) { continue; }
      out.files.push({ path: p, size: Number(st.size) || 0 });
    }
  }

  function clean(opts) {
    var o = opts || {};
    var res = { ok: false, files: 0, dirs: 0, bytes: 0, kept: 0, err: "" };
    var fs = o.fs;
    if (!fs || !o.outDir) { res.err = "no-fs"; return res; }

    var days = Number(typeof o.days === "function" ? o.days() : o.days);
    if (!(days >= 1)) { days = 7; }
    if (days > 90) { days = 90; }

    var now = Number(o.now) || Date.now();
    var ctx = {
      cutoff: now - days * DAY,
      guard: now - (Number(o.guardMs) >= 0 ? Number(o.guardMs) : HOUR),
      keepFiles: (function () {
        var s = setOf(KEEP_FILES);
        var extra = setOf(o.keep || []);
        for (var k in extra) { s[k] = true; }
        return s;
      })(),
      skipDirs: setOf(o.skipDirs || []),
      skipPaths: {}
    };
    var skipPaths = (typeof o.skipPaths === "function" ? o.skipPaths() : (o.skipPaths || []));
    skipPaths.forEach(function (p) {
      if (p) { ctx.skipPaths[normKey(p)] = true; }
    });

    var out = { files: [], dirs: [], kept: 0 };
    collect(fs, o.outDir, ctx, out);

    for (var i = 0; i < out.files.length; i++) {
      try {
        fs.unlinkSync(out.files[i].path);
        res.files++;
        res.bytes += out.files[i].size;
      } catch (e) { /* 文件被占用 / 已删除：跳过 */ }
    }
    for (var j = 0; j < out.dirs.length; j++) {
      try {
        fs.rmdirSync(out.dirs[j]);       // 只删空目录，非空会抛 ENOTEMPTY
        res.dirs++;
      } catch (e2) { }
    }
    res.kept = out.kept;
    res.ok = true;
    if (o.log) {
      o.log("缓存清理：删除 " + res.files + " 个文件 / " + res.dirs + " 个空目录，释放 " +
        human(res.bytes) + "（保留最近 " + days + " 天，跳过 " + res.kept + " 个运行态文件）");
    }
    return res;
  }

  function schedule(opts) {
    var o = opts || {};
    var timer = null;
    var first = null;
    function runNow() {
      var r = clean(o);
      if (typeof o.onDone === "function") {
        try { o.onDone(r); } catch (e) { }
      }
      return r;
    }
    if (o.delayMs !== 0) {
      first = setTimeout(function () { first = null; runNow(); }, Number(o.delayMs) >= 0 ? Number(o.delayMs) : 25000);
    }
    var every = Number(o.intervalMs);
    if (!(every >= 60000)) { every = 6 * HOUR; }
    timer = setInterval(runNow, every);
    return {
      runNow: runNow,
      stop: function () {
        if (first) { clearTimeout(first); first = null; }
        if (timer) { clearInterval(timer); timer = null; }
      }
    };
  }

  return { clean: clean, schedule: schedule, human: human, KEEP_FILES: KEEP_FILES };
});
