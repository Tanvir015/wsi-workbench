"use strict";
/* WSI Workbench — workspace client.
   The viewer never asks for the whole image: it works out which pyramid level matches
   the current zoom and requests only the visible 256 px tiles of that level. */

const $ = (id) => document.getElementById(id);
const fmt = new Intl.NumberFormat("en-GB");
const fmt1 = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 1 });
const fmt3 = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 3 });

const state = {
  actor: "", role: "", slides: [], s3: false, desktop: false,
  slide: null, info: null, levels: [], tile: 256, mpp: null, objective: null,
  scale: 1, cx: 0, cy: 0, fitScale: 1,
  tool: "pan", roi: null, notes: [], overlay: null, lastAnalysis: null,
};

/* ------------------------------------------------------------------ helpers */

async function api(path, { method = "GET", body, blob = false } = {}) {
  const options = { method, credentials: "same-origin", headers: {} };
  if (method !== "GET") {
    options.headers["X-WSI-Request"] = "1";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body || {});
  }
  const response = await fetch(path, options);
  if (response.status === 401) {
    location.href = "/";
    throw new Error("Your session has ended. Sign in again.");
  }
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try { message = (await response.json()).error || message; } catch { /* not JSON */ }
    throw new Error(message);
  }
  if (blob) return response.blob();
  return response.json();
}

function toast(message, kind = "") {
  const node = document.createElement("div");
  node.className = "toast " + kind;
  node.textContent = message;
  $("toasts").append(node);
  setTimeout(() => node.remove(), kind === "error" ? 7000 : 4000);
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value === true) node.setAttribute(key, "");
    else if (value !== false && value != null) node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child != null) node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

function setTable(table, headers, rows) {
  table.replaceChildren();
  if (headers) table.append(el("thead", {}, el("tr", {}, headers.map((h) => el("th", { class: h.r ? "r" : "" }, h.t ?? h)))));
  table.append(el("tbody", {}, rows));
}

function kvRows(table, pairs) {
  table.replaceChildren(...pairs.filter(Boolean).map(([k, v]) => el("tr", {}, el("th", { text: k }), el("td", {}, v))));
}

