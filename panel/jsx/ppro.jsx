// ppro.jsx - PR Subtitle Assistant ExtendScript layer
// Pure ASCII only. PR ExtendScript has no JSON object - use J().
// Loaded by CEP as ScriptPath.

function J(o) {
    if (o === null) return "null";
    var t = typeof o;
    if (t === "string") {
        var s = o, out = "";
        for (var i = 0; i < s.length; i++) {
            var c = s.charCodeAt(i);
            var ch = s.charAt(i);
            if (ch === '"') out += '\\"';
            else if (ch === "\\") out += "\\\\";
            else if (c < 32 || c > 126) out += "\\u" + ("0000" + c.toString(16)).slice(-4);
            else out += ch;
        }
        return '"' + out + '"';
    }
    if (t === "number") return isFinite(o) ? String(o) : "0";
    if (t === "boolean") return o ? "true" : "false";
    if (t === "undefined") return "null";
    var p = [];
    if (o instanceof Array) {
        for (var k = 0; k < o.length; k++) p.push(J(o[k]));
        return "[" + p.join(",") + "]";
    }
    for (var key in o) {
        if (typeof o[key] !== "function") p.push('"' + key + '":' + J(o[key]));
    }
    return "{" + p.join(",") + "}";
}

function _secs(t) {
    if (t === undefined || t === null || t === "") return 0;
    try {
        if (t.ticks !== undefined && t.ticks !== "") {
            var tv = parseFloat(t.ticks);
            if (!isNaN(tv)) return Math.abs(tv) > 1e9 ? tv / 254016000000 : tv;
        }
    } catch (e) {}
    var v = parseFloat(t);
    if (isNaN(v)) return 0;
    if (Math.abs(v) > 1e9) return v / 254016000000;
    return v;
}

function _rootDir() {
    try {
        var f = new File($.fileName);
        return f.parent.parent.parent.fsName.split("\\").join("/");
    } catch (e) { return ""; }
}

function _seqInfo(seq) {
    var o = { name: "", id: "", duration: 0, inPoint: 0, outPoint: 0, end: 0,
              audioTracks: [], videoTracks: 0, fps: 0 };
    try { o.name = seq.name || ""; } catch (e) {}
    try { o.id = seq.sequenceID || ""; } catch (e) {}
    try { o.end = _secs(seq.end); } catch (e) {}
    try { o.inPoint = _secs(seq.getInPoint()); } catch (e) {}
    try { o.outPoint = _secs(seq.getOutPoint()); } catch (e) {}
    o.duration = o.end;
    try {
        var st = seq.getSettings();
        if (st && st.videoFrameRate) {
            var f = st.videoFrameRate;
            o.fps = (typeof f === "number") ? f : _secs(f);
            if (o.fps > 1000) o.fps = o.fps / 254016000000;
            if (o.fps > 0 && o.fps < 1) o.fps = Math.round((1 / o.fps) * 100) / 100;
        }
    } catch (e) {}
    try {
        var n = seq.videoTracks.numTracks;
        o.videoTracks = n;
    } catch (e) {}
    try {
        var qe = null;
        try { app.enableQE(); qe = qe.project.getActiveSequence(); } catch (e2) {}
        if (qe) {
            for (var i = 0; i < qe.numAudioTracks; i++) {
                var tr = qe.getAudioTrackAt(i);
                var a = { index: i, name: "A" + (i + 1), muted: false, solo: false };
                try { a.muted = tr.isMuted(); } catch (e3) {}
                try { a.solo = tr.isSolo(); } catch (e3) {}
                o.audioTracks.push(a);
            }
        } else {
            var at = seq.audioTracks;
            for (var j = 0; j < at.numTracks; j++) {
                var t2 = at[j];
                var b = { index: j, name: t2.name || ("A" + (j + 1)), muted: false, solo: false };
                try { b.muted = t2.isMuted(); } catch (e4) {}
                try { b.solo = t2.isSolo(); } catch (e4) {}
                o.audioTracks.push(b);
            }
        }
    } catch (e5) {}
    return o;
}

