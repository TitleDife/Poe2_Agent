"use strict";

// The `ต้นไม้` tab: PoB2's passive tree on a canvas, drawn with PoB2's own art
// (converted sprite sheets under /tree-assets/). Game text goes in with
// textContent only. Uses el/fmtNum/pctSpan from app.js (loaded after this file,
// called only at run time).
const PassiveTree = (() => {
  const TT = {
    unreachable: "เดินไปไม่ถึงจากต้นไม้ตอนนี้",
    busy: "กำลังคำนวณ…",
    fallback: "แปลงรูปต้นไม้ไม่สำเร็จ — แสดงแบบเรียบ",
    loading: "กำลังโหลดต้นไม้…",
    notReady: "รอวิเคราะห์ตัวละครให้เสร็จก่อน",
    layoutError: "โหลดต้นไม้ไม่สำเร็จ",
    evalError: "คำนวณ passive นี้ไม่สำเร็จ",
    evalStale: "ตัวละครเปลี่ยนระหว่างคำนวณ — คลิกจุดนี้อีกครั้ง",
    evalNoAnalysis: "วิเคราะห์ตัวละครไม่สำเร็จ — ยังคำนวณจุดนี้ไม่ได้",
    points: (used, total) => `แต้มที่ใช้ ${used === null || used === undefined ? "—" : used}`
      + (total ? `/${total}` : ""),
    preset: (name) => `preset: ${name}`,
    needPoints: (n) => `ต้องใช้ ${n} แต้ม`,
    via: (names) => `ผ่าน: ${names.join(" → ")}`,
    allocated: "อัปแล้ว",
    ifRemoved: "ถ้าถอดจุดนี้",
    ifRemovedBranch: (n) => `ถ้าถอดทั้งกิ่ง (${n} จุด)`,
    granted: "ได้จากไอเท็ม",
    ifGrantedGone: "ถ้าไม่มีจุดนี้",
    startNode: "จุดเริ่มต้น ถอดไม่ได้",
    recommended: "ทางที่แนะนำ:",
    damage: (i) => `ดาเมจ ${i}`,
    defence: (i) => `ป้องกัน ${i}`,
    view: "ดู",
    noPaths: "ยังไม่มีทางแนะนำ",
    hint: "คลิกจุดบนต้นไม้เพื่อดูว่าอัปแล้วได้อะไร",
  };
  const TYPE_LABEL = { notable: "Notable", keystone: "Keystone", jewel: "Jewel Socket",
    attribute: "Attribute", ascendancy: "Ascendancy", ascendancy_start: "Ascendancy",
    class_start: "Class Start" };
  const COLORS = { damage: "#ff8c1a", defence: "#3aa0ff", clicked: "#ffffff", remove: "#e0675f" };
  // Plain-mode radius (tree units) per node type, and the hit radius when a node has no art.
  const PLAIN_R = { normal: 28, attribute: 28, notable: 48, keystone: 76, jewel: 48,
    ascendancy: 36, ascendancy_start: 50, class_start: 70 };
  const DOT_TYPES = new Set(["normal", "attribute"]);
  const LIVE_STATUSES = new Set(["starting", "loading", "analyzing", "ready"]);
  const LOD_SCALE = 0.09;   // below this zoom, normal nodes are dots without icons
  const MAX_SCALE = 1.5;
  const FOCUS_MAX_SCALE = 0.35;
  const SCENE_MARGIN = 0.5;  // cached scene reaches this fraction of the view beyond each edge
  const SETTLE_MS = 120;     // re-render the cached scene after zoom/pan input stops this long
  const STATS = [["DPS", "combined_dps"], ["EHP", "total_ehp"], ["Life", "life"]];

  let canvas = null;
  let ctx = null;
  let dc = null;             // context the scene drawing functions draw into
  let drawScale = 1;         // device pixels per tree unit while drawing the scene
  let state = null;          // last app state
  let visible = false;

  // layout
  let L = null;              // {version, nodes, byId, conns, connByPair, art, groups, bounds}
  let layoutKey = null;      // class_start|ascendancy|tree_version the layout belongs to
  let layoutLoading = false;
  let layoutRetry = null;
  let message = null;

  // art
  let manifest = null;
  let manifestState = "none"; // none | loading | ok | failed
  const sheets = new Map();   // file -> {img, ok, failed}
  let sheetFailed = false;

  // tree state
  let allocSet = new Set();
  let grantedSet = new Set();
  let allocKey = null;
  let highlights = [];       // [{color, ids:Set, path:Path2D}]
  let highlightStateKey = null; // stateHighlightKey() the highlights were last built for

  // view (screen = tree * scale + t, CSS pixels)
  const view = { scale: 0.1, tx: 0, ty: 0, w: 0, h: 0, dpr: 1, minScale: 0.01 };
  let fitted = false;
  let pendingFocus = null;
  let focusPath = null;      // {ids, color} from `ดู` / `ดูบนต้นไม้`
  let drawQueued = false;
  // The static scene (art, lines, nodes, highlights) is drawn into an offscreen canvas
  // at one scale with a margin; frames only blit it (scaled while a wheel zoom runs).
  const scene = { canvas: null, ctx: null, scale: 0, ox: 0, oy: 0, cw: 0, ch: 0, valid: false };
  let zooming = false;
  let settleTimer = null;
  let artTimer = null;

  // interaction / evaluation
  let hoverId = null;
  let selectedId = null;
  let evalSeq = 0;
  let evalResult = null;
  let evalBusy = false;
  let evalError = null;
  let evalWaiting = false;   // re-ask when the analysis is ready again
  let staleTries = 0;
  let drag = null;
  let tipSize = { w: 0, h: 0 };

  const $ = (id) => document.getElementById(id);

  // ---------- art ----------

  // Cache key: the PoB2 version the art was converted from, plus the tree data version.
  function assetUrl(file) {
    const pob = (state && state.tree && state.tree.assets_version) || "";
    const v = `${pob}_${L ? L.version : ""}`;
    return `/tree-assets/${encodeURIComponent(file)}?v=${encodeURIComponent(v)}`;
  }

  function plainMode() {
    return manifestState !== "ok" || (state && state.tree && state.tree.assets === "fallback");
  }

  function loadManifest() {
    if (manifestState !== "none" || !L || !state || !state.tree || state.tree.assets !== "ok") return;
    manifestState = "loading";
    fetch(assetUrl("manifest.json"))
      .then((r) => { if (!r.ok) throw new Error(`manifest ${r.status}`); return r.json(); })
      .then((m) => {
        manifest = { sprites: m.sprites || {}, images: m.images || {} };
        manifestState = "ok";
        renderBar();
        invalidateScene();
      })
      .catch((e) => {
        console.error("tree manifest", e);
        manifestState = "failed";
        renderBar();
        invalidateScene();
      });
  }

  // A sheet as a decoded bitmap, once loaded; starts loading it on first use (lazily,
  // so only sheets that drawn sprites need are fetched). An ImageBitmap keeps its
  // pixels: an off-page Image may drop its decoded copy and decode the PNG (up to
  // 15 MB) again on a later draw.
  const MAX_BITMAP_PX = 2048;

  // Bitmap scale for a loaded file. Only a single big image (class/BGTree art: a
  // manifest "images" file, or a file that is exactly one sprite) is reduced to
  // MAX_BITMAP_PX to save memory. Sprite sheets always keep full resolution: the
  // pre-scaled sprite copies sample them, and icons must stay sharp up close.
  function bitmapScale(file, man, w, h) {
    const big = Math.max(w, h);
    if (big <= MAX_BITMAP_PX || !man) return 1;
    let single = Object.values(man.images || {}).includes(file);
    if (!single) {
      const rects = Object.values(man.sprites || {}).filter((sp) => sp.sheet === file);
      single = rects.length > 0
        && rects.every((sp) => sp.x === 0 && sp.y === 0 && sp.w === w && sp.h === h);
    }
    return single ? MAX_BITMAP_PX / big : 1;
  }

  function sheetImage(file) {
    let entry = sheets.get(file);
    if (!entry) {
      entry = { bitmap: null, k: 1, ok: false, failed: false };
      sheets.set(file, entry);
      const img = new Image();
      img.decoding = "async";
      img.src = assetUrl(file);
      img.decode()
        .then(() => {
          const k = bitmapScale(file, manifest, img.naturalWidth, img.naturalHeight);
          const opts = k < 1 ? { resizeWidth: Math.round(img.naturalWidth * k),
            resizeHeight: Math.round(img.naturalHeight * k), resizeQuality: "high" } : {};
          return createImageBitmap(img, opts).then((bitmap) => {
            entry.bitmap = bitmap;
            entry.k = bitmap.width / img.naturalWidth;
            entry.ok = true;
            artArrived();
          });
        })
        .catch(() => {
          entry.failed = true;
          if (!sheetFailed) { sheetFailed = true; renderBar(); }
          artArrived();
        });
    }
    return entry.ok ? entry : null;
  }

  // Sheets arrive one by one: redraw the scene once they stop arriving for a moment.
  function artArrived() {
    clearTimeout(artTimer);
    artTimer = setTimeout(invalidateScene, 60);
  }

  // Source rect of a manifest sprite (or whole image) once its sheet is decoded.
  function spriteSource(key) {
    const sp = manifest.sprites[key];
    if (sp) {
      const e = sheetImage(sp.sheet);
      return e && { img: e.bitmap, sx: sp.x * e.k, sy: sp.y * e.k, sw: sp.w * e.k, sh: sp.h * e.k };
    }
    const file = manifest.images[key];
    const e = file && sheetImage(file);
    return e && { img: e.bitmap, sx: 0, sy: 0, sw: e.bitmap.width, sh: e.bitmap.height };
  }

  // Sprites are drawn from copies pre-scaled to a power-of-two pixel size: the sheets
  // are up to 8192 px wide and 15 MB, and thousands of draws straight from them per
  // render are slow. Small sizes share atlas canvases; bigger ones get their own.
  const ATLAS_PX = 1024;
  const ATLAS_MAX_CELL = 128;
  const MAX_CACHED_PX = 2048;
  const MAX_CACHED = 8000;
  const scaled = new Map();  // "key@px" -> {canvas, x, y, w, h}
  const atlases = new Map(); // px -> {canvases, used}

  function clearScaled() {
    scaled.clear();
    atlases.clear();
  }

  function scaledCopy(key, src, px) {
    const id = `${key}@${px}`;
    let entry = scaled.get(id);
    if (entry) return entry;
    if (scaled.size >= MAX_CACHED) clearScaled();
    const big = Math.max(src.sw, src.sh);
    const w = Math.max(1, Math.round((px * src.sw) / big));
    const h = Math.max(1, Math.round((px * src.sh) / big));
    let target;
    let x = 0;
    let y = 0;
    if (px <= ATLAS_MAX_CELL) {
      let atlas = atlases.get(px);
      if (!atlas) { atlas = { canvases: [], used: 0 }; atlases.set(px, atlas); }
      const per = ATLAS_PX / px;
      const slot = atlas.used++;
      const index = Math.floor(slot / (per * per));
      if (index >= atlas.canvases.length) {
        const c = document.createElement("canvas");
        c.width = ATLAS_PX;
        c.height = ATLAS_PX;
        atlas.canvases.push(c);
      }
      target = atlas.canvases[index];
      x = (slot % per) * px;
      y = Math.floor((slot % (per * per)) / per) * px;
    } else {
      target = document.createElement("canvas");
      target.width = w;
      target.height = h;
    }
    const g = target.getContext("2d");
    g.drawImage(src.img, src.sx, src.sy, src.sw, src.sh, x, y, w, h);
    entry = { canvas: target, x, y, w, h };
    scaled.set(id, entry);
    return entry;
  }

  // Draws a manifest sprite (or whole image) into the box; false if not available yet.
  function drawSprite(key, x, y, w, h) {
    if (!key || !manifest) return false;
    const src = spriteSource(key);
    if (!src) return false;
    const need = Math.max(w, h) * drawScale;
    const px = 2 ** Math.ceil(Math.log2(Math.max(4, need)));
    if (px <= MAX_CACHED_PX && px < Math.max(src.sw, src.sh) * 2) {
      const c = scaledCopy(key, src, px);
      dc.drawImage(c.canvas, c.x, c.y, c.w, c.h, x, y, w, h);
    } else {
      dc.drawImage(src.img, src.sx, src.sy, src.sw, src.sh, x, y, w, h);
    }
    return true;
  }

  // ---------- layout ----------

  function keyOf(s) {
    const t = (s && s.tree) || {};
    return `${t.class_start}|${t.ascendancy}|${t.tree_version}`;
  }

  // The parts of a state the highlights and the scene are drawn from: a state that only
  // changes other things (timestamps, explanation, supports…) leaves them as they are.
  function stateHighlightKey(s) {
    const t = (s && s.tree) || {};
    const paths = ((s && s.passives) || []).map((o) => `${o.kind}:${(o.node_ids || []).join(",")}`);
    return JSON.stringify([keyOf(s), t.allocated || [], t.granted || [], t.assets || null, paths]);
  }

  function treeKnown(s) {
    return Boolean(s && s.tree && s.tree.class_start !== null && s.tree.class_start !== undefined);
  }

  function treeReady(s) {
    return treeKnown(s) && s.character && (s.status === "analyzing" || s.status === "ready");
  }

  function ensureLayout() {
    if (!state || layoutLoading) return;
    const key = keyOf(state);
    if (L && layoutKey === key) return;
    if (!treeReady(state)) {
      if (!L) setMessage(TT.notReady);
      return;
    }
    layoutLoading = true;
    let again = false;
    if (!L) setMessage(TT.loading);
    fetch("/api/tree/layout")
      .then(async (r) => {
        if (r.status === 503) { scheduleLayoutRetry(); return; }
        const body = await r.json().catch(() => ({}));
        // The class/ascendancy/tree version changed while it loaded: not this tree's layout.
        if (treeKnown(state) && keyOf(state) !== key) { again = true; return; }
        if (!r.ok || body.error) {
          setMessage(body.error || TT.layoutError);
          return;
        }
        buildLayout(body, key);
      })
      .catch((e) => { console.error("tree layout", e); setMessage(TT.layoutError); scheduleLayoutRetry(); })
      .finally(() => {
        layoutLoading = false;
        if (again) ensureLayout();
      });
  }

  function scheduleLayoutRetry() {
    if (layoutRetry) return;
    layoutRetry = setTimeout(() => { layoutRetry = null; if (visible || pendingFocus) ensureLayout(); }, 2000);
  }

  function buildLayout(raw, key) {
    const byId = new Map();
    const nodes = [];
    for (const n of raw.nodes || []) {
      const size = n.size || { icon: 0, frame: 0 };
      const node = {
        id: n.id, x: n.x, y: n.y, name: n.name, type: n.type, stats: n.stats || [],
        sprites: n.sprites || {}, icon: size.icon || 0, frame: size.frame || 0,
        hit: size.frame || size.icon || PLAIN_R[n.type] || 30, adj: [],
      };
      nodes.push(node);
      byId.set(node.id, node);
    }
    const conns = [];
    const connByPair = new Map();
    for (const c of raw.connections || []) {
      const a = byId.get(c.a);
      const b = byId.get(c.b);
      // PoB does not draw class start links (its class art covers them).
      if (!a || !b || a.type === "class_start" || b.type === "class_start") continue;
      const conn = { a, b, arc: c.arc || null, box: connBox(a, b, c.arc) };
      conns.push(conn);
      connByPair.set(pairKey(a.id, b.id), conn);
      a.adj.push(b.id);
      b.adj.push(a.id);
    }
    L = { version: String(raw.version || ""), nodes, byId, conns, connByPair,
      art: raw.class_art || [], groups: (raw.groups || []).filter((g) => g.background),
      bounds: raw.bounds || null };
    layoutKey = key;
    allocKey = null;
    setMessage(null);
    resetArt();
    applyTreeState();
    updateMinScale();
    if (pendingFocus) {
      const ids = pendingFocus;
      pendingFocus = null;
      focusOn(ids);
    } else if (!fitted) {
      fitAllocated();
    }
    renderPanel();
    requestDraw();
  }

  function resetArt() {
    manifest = null;
    manifestState = "none";
    for (const e of sheets.values()) if (e.bitmap) e.bitmap.close();
    sheets.clear();
    clearScaled();
    sheetFailed = false;
    loadManifest();
  }

  // Bounding box of a link (a whole circle for an arc: cheap and safe for culling).
  function connBox(a, b, arc) {
    if (arc) return [arc.cx - arc.r, arc.cy - arc.r, arc.cx + arc.r, arc.cy + arc.r];
    return [Math.min(a.x, b.x), Math.min(a.y, b.y), Math.max(a.x, b.x), Math.max(a.y, b.y)];
  }

  function pairKey(a, b) {
    return a < b ? `${a}:${b}` : `${b}:${a}`;
  }

  function addConn(path, c) {
    if (c.arc) {
      const a = c.arc;
      path.moveTo(a.cx + a.r * Math.cos(a.start), a.cy + a.r * Math.sin(a.start));
      path.arc(a.cx, a.cy, a.r, a.start, a.end, false);
    } else {
      path.moveTo(c.a.x, c.a.y);
      path.lineTo(c.b.x, c.b.y);
    }
  }

  function isAlloc(id) {
    return allocSet.has(id) || grantedSet.has(id);
  }

  // Allocated (and item-granted) nodes from the state.
  function applyTreeState() {
    if (!L) return;
    const t = (state && state.tree) || {};
    const key = `${(t.allocated || []).join(",")}/${(t.granted || []).join(",")}`;
    if (key === allocKey) return;
    allocKey = key;
    allocSet = new Set(t.allocated || []);
    grantedSet = new Set(t.granted || []);
    buildHighlights();
  }

  // Links along a path in order, plus the link from either end to an allocated node.
  function pathLinks(ids) {
    const links = [];
    for (let i = 1; i < ids.length; i++) {
      const c = L.connByPair.get(pairKey(ids[i - 1], ids[i]));
      if (c) links.push(c);
    }
    const inPath = new Set(ids);
    for (const end of [ids[0], ids[ids.length - 1]]) {
      const node = L.byId.get(end);
      const next = node && node.adj.find((id) => isAlloc(id) && !inPath.has(id));
      if (next !== undefined) links.push(L.connByPair.get(pairKey(end, next)));
    }
    return links;
  }

  function highlight(color, ids, links) {
    const path = new Path2D();
    for (const c of links) addConn(path, c);
    return { color, ids: new Set(ids), path };
  }

  function recommendedPaths() {
    const out = [];
    const options = (state && state.passives) || [];
    for (const kind of ["damage", "defence"]) {
      options.filter((o) => o.kind === kind && (o.node_ids || []).length).slice(0, 2)
        .forEach((o, i) => out.push({ kind, rank: i + 1, option: o }));
    }
    return out;
  }

  function buildHighlights() {
    highlights = [];
    scene.valid = false;
    if (!L) return;
    const known = (ids) => (ids || []).filter((id) => L.byId.has(id));
    if ($("tree-show-paths").checked) {
      for (const p of recommendedPaths()) {
        const ids = known(p.option.node_ids);
        if (ids.length) highlights.push(highlight(COLORS[p.kind], ids, pathLinks(ids)));
      }
    }
    if (focusPath) {
      const ids = known(focusPath.ids);
      if (ids.length) highlights.push(highlight(focusPath.color, ids, pathLinks(ids)));
    }
    const r = evalResult;
    if (r && r.node_id === selectedId) {
      const deps = known(r.depends_ids);
      if (deps.length && r.after_with_dependents) {
        const set = new Set(deps.concat([selectedId]));
        const links = L.conns.filter((c) => set.has(c.a.id) && set.has(c.b.id));
        highlights.push(highlight(COLORS.remove, [...set], links));
      }
      const ids = known(r.path_ids);
      if (ids.length) highlights.push(highlight(COLORS.clicked, ids, pathLinks(ids)));
    }
  }

  // ---------- view ----------

  function resize() {
    const box = $("tree-view");
    const w = box.clientWidth;
    const h = box.clientHeight;
    if (!w || !h) return;
    const dpr = window.devicePixelRatio || 1;
    view.dpr = dpr;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    const first = !view.w;
    view.w = w;
    view.h = h;
    scene.valid = false;
    updateMinScale();
    if (L && (first || !fitted)) {
      if (pendingFocus) { const ids = pendingFocus; pendingFocus = null; focusOn(ids); } else fitAllocated();
    }
    requestDraw();
  }

  function updateMinScale() {
    const b = L && L.bounds;
    if (!b || !view.w) return;
    const fit = Math.min(view.w / (b.max_x - b.min_x + 2000), view.h / (b.max_y - b.min_y + 2000));
    view.minScale = Math.max(0.005, fit * 0.6);
  }

  function clampScale(s) {
    return Math.min(MAX_SCALE, Math.max(view.minScale, s));
  }

  function fitNodes(nodes, maxScale) {
    if (!nodes.length || !view.w) return false;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const n of nodes) {
      x0 = Math.min(x0, n.x); y0 = Math.min(y0, n.y);
      x1 = Math.max(x1, n.x); y1 = Math.max(y1, n.y);
    }
    const pad = 400;
    const s = clampScale(Math.min(maxScale,
      view.w / (x1 - x0 + 2 * pad), view.h / (y1 - y0 + 2 * pad)));
    view.scale = s;
    view.tx = view.w / 2 - ((x0 + x1) / 2) * s;
    view.ty = view.h / 2 - ((y0 + y1) / 2) * s;
    requestDraw();
    return true;
  }

  // First open and `กลับไปตำแหน่งตัวละคร`: the allocated nodes (else the class start).
  function fitAllocated() {
    if (!L || !view.w) return;
    let nodes = L.nodes.filter((n) => isAlloc(n.id) && n.type !== "ascendancy"
      && n.type !== "ascendancy_start");
    if (!nodes.length) {
      const start = L.byId.get(state && state.tree ? state.tree.class_start : null);
      nodes = start ? [start] : [];
    }
    if (!nodes.length && L.bounds) {
      const b = L.bounds;
      nodes = [{ x: b.min_x, y: b.min_y }, { x: b.max_x, y: b.max_y }];
    }
    fitted = fitNodes(nodes, 0.25) || fitted;
  }

  function focusOn(ids) {
    if (!L || !view.w) { pendingFocus = ids; return; }
    const nodes = [];
    for (const id of ids) {
      const n = L.byId.get(id);
      if (!n) continue;
      nodes.push(n);
      const next = n.adj.find((a) => isAlloc(a));
      if (next !== undefined) nodes.push(L.byId.get(next));
    }
    if (fitNodes(nodes, FOCUS_MAX_SCALE)) fitted = true;
  }

  function zoomAt(sx, sy, factor) {
    const s = clampScale(view.scale * factor);
    const k = s / view.scale;
    view.tx = sx - (sx - view.tx) * k;
    view.ty = sy - (sy - view.ty) * k;
    view.scale = s;
    requestDraw();
  }

  function toTree(sx, sy) {
    return { x: (sx - view.tx) / view.scale, y: (sy - view.ty) / view.scale };
  }

  // ---------- drawing ----------

  function requestDraw() {
    if (drawQueued || !visible) return;
    drawQueued = true;
    requestAnimationFrame(() => { drawQueued = false; draw(); });
  }

  function invalidateScene() {
    scene.valid = false;
    requestDraw();
  }

  // After zoom/pan input stops: re-render the scene at the final scale, centred again.
  function settleSoon() {
    clearTimeout(settleTimer);
    settleTimer = setTimeout(() => {
      zooming = false;
      const mx = view.w * SCENE_MARGIN, my = view.h * SCENE_MARGIN;
      const offX = Math.abs((scene.ox + mx / scene.scale) * view.scale + view.tx);
      const offY = Math.abs((scene.oy + my / scene.scale) * view.scale + view.ty);
      if (scene.scale !== view.scale || offX > mx / 2 || offY > my / 2) invalidateScene();
    }, SETTLE_MS);
  }

  function viewRect() {
    const s = view.scale;
    return { x0: -view.tx / s, y0: -view.ty / s, x1: (view.w - view.tx) / s, y1: (view.h - view.ty) / s };
  }

  function sceneCovers() {
    const r = viewRect();
    const s = scene.scale;
    return r.x0 >= scene.ox && r.y0 >= scene.oy
      && r.x1 <= scene.ox + scene.cw / s && r.y1 <= scene.oy + scene.ch / s;
  }

  // Draws the static scene around the view, at the current scale, into the offscreen canvas.
  function renderScene() {
    const dpr = window.devicePixelRatio || 1;
    const s = view.scale;
    const mx = view.w * SCENE_MARGIN, my = view.h * SCENE_MARGIN;
    const cw = view.w + 2 * mx, ch = view.h + 2 * my;
    if (!scene.canvas) {
      scene.canvas = document.createElement("canvas");
      scene.ctx = scene.canvas.getContext("2d");
    }
    const bw = Math.round(cw * dpr), bh = Math.round(ch * dpr);
    if (scene.canvas.width !== bw || scene.canvas.height !== bh) {
      scene.canvas.width = bw;
      scene.canvas.height = bh;
    }
    const g = scene.ctx;
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.clearRect(0, 0, bw, bh);
    scene.scale = s;
    scene.ox = (-view.tx - mx) / s;
    scene.oy = (-view.ty - my) / s;
    scene.cw = cw;
    scene.ch = ch;
    g.setTransform(dpr * s, 0, 0, dpr * s, -scene.ox * s * dpr, -scene.oy * s * dpr);
    drawScene(g, s, { x0: scene.ox, y0: scene.oy, x1: scene.ox + cw / s, y1: scene.oy + ch / s });
    scene.valid = true;
  }

  function draw() {
    if (!ctx || !view.w) return;
    if ((window.devicePixelRatio || 1) !== view.dpr) resize(); // also caught by watchPixelRatio
    const dpr = view.dpr;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.fillStyle = "#08090b";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    if (!L) return;
    // While a wheel zoom runs the old scene is shown scaled; otherwise it must match the view.
    if (!scene.valid || (!zooming && (scene.scale !== view.scale || !sceneCovers()))) renderScene();
    const s = view.scale;
    const k = s / scene.scale;
    ctx.drawImage(scene.canvas, (scene.ox * s + view.tx) * dpr, (scene.oy * s + view.ty) * dpr,
      scene.canvas.width * k, scene.canvas.height * k);
    // Hover and selection rings change often: drawn on top every frame.
    ctx.setTransform(dpr * s, 0, 0, dpr * s, dpr * view.tx, dpr * view.ty);
    for (const id of [hoverId, selectedId]) {
      const n = id === null ? null : L.byId.get(id);
      if (!n) continue;
      const r = Math.max(n.hit * 1.15, 7 / s);
      ctx.strokeStyle = COLORS.clicked;
      ctx.lineWidth = Math.max(6, 1.5 / s);
      ctx.beginPath();
      ctx.arc(n.x, n.y, r, 0, Math.PI * 2);
      ctx.stroke();
    }
  }

  function drawScene(g, s, rect) {
    dc = g;
    drawScale = s * (window.devicePixelRatio || 1);
    const inView = (x, y, r) => x + r >= rect.x0 && x - r <= rect.x1 && y + r >= rect.y0 && y - r <= rect.y1;
    const plain = plainMode();

    if (!plain) {
      for (const a of L.art) {
        if (inView(a.x, a.y, Math.max(a.w, a.h) / 2)) drawSprite(a.key, a.x - a.w / 2, a.y - a.h / 2, a.w, a.h);
      }
      for (const gr of L.groups) drawGroupBackground(gr, inView);
    }

    const dim = new Path2D();
    const lit = new Path2D();
    for (const c of L.conns) {
      const b = c.box;
      if (b[2] < rect.x0 || b[0] > rect.x1 || b[3] < rect.y0 || b[1] > rect.y1) continue;
      addConn(isAlloc(c.a.id) && isAlloc(c.b.id) ? lit : dim, c);
    }
    g.lineCap = "round";
    g.strokeStyle = "#3b3d42";
    g.lineWidth = Math.max(9, 1.2 / s);
    g.stroke(dim);
    g.strokeStyle = "#d6ad55";
    g.lineWidth = Math.max(13, 2 / s);
    g.stroke(lit);
    for (const h of highlights) {
      g.strokeStyle = h.color;
      g.lineWidth = Math.max(18, 3 / s);
      g.stroke(h.path);
    }

    const icons = s >= LOD_SCALE;
    const dotsOff = new Path2D();
    const dotsOn = new Path2D();
    const minDot = 1.6 / s;
    const dot = (n, alloc, dr) => {
      const p = alloc ? dotsOn : dotsOff;
      p.moveTo(n.x + dr, n.y);
      p.arc(n.x, n.y, dr, 0, Math.PI * 2);
    };
    for (const n of L.nodes) {
      if (!inView(n.x, n.y, Math.max(n.hit, minDot))) continue;
      const alloc = isAlloc(n.id);
      if (plain) dot(n, alloc, Math.max(PLAIN_R[n.type] || 30, minDot));
      else if ((!icons && DOT_TYPES.has(n.type)) || n.hit * s < 2.5) dot(n, alloc, Math.max(n.hit * 0.55, minDot));
      // Art not loaded yet, or its sheet failed: a circle sized by type.
      else if (!drawNode(n, alloc)) dot(n, alloc, Math.max(PLAIN_R[n.type] || 30, minDot));
    }
    g.fillStyle = "#55585f";
    g.fill(dotsOff);
    g.fillStyle = "#e3b75c";
    g.fill(dotsOn);

    g.lineWidth = Math.max(8, 2 / s);
    for (const h of highlights) {
      g.strokeStyle = h.color;
      g.beginPath();
      for (const id of h.ids) {
        const n = L.byId.get(id);
        const r = Math.max(n.hit * 1.05, 5 / s);
        if (!inView(n.x, n.y, r)) continue;
        g.moveTo(n.x + r, n.y);
        g.arc(n.x, n.y, r, 0, Math.PI * 2);
      }
      g.stroke();
    }
  }

  // Icon, then frame on top (PoB's order). False if no art could be drawn yet.
  function drawNode(n, alloc) {
    const sp = n.sprites;
    let drew = false;
    if (n.icon > 0) {
      const key = alloc ? sp.icon_active : sp.icon_inactive;
      // No disabled copy of the icon: PoB tints it half grey when unallocated.
      const tint = !alloc && key && key === sp.icon_active;
      if (tint) dc.globalAlpha = 0.5;
      drew = drawSprite(key, n.x - n.icon, n.y - n.icon, 2 * n.icon, 2 * n.icon) || drew;
      if (tint) dc.globalAlpha = 1;
    }
    if (n.frame > 0) {
      const lit = alloc || n.id === selectedId;
      const onPath = !lit && highlights.some((h) => h.ids.has(n.id));
      const key = lit ? sp.frame_alloc : onPath ? sp.frame_path : sp.frame_unalloc;
      drew = drawSprite(key, n.x - n.frame, n.y - n.frame, 2 * n.frame, 2 * n.frame) || drew;
    }
    return drew || n.type === "class_start";
  }

  function drawGroupBackground(gr, inView) {
    const sp = manifest && manifest.sprites[gr.background];
    if (!sp) return;
    const w = sp.w;
    const h = gr.background_half ? sp.h * 2 : sp.h;
    if (!inView(gr.x, gr.y, Math.max(w, h) / 2)) return;
    if (!gr.background_half) {
      drawSprite(gr.background, gr.x - w / 2, gr.y - h / 2, w, h);
      return;
    }
    drawSprite(gr.background, gr.x - w / 2, gr.y - sp.h, w, sp.h);
    dc.save();
    dc.translate(0, 2 * gr.y);
    dc.scale(1, -1);
    drawSprite(gr.background, gr.x - w / 2, gr.y - sp.h, w, sp.h);
    dc.restore();
  }

  // ---------- pointer ----------

  function hitTest(sx, sy) {
    if (!L) return null;
    const p = toTree(sx, sy);
    const min = 6 / view.scale;
    let best = null;
    let bestD = Infinity;
    for (const n of L.nodes) {
      const r = Math.max(n.hit, min);
      const dx = n.x - p.x, dy = n.y - p.y;
      if (Math.abs(dx) > r || Math.abs(dy) > r) continue;
      const d = dx * dx + dy * dy;
      if (d <= r * r && d < bestD) { best = n; bestD = d; }
    }
    return best;
  }

  function setHover(n, sx, sy) {
    const id = n ? n.id : null;
    canvas.style.cursor = drag && drag.moved ? "grabbing" : n ? "pointer" : "grab";
    const tip = $("tree-tooltip");
    if (!n) {
      tip.hidden = true;
    } else {
      const fresh = id !== hoverId || tip.hidden;
      if (id !== hoverId) {
        tip.replaceChildren(el("div", "tip-name", n.name));
        for (const line of n.stats) tip.append(el("div", "tip-stat", line));
      }
      tip.hidden = false;
      // Measure only when the content changes: reading the size forces a layout.
      if (fresh) tipSize = { w: tip.offsetWidth, h: tip.offsetHeight };
      const left = Math.min(sx + 18, view.w - tipSize.w - 6);
      const top = sy + 18 + tipSize.h > view.h ? sy - tipSize.h - 12 : sy + 18;
      tip.style.left = `${Math.max(4, left)}px`;
      tip.style.top = `${Math.max(4, top)}px`;
    }
    if (id !== hoverId) {
      hoverId = id;
      requestDraw();
    }
  }

  function bindPointer() {
    canvas.addEventListener("wheel", (e) => {
      e.preventDefault();
      zooming = true; // frames show the cached scene scaled until the wheel stops
      zoomAt(e.offsetX, e.offsetY, Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0015)));
      settleSoon();
    }, { passive: false });
    canvas.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      try { canvas.setPointerCapture(e.pointerId); } catch (_) { /* synthetic pointer */ }
      drag = { x: e.offsetX, y: e.offsetY, tx: view.tx, ty: view.ty, moved: false };
    });
    canvas.addEventListener("pointermove", (e) => {
      if (drag) {
        const dx = e.offsetX - drag.x, dy = e.offsetY - drag.y;
        if (!drag.moved && Math.hypot(dx, dy) > 4) {
          drag.moved = true;
          setHover(null);
          canvas.style.cursor = "grabbing";
        }
        if (drag.moved) {
          view.tx = drag.tx + dx;
          view.ty = drag.ty + dy;
          requestDraw();
          return;
        }
      }
      setHover(hitTest(e.offsetX, e.offsetY), e.offsetX, e.offsetY);
    });
    canvas.addEventListener("pointerup", (e) => {
      const d = drag;
      drag = null;
      if (d && !d.moved) {
        const n = hitTest(e.offsetX, e.offsetY);
        if (n) selectNode(n.id); else clearSelection();
      } else if (d) {
        settleSoon();
      }
      setHover(hitTest(e.offsetX, e.offsetY), e.offsetX, e.offsetY);
    });
    canvas.addEventListener("pointercancel", () => { if (drag && drag.moved) settleSoon(); drag = null; });
    canvas.addEventListener("pointerleave", () => { if (!drag) setHover(null); });
  }

  // ---------- evaluation ----------

  function selectNode(id) {
    selectedId = id;
    evalResult = null;
    evalError = null;
    evalBusy = true;
    evalWaiting = false;
    const seq = ++evalSeq;
    buildHighlights();
    renderPanel();
    requestDraw();
    fetch("/api/tree/eval", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ node_id: id }),
    })
      .then(async (r) => {
        const body = await r.json().catch(() => ({}));
        if (seq !== evalSeq) return; // a newer click or a re-ask took over
        if (body.stale) {
          // The character changed while PoB2 was answering: ask again on the new analysis.
          evalWaiting = true;
          if (state && state.status === "ready") {
            if (staleTries++ < 3) {
              setTimeout(() => { if (seq === evalSeq && evalWaiting) selectNode(id); }, 400);
            } else {
              // Still stale after the retries: stop waiting and say so.
              staleTries = 0;
              evalWaiting = false;
              evalBusy = false;
              evalError = TT.evalStale;
              renderPanel();
            }
          }
          return;
        }
        staleTries = 0;
        evalBusy = false;
        if (!r.ok || body.error || !body.status) evalError = body.error || TT.evalError;
        else evalResult = body;
        buildHighlights();
        renderPanel();
        requestDraw();
      })
      .catch((e) => {
        if (seq !== evalSeq) return;
        console.error("tree eval", e);
        evalBusy = false;
        evalError = TT.evalError;
        renderPanel();
      });
  }

  function clearSelection() {
    if (selectedId === null) return;
    selectedId = null;
    evalResult = null;
    evalError = null;
    evalBusy = false;
    evalWaiting = false;
    evalSeq++;
    buildHighlights();
    renderPanel();
    requestDraw();
  }

  // ---------- panel ----------

  function statRows(before, after) {
    const box = el("div", "tree-stats");
    for (const [labelText, key] of STATS) {
      const b = before ? before[key] : null;
      const a = after ? after[key] : null;
      const row = el("div", "tree-stat");
      row.append(el("span", "k", labelText), `${fmtNum(b)} → ${fmtNum(a)} `);
      if (b && a !== null && a !== undefined) row.append(pctSpan(((a - b) / b) * 100));
      box.append(row);
    }
    return box;
  }

  function renderNodePanel(box) {
    const n = L && selectedId !== null ? L.byId.get(selectedId) : null;
    if (!n) {
      box.append(el("div", "muted", TT.hint));
      return;
    }
    const title = el("h3", "tree-node-name", n.name);
    if (TYPE_LABEL[n.type]) title.append(el("span", "tree-node-type", ` (${TYPE_LABEL[n.type]})`));
    box.append(title);
    for (const line of n.stats) box.append(el("div", "tree-node-stat", line));
    const r = evalResult;
    if (evalBusy || (r && r.node_id !== selectedId)) {
      box.append(el("div", "tree-busy", TT.busy));
      return;
    }
    if (evalError) {
      box.append(el("div", "tree-error", evalError));
      return;
    }
    if (!r) return;
    if (r.status === "unreachable") {
      box.append(el("div", "tree-unreachable", TT.unreachable));
    } else if (r.status === "add") {
      box.append(el("div", "tree-points-need", TT.needPoints(r.points)));
      if ((r.path_names || []).length) box.append(el("div", "tree-via", TT.via(r.path_names)));
      box.append(statRows(r.before, r.after));
    } else if (r.status === "allocated") {
      box.append(el("div", "label-on", TT.allocated));
      if (!r.after) {
        box.append(el("div", "muted", TT.startNode));
      } else {
        box.append(el("div", "tree-sub", TT.ifRemoved), statRows(r.before, r.after));
        if (r.after_with_dependents) {
          const count = (r.depends_ids || []).length + 1;
          const head = el("div", "tree-sub remove", TT.ifRemovedBranch(count));
          box.append(head, statRows(r.before, r.after_with_dependents));
        }
      }
    } else if (r.status === "granted") {
      box.append(el("div", "label-on", TT.granted));
      if (r.after) box.append(el("div", "tree-sub", TT.ifGrantedGone), statRows(r.before, r.after));
    }
  }

  function renderPathsPanel(box) {
    box.append(el("h3", null, TT.recommended));
    const paths = recommendedPaths();
    if (!paths.length) {
      box.append(el("div", "muted", TT.noPaths));
      return;
    }
    for (const p of paths) {
      const o = p.option;
      const row = el("div", "tree-path");
      const sw = el("i", `sw ${p.kind}`);
      const label = p.kind === "damage" ? TT.damage(p.rank) : TT.defence(p.rank);
      const text = el("span", "tree-path-text", `${label}: ${o.target_name} `);
      const pct = p.kind === "damage" ? o.dps_pct : o.ehp_pct;
      if (pct !== null && pct !== undefined) {
        text.append(pctSpan(pct));
        if (p.kind === "defence") text.append(" EHP");
      }
      const btn = el("button", "tree-path-view", TT.view);
      btn.type = "button";
      btn.addEventListener("click", () => showPath(o.node_ids));
      row.append(sw, text, btn);
      box.append(row);
    }
  }

  function renderPanel() {
    const node = $("tree-node");
    const paths = $("tree-paths");
    if (!node) return;
    node.replaceChildren();
    paths.replaceChildren();
    renderNodePanel(node);
    renderPathsPanel(paths);
  }

  function renderBar() {
    const t = (state && state.tree) || {};
    const bar = $("tree-points");
    if (!bar) return;
    const presets = (typeof T !== "undefined" && T.presets) || {};
    const preset = state && state.preset ? presets[state.preset] || state.preset : null;
    bar.textContent = [TT.points(t.points_used, t.points_total), preset ? TT.preset(preset) : null]
      .filter(Boolean).join(" · ");
    const summary = $("tree-summary");
    summary.textContent = typeof t.summary === "string" && t.summary ? `"${t.summary}" (Claude)` : "";
    summary.hidden = !summary.textContent;
    const warn = $("tree-fallback");
    const failed = t.assets === "fallback" || manifestState === "failed" || sheetFailed;
    warn.textContent = failed ? TT.fallback : "";
    warn.hidden = !failed;
  }

  function setMessage(text) {
    message = text;
    const box = $("tree-message");
    if (!box) return;
    box.textContent = text || "";
    box.hidden = !text;
  }

  // ---------- public ----------

  function pathColor(ids) {
    const key = (ids || []).join(",");
    const o = ((state && state.passives) || []).find((p) => (p.node_ids || []).join(",") === key);
    return o && o.kind === "defence" ? COLORS.defence : COLORS.damage;
  }

  // `ดู` and `ดูบนต้นไม้`: highlight that path and fit the view to it.
  function showPath(ids) {
    if (!ids || !ids.length) return;
    focusPath = { ids: ids.slice(), color: pathColor(ids) };
    if (L) buildHighlights();
    focusOn(ids);
    if (!L) ensureLayout();
    requestDraw();
  }

  function setState(s) {
    const prevStatus = state ? state.status : null;
    state = s;
    renderBar();
    if (!s) return;
    // While a new analysis loads, the state carries an empty tree: keep drawing the last one.
    const known = treeKnown(s);
    if (L && known && keyOf(s) !== layoutKey) {
      // Another class/ascendancy/tree version: a new layout (and art) is needed.
      L = null;
      fitted = false;
      focusPath = null;
      clearSelection();
    }
    if (visible || pendingFocus) ensureLayout();
    let allocChanged = false;
    if (L && known) {
      const before = allocKey;
      applyTreeState();
      allocChanged = allocKey !== before;
      if (allocChanged && selectedId !== null) {
        // The open answer is for the old tree: drop it and ask again once analysed.
        evalResult = null;
        evalBusy = true;
        evalWaiting = true;
        evalSeq++;
      }
      loadManifest();
    }
    const highlightKey = stateHighlightKey(s);
    if (allocChanged || highlightKey !== highlightStateKey) {
      highlightStateKey = highlightKey;
      buildHighlights();
    }
    if (evalBusy && selectedId !== null && !LIVE_STATUSES.has(s.status)) {
      // The analysis failed (error, no PoB2…): no answer will come; the next ready re-asks.
      evalSeq++;
      evalBusy = false;
      evalWaiting = false;
      evalResult = null;
      evalError = TT.evalNoAnalysis;
      buildHighlights(); // drop the clicked-node path
    }
    // Every finished analysis (new tree, preset or main skill) re-asks the selected node.
    if (selectedId !== null && s.status === "ready" && (prevStatus !== "ready" || allocChanged)) {
      staleTries = 0;
      selectNode(selectedId);
    }
    renderPanel();
    requestDraw();
  }

  function setVisible(on) {
    visible = on;
    if (!on) { setHover(null); return; }
    resize();
    ensureLayout();
    renderPanel();
    requestDraw();
  }

  // Moving the window to a screen with another pixel ratio: size the canvas and redraw
  // the scene for it. The media query matches one ratio, so it is renewed each change.
  function watchPixelRatio() {
    if (!window.matchMedia) return;
    const query = window.matchMedia(`(resolution: ${window.devicePixelRatio || 1}dppx)`);
    query.addEventListener("change", () => {
      scene.valid = false;
      if (visible) resize();
      watchPixelRatio();
    }, { once: true });
  }

  function init() {
    canvas = $("tree-canvas");
    ctx = canvas.getContext("2d");
    bindPointer();
    new ResizeObserver(() => { if (visible) resize(); }).observe($("tree-view"));
    watchPixelRatio();
    $("tree-recenter").addEventListener("click", () => { focusPath = null; buildHighlights(); fitAllocated(); });
    $("tree-show-paths").addEventListener("change", () => { buildHighlights(); requestDraw(); });
    renderPanel();
  }

  // _bitmapScale, _keyOf, _stateHighlightKey: exposed for tests/test_tree_js.py only.
  return { init, setState, setVisible, showPath, _bitmapScale: bitmapScale, _keyOf: keyOf,
    _stateHighlightKey: stateHighlightKey };
})();
