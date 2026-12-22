"use strict";

// Thai UI strings. Game names (skills, gems, nodes) stay English.
const T = {
  presets: { boss: "บอสเนื้อเรื่อง", mapping: "เคลียร์ม็อบ" },
  disclaimer: "ตัวเลขใช้เทียบ ไม่ใช่ค่าจริง 100%",
  status: {
    starting: "กำลังเริ่มระบบ…",
    loading: "กำลังคำนวณ…",
    analyzing: "กำลังคำนวณ…",
    ready: "",
    no_pob: "ไม่พบ PoB2",
    outdated_pob: "ต้องอัปเดต PoB2",
    error: "เกิดข้อผิดพลาด",
  },
  disconnected: "ขาดการเชื่อมต่อกับเซิร์ฟเวอร์ — กำลังเชื่อมต่อใหม่…",
  explainPending: "กำลังเขียนคำอธิบาย…",
  noOptions: "ไม่มีตัวเลือก",
  calculating: "กำลังคำนวณ…",
  damage: "ทางดาเมจ",
  defence: "ทางป้องกัน",
  noDirectDamage: "ไม่มีดาเมจตรง",
  unmeasured: "ไม่มีตัวเลข",
  conflict: "ขัดกัน",
  needsSocket: "ต้องเพิ่มช่องด้วย Jeweller's Orb",
  tier: (x) => `ต้องใช้ Uncut Support tier ${x}`,
  moveFrom: (x, y) => `ย้ายมาจาก ${x} (-${y}%)`,
  remove: (g) => `ถอด ${g}`,
  add: (g) => `ใส่ ${g}`,
  swap: (from, g) => `สลับ ${from} → ${g}`,
  points: (n) => `${n} แต้ม`,
  updated: (t) => `อัปเดตล่าสุด ${t}`,
  level: (n) => `Lv ${n}`,
  pros: "ข้อดี",
  cons: "ข้อเสีย",
  sourceCharacter: "ตัวละครจาก PoB2",
  viewOnTree: "ดูบนต้นไม้",
};

const SHOWN = 3;          // options per card
const SHOWN_PASSIVE = 2;  // per passive group

let state = null;
const revealed = { supports: false, pairings: false, passives: false };

// ---------- helpers ----------

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function fmtNum(n) {
  if (n === null || n === undefined || Number.isNaN(n)) return "—";
  return Math.round(n).toLocaleString("en-US");
}

function fmtPct(p) {
  const sign = p > 0 ? "+" : "";
  return `${sign}${p.toFixed(1)}%`;
}

function pctSpan(p) {
  return el("span", p >= 0 ? "pct-up" : "pct-down", fmtPct(p));
}

function label(text, warn) {
  return el("span", warn ? "label warn" : "label", text);
}

function asList(v) {
  if (Array.isArray(v)) return v.filter((x) => x);
  return v ? [String(v)] : [];
}