function getInfo() {
    var out = { ok: 1, host: "PPRO", root: _rootDir(), project: null, sequence: null };
    try { out.version = String(app.version || ""); } catch (e) {}
    try {
        if (app.project) {
            out.project = { name: String(app.project.name || ""), path: String(app.project.path || "") };
            if (app.project.activeSequence) {
                out.sequence = _seqInfo(app.project.activeSequence);
            }
        }
    } catch (e) { out.ok = 0; out.error = String(e); }
    return J(out);
}

function ping() { return J({ ok: 1, pong: new Date().getTime() }); }

function _rmFile(p) {
    try { var f = new File(p); if (f.exists) f.remove(); } catch (e) {}
}

// Export active sequence audio to WAV. Returns diagnostics so callers can see
// exactly which strategy worked (work area vs full sequence).
var TICKS_PER_SEC = 254016000000;

// Selected timeline items -> sorted ranges (seconds).
function _selItems(seq) {
    var out = [];
    try {
        var sel = seq.getSelection ? seq.getSelection() : null;
        if (!sel) return out;
        for (var i = 0; i < sel.length; i++) {
            var it = sel[i];
            if (!it) continue;
            var a = _secs(it.start), b = _secs(it.end);
            if (!(b > a + 0.001)) continue;
            out.push({ start: a, end: b, type: String(it.mediaType || ""), name: String(it.name || "") });
        }
    } catch (e) {}
    out.sort(function (p, q) { return p.start - q.start; });
    return out;
}

// ExtendScript is ES3: no Array.prototype.indexOf.
function _has(arr, v) {
    for (var i = 0; i < arr.length; i++) { if (arr[i] === v) return true; }
    return false;
}

// Which audio track holds a clip with this start/end (and name)? -1 if unknown.
function _audioTrackOfClip(seq, a, b, name) {
    try {
        var nt = seq.audioTracks.numTracks;
        for (var t = 0; t < nt; t++) {
            var tr = seq.audioTracks[t];
            var nc = tr.clips.numItems;
            for (var c = 0; c < nc; c++) {
                var cl = tr.clips[c];
                if (Math.abs(_secs(cl.start) - a) <= 0.004 && Math.abs(_secs(cl.end) - b) <= 0.004) {
                    if (!name || String(cl.name) === String(name)) return t;
                }
            }
        }
    } catch (e) {}
    return -1;
}

function _mergeRanges(list, minGap) {
    var out = [];
    for (var i = 0; i < list.length; i++) {
        var r = list[i];
        if (!out.length) { out.push([r.start, r.end]); continue; }
        var last = out[out.length - 1];
        if (r.start - last[1] <= minGap) {
            if (r.end > last[1]) last[1] = r.end;
        } else {
            out.push([r.start, r.end]);
        }
    }
    return out;
}

function _hasInOut(seq, endT) {
    var inP = -1, outP = -1;
    try { inP = _secs(seq.getInPoint()); } catch (e) {}
    try { outP = _secs(seq.getOutPoint()); } catch (e) {}
    var ok = (inP >= 0 && outP > inP + 0.03 && outP <= endT + 0.06);
    return { ok: ok, start: inP, end: outP };
}

// Range probe for the panel: what each export mode would grab right now.
function getRangeInfo() {
    var o = { ok: 1, end: 0, mode: "", inOut: { valid: false, start: 0, end: 0 },
              selection: { count: 0, start: 0, end: 0, ranges: [] } };
    try {
        var seq = app.project.activeSequence;
        if (!seq) return J({ ok: 0, error: "no_sequence" });
        var endT = _secs(seq.end);
        o.end = endT;
        var io = _hasInOut(seq, endT);
        o.inOut = { valid: io.ok, start: io.start, end: io.end };
        var sel = _selItems(seq);
        o.selection.count = sel.length;
        if (sel.length) {
            o.selection.start = sel[0].start;
            o.selection.end = sel[sel.length - 1].end;
            o.selection.ranges = _mergeRanges(sel, 0.02);
        }
        o.mode = io.ok ? "inout" : "entire";
    } catch (e) { return J({ ok: 0, error: String(e) }); }
    return J(o);
}