function download(blob, name) {
  const url = URL.createObjectURL(blob);
  const a = el("a", { href: url, download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function busy(button, on, label) {
  if (on) { button.dataset.label = button.textContent; button.textContent = label || "Working…"; button.disabled = true; }
  else { button.textContent = button.dataset.label || button.textContent; button.disabled = false; }
}

function bytes(n) {
  if (!n) return "—";
  const units = ["B", "KiB", "MiB", "GiB"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${fmt1.format(n)} ${units[i]}`;
}

function microns(px) {
  if (!state.mpp) return null;
  const um = px * state.mpp;
  return um >= 1000 ? `${fmt3.format(um / 1000)} mm` : `${fmt1.format(um)} µm`;
}

/* ------------------------------------------------------------------ navigation */

function showPage(name) {
  for (const button of document.querySelectorAll(".nav button")) {
    button.toggleAttribute("aria-current", button.dataset.page === name);
    if (button.dataset.page === name) button.setAttribute("aria-current", "page");
  }
  for (const page of ["viewer", "batch", "admin", "compliance"]) $("page-" + page).hidden = page !== name;
  if (name === "viewer") requestAnimationFrame(resize);
  if (name === "batch") loadBatch();
  if (name === "admin") showAdmin(document.querySelector(".subnav [aria-selected='true']").dataset.admin);
}
document.querySelectorAll(".nav button").forEach((b) => b.addEventListener("click", () => showPage(b.dataset.page)));

function showTab(name) {
  document.querySelectorAll(".tabs [role=tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === name)));
  for (const tab of ["region", "process", "analyze", "info"]) $("tab-" + tab).hidden = tab !== name;
}
document.querySelectorAll(".tabs [role=tab]").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

$("logout").addEventListener("click", async () => {
  try { await api("/api/logout", { method: "POST" }); } finally { location.href = "/"; }
});

/* ------------------------------------------------------------------ slide library */

async function loadSlides(selectId) {
  const data = await api("/api/slides");
  Object.assign(state, { actor: data.actor, role: data.role, slides: data.slides, s3: data.s3, desktop: data.desktop });
  $("actor").textContent = data.actor;
  const badge = $("role-badge");
  badge.textContent = { admin: "Administrator", doctor: "Clinician", researcher: "Researcher" }[data.role] || data.role;
  badge.className = "badge " + data.role;
  $("nav-admin").hidden = data.role !== "admin";
  $("export").hidden = data.role === "researcher";
  renderSlideList();
  fillSlideSelects();
  const target = selectId || state.slide?.id || (data.slides.find((s) => s.id === "public-sample") || data.slides[0])?.id;
  if (target && target !== state.slide?.id) openSlide(target);
}

function renderSlideList() {
  const filter = $("slide-search").value.trim().toLowerCase();
  const list = $("slide-list");
  const shown = state.slides.filter((s) => s.name.toLowerCase().includes(filter));
  $("slide-count").textContent = state.slides.length;
  list.replaceChildren(...shown.map((s) => el("li", {},
    el("button", { class: "slide-item", "aria-current": String(state.slide?.id === s.id), onclick: () => openSlide(s.id) },
      el("img", { src: `/api/slide/${encodeURIComponent(s.id)}/thumbnail`, alt: "", loading: "lazy" }),
      el("div", {}, el("strong", { text: s.name }), el("span", { text: s.id === "demo" ? "generated in memory" : s.id.slice(0, 12) }))))));
}
$("slide-search").addEventListener("input", renderSlideList);

function fillSlideSelects() {
  for (const id of ["access-slide", "review-slide", "perf-slide"]) {
    const select = $(id);
    const keep = select.value;
    select.replaceChildren(...state.slides.map((s) => el("option", { value: s.id, text: s.name })));
    if (keep) select.value = keep;
  }
}

async function openSlide(id) {
  try {
    const [meta, info] = await Promise.all([
      api(`/api/slide/${encodeURIComponent(id)}/open`, { method: "POST" }),
      api(`/api/slide/${encodeURIComponent(id)}/info`),
    ]);
    state.slide = state.slides.find((s) => s.id === id) || { id, name: id };
    Object.assign(state, { info, levels: meta.levels, tile: meta.tile, mpp: meta.mpp, objective: info.objective ? Number(info.objective) : null });
    state.roi = null;
    state.overlay = null;
    tiles.clear();
    $("empty-stage").hidden = true;
    $("minimap-box").hidden = false;
    renderSlideList();
    renderInfo();
    updateRoi();
    loadMinimap();
    await loadNotes();
    fit();
  } catch (error) {
    toast(error.message, "error");
  }
}

/* ------------------------------------------------------------------ tiled viewer */

const canvas = $("canvas");
const ctx = canvas.getContext("2d");
const tiles = new Map();          // key -> HTMLImageElement, insertion order = LRU
const TILE_CACHE = 900;
let frame = 0;

function schedule() {
  if (!frame) frame = requestAnimationFrame(() => { frame = 0; draw(); });
}

function resize() {
  const rect = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, Math.round(rect.width * dpr));
  canvas.height = Math.max(1, Math.round(rect.height * dpr));
  if (state.slide && !state.scale) fit();
  schedule();
}
new ResizeObserver(resize).observe(canvas);

const view = () => { const r = canvas.getBoundingClientRect(); return { w: r.width, h: r.height }; };
const toSlide = (px, py) => { const v = view(); return [state.cx + (px - v.w / 2) / state.scale, state.cy + (py - v.h / 2) / state.scale]; };
const toScreen = (sx, sy) => { const v = view(); return [(sx - state.cx) * state.scale + v.w / 2, (sy - state.cy) * state.scale + v.h / 2]; };

function fit() {
  if (!state.levels.length) return;
  const [w, h] = state.levels[0];
  const v = view();
  state.fitScale = Math.min(v.w / w, v.h / h) * 0.94;
  state.scale = state.fitScale;
  state.cx = w / 2;
  state.cy = h / 2;
  schedule();
}

function clampView() {
  const [w, h] = state.levels[0];
  state.scale = Math.min(2, Math.max(state.fitScale * 0.5, state.scale));
  state.cx = Math.min(w, Math.max(0, state.cx));
  state.cy = Math.min(h, Math.max(0, state.cy));
}

function zoomAt(factor, px, py) {
  if (!state.slide) return;
  const v = view();
  px ??= v.w / 2; py ??= v.h / 2;
  const [sx, sy] = toSlide(px, py);
  state.scale *= factor;
  clampView();
  state.cx = sx - (px - v.w / 2) / state.scale;
  state.cy = sy - (py - v.h / 2) / state.scale;
  clampView();
  schedule();
}

function bestLevel() {
  // Highest downsample that still has at least one level pixel per screen pixel.
  const dpr = window.devicePixelRatio || 1;
  const wanted = 1 / (state.scale * dpr);
  let best = 0;
  state.levels.forEach(([, , down], i) => { if (down <= wanted * 1.15) best = i; });
  return best;
}

function tile(level, col, row, fetch) {
  const key = `${state.slide.id}/${level}/${col}/${row}`;
  let img = tiles.get(key);
  if (img) {
    tiles.delete(key);
    tiles.set(key, img);
    return img.complete && img.naturalWidth ? img : null;
  }
  if (!fetch) return null;
  img = new Image();
  img.decoding = "async";
  img.onload = schedule;
  img.src = `/api/slide/${encodeURIComponent(state.slide.id)}/tile/${level}/${col}/${row}`;
  tiles.set(key, img);
  if (tiles.size > TILE_CACHE) tiles.delete(tiles.keys().next().value);
  return null;
}

function drawLevel(level, fetch) {
  const [lw, lh, down] = state.levels[level];
  const T = state.tile;
  const v = view();
  const [x0, y0] = toSlide(0, 0);
  const [x1, y1] = toSlide(v.w, v.h);
  const c0 = Math.max(0, Math.floor(x0 / down / T)), c1 = Math.min(Math.ceil(lw / T) - 1, Math.floor(x1 / down / T));
  const r0 = Math.max(0, Math.floor(y0 / down / T)), r1 = Math.min(Math.ceil(lh / T) - 1, Math.floor(y1 / down / T));
  // Request tiles from the centre outwards so the area being looked at fills first.
  const cc = (c0 + c1) / 2, rc = (r0 + r1) / 2;
  const order = [];
  for (let r = r0; r <= r1; r++) for (let c = c0; c <= c1; c++) order.push([c, r]);
  order.sort((a, b) => Math.hypot(a[0] - cc, a[1] - rc) - Math.hypot(b[0] - cc, b[1] - rc));
  let missing = 0;
  for (const [c, r] of order) {
    const img = tile(level, c, r, fetch);
    if (!img) { missing++; continue; }
    const [sx, sy] = toScreen(c * T * down, r * T * down);
    const [ex, ey] = toScreen((c * T + img.naturalWidth) * down, (r * T + img.naturalHeight) * down);
    ctx.drawImage(img, Math.floor(sx), Math.floor(sy), Math.ceil(ex - sx) + 1, Math.ceil(ey - sy) + 1);
  }
  return missing;
}

function draw() {
  const dpr = window.devicePixelRatio || 1;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const v = view();
  ctx.clearRect(0, 0, v.w, v.h);
  if (!state.slide || !state.levels.length) return;
  const [w, h] = state.levels[0];
  const [sx, sy] = toScreen(0, 0);
  const [ex, ey] = toScreen(w, h);
  ctx.fillStyle = "#fff";
  ctx.shadowColor = "rgba(16,24,40,.18)";
  ctx.shadowBlur = 8;
  ctx.fillRect(sx, sy, ex - sx, ey - sy);
  ctx.shadowBlur = 0;
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";

  const target = bestLevel();
  const coarsest = state.levels.length - 1;
  // Coarse levels first as a placeholder, then the sharp level on top.
  for (let level = coarsest; level >= target; level--) drawLevel(level, level === coarsest || level === target);

  if (state.overlay) {
    const o = state.overlay;
    const [ox, oy] = toScreen(o.x, o.y);
    ctx.globalAlpha = 0.85;
    ctx.drawImage(o.img, ox, oy, o.w * state.scale, o.h * state.scale);
    ctx.globalAlpha = 1;
  }
  drawNotes();
  drawRoi();
  updateReadouts(target);
  drawMinimap();
}

function drawNotes() {
  ctx.font = "600 12px Segoe UI, sans-serif";
  for (const note of state.notes) {
    const [x, y] = toScreen(note.x, note.y);
    const ww = note.w * state.scale, hh = note.h * state.scale;
    ctx.strokeStyle = "#c2477a";
    ctx.lineWidth = 1.5;
    ctx.strokeRect(x, y, ww, hh);
    const text = note.label;
    const tw = ctx.measureText(text).width + 10;
    ctx.fillStyle = "#c2477a";
    ctx.fillRect(x, y - 18, tw, 18);
    ctx.fillStyle = "#fff";
    ctx.fillText(text, x + 5, y - 5);
  }
}

function drawRoi() {
  if (!state.roi) return;
  const { x, y, w, h } = state.roi;
  const [sx, sy] = toScreen(x, y);
  ctx.save();
  ctx.fillStyle = "rgba(28,78,128,.08)";
  ctx.fillRect(sx, sy, w * state.scale, h * state.scale);
  ctx.strokeStyle = "#1c4e80";
  ctx.lineWidth = 1.5;
  ctx.setLineDash([6, 4]);
  ctx.strokeRect(sx, sy, w * state.scale, h * state.scale);
  ctx.restore();
}

function niceLength(target) {
  const p = 10 ** Math.floor(Math.log10(target));
  for (const m of [1, 2, 5, 10]) if (m * p >= target) return m * p;
  return 10 * p;
}

function updateReadouts(level) {
  const [, , down] = state.levels[level];
  const zoom = state.objective ? `${fmt1.format(state.objective * state.scale)}×` : `${fmt1.format(state.scale * 100)}%`;
  $("readout").textContent = `${zoom}  ·  level ${level + 1}/${state.levels.length}  (÷${fmt1.format(down)})`;
  if (state.mpp) {
    const umPerPx = state.mpp / state.scale;
    const um = niceLength(umPerPx * 110);
    $("scale-bar").style.width = `${um / umPerPx}px`;
    $("scale-label").textContent = um >= 1000 ? `${um / 1000} mm` : `${um} µm`;
    $("scalebar").hidden = false;
  } else {
    $("scalebar").hidden = true;
  }
}

/* minimap */
const mini = { img: null, scale: 1, w: 0, h: 0 };
function loadMinimap() {
  const img = new Image();
  img.onload = () => { mini.img = img; drawMinimap(); };
  img.src = `/api/slide/${encodeURIComponent(state.slide.id)}/thumbnail`;
}
function drawMinimap() {
  const c = $("minimap");
  const g = c.getContext("2d");
  if (!mini.img || !state.levels.length) return;
  const [w, h] = state.levels[0];
  const s = Math.min(180 / w, 140 / h);
  mini.scale = s; mini.w = Math.round(w * s); mini.h = Math.round(h * s);
  if (c.width !== mini.w || c.height !== mini.h) { c.width = mini.w; c.height = mini.h; }
  g.drawImage(mini.img, 0, 0, mini.w, mini.h);
  const v = view();
  const [x0, y0] = toSlide(0, 0);
  g.strokeStyle = "#1c4e80";
  g.lineWidth = 2;
  g.strokeRect(x0 * s, y0 * s, (v.w / state.scale) * s, (v.h / state.scale) * s);
}
function miniJump(event) {
  const r = $("minimap").getBoundingClientRect();
  state.cx = (event.clientX - r.left) / mini.scale;
  state.cy = (event.clientY - r.top) / mini.scale;
  clampView();
  schedule();
}
$("minimap").addEventListener("pointerdown", (e) => { miniJump(e); $("minimap").setPointerCapture(e.pointerId); });
$("minimap").addEventListener("pointermove", (e) => { if (e.buttons) miniJump(e); });

/* pointer interaction */
let drag = null;
canvas.addEventListener("pointerdown", (event) => {
  if (!state.slide || event.button !== 0) return;
  canvas.setPointerCapture(event.pointerId);
  canvas.focus();
  const [sx, sy] = toSlide(event.offsetX, event.offsetY);
  if (state.tool === "roi") {
    const [w, h] = state.levels[0];
    drag = { mode: "roi", ox: Math.min(w, Math.max(0, sx)), oy: Math.min(h, Math.max(0, sy)) };
  } else {
    drag = { mode: "pan", px: event.offsetX, py: event.offsetY, cx: state.cx, cy: state.cy };
    canvas.classList.add("dragging");
  }
});
canvas.addEventListener("pointermove", (event) => {
  if (!state.slide) return;
  const [sx, sy] = toSlide(event.offsetX, event.offsetY);
  const [w, h] = state.levels[0];
  const pos = $("cursor-pos");
  if (sx >= 0 && sy >= 0 && sx <= w && sy <= h) {
    pos.hidden = false;
    pos.textContent = `x ${fmt.format(Math.round(sx))}  y ${fmt.format(Math.round(sy))} px`;
  } else pos.hidden = true;
  if (!drag) return;
  if (drag.mode === "pan") {
    state.cx = drag.cx - (event.offsetX - drag.px) / state.scale;
    state.cy = drag.cy - (event.offsetY - drag.py) / state.scale;
    clampView();
  } else {
    const x = Math.min(w, Math.max(0, sx)), y = Math.min(h, Math.max(0, sy));
    state.roi = { x: Math.round(Math.min(x, drag.ox)), y: Math.round(Math.min(y, drag.oy)),
                  w: Math.round(Math.abs(x - drag.ox)), h: Math.round(Math.abs(y - drag.oy)) };
  }
  schedule();
});
function endDrag() {
  if (drag?.mode === "roi") {
    if (!state.roi || state.roi.w < 4 || state.roi.h < 4) state.roi = null;
    state.overlay = null;
    updateRoi();
  }
  drag = null;
  canvas.classList.remove("dragging");
  schedule();
}
canvas.addEventListener("pointerup", endDrag);
canvas.addEventListener("pointercancel", endDrag);
canvas.addEventListener("pointerleave", () => { $("cursor-pos").hidden = true; });
canvas.addEventListener("wheel", (event) => {
  event.preventDefault();
  zoomAt(Math.pow(1.0018, -event.deltaY), event.offsetX, event.offsetY);
}, { passive: false });
canvas.addEventListener("dblclick", (event) => zoomAt(2, event.offsetX, event.offsetY));
canvas.addEventListener("keydown", (event) => {
  const step = 80 / state.scale;
  const actions = {
    "+": () => zoomAt(1.5), "=": () => zoomAt(1.5), "-": () => zoomAt(1 / 1.5), "0": fit, "1": () => setScale(1),
    ArrowLeft: () => { state.cx -= step; }, ArrowRight: () => { state.cx += step; },
    ArrowUp: () => { state.cy -= step; }, ArrowDown: () => { state.cy += step; },
    p: () => setTool("pan"), r: () => setTool("roi"), Escape: () => { state.roi = null; updateRoi(); },
  };
  if (actions[event.key]) { event.preventDefault(); actions[event.key](); clampView(); schedule(); }
});

function setScale(scale) { if (!state.slide) return; state.scale = scale; clampView(); schedule(); }
function setTool(tool) {
  state.tool = tool;
  $("tool-pan").setAttribute("aria-pressed", String(tool === "pan"));
  $("tool-roi").setAttribute("aria-pressed", String(tool === "roi"));
  canvas.classList.toggle("roi", tool === "roi");
}
$("tool-pan").addEventListener("click", () => setTool("pan"));
$("tool-roi").addEventListener("click", () => setTool("roi"));
$("zoom-in").addEventListener("click", () => zoomAt(1.6));
$("zoom-out").addEventListener("click", () => zoomAt(1 / 1.6));
$("fit").addEventListener("click", fit);
$("actual").addEventListener("click", () => setScale(1 / (window.devicePixelRatio || 1)));

/* ------------------------------------------------------------------ region & annotations */

function updateRoi() {
  const roi = state.roi;
  $("clear-roi").disabled = !roi;
  $("save").disabled = !roi;
  $("roi-table").hidden = !roi;
  $("roi-info").hidden = !!roi;
  if (!roi) return;
  const big = Math.max(roi.w, roi.h) > 2048;
  kvRows($("roi-table"), [
    ["Origin (level 0)", `${fmt.format(roi.x)}, ${fmt.format(roi.y)} px`],
    ["Size", `${fmt.format(roi.w)} × ${fmt.format(roi.h)} px`],
    state.mpp && ["Physical size", `${microns(roi.w)} × ${microns(roi.h)}`],
    state.mpp && ["Area", `${fmt3.format(roi.w * roi.h * state.mpp ** 2 / 1e6)} mm²`],
    ["Processing", big ? el("span", { class: "badge off", text: "too large — max 2048 px" }) : el("span", { class: "badge doctor", text: "ready" })],
  ]);
}
$("clear-roi").addEventListener("click", () => { state.roi = null; state.overlay = null; updateRoi(); schedule(); });

async function loadNotes() {
  state.notes = await api(`/api/slide/${encodeURIComponent(state.slide.id)}/annotations`);
  $("note-count").textContent = state.notes.length;
  $("geojson").href = `/api/slide/${encodeURIComponent(state.slide.id)}/annotations.geojson`;
  $("annotations").replaceChildren(...state.notes.map((note) => el("li", {},
    el("button", { class: "go", onclick: () => goTo(note) }, note.label,
      el("small", { text: `${fmt.format(note.w)} × ${fmt.format(note.h)} px · ${note.actor}` })),
    (note.actor === state.actor || state.role === "admin")
      ? el("button", { class: "sm ghost danger", title: "Delete annotation", onclick: () => deleteNote(note) }, "Delete") : null)));
  if (!state.notes.length) $("annotations").append(el("li", { class: "muted small", text: "No annotations on this slide yet." }));
  schedule();
}

function goTo(note) {
  const v = view();
  state.scale = Math.min(v.w / note.w, v.h / note.h) * 0.7;
  state.cx = note.x + note.w / 2;
  state.cy = note.y + note.h / 2;
  state.roi = { x: note.x, y: note.y, w: note.w, h: note.h };
  clampView();
  updateRoi();
  schedule();
}

async function deleteNote(note) {
  if (!confirm(`Delete the annotation “${note.label}”?`)) return;
  try {
    await api(`/api/slide/${encodeURIComponent(state.slide.id)}/annotations/delete`, { method: "POST", body: { id: note.id } });
    await loadNotes();
    toast("Annotation deleted.", "ok");
  } catch (error) { toast(error.message, "error"); }
}

$("annotation-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!state.roi) return;
  try {
    await api(`/api/slide/${encodeURIComponent(state.slide.id)}/annotations`, { method: "POST", body: { ...state.roi, label: $("label").value } });
    $("label").value = "";
    await loadNotes();
    toast("Annotation saved.", "ok");
  } catch (error) { toast(error.message, "error"); }
});

/* ------------------------------------------------------------------ processing */

const MODES = {
  blur: { name: "Blur radius (px)", min: 0, max: 20, step: 0.5, value: 2 },
  median: { name: "Median window (px)", min: 3, max: 15, step: 2, value: 5 },
  threshold: { name: "Threshold (grey 0–255)", min: 0, max: 255, step: 1, value: 160 },
};

function syncMode() {
  const mode = $("mode").value;
  const setting = MODES[mode];
  $("value-field").hidden = !setting;
  if (setting) {
    $("value-name").textContent = setting.name;
    for (const id of ["value", "value-range"]) Object.assign($(id), { min: setting.min, max: setting.max, step: setting.step, value: setting.value });
  }
  const stained = ["stain1", "stain2", "nuclei_overlay"].includes(mode);
  document.querySelector(".stain-field").hidden = !stained;
  $("vectors-field").hidden = !stained || $("stain").value !== "custom";
}
$("mode").addEventListener("change", syncMode);
$("stain").addEventListener("change", syncMode);
$("value-range").addEventListener("input", () => { $("value").value = $("value-range").value; });
$("value").addEventListener("input", () => { $("value-range").value = $("value").value; });
syncMode();

function vectors() { return $("vectors").value.split(",").map((v) => Number(v.trim())); }

function roiBody(extra = {}) {
  if (!state.slide) throw new Error("Open a slide first.");
  if (!state.roi) throw new Error("Draw a region first: choose Region in the toolbar and drag on the slide.");
  if (Math.max(state.roi.w, state.roi.h) > 2048) throw new Error("The region is larger than 2048 px. Draw a smaller one or zoom in.");
  const mode = $("mode").value;
  return { ...state.roi, mode, value: Number($("value").value || 0), stain: $("stain").value, vectors: vectors(), ...extra };
}

const PREVIEW_NAMES = { stain1: "Channel 1", stain2: "Channel 2", tissue_mask: "Tissue mask", nuclei_overlay: "Nuclei" };
async function render(extra) {
  const body = roiBody(extra);
  return api(`/api/slide/${encodeURIComponent(state.slide.id)}/process`, { method: "POST", body, blob: true });
}

$("process").addEventListener("click", async () => {
  const button = $("process");
  try {
    busy(button, true);
    const [original, processed] = await Promise.all([render({ mode: "original" }), render()]);
    $("original").src = URL.createObjectURL(original);
    $("preview").src = URL.createObjectURL(processed);
    $("preview-label").textContent = PREVIEW_NAMES[$("mode").value] || $("mode").selectedOptions[0].textContent;
    $("comparison").hidden = false;
  } catch (error) { toast(error.message, "error"); }
  finally { busy(button, false); }
});

async function overlayOnSlide(extra, button) {
  try {
    busy(button, true);
    const blob = await render(extra);
    const img = new Image();
    img.onload = () => { state.overlay = { img, ...state.roi }; schedule(); };
    img.src = URL.createObjectURL(blob);
  } catch (error) { toast(error.message, "error"); }
  finally { busy(button, false); }
}
$("overlay-btn").addEventListener("click", () => overlayOnSlide({}, $("overlay-btn")));

$("export").addEventListener("click", async () => {
  try {
    const blob = await api(`/api/slide/${encodeURIComponent(state.slide.id)}/export`, { method: "POST", body: roiBody(), blob: true });
    download(blob, `${state.slide.name.replace(/[^\w.-]+/g, "_")}_${$("mode").value}_${state.roi.x}_${state.roi.y}.png`);
    toast("Export recorded in the audit log.", "ok");
  } catch (error) { toast(error.message, "error"); }
});

/* ------------------------------------------------------------------ analysis */

function analysisParams() {
  return { tissue_od: Number($("p-tissue").value), stain2_threshold: Number($("p-stain2").value),
           nucleus_min_um2: Number($("p-nmin").value), nucleus_max_um2: Number($("p-nmax").value) };
}

$("analyze").addEventListener("click", async () => {
  const button = $("analyze");
  try {
    busy(button, true, "Analysing…");
    const body = roiBody({ stain: $("a-stain").value, value: Number($("value").value || 160), params: analysisParams() });
    const result = await api(`/api/slide/${encodeURIComponent(state.slide.id)}/measure`, { method: "POST", body });
    state.lastAnalysis = { slide: state.slide.name, ...result };
    renderAnalysis(result);
  } catch (error) { toast(error.message, "error"); }
  finally { busy(button, false); }
});
$("show-nuclei").addEventListener("click", () => overlayOnSlide({ mode: "nuclei_overlay", stain: $("a-stain").value }, $("show-nuclei")));
$("show-tissue").addEventListener("click", () => overlayOnSlide({ mode: "tissue_mask" }, $("show-tissue")));

function metric(label, value, unit) {
  return el("div", { class: "metric" }, el("span", { text: label }), el("strong", {}, value, unit ? el("small", { text: " " + unit }) : null));
}

function renderAnalysis(r) {
  const [s1, s2] = r.stain_names;
  const pct = (v) => fmt1.format(100 * v);
  $("metrics").replaceChildren(
    metric("Tissue fraction", pct(r.tissue_fraction), "%"),
    metric("Tissue area", fmt3.format(r.tissue_area_mm2), "mm²"),
    metric("Nuclei count", fmt.format(r.nuclei_count)),
    metric("Nuclear density", fmt.format(Math.round(r.nuclei_per_mm2)), "/mm²"),
    metric(`${s2}-positive`, pct(r.stain2_fraction), "% tissue"),
    metric("Orientation coherence", fmt3.format(r.orientation.coherence)),
  );
  kvRows($("metric-table"), [
    ["Region", `${fmt.format(r.width)} × ${fmt.format(r.height)} px`],
    ["Pixel size", `${r.mpp} µm${r.calibrated ? "" : " (assumed)"}`],
    ["Tissue pixels", fmt.format(r.tissue_pixels)],
    ["Nuclei per 10,000 px² tissue", fmt1.format(r.nuclei_density)],
    ["Mean nucleus area", `${fmt1.format(r.nucleus_mean_area_um2)} µm²`],
    [`Mean ${s1} OD`, fmt3.format(r.stain1_mean_od)],
    [`Mean ${s2} OD`, fmt3.format(r.stain2_mean_od)],
    ["Dominant orientation", r.orientation.angle_deg == null ? "—" : `${r.orientation.angle_deg}°`],
    ["Pixels below grey threshold", `${pct(r.fraction)} %`],
    ["Mean grey intensity", fmt1.format(r.mean_intensity)],
    ...Object.values(r.plugins || {}).flatMap((p) => p.error ? [[p.label, "error"]] :
      Object.entries(p.values).map(([k, v]) => [`${p.label}: ${k}`, typeof v === "number" ? fmt3.format(v) : String(v)])),
    ["Computation time", `${fmt1.format(r.elapsed_ms)} ms`],
  ]);
  drawRose(r.orientation);
  $("rose-note").textContent = r.calibrated ? "" : "Slide has no pixel calibration; areas assume 0.5 µm/px.";
  $("analysis-result").hidden = false;
}

function drawRose(o) {
  const c = $("rose");
  const g = c.getContext("2d");
  const W = c.width, H = c.height, cx = W / 2, cy = H - 14, R = Math.min(cx - 10, cy - 8);
  g.clearRect(0, 0, W, H);
  g.strokeStyle = "#e3e6eb";
  g.lineWidth = 1;
  for (const f of [0.33, 0.66, 1]) { g.beginPath(); g.arc(cx, cy, R * f, Math.PI, 2 * Math.PI); g.stroke(); }
  g.beginPath(); g.moveTo(cx - R, cy); g.lineTo(cx + R, cy); g.stroke();
  const max = Math.max(...o.histogram, 1e-6);
  o.histogram.forEach((v, i) => {
    const a0 = Math.PI + (i * Math.PI) / 18, a1 = a0 + Math.PI / 18;
    const r = R * (v / max);
    g.beginPath(); g.moveTo(cx, cy); g.arc(cx, cy, r, a0, a1); g.closePath();
    g.fillStyle = "rgba(91,75,154,.55)"; g.fill();
  });
  if (o.angle_deg != null) {
    const a = Math.PI + Math.PI - (o.angle_deg * Math.PI) / 180;
    g.strokeStyle = "#c2477a"; g.lineWidth = 2;
    g.beginPath(); g.moveTo(cx, cy); g.lineTo(cx + Math.cos(a) * R, cy + Math.sin(a) * R); g.stroke();
  }
  g.fillStyle = "#6b7686"; g.font = "11px Segoe UI, sans-serif";
  g.fillText("0°", cx + R - 10, cy + 12); g.fillText("90°", cx - 8, 10); g.fillText("180°", cx - R - 4, cy + 12);
}

$("dl-json").addEventListener("click", () => {
  if (state.lastAnalysis) download(new Blob([JSON.stringify(state.lastAnalysis, null, 2)], { type: "application/json" }), "roi-analysis.json");
});
$("dl-csv").addEventListener("click", () => {
  const r = state.lastAnalysis;
  if (!r) return;
  const flat = { slide: r.slide, x: r.roi.x, y: r.roi.y, w: r.roi.w, h: r.roi.h, mpp: r.mpp, tissue_fraction: r.tissue_fraction,
    tissue_area_mm2: r.tissue_area_mm2, nuclei_count: r.nuclei_count, nuclei_per_mm2: r.nuclei_per_mm2,
    nucleus_mean_area_um2: r.nucleus_mean_area_um2, stain2_fraction: r.stain2_fraction,
    orientation_deg: r.orientation.angle_deg, orientation_coherence: r.orientation.coherence };
  const csv = Object.keys(flat).join(",") + "\n" + Object.values(flat).map((v) => `"${String(v ?? "").replace(/"/g, '""')}"`).join(",") + "\n";
  download(new Blob([csv], { type: "text/csv" }), "roi-analysis.csv");
});

/* ------------------------------------------------------------------ slide info */

function renderInfo() {
  const i = state.info;
  $("info-name").textContent = i.name;
  kvRows($("info-table"), [
    ["Dimensions", `${fmt.format(i.width)} × ${fmt.format(i.height)} px`],
    ["Megapixels", fmt1.format((i.width * i.height) / 1e6)],
    ["Uncompressed RGB", bytes(i.width * i.height * 3)],
    ["File size", bytes(i.file_bytes)],
    ["Format / vendor", `${i.format} · ${i.vendor}`],
    ["Pixel size", i.mpp ? `${fmt3.format(i.mpp)} µm/px` : "not calibrated"],
    ["Objective", i.objective ? `${i.objective}×` : "—"],
    ["Pyramid levels", i.levels.length],
    ["Metadata properties", fmt.format(i.properties)],
  ]);
  const assoc = i.associated || [];
  $("assoc-section").hidden = i.vendor === "synthetic";
  const sensitive = assoc.filter((a) => /label|macro/i.test(a));
  $("assoc-note").replaceChildren(
    assoc.length ? el("p", { class: "small" }, assoc.map((a, k) => [k ? ", " : "", el("code", { text: a })])) : el("p", { class: "small muted", text: "None embedded." }),
    sensitive.length ? el("div", { class: "note warn small", text: "This file embeds a label or macro image, which may show patient identifiers. Create a pseudonymised copy before any transfer." })
                     : el("div", { class: "note ok small", text: "No label or macro image embedded." }));
  setTable($("level-table"), ["Level", { t: "Size", r: 1 }, { t: "Downsample", r: 1 }, { t: "Tiles", r: 1 }],
    i.levels.map(([w, h, d], k) => el("tr", {}, el("td", { text: k }), el("td", { class: "r num", text: `${fmt.format(w)} × ${fmt.format(h)}` }),
      el("td", { class: "r num", text: fmt1.format(d) }), el("td", { class: "r num", text: fmt.format(Math.ceil(w / 256) * Math.ceil(h / 256)) }))));
}

/* ------------------------------------------------------------------ upload */

$("upload-file").addEventListener("change", () => {
  const file = $("upload-file").files[0];
  if (!file) return;
  const progress = $("upload-progress");
  const status = $("transfer-status");
  const xhr = new XMLHttpRequest();
  xhr.open("POST", `/api/upload?name=${encodeURIComponent(file.name)}`);
  xhr.setRequestHeader("X-WSI-Request", "1");
  xhr.setRequestHeader("Content-Type", "application/octet-stream");
  xhr.upload.onprogress = (e) => { if (e.lengthComputable) progress.value = (100 * e.loaded) / e.total; };
  xhr.onload = async () => {
    progress.hidden = true;
    $("upload-file").value = "";
    let data = {};
    try { data = JSON.parse(xhr.responseText); } catch { /* ignore */ }
    if (xhr.status >= 300) { status.textContent = ""; toast(data.error || "Upload failed.", "error"); return; }
    status.textContent = `${file.name} uploaded and verified.`;
    await loadSlides(data.id);
  };
  xhr.onerror = () => { progress.hidden = true; toast("Upload interrupted.", "error"); };
  progress.hidden = false;
  progress.value = 0;
  status.textContent = `Uploading ${file.name} (${bytes(file.size)})…`;
  xhr.send(file);
});

/* ------------------------------------------------------------------ batch page */

async function loadBatch() {
  try {
    const data = await api("/api/batch-results");
    $("batch-count").textContent = `${data.results.length} slides`;
    setTable($("batch-table"), ["Slide", { t: "Size (px)", r: 1 }, { t: "Levels", r: 1 }, { t: "Tissue %", r: 1 }, { t: "Tissue mm²", r: 1 },
      { t: "Nuclei /mm²", r: 1 }, { t: "Est. nuclei", r: 1 }, { t: `Stain-2 %`, r: 1 }, { t: "Coherence", r: 1 }, { t: "Time (s)", r: 1 }],
      data.results.length ? data.results.map((r) => el("tr", {},
        el("td", { text: r.slide_name }),
        el("td", { class: "r num", text: r.full_dimensions.map((v) => fmt.format(v)).join(" × ") }),
        el("td", { class: "r num", text: r.pyramid_levels }),
        el("td", { class: "r num", text: fmt1.format(r.tissue_percentage) }),
        el("td", { class: "r num", text: r.tissue_area_mm2 != null ? fmt3.format(r.tissue_area_mm2) : "—" }),
        el("td", { class: "r num", text: r.nuclei_per_mm2 != null ? fmt.format(Math.round(r.nuclei_per_mm2)) : "—" }),
        el("td", { class: "r num", text: fmt.format(r.estimated_total_nuclei) }),
        el("td", { class: "r num", text: r.stain2_percentage != null ? fmt1.format(r.stain2_percentage) : "—" }),
        el("td", { class: "r num", text: r.orientation_coherence != null ? fmt3.format(r.orientation_coherence) : "—" }),
        el("td", { class: "r num", text: fmt1.format(r.elapsed_seconds) }),
      )) : [el("tr", {}, el("td", { colspan: 10, class: "muted", text: "No batch results yet. Run batch_analysis.py (see below)." }))]);
  } catch (error) { toast(error.message, "error"); }
}
$("batch-refresh").addEventListener("click", loadBatch);

/* ------------------------------------------------------------------ administration */

function showAdmin(name) {
  document.querySelectorAll(".subnav button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.admin === name)));
  for (const section of ["accounts", "access", "sources", "review", "audit", "perf"]) $("admin-" + section).hidden = section !== name;
  ({ accounts: loadUsers, audit: loadAudit, review: loadReviews, sources: syncSources })[name]?.();
}
document.querySelectorAll(".subnav button").forEach((b) => b.addEventListener("click", () => showAdmin(b.dataset.admin)));

async function loadUsers() {
  try {
    const users = await api("/api/users");
    setTable($("users-table"), ["Account", "Status", "Role", "Requested", ""], users.map((u) => {
      const role = el("select", { "aria-label": `Role of ${u.username}` }, ["researcher", "doctor", "admin"].map((r) =>
        el("option", { value: r, text: { admin: "Administrator", doctor: "Clinician", researcher: "Researcher" }[r] })));
      role.value = u.role;
      const self = u.username === state.actor;
      role.disabled = self;
      const save = (active) => async () => {
        try {
          await api("/api/users", { method: "POST", body: { username: u.username, role: role.value, active } });
          toast(`${u.username}: ${active ? "active" : "disabled"} as ${role.value}.`, "ok");
          loadUsers();
        } catch (error) { toast(error.message, "error"); }
      };
      return el("tr", {},
        el("td", {}, el("strong", { text: u.username }), self ? el("span", { class: "muted small", text: "  (you)" }) : null),
        el("td", {}, el("span", { class: "badge " + (u.active ? "doctor" : "researcher"), text: u.active ? "Active" : "Pending" })),
        el("td", {}, role),
        el("td", { class: "muted small", text: u.created || "" }),
        el("td", { class: "r" }, self ? null : el("div", { class: "row end" },
          el("button", { class: "sm primary", onclick: save(true), text: u.active ? "Save" : "Approve" }),
          u.active ? el("button", { class: "sm danger", onclick: save(false), text: "Disable" }) : null)));
    }));
  } catch (error) { toast(error.message, "error"); }
}
$("users-refresh").addEventListener("click", loadUsers);

$("access-load").addEventListener("click", async () => {
  try {
    const data = await api(`/api/slide-access?slide=${encodeURIComponent($("access-slide").value)}`);
    $("access-restricted").checked = data.restricted;
    $("access-users").replaceChildren(...(data.users.length ? data.users.map((u) =>
      el("label", { class: "check" }, el("input", { type: "checkbox", value: u, checked: data.granted.includes(u) }), u))
      : [el("p", { class: "small muted", text: "No non-administrator accounts yet." })]));
    $("access-body").hidden = false;
  } catch (error) { toast(error.message, "error"); }
});
$("access-save").addEventListener("click", async () => {
  try {
    const users = [...$("access-users").querySelectorAll("input:checked")].map((i) => i.value);
    await api("/api/slide-access", { method: "POST", body: { slide: $("access-slide").value, restricted: $("access-restricted").checked, users } });
    toast("Access policy saved.", "ok");
  } catch (error) { toast(error.message, "error"); }
});

function syncSources() {
  $("s3-off").hidden = state.s3;
  $("s3-on").hidden = !state.s3;
  $("browse").hidden = !state.desktop;
}
$("import").addEventListener("click", async () => {
  try {
    const data = await api("/api/import", { method: "POST", body: { path: $("path").value } });
    toast("Slide registered.", "ok");
    await loadSlides(data.id);
    showPage("viewer");
  } catch (error) { toast(error.message, "error"); }
});
$("browse").addEventListener("click", async () => {
  try {
    const data = await api("/api/pick-slide", { method: "POST" });
    if (data.cancelled) return;
    toast("Slide registered.", "ok");
    await loadSlides(data.id);
    showPage("viewer");
  } catch (error) { toast(error.message, "error"); }
});
$("s3-check").addEventListener("click", async () => {
  try { await api("/api/s3-check", { method: "POST", body: { key: $("s3-key").value } }); toast("Object is readable.", "ok"); }
  catch (error) { toast(error.message, "error"); }
});
$("s3-import").addEventListener("click", async () => {
  const button = $("s3-import");
  try {
    busy(button, true, "Importing…");
    const data = await api("/api/s3", { method: "POST", body: { key: $("s3-key").value } });
    await loadSlides(data.id);
    showPage("viewer");
  } catch (error) { toast(error.message, "error"); }
  finally { busy(button, false); }
});

async function loadReviews() {
  try {
    const rows = await api("/api/slide-review");
    setTable($("review-table"), ["Pseudonym", "Status", "Reviewer", "Destination", "SHA-256", ""], rows.length ? rows.map((r) => el("tr", {},
      el("td", {}, el("code", { text: r.slide.slice(0, 16) + "…" })),
      el("td", {}, el("span", { class: "badge " + (r.reviewer ? "doctor" : "researcher"), text: r.reviewer ? "Released" : "Awaiting review" })),
      el("td", { text: r.reviewer || "—" }),
      el("td", { text: r.destination || "—" }),
      el("td", {}, r.sha256 ? el("code", { title: r.sha256, text: r.sha256.slice(0, 12) + "…" }) : "—"),
      el("td", { class: "r" }, el("div", { class: "row end" },
        el("button", { class: "sm", onclick: () => { loadSlides(r.slide).then(() => showPage("viewer")); }, text: "Open" }),
        r.reviewer ? null : el("button", { class: "sm primary", onclick: () => startReview(r.slide), text: "Review" })))))
      : [el("tr", {}, el("td", { colspan: 6, class: "muted", text: "No pseudonymised derivatives yet." }))]);
  } catch (error) { toast(error.message, "error"); }
}

function startReview(slide) {
  $("review-target").textContent = slide;
  $("review-form").dataset.slide = slide;
  $("review-form").hidden = false;
}

$("review-create").addEventListener("click", async () => {
  const button = $("review-create");
  const source = $("review-slide").value;
  try {
    busy(button, true, "Converting tiles…");
    const data = await api("/api/slide-review", { method: "POST", body: { action: "create", slide: source } });
    const [before, after] = await Promise.all([api(`/api/slide/${encodeURIComponent(source)}/info`), api(`/api/slide/${encodeURIComponent(data.id)}/info`)]);
    const describe = (title, i) => el("div", { class: "note" }, el("strong", { text: title }),
      el("table", { class: "kv" }, el("tbody", {},
        el("tr", {}, el("th", { text: "Metadata properties" }), el("td", { text: i.properties })),
        el("tr", {}, el("th", { text: "Associated images" }), el("td", { text: i.associated.join(", ") || "none" })),
        el("tr", {}, el("th", { text: "Vendor" }), el("td", { text: i.vendor })),
        el("tr", {}, el("th", { text: "Name" }), el("td", { text: i.name })))));
    $("review-compare").replaceChildren(describe("Original", before), describe("Pseudonymised copy", after));
    $("review-compare").hidden = false;
    toast("Pseudonymised copy created. Record the visual review before release.", "ok");
    await loadSlides();
    loadReviews();
    startReview(data.id);
  } catch (error) { toast(error.message, "error"); }
  finally { busy(button, false); }
});

$("review-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const data = await api("/api/slide-review", { method: "POST", body: {
      action: "approve", slide: $("review-form").dataset.slide, visual_review_complete: $("review-visual").checked,
      destination: $("review-dest").value, approval: $("review-approval").value } });
    toast(`Review recorded. SHA-256 ${data.sha256.slice(0, 16)}…`, "ok");
    $("review-form").hidden = true;
    $("review-form").reset();
    loadReviews();
  } catch (error) { toast(error.message, "error"); }
});