async function post(url, body) {
  try {
    await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch (e) {
    console.error(url, e);
  }
}

// Indices of options to show: best and explained ones first, then the top ranked.
function pickIndices(indices, preferred, limit) {
  const chosen = [];
  for (const i of preferred.concat(indices)) {
    if (chosen.length >= limit) break;
    if (indices.includes(i) && !chosen.includes(i)) chosen.push(i);
  }
  return chosen.sort((a, b) => indices.indexOf(a) - indices.indexOf(b));
}

function explanationsFor(section) {
  const exp = state.explanation || {};
  const byRef = new Map();
  if (exp.status === "ok" && exp.sections && Array.isArray(exp.sections[section])) {
    for (const item of exp.sections[section]) {
      if (item && Number.isInteger(item.option_ref) && !byRef.has(item.option_ref)) {
        byRef.set(item.option_ref, item);
      }
    }
  }
  return byRef;
}

// ---------- option renderers ----------

function supportOption(o) {
  const box = el("div", "option");
  let title;
  if (o.kind === "remove") title = T.remove(o.gem_name);
  else if (o.kind === "swap") title = T.swap(o.replaces, o.gem_name);
  else title = T.add(o.gem_name);
  box.append(el("div", "title", title));

  const numbers = el("div", "numbers");
  const labels = el("div", "labels");
  if (o.pct === null || o.pct === undefined) {
    numbers.append(`DPS ${fmtNum(o.dps_after)}`);
    labels.append(label(T.noDirectDamage));
  } else {
    numbers.append(`DPS ${fmtNum(o.dps_before)} → ${fmtNum(o.dps_after)} `, pctSpan(o.pct));
  }
  box.append(numbers);

  if (o.kind !== "remove" && o.tier > 0) labels.append(label(T.tier(o.tier)));
  if (o.move_from) {
    const loss = o.move_from_loss_pct === null || o.move_from_loss_pct === undefined
      ? "?" : Math.abs(o.move_from_loss_pct).toFixed(1);
    labels.append(label(T.moveFrom(o.move_from, loss), true));
  }
  if (o.conflict) labels.append(label(T.conflict, true));
  if (o.kind === "add" && o.needs_socket) labels.append(label(T.needsSocket, true));
  if (labels.childNodes.length) box.append(labels);
  return box;
}

function pairingOption(o) {
  const box = el("div", "option");
  box.append(el("div", "title", o.condition_label));
  const numbers = el("div", "numbers");
  const labels = el("div", "labels");
  if (!o.measured) {
    labels.append(label(T.unmeasured));
  } else if (o.dps_pct === null || o.dps_pct === undefined) {
    labels.append(label(T.noDirectDamage));
  } else {
    numbers.append("DPS ", pctSpan(o.dps_pct));
  }
  if (numbers.childNodes.length) box.append(numbers);
  if (o.candidate_skills && o.candidate_skills.length) {
    box.append(el("div", "sub", o.candidate_skills.join(", ")));
  }
  if (labels.childNodes.length) box.append(labels);
  return box;
}

function passiveOption(o) {
  const box = el("div", "option");
  box.append(el("div", "title", o.target_name));
  // node_names arrive target first; show from the tree towards the target.
  const path = (o.node_names || []).slice().reverse();
  box.append(el("div", "sub", `${path.join(" → ")} (${T.points(o.points)})`));

  const numbers = el("div", "numbers");
  const labels = el("div", "labels");
  if (o.dps_pct === null || o.dps_pct === undefined) labels.append(label(T.noDirectDamage));
  else numbers.append("DPS ", pctSpan(o.dps_pct), " ");
  if (o.ehp_pct !== null && o.ehp_pct !== undefined && o.ehp_pct !== 0) {
    numbers.append("EHP ", pctSpan(o.ehp_pct), " ");
  }
  const deltas = [["Life", o.life_delta], ["ES", o.es_delta], ["Evasion", o.evasion_delta]];
  for (const [name, d] of deltas) {
    if (d) numbers.append(`${name} ${d > 0 ? "+" : ""}${fmtNum(d)} `);
  }
  if (numbers.childNodes.length) box.append(numbers);
  if (labels.childNodes.length) box.append(labels);
  if (o.node_ids && o.node_ids.length) {
    const view = el("button", "view-tree", T.viewOnTree);
    view.type = "button";
    view.addEventListener("click", () => window.showTreePath(o.node_ids));
    box.append(view);
  }
  return box;
}

function explanationBlock(item) {
  const box = el("div", "explain");
  if (item.title) box.append(el("div", null, item.title));
  if (item.why) box.append(el("div", "why", item.why));
  const pros = asList(item.pros);
  const cons = asList(item.cons);
  if (pros.length) box.append(el("div", "pros", `${T.pros}: ${pros.join(" · ")}`));
  if (cons.length) box.append(el("div", "cons", `${T.cons}: ${cons.join(" · ")}`));
  return box;
}

const RENDER = { supports: supportOption, pairings: pairingOption, passives: passiveOption };

function renderOptions(section, options, indices, limit, container) {
  const best = state.best ? state.best[section] : null;
  const explained = explanationsFor(section);
  const preferred = (best === null || best === undefined ? [] : [best]).concat([...explained.keys()]);
  for (const i of pickIndices(indices, preferred, limit)) {
    const box = RENDER[section](options[i]);
    if (revealed[section] && i === best) box.classList.add("best");
    const item = explained.get(i);
    if (item) box.append(explanationBlock(item));
    container.append(box);
  }
}

function renderCard(card) {
  const section = card.dataset.section;
  const body = card.querySelector(".body");
  const reveal = card.querySelector(".reveal");
  body.replaceChildren();
  const options = state[section] || [];
  const busy = state.status === "loading" || state.status === "analyzing";
  const best = state.best ? state.best[section] : null;
  reveal.disabled = best === null || best === undefined;
  reveal.classList.toggle("active", revealed[section]);

  if (!options.length) {
    body.append(el("div", "empty", busy ? T.calculating : (state.status === "ready" ? T.noOptions : "—")));
    return;
  }
  const all = options.map((_, i) => i);
  if (section === "passives") {
    for (const [kind, title] of [["damage", T.damage], ["defence", T.defence]]) {
      const indices = all.filter((i) => options[i].kind === kind);
      if (!indices.length) continue;
      body.append(el("div", "group-title", title));
      renderOptions(section, options, indices, SHOWN_PASSIVE, body);
    }
  } else {
    renderOptions(section, options, all, SHOWN, body);
  }

  const exp = state.explanation || {};
  if (state.status === "ready" && exp.status === "pending") {
    body.append(el("div", "explain-note", T.explainPending));
  } else if (exp.status === "unavailable" && exp.message) {
    body.append(el("div", "explain-note", exp.message));
  }
}

// ---------- page ----------

function renderHeader() {
  const c = state.character;
  document.getElementById("character").textContent = c
    ? [c.ascendancy || c.class_name, c.ascendancy ? `(${c.class_name})` : null, T.level(c.level)]
        .filter(Boolean).join(" ")
    : "—";
  const t = state.updated_at ? new Date(state.updated_at) : null;
  document.getElementById("updated").textContent =
    t && !Number.isNaN(t.getTime()) ? T.updated(t.toLocaleTimeString("th-TH")) : "";
  for (const b of document.querySelectorAll(".presets button")) {
    b.classList.toggle("active", b.dataset.preset === state.preset);
  }
  document.getElementById("preset-label").textContent = T.presets[state.preset] || state.preset || "";
  const status = T.status[state.status];
  document.getElementById("status").textContent = status === undefined ? state.status : status;

  const warnings = document.getElementById("warnings");
  warnings.replaceChildren(...(state.warnings || []).map((w) => el("div", null, w)));
  warnings.hidden = !(state.warnings || []).length;

  // Main skill and its numbers; PoB2's own warnings (text only).
  const main = (state.skills || []).find((g) => g.index === state.main_skill);
  document.getElementById("main-skill-label").textContent = main ? main.label : "—";
  const s = state.stats || {};
  const statIds = [["stat-dps", s.combined_dps], ["stat-ehp", s.total_ehp], ["stat-life", s.life],
    ["stat-es", s.energy_shield], ["stat-evasion", s.evasion]];
  for (const [id, value] of statIds) document.getElementById(id).textContent = fmtNum(value);
  const pobWarnings = document.getElementById("pob-warnings");
  const lines = Array.isArray(s.warnings) ? s.warnings : [];
  pobWarnings.replaceChildren(...lines.map((w) => el("div", null, String(w))));
  pobWarnings.hidden = !lines.length;

  const select = document.getElementById("source");
  if (state.source && [...select.options].some((o) => o.value === state.source)) {
    select.value = state.source;
  }
}

function renderSkills() {
  const list = document.getElementById("skills");
  list.replaceChildren();
  for (const g of state.skills || []) {
    const li = el("li", g.index === state.main_skill ? "main" : null);
    li.append(el("span", "name", g.label), el("span", "dps", fmtNum(g.dps)));
    li.addEventListener("click", () => post("/api/main-skill", { index: g.index }));
    list.append(li);
  }
}

function render() {
  if (!state) return;
  renderHeader();
  renderSkills();
  for (const card of document.querySelectorAll(".card")) renderCard(card);
  treeCall("setState", state);
}

// ---------- tabs ----------

// The tree tab must never break the main tab: its calls are isolated, and after a
// failed init it is left alone.
let treeOk = false;

function treeCall(name, ...args) {
  if (!treeOk && name !== "init") return;
  try {
    PassiveTree[name](...args);
    if (name === "init") treeOk = true;
  } catch (e) {
    console.error("tree", name, e);
  }
}

function showTab(name) {
  const tree = name === "tree";
  for (const b of document.querySelectorAll(".tabs button")) {
    b.classList.toggle("active", b.dataset.tab === name);
    b.setAttribute("aria-selected", String(b.dataset.tab === name));
  }
  document.getElementById("tab-main").hidden = tree;
  document.getElementById("tab-tree").hidden = !tree;
  document.body.classList.toggle("tree-mode", tree);
  treeCall("setVisible", tree);
}

// Used by the passive cards' `ดูบนต้นไม้`: switch tab and fit the view to the path.
window.showTreePath = (nodeIds) => {
  showTab("tree");
  treeCall("showPath", nodeIds);
};

async function loadBuilds() {
  try {
    const res = await fetch("/api/builds");
    const { builds } = await res.json();
    const select = document.getElementById("source");
    const options = [new Option(T.sourceCharacter, "character")]
      .concat(builds.map((name) => new Option(name, `build:${name}`)));
    select.replaceChildren(...options);
    if (state) select.value = state.source;
  } catch (e) {
    console.error("builds", e);
  }
}

function connect() {
  const ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onmessage = (ev) => {
    state = JSON.parse(ev.data);
    render();
  };
  ws.onclose = () => {
    document.getElementById("status").textContent = T.disconnected;
    setTimeout(connect, 2000);
  };
}

function init() {
  for (const b of document.querySelectorAll(".tabs button")) {
    b.addEventListener("click", () => showTab(b.dataset.tab));
  }
  for (const b of document.querySelectorAll(".presets button")) {
    b.addEventListener("click", () => post("/api/preset", { preset: b.dataset.preset }));
  }
  for (const card of document.querySelectorAll(".card")) {
    card.querySelector(".reveal").addEventListener("click", () => {
      const section = card.dataset.section;
      revealed[section] = !revealed[section];
      if (state) renderCard(card);
    });
  }
  const select = document.getElementById("source");
  select.addEventListener("focus", loadBuilds);
  treeCall("init"); // after the main tab is wired: a tree failure leaves it working
  select.addEventListener("change", () => {
    const v = select.value;
    if (v === "character") post("/api/source", { kind: "character" });
    else post("/api/source", { kind: "build", path: v.slice("build:".length) });
  });
  fetch("/api/state").then((r) => r.json()).then((s) => { if (!state) { state = s; render(); } })
    .catch((e) => console.error("state", e));
  loadBuilds();
  connect();
}

init();