// Export active sequence audio to WAV.
// opt: "entire" | "inout" | "select" | { mode: "auto|entire|inout|select" }
// A non-entire range is exported by temporarily writing the sequence In/Out
// (restored afterwards) and encoding in work-area mode; the returned
// start/end let the panel shift ASR timestamps to absolute timeline time.
function exportAudio(outPath, presetPath, opt) {
    var diag = { out: "", epr: "", wt: -1, tries: [], mode: "", start: 0, end: 0 };
    var seq = null, qeSeq = null, st = [], oldIn = null, oldOut = null, ioSet = false;
    try {
        if (!app.project) return J({ ok: 0, error: "no_project", diag: diag });
        seq = app.project.activeSequence;
        if (!seq) return J({ ok: 0, error: "no_sequence", diag: diag });
        var eprFile = new File(presetPath || (_rootDir() + "/presets/WAV_48kHz_16bit.epr"));
        if (!eprFile.exists) return J({ ok: 0, error: "no_preset: " + eprFile.fsName, diag: diag });
        var epr = eprFile.fsName;
        diag.epr = epr;
        var out = new File(outPath).fsName;
        diag.out = out;

        var mode = "auto";
        if (typeof opt === "string") mode = opt;
        else if (opt && opt.mode) mode = String(opt.mode);

        var endT = _secs(seq.end);
        diag.endT = endT;
        var io = _hasInOut(seq, endT);
        var ioValidBefore = io.ok;
        diag.inP = io.start;
        diag.outP = io.end;
        diag.hasIO = io.ok;
        var sel = _selItems(seq);
        diag.selCount = sel.length;

        if (mode === "auto") mode = io.ok ? "inout" : "entire";
        var t0 = 0, t1 = endT, ranges = [[0, endT]];
        if (mode === "select") {
            if (!sel.length) return J({ ok: 0, error: "no_selection", diag: diag });
            t0 = sel[0].start;
            t1 = sel[sel.length - 1].end;
            ranges = _mergeRanges(sel, 0.02);
        } else if (mode === "inout") {
            if (!io.ok) return J({ ok: 0, error: "no_inout", diag: diag });
            t0 = io.start;
            t1 = io.end;
            ranges = [[t0, t1]];
        } else {
            mode = "entire";
        }
        if (t1 - t0 < 0.2) return J({ ok: 0, error: "range_too_short", diag: diag });
        if (t1 > endT) t1 = endT;
        diag.mode = mode;
        diag.start = t0;
        diag.end = t1;
        diag.ranges = ranges;
        diag.sel = sel;

        var useWork = (t0 > 0.02) || (t1 < endT - 0.02);

        // "select": only the tracks that hold the selected clips may be heard.
        var selTracks = [];
        if (mode === "select") {
            for (var si = 0; si < sel.length; si++) {
                var ti = _audioTrackOfClip(seq, sel[si].start, sel[si].end, sel[si].name);
                if (ti >= 0 && !_has(selTracks, ti)) selTracks.push(ti);
            }
            selTracks.sort(function (x, y) { return x - y; });
        }
        // PR 2026 has no solo API on tracks (QE and ExtendScript expose only
        // isMuted/setMute), so "only the selected tracks" is done by muting the
        // other audio tracks for the duration of the export.
        var onlySel = (mode === "select" && selTracks.length) ? 1 : 0;
        var mutedTracks = [];
        if (onlySel) {
            for (var mt = 0; mt < seq.audioTracks.numTracks; mt++) {
                if (!_has(selTracks, mt)) mutedTracks.push(mt);
            }
        }
        diag.selTracks = selTracks;
        diag.onlySelTracks = onlySel;

        try { app.enableQE(); qeSeq = qe.project.getActiveSequence(); } catch (e) { diag.qeErr = String(e); }
        if (qeSeq) {
            for (var i = 0; i < qeSeq.numAudioTracks; i++) {
                var tr = qeSeq.getAudioTrackAt(i);
                if (!tr) continue;
                var s = { i: i };
                try { if (typeof tr.isMuted === "function") s.m = tr.isMuted(); } catch (e) {}
                try { if (typeof tr.isSolo === "function") s.s = tr.isSolo(); } catch (e) {}
                st.push(s);
                var want = onlySel ? _has(selTracks, i) : true;
                try { if (typeof tr.setMute === "function") tr.setMute(!want); } catch (e) {}
                try { if (typeof tr.setSolo === "function") tr.setSolo(false); } catch (e) {}
            }
        }
        diag.tracks = st.length;
        try { diag.videoTracks = seq.videoTracks.numTracks; } catch (e) {}
        if (qeSeq && onlySel) {
            var sa = [];
            for (var z = 0; z < qeSeq.numAudioTracks; z++) {
                var tz = qeSeq.getAudioTrackAt(z), oz = { i: z };
                try { if (typeof tz.isMuted === "function") oz.m = tz.isMuted(); } catch (e) {}
                sa.push(oz);
            }
            diag.muteAfter = sa;
        }

        if (useWork) {
            try {
                oldIn = seq.getInPoint();
                oldOut = seq.getOutPoint();
            } catch (e) { diag.ioSaveErr = String(e); }
            try {
                seq.setInPoint(String(Math.round(t0 * TICKS_PER_SEC)));
                seq.setOutPoint(String(Math.round(t1 * TICKS_PER_SEC)));
                ioSet = true;
            } catch (e2) { diag.ioErr = String(e2); }
            if (!ioSet) return J({ ok: 0, error: "set_inout_failed: " + diag.ioErr, diag: diag });
            diag.ioSet = { start: _secs(seq.getInPoint()), end: _secs(seq.getOutPoint()) };
        }

        // PR 2025+ expects the app.encoder enums (not raw 0/1) here; raw
        // numbers make exportAsMediaDirect return "Unknown Error".
        // exportAsMediaDirect takes ENCODE_ENTIRE (0) / ENCODE_IN_TO_OUT (1);
        // ENCODE_WORKAREA (2) is for the encoder queue and means "entire" here.
        var ENTIRE = 0, INOUT = 1;
        try { if (app.encoder && app.encoder.ENCODE_ENTIRE !== undefined) ENTIRE = app.encoder.ENCODE_ENTIRE; } catch (e) {}
        try { if (app.encoder && app.encoder.ENCODE_IN_TO_OUT !== undefined) INOUT = app.encoder.ENCODE_IN_TO_OUT; } catch (e) {}
        var order = useWork ? [INOUT, INOUT, ENTIRE] : [ENTIRE, INOUT];
        var lastRes = "";
        for (var k = 0; k < order.length; k++) {
            _rmFile(out);
            var res;
            try { res = seq.exportAsMediaDirect(out, epr, order[k]); }
            catch (e1) { res = String(e1); }
            diag.tries.push({ wt: (order[k] === INOUT ? 1 : 0), res: String(res) });
            lastRes = String(res);
            if (res === "No Error" || res === true || res === 0) {
                if (new File(out).exists && new File(out).length > 44) {
                    var sz = new File(out).length;
                    diag.wt = (order[k] === INOUT ? 1 : 0);
                    return J({ ok: 1, path: out, workArea: diag.wt, size: sz,
                               mode: mode, start: t0, end: t1, ranges: ranges,
                               selected: sel, mutedTracks: mutedTracks,
                               clearedInOut: (useWork && (mode === "inout" || !ioValidBefore)) ? 1 : 0,
                               diag: diag });
                }
                diag.note = "reported success but file missing/short";
            }
        }
        return J({ ok: 0, error: "export_failed: " + lastRes, diag: diag });
    } catch (e) {
        return J({ ok: 0, error: String(e), diag: diag });
    } finally {
        for (var j = 0; j < st.length; j++) {
            try {
                var rt = qeSeq.getAudioTrackAt(st[j].i);
                if (rt && typeof rt.setMute === "function" && st[j].m !== undefined) rt.setMute(st[j].m);
                if (rt && typeof rt.setSolo === "function" && st[j].s !== undefined) rt.setSolo(st[j].s);
            } catch (e) {}
        }
        // In/Out export: drop the range afterwards so the timeline is not left
        // with a stale In/Out (requested behaviour). Other modes only remove the
        // temporary range they created themselves.
        if (ioSet && (mode === "inout" || !ioValidBefore)) {
            // Must be the NUMBER -400000: the string "-400000" is accepted but
            // lands the Out point on 0, leaving a stray out marker at the start.
            try { seq.setInPoint(-400000); } catch (e) {}
            try { seq.setOutPoint(-400000); } catch (e) {}
            diag.ioCleared = true;
        } else if (ioSet && oldIn !== null && oldOut !== null) {
            try { seq.setInPoint(oldIn); } catch (e) {}
            try { seq.setOutPoint(oldOut); } catch (e) {}
        }
    }
}