let auditRows = [];
async function loadAudit() {
  try { auditRows = await api("/api/audit"); renderAudit(); }
  catch (error) { toast(error.message, "error"); }
}
function renderAudit() {
  const q = $("audit-filter").value.trim().toLowerCase();
  const names = Object.fromEntries(state.slides.map((s) => [s.id, s.name]));
  const rows = auditRows.filter((r) => !q || `${r.actor} ${r.action} ${r.slide} ${names[r.slide] || ""}`.toLowerCase().includes(q));
  setTable($("audit-table"), ["Time (UTC)", "User", "Action", "Target"], rows.map((r) => el("tr", {},
    el("td", { class: "num muted", text: r.at }), el("td", {}, el("strong", { text: r.actor })),
    el("td", {}, el("code", { text: r.action })), el("td", { text: names[r.slide] || r.slide || "—" }))));
}
$("audit-filter").addEventListener("input", renderAudit);
$("audit-refresh").addEventListener("click", loadAudit);

const perfHistory = [];
$("perf-run").addEventListener("click", async () => {
  const button = $("perf-run");
  const id = $("perf-slide").value;
  try {
    busy(button, true, "Measuring…");
    const r = await api(`/api/slide/${encodeURIComponent(id)}/benchmark`, { method: "POST" });
    const name = state.slides.find((s) => s.id === id)?.name || id;
    const full = r.levels[0];
    perfHistory.unshift({ name, ...r });
    const result = $("perf-result");
    result.hidden = false;
    result.replaceChildren(
      el("div", { class: "metric-grid" },
        metric("Open time", fmt1.format(r.open_ms), "ms"),
        metric("Median tile (full res.)", fmt1.format(full.median_ms), "ms"),
        metric("Throughput (full res.)", fmt1.format(full.tiles_per_sec), "tiles/s"),
        metric("Server memory", r.memory_after_mib ?? "—", "MiB")),
      el("table", { class: "data" }, el("thead", {}, el("tr", {}, ["Level", "Size", "Tiles", "Median ms", "Tiles/s", "MPix/s"].map((h) => el("th", { text: h })))),
        el("tbody", {}, r.levels.map((l) => el("tr", {}, el("td", { text: l.level }), el("td", { class: "num", text: l.dimensions.map((v) => fmt.format(v)).join(" × ") }),
          el("td", { class: "num", text: l.tiles }), el("td", { class: "num", text: l.median_ms }), el("td", { class: "num", text: l.tiles_per_sec }), el("td", { class: "num", text: l.mpixels_per_sec }))))));
    setTable($("perf-history"), ["Slide", { t: "File", r: 1 }, { t: "Megapixels", r: 1 }, { t: "If fully loaded", r: 1 }, { t: "Open ms", r: 1 }, { t: "Tiles/s", r: 1 }, { t: "Memory MiB", r: 1 }],
      perfHistory.map((h) => el("tr", {}, el("td", { text: h.name }), el("td", { class: "r num", text: `${h.file_mib} MiB` }), el("td", { class: "r num", text: h.full_megapixels }),
        el("td", { class: "r num", text: `${h.uncompressed_gib} GiB` }), el("td", { class: "r num", text: h.open_ms }), el("td", { class: "r num", text: h.levels[0].tiles_per_sec }),
        el("td", { class: "r num", text: h.memory_after_mib ?? "—" }))));
  } catch (error) { toast(error.message, "error"); }
  finally { busy(button, false); }
});

/* ------------------------------------------------------------------ start */

loadSlides().catch((error) => toast(error.message, "error"));