// Generic evaluation hook used by the bridge for troubleshooting.
function evalJsx(code) {
    try {
        var v = eval(String(code));
        return J({ ok: 1, ret: String(v) });
    } catch (e) {
        return J({ ok: 0, error: String(e) });
    }
}

function reloadJSX() {
    try {
        $.evalFile(_rootDir() + "/panel/jsx/ppro.jsx");
        return J({ ok: 1, reloaded: true });
    } catch (e) {
        return J({ ok: 0, error: String(e) });
    }
}

function importCaptions(srtPath, count, startAt) {
    try {
        if (!app.project) return J({ ok: 0, error: "no_project" });
        var seq = app.project.activeSequence;
        if (!seq) return J({ ok: 0, error: "no_sequence" });
        var root = app.project.rootItem;
        var before = root.children.numItems;
        app.project.importFiles([srtPath], true, root, false);
        var after = root.children.numItems;
        var item = null;
        if (after > before) {
            item = root.children[after - 1];
        } else {
            var base = new File(srtPath).name.replace(/\.[^.]+$/, "");
            for (var i = root.children.numItems - 1; i >= 0; i--) {
                var c = root.children[i];
                if (c && c.name && c.name.indexOf(base) !== -1) { item = c; break; }
            }
        }
        if (!item) return J({ ok: 0, error: "srt_import_failed" });
        try {
            var track = seq.createCaptionTrack(item, startAt || 0);
        } catch (e2) {
            return J({ ok: 0, error: "caption_track_failed: " + String(e2), itemName: item.name, imported: 1 });
        }
        return J({ ok: 1, itemName: item.name, track: track ? String(track.name || "") : "",
                   count: Number(count) || 0, imported: 1 });
    } catch (e) {
        return J({ ok: 0, error: String(e) });
    }
}

function addMarkers(itemsJson) {
    try {
        if (!app.project || !app.project.activeSequence) return J({ ok: 0, error: "no_sequence" });
        var seq = app.project.activeSequence;
        var items = eval("(" + itemsJson + ")");
        var n = 0, err = "";
        for (var i = 0; i < items.length; i++) {
            try {
                var m = seq.markers.createMarker(Number(items[i].start));
                if (m) {
                    m.name = String(items[i].name || ("SUB " + (i + 1)));
                    try { m.comments = String(items[i].text || ""); } catch (e0) {}
                    n++;
                }
            } catch (e1) { err = String(e1); }
        }
        return J({ ok: n > 0 ? 1 : 0, count: n, error: err });
    } catch (e) { return J({ ok: 0, error: String(e) }); }
}

function clearMarkers(prefix) {
    try {
        if (!app.project || !app.project.activeSequence) return J({ ok: 0, error: "no_sequence" });
        var seq = app.project.activeSequence;
        var n = 0, m = null;
        try { m = seq.markers.getFirstMarker(); } catch (e) { return J({ ok: 0, error: String(e) }); }
        while (m) {
            var next = null;
            try { next = seq.markers.getNextMarker(m); } catch (e) {}
            var name = "";
            try { name = String(m.name || ""); } catch (e) {}
            if (name.indexOf(prefix) === 0) {
                var done = false;
                try { m.deleteMarker(); done = true; } catch (e2) {}
                if (!done) { try { seq.markers.deleteMarker(m); done = true; } catch (e3) {} }
                if (done) n++;
            }
            m = next;
        }
        var left = 0;
        try { left = seq.markers.numMarkers; } catch (e4) {}
        return J({ ok: 1, count: n, left: left });
    } catch (e) { return J({ ok: 0, error: String(e) }); }
}

function jumpTo(sec) {
    try {
        if (!app.project || !app.project.activeSequence) return J({ ok: 0, error: "no_sequence" });
        var seq = app.project.activeSequence;
        var ticks = String(Math.round(Number(sec) * 254016000000));
        seq.setPlayerPosition(ticks);
        return J({ ok: 1, sec: Number(sec) });
    } catch (e) { return J({ ok: 0, error: String(e) }); }
}

function saveProject() {
    try { app.project.save(); return J({ ok: 1 }); }
    catch (e) { return J({ ok: 0, error: String(e) }); }
}
