"use strict";
/* batchdl web interface: a small hash-routed page over the daemon's JSON API. */

// ------------------------------------------------------------------ helpers
const $ = (sel, el = document) => el.querySelector(sel);

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else if (k === "checked") el.checked = !!v;
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : String(kid));
  }
  return el;
}

function setText(el, text) {
  text = String(text);
  if (el.textContent !== text) el.textContent = text;
}

function human(n) {
  if (n == null) return "?";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let i = 0;
  n = Number(n);
  while (Math.abs(n) >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return i === 0 ? `${Math.round(n)} B` : `${n.toFixed(1)} ${units[i]}`;
}
const fmtSpeed = (n) => (n ? `${human(n)}/s` : "–");
function fmtEta(s) {
  if (s == null) return "–";
  s = Math.round(s);
  const hh = Math.floor(s / 3600), mm = Math.floor((s % 3600) / 60), ss = s % 60;
  return hh ? `${hh}h${String(mm).padStart(2, "0")}m` : `${mm}m${String(ss).padStart(2, "0")}s`;
}
const fmtTime = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : "–");
function fmtUptime(s) {
  s = Math.round(s || 0);
  const d = Math.floor(s / 86400), hh = Math.floor((s % 86400) / 3600), mm = Math.floor((s % 3600) / 60);
  return d ? `${d}d ${hh}h` : hh ? `${hh}h ${mm}m` : `${mm}m`;
}
function niceUrl(u) {
  try { return decodeURI(u); } catch (e) { return u; }
}
function runFrac(r) {
  if (r.status === "completed") return 1;
  return r.bytes_total ? Math.min(1, r.bytes_done / r.bytes_total) : 0;
}
function bar(frac, big) {
  const i = h("i");
  i.style.width = `${(frac * 100).toFixed(1)}%`;
  return h("div", { class: "bar" + (big ? " big" : "") + (frac >= 1 ? " done" : "") }, i);
}
function setBar(el, frac) {
  el.firstChild.style.width = `${(frac * 100).toFixed(1)}%`;
  el.classList.toggle("done", frac >= 1);
}

async function api(path, body) {
  const opts = { credentials: "same-origin", headers: { "X-Batchdl": "1" } };
  if (body !== undefined) {
    opts.method = "POST";
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  let r;
  try {
    r = await fetch(path, opts);
  } catch (e) {
    setDaemon(null);
    throw new Error("Cannot reach batchdl");
  }
  let j = null;
  try { j = await r.json(); } catch (e) { /* not JSON */ }
  if (!r.ok || !j || !j.ok) {
    const err = new Error((j && j.error) || `${r.status} ${r.statusText}`);
    err.data = j || {};
    throw err;
  }
  return j.result;
}

let toastTimer = null;
function toast(msg, bad) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "show" + (bad ? " bad" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.className = bad ? "bad" : ""; }, bad ? 5000 : 2500);
}
const fail = (e) => toast(e.message || String(e), true);

// ------------------------------------------------------------------ dialogs
function dialog({ title, body, buttons, onOpen }) {
  const dlg = $("#dialog");
  const form = $("#dialog-form");
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => {
      if (done) return;
      done = true;
      dlg.removeEventListener("cancel", onCancel);
      if (dlg.open) dlg.close();
      resolve(v);
    };
    const onCancel = (ev) => { ev.preventDefault(); finish(null); };
    const foot = h("div", { class: "dlg-foot" });
    for (const b of buttons) {
      foot.append(h("button", {
        type: b.submit ? "submit" : "button",
        class: (b.primary ? "primary" : "") + (b.danger ? " danger" : ""),
        onclick: async (ev) => {
          ev.preventDefault();
          if (b.action) {
            const v = await b.action();
            if (v === undefined) return; // keep the dialog open
            finish(v);
          } else finish(b.value === undefined ? null : b.value);
        },
      }, b.label));
    }
    form.replaceChildren(h("div", { class: "dlg-body" }, h("h2", {}, title), body), foot);
    form.onsubmit = (ev) => {
      ev.preventDefault();
      const sub = foot.querySelector("button[type=submit]");
      if (sub) sub.click();
    };
    dlg.addEventListener("cancel", onCancel);
    dlg.showModal();
    if (onOpen) onOpen(form);
    else { const f = form.querySelector("input, textarea, select, button.primary"); if (f) f.focus(); }
  });
}

function confirmDialog(title, text, okLabel, danger, check) {
  const box = check ? h("input", { type: "checkbox", checked: check.checked }) : null;
  const body = h("div", {}, h("p", {}, text),
    check ? h("label", { class: "check" }, box, check.label) : null);
  return dialog({
    title, body,
    buttons: [
      { label: "Cancel", value: null },
      { label: okLabel || "OK", primary: !danger, danger, submit: true, action: () => ({ ok: true, checked: box ? box.checked : false }) },
    ],
  });
}

function promptDialog(title, label, value, opts = {}) {
  const input = opts.multiline
    ? h("textarea", { rows: 10, placeholder: opts.placeholder || "" })
    : h("input", { type: opts.type || "text", placeholder: opts.placeholder || "" });
  input.value = value == null ? "" : value;
  const err = h("div", { class: "err" });
  const body = h("div", {}, h("label", { class: "field" }, h("span", {}, label), input,
    opts.help ? h("div", { class: "help" }, opts.help) : null, err));
  return dialog({
    title, body,
    buttons: [
      { label: "Cancel", value: null },
      {
        label: opts.ok || "OK", primary: true, submit: !opts.multiline, action: async () => {
          if (!opts.validate) return input.value;
          try {
            await opts.validate(input.value);
            return input.value;
          } catch (e) {
            err.textContent = e.message;
            return undefined;
          }
        },
      },
    ],
  });
}

async function browseDialog(start) {
  let cur = null;
  const pathEl = h("div", { class: "dirpath" });
  const list = h("div", { class: "dirs" });
  const err = h("div", { class: "err" });
  const note = h("div", { class: "dirnote", hidden: true });
  const saved = h("div", { class: "jump", hidden: true });
  const upBtn = h("button", { type: "button", class: "small", onclick: () => cur && cur.parent != null && load(cur.parent) }, "↑ Up");
  const newBtn = h("button", {
    type: "button", class: "small", onclick: async () => {
      if (!cur || !cur.path) return;
      const name = window.prompt("New folder name");
      if (!name) return;
      try { const r = await api("/api/mkdir", { path: cur.path, name }); load(r.path); } catch (e) { err.textContent = e.message; }
    },
  }, "+ New folder");
  async function load(path) {
    err.textContent = "";
    try {
      cur = await api("/api/browse?path=" + encodeURIComponent(path || ""));
    } catch (e) { err.textContent = e.message; return; }
    setText(pathEl, cur.drives ? "Drives" : cur.path + (cur.writable ? "" : "  (read-only)"));
    upBtn.disabled = cur.parent == null;
    newBtn.disabled = !cur.path;
    const sep = cur.sep || "/";
    list.replaceChildren(...(cur.dirs.length ? cur.dirs.map((d) => h("button", {
      type: "button", onclick: () => load(cur.drives ? d : (cur.path.endsWith(sep) ? cur.path + d : cur.path + sep + d)),
    }, "📁 ", d)) : [h("div", { class: "help pad" }, "No subfolders")]));
    const sv = cur.saved || [];
    saved.hidden = !sv.length;
    saved.replaceChildren(h("span", {}, "Saved folders:"),
      ...sv.map((p) => h("button", { type: "button", class: "small" + (p.path === cur.path ? " on" : ""), title: p.path, onclick: () => load(p.path) }, p.name)));
    note.hidden = !cur.container;
    if (cur.container) {
      const mapped = cur.mapped || [];
      note.replaceChildren(
        h("p", {}, "batchdl runs in Docker, so it only sees folders mapped into the container. " +
          "To save somewhere else, add a path to the container (on Unraid: Docker → batchdl → Edit → Add another Path) " +
          "and it will show up here."),
        mapped.length
          ? h("div", { class: "jump" }, h("span", {}, "Mapped folders:"),
            mapped.map((m) => h("button", { type: "button", class: "small" + (m === cur.path ? " on" : ""), onclick: () => load(m) }, m)))
          : null);
    }
  }
  const body = h("div", {}, note, saved, pathEl, list, h("div", { class: "btns" }, upBtn, newBtn), err);
  load(start || "");
  return dialog({
    title: "Choose a folder", body,
    buttons: [
      { label: "Cancel", value: null },
      { label: "Use this folder", primary: true, action: () => (cur && cur.path ? cur.path : undefined) },
    ],
    onOpen: () => {},
  });
}

// ------------------------------------------------------------------ header / polling
let lastStatus = null;
function setDaemon(st) {
  const box = $("#daemon");
  box.classList.toggle("ok", !!st);
  box.classList.toggle("down", !st);
  if (!st) { setText($("#daemon-text"), "not reachable"); return; }
  const parts = [st.active ? `${st.active} downloading · ${fmtSpeed(st.speed)}` : "idle"];
  setText($("#daemon-text"), parts.join(""));
  box.title = `batchdl ${st.version} · up ${fmtUptime(st.uptime)}`;
}

let view = null;      // current view object: {refresh(), interval}
let pollTimer = null;
let ticking = false, again = false;
async function tick() {
  if (ticking) { again = true; return; }
  ticking = true;
  clearTimeout(pollTimer);
  if (document.visibilityState !== "hidden") {
    try {
      lastStatus = await api("/api/status?which=active");
      setDaemon(lastStatus);
    } catch (e) { /* header shows it */ }
    if (view && view.refresh) {
      try { await view.refresh(); } catch (e) { if (view && view.onError) view.onError(e); }
    }
  }
  ticking = false;
  if (again) { again = false; return tick(); }
  pollTimer = setTimeout(tick, (view && view.interval) || 1500);
}

// ------------------------------------------------------------------ views
function runActions(r, after) {
  const id = r.id;
  const cmd = async (c, extra) => {
    try { await api("/api/cmd", Object.assign({ cmd: c, run_id: id }, extra || {})); if (after) after(); tick(); } catch (e) { fail(e); }
  };
  const b = [];
  if (r.status === "running") b.push(h("button", { class: "small", onclick: (ev) => { ev.stopPropagation(); cmd("pause_run"); } }, "Pause"));
  if (r.status === "paused") b.push(h("button", { class: "small", onclick: (ev) => { ev.stopPropagation(); cmd("resume_run"); } }, "Resume"));
  if (r.status === "draft") b.push(h("button", { class: "small primary", onclick: (ev) => { ev.stopPropagation(); cmd("resume_run"); } }, "Start"));
  return b;
}

function runsView(which) {
  const main = $("#main");
  const history = which === "history";
  const tbody = h("tbody");
  const totals = h("div", { class: "totals" });
  const table = h("table", {},
    h("thead", {}, h("tr", {},
      h("th", { class: "num hide-sm" }, "#"), h("th", {}, "Name"), h("th", {}, "Status"),
      h("th", {}, "Progress"), h("th", { class: "num hide-sm" }, "Size"),
      history ? h("th", { class: "num hide-sm" }, "Finished") : [h("th", { class: "num" }, "Speed"), h("th", { class: "num hide-sm" }, "ETA")],
      h("th", { class: "num hide-sm" }, "Files"), h("th", {}, ""))),
    tbody);
  const panel = h("div", { class: "panel scroll-x" }, table);
  const empty = h("div", { class: "panel empty" },
    h("p", {}, history ? "No finished runs yet." : "No active runs."),
    history ? null : h("a", { class: "btn", href: "#/new" }, "Start a new batch"));
  main.replaceChildren(
    h("div", { class: "head" }, h("h1", {}, history ? "History" : "Active runs"),
      history ? null : h("a", { class: "btn", href: "#/new" }, "+ New batch")),
    panel, empty, totals);
  const rows = new Map();

  function makeRow(r) {
    const c = {
      id: h("td", { class: "num hide-sm" }), name: h("td", { class: "name" }), status: h("td"),
      prog: h("td", { class: "prog" }), size: h("td", { class: "num hide-sm" }),
      speed: h("td", { class: "num" }), eta: h("td", { class: "num hide-sm" }), fin: h("td", { class: "num hide-sm" }),
      files: h("td", { class: "num hide-sm" }), act: h("td", { class: "num" }),
    };
    const link = h("a", { href: `#/run/${r.id}` });
    c.name.append(link);
    const badge = h("span", { class: "badge" });
    c.status.append(badge);
    const b = bar(0), pct = h("span", { class: "pct" });
    c.prog.append(h("div", { class: "prog-line" }, b, pct));
    const tr = h("tr", { class: "link", onclick: () => { location.hash = `#/run/${r.id}`; } },
      c.id, c.name, c.status, c.prog, c.size, history ? c.fin : [c.speed, c.eta], c.files, c.act);
    let actKey = "";
    return {
      tr,
      update(r) {
        setText(c.id, r.id);
        setText(link, r.name);
        setText(badge, r.status);
        badge.className = "badge " + r.status;
        const f = runFrac(r);
        setBar(b, f);
        setText(pct, `${(f * 100).toFixed(1)}%`);
        setText(c.size, `${human(r.bytes_done)} / ${human(r.bytes_total)}${r.sizes_unknown ? "+" : ""}`);
        setText(c.speed, fmtSpeed(r.speed));
        setText(c.eta, fmtEta(r.eta));
        setText(c.fin, fmtTime(r.finished));
        setText(c.files, `${r.files_done}/${r.files_total}` + (r.files_failed ? ` · ${r.files_failed} failed` : ""));
        const key = r.status;
        if (key !== actKey) {
          actKey = key;
          c.act.replaceChildren(...(history ? [h("button", {
            class: "small danger", onclick: (ev) => { ev.stopPropagation(); deleteRun(r, () => tick()); },
          }, "Delete")] : runActions(r)));
        }
      },
    };
  }

  return {
    interval: history ? 4000 : 1000,
    async refresh() {
      const st = history ? await api("/api/status?which=history") : lastStatus;
      if (!st) return;
      const runs = history ? st.runs.slice().reverse() : st.runs;
      panel.hidden = !runs.length;
      empty.hidden = !!runs.length;
      const seen = new Set();
      runs.forEach((r, i) => {
        seen.add(r.id);
        let row = rows.get(r.id);
        if (!row) { row = makeRow(r); rows.set(r.id, row); }
        row.update(r);
        if (tbody.children[i] !== row.tr) tbody.insertBefore(row.tr, tbody.children[i] || null);
      });
      for (const [id, row] of rows) if (!seen.has(id)) { row.tr.remove(); rows.delete(id); }
      if (!history) {
        const cd = Object.entries(st.cooldowns || {});
        setText(totals, `Total ${fmtSpeed(st.speed)}, ${st.active} of ${st.workers} download slots in use` +
          (cd.length ? ` · cooling down after 429: ${cd.map(([host, s]) => `${host} ${s}s`).join(", ")}` : ""));
      } else setText(totals, "");
    },
  };
}

async function deleteRun(r, after) {
  const res = await confirmDialog(`Delete run #${r.id}?`,
    `“${r.name}” is removed from batchdl. Downloaded files stay on disk.`, "Delete", true,
    { label: "Also delete partial downloads (.part files)", checked: true });
  if (!res) return;
  try {
    await api("/api/cmd", { cmd: "delete_run", run_id: r.id, delete_parts: res.checked });
    toast("Run deleted");
    if (after) after();
  } catch (e) { fail(e); }
}

async function addUrlsDialog(runId) {
  const v = await promptDialog("Add URLs", "One URL per line. Folders (ending in /) are downloaded recursively.", "", {
    multiline: true, ok: "Add", placeholder: "https://mirror.example.org/pub/folder/",
    validate: async (text) => {
      const r = await api("/api/add_urls", { run_id: runId, text });
      toast(`Added ${r.added} URL(s)` + (r.bad.length ? `, skipped ${r.bad.length} invalid line(s)` : ""));
    },
  });
  if (v != null) tick();
}

const FILE_ICON = { done: "✓", skipped: "✓", failed: "✕", paused: "‖", active: "↓", queued: "…" };

function runView(id) {
  const main = $("#main");
  const collapsed = new Set();
  let hideDone = localStorage.getItem("batchdl.hideDone") === "1";
  let data = null;

  const title = h("h1", {}, `Run #${id}`);
  const badge = h("span", { class: "badge" });
  const actions = h("div", { class: "btns" });
  const outdir = h("div", { class: "outdir" });
  const bigbar = bar(0, true);
  const stat = (label) => { const b = h("b"); return [b, h("div", { class: "stat" }, b, h("span", {}, label))]; };
  const [sDone, sDoneEl] = stat("Downloaded");
  const [sPct, sPctEl] = stat("Progress");
  const [sSpeed, sSpeedEl] = stat("Speed");
  const [sEta, sEtaEl] = stat("Time left");
  const [sFiles, sFilesEl] = stat("Files");
  const [sConc, sConcEl] = stat("Concurrency");
  const notes = h("div", { class: "notes" });
  const sourcesEl = h("div");
  const hideBox = h("input", { type: "checkbox", checked: hideDone, onchange: () => { hideDone = hideBox.checked; localStorage.setItem("batchdl.hideDone", hideDone ? "1" : "0"); render(); } });

  main.replaceChildren(
    h("div", { class: "head" }, h("a", { class: "btn", href: "#/runs", title: "Back to active runs" }, "←"), title, badge, actions),
    h("div", { class: "panel pad" }, bigbar, h("div", { class: "stats" }, sDoneEl, sPctEl, sSpeedEl, sEtaEl, sFilesEl, sConcEl), notes, outdir),
    h("div", { class: "panel" },
      h("div", { class: "toolbar" }, h("h2", { class: "grow" }, "Files"),
        h("label", { class: "check" }, hideBox, "Hide finished"),
        h("button", { class: "small", onclick: () => { if (!data) return; data.sources.forEach((s) => collapsed.add(s.id)); render(); } }, "Collapse all"),
        h("button", { class: "small", onclick: () => { collapsed.clear(); render(); } }, "Expand all")),
      sourcesEl));

  const cmd = async (c, extra, msg) => {
    try { await api("/api/cmd", Object.assign({ cmd: c }, extra)); if (msg) toast(msg); tick(); } catch (e) { fail(e); }
  };

  let actKey = "";
  function renderActions(r) {
    const key = `${r.status}|${r.files_failed > 0}`;
    if (key === actKey) return;
    actKey = key;
    const b = [];
    const live = ["running", "paused", "draft"].includes(r.status);
    if (r.status === "running") b.push(h("button", { onclick: () => cmd("pause_run", { run_id: id }) }, "Pause"));
    if (r.status === "paused") b.push(h("button", { class: "primary", onclick: () => cmd("resume_run", { run_id: id }) }, "Resume"));
    if (r.status === "draft") b.push(h("button", { class: "primary", onclick: () => cmd("resume_run", { run_id: id }) }, "Start"));
    if (r.status !== "cancelled") b.push(h("button", { onclick: () => addUrlsDialog(id) }, "Add URLs"));
    if (r.files_failed) b.push(h("button", { onclick: () => cmd("retry_failed", { run_id: id }, "Retrying failed files") }, "Retry failed"));
    b.push(h("button", {
      onclick: async () => {
        const v = await promptDialog("Concurrency for this run", "Files from this run downloading at once. Leave empty for automatic (the global setting).",
          data.run.concurrency || "", { type: "number" });
        if (v != null) cmd("set_run_concurrency", { run_id: id, value: v ? Number(v) : null });
      },
    }, "Concurrency"));
    b.push(h("button", {
      onclick: async () => {
        const v = await promptDialog("Rename run", "Name", data.run.name);
        if (v != null) cmd("rename_run", { run_id: id, name: v });
      },
    }, "Rename"));
    b.push(h("a", { class: "btn", href: `#/log?run=${id}` }, "Log"));
    if (live) b.push(h("button", {
      class: "danger", onclick: async () => {
        const ok = await confirmDialog("Cancel this run?", "Active downloads stop and the run is moved to History. Finished files are kept.", "Cancel run", true);
        if (ok) cmd("cancel_run", { run_id: id }, "Run cancelled");
      },
    }, "Cancel run"));
    else b.push(h("button", { class: "danger", onclick: () => deleteRun(data.run, () => { location.hash = "#/history"; }) }, "Delete"));
    actions.replaceChildren(...b);
  }

  const srcEls = new Map();
  function makeSource(s) {
    const caret = h("span", { class: "caret" }, "▾");
    const url = h("span", { class: "src-url" });
    const state = h("span", { class: "src-state" });
    const rm = h("button", {
      class: "icon danger", title: "Remove this URL from the run", onclick: async (ev) => {
        ev.stopPropagation();
        const ok = await confirmDialog("Remove this URL?", niceUrl(s.url) + " and its unfinished files are removed from the run. Finished files stay on disk.", "Remove", true);
        if (ok) cmd("remove_source", { source_id: s.id }, "Removed");
      },
    }, "✕");
    const head = h("div", {
      class: "src-head", tabindex: "0", role: "button",
      onclick: () => { collapsed.has(s.id) ? collapsed.delete(s.id) : collapsed.add(s.id); render(); },
      onkeydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); head.click(); } },
    }, caret, h("span", { class: "badge" }, s.kind), url, state, rm);
    const files = h("div", { class: "files" });
    const el = h("div", { class: "source" }, head, files);
    return { el, url, state, files, rows: new Map() };
  }

  function makeFile(f) {
    const ico = h("span", { class: "ico" });
    const name = h("bdi");
    const fname = h("div", { class: "fname" }, name);
    const b = bar(0);
    const fprog = h("div", { class: "fprog" });
    const fsize = h("div", { class: "fsize" });
    const fspeed = h("div", { class: "fspeed" });
    const toggle = h("button", { class: "icon", onclick: () => cmd("toggle_file", { file_id: f.id }) });
    const rm = h("button", {
      class: "icon danger", title: "Remove file from the run", onclick: async () => {
        const ok = await confirmDialog("Remove this file?", f.rel_path + " is removed from the run" + (f.status === "done" ? ". The downloaded file stays on disk." : "."), "Remove", true);
        if (ok) cmd("remove_file", { file_id: f.id }, "Removed");
      },
    }, "✕");
    const acts = h("div", { class: "factions" }, toggle, rm);
    const err = h("div", { class: "ferr" });
    const el = h("div", { class: "file" }, ico, fname, fprog, fsize, fspeed, acts, err);
    let progMode = "";
    return {
      el,
      update(f) {
        el.className = "file " + f.status;
        setText(ico, FILE_ICON[f.status] || "");
        setText(name, f.rel_path);
        fname.title = f.rel_path;
        const frac = f.size ? Math.min(1, f.bytes_done / f.size) : 0;
        const mode = f.status === "active" ? "bar" : "text";
        if (mode !== progMode) { progMode = mode; fprog.replaceChildren(mode === "bar" ? b : h("span", { class: "fstate" })); }
        if (mode === "bar") { setBar(b, frac); fprog.title = `${(frac * 100).toFixed(1)}%`; }
        else setText(fprog.firstChild, f.status === "done" ? "done" : f.status === "skipped" ? "already existed" :
          `${f.status}${frac > 0 && frac < 1 ? ` · ${(frac * 100).toFixed(0)}%` : ""}`);
        setText(fsize, human(f.size));
        setText(fspeed, f.status === "active" ? fmtSpeed(f.speed) : "");
        const canToggle = ["active", "queued", "paused", "failed"].includes(f.status);
        toggle.hidden = !canToggle;
        setText(toggle, f.status === "paused" || f.status === "failed" ? "▶" : "‖");
        toggle.title = f.status === "paused" ? "Resume" : f.status === "failed" ? "Retry" : "Pause";
        const showErr = f.error && ["failed", "queued", "paused"].includes(f.status);
        err.hidden = !showErr;
        setText(err, showErr ? f.error : "");
      },
    };
  }

  function render() {
    if (!data) return;
    const r = data.run;
    setText(title, r.name);
    document.title = `${r.name} · batchdl`;
    setText(badge, r.status);
    badge.className = "badge " + r.status;
    renderActions(r);
    setText(outdir, `Saving to ${r.output_dir}`);
    const f = runFrac(r);
    setBar(bigbar, f);
    setText(sDone, `${human(r.bytes_done)} / ${human(r.bytes_total)}${r.sizes_unknown ? "+" : ""}`);
    setText(sPct, `${(f * 100).toFixed(1)}%`);
    setText(sSpeed, fmtSpeed(r.speed));
    setText(sEta, fmtEta(r.eta));
    setText(sFiles, `${r.files_done} / ${r.files_total}`);
    setText(sConc, r.concurrency || "auto");
    const n = [];
    if (r.files_failed) n.push(["bad", `${r.files_failed} failed – use Retry failed`]);
    if (r.sources_pending) n.push(["accent", "Listing folders…"]);
    if (r.sizes_unknown) n.push(["", `${r.sizes_unknown} file size(s) not known yet`]);
    if (r.sources_error) n.push(["bad", `${r.sources_error} URL(s) could not be listed`]);
    if (r.low_space) n.push(["bad", "Not enough free disk space for the rest"]);
    if (r.note && r.status === "paused") n.push(["warn", r.note]);
    const nk = JSON.stringify(n);
    if (notes.dataset.k !== nk) { notes.dataset.k = nk; notes.replaceChildren(...n.map(([c, t]) => h("span", { class: "note " + c }, t))); }

    const byS = new Map();
    for (const fl of data.files) {
      if (fl.status === "removed") continue;
      if (!byS.has(fl.source_id)) byS.set(fl.source_id, []);
      byS.get(fl.source_id).push(fl);
    }
    const seen = new Set();
    let i = 0;
    for (const s of data.sources) {
      if (s.status === "removed") continue;
      seen.add(s.id);
      let se = srcEls.get(s.id);
      if (!se) { se = makeSource(s); srcEls.set(s.id, se); }
      if (sourcesEl.children[i] !== se.el) sourcesEl.insertBefore(se.el, sourcesEl.children[i] || null);
      i++;
      const fl = byS.get(s.id) || [];
      const done = fl.filter((x) => x.status === "done" || x.status === "skipped").length;
      setText(se.url, niceUrl(s.url));
      setText(se.state, { pending: "waiting to list", listing: "listing…", listed: `${done}/${fl.length} files`, error: `error: ${s.error || ""}` }[s.status] || s.status);
      se.el.classList.toggle("closed", collapsed.has(s.id));
      if (collapsed.has(s.id)) continue;
      const fseen = new Set();
      let j = 0;
      for (const x of fl) {
        if (hideDone && (x.status === "done" || x.status === "skipped")) continue;
        fseen.add(x.id);
        let fe = se.rows.get(x.id);
        if (!fe) { fe = makeFile(x); se.rows.set(x.id, fe); }
        fe.update(x);
        if (se.files.children[j] !== fe.el) se.files.insertBefore(fe.el, se.files.children[j] || null);
        j++;
      }
      for (const [fid, fe] of se.rows) if (!fseen.has(fid)) { fe.el.remove(); se.rows.delete(fid); }
    }
    for (const [sid, se] of srcEls) if (!seen.has(sid)) { se.el.remove(); srcEls.delete(sid); }
    if (!sourcesEl.children.length) sourcesEl.replaceChildren(h("div", { class: "empty" }, "No URLs in this run."));
  }

  return {
    interval: 1000,
    async refresh() {
      try {
        data = await api(`/api/run/${id}`);
      } catch (e) {
        if (/No run/.test(e.message)) { main.replaceChildren(h("div", { class: "panel empty" }, h("p", {}, `Run #${id} no longer exists.`), h("a", { class: "btn", href: "#/runs" }, "Back to active runs"))); view = null; return; }
        throw e;
      }
      render();
    },
  };
}

function newView() {
  const main = $("#main");
  const text = h("textarea", {
    rows: 14, spellcheck: "false", autofocus: true,
    placeholder: "# One URL per line. Lines starting with # are ignored.\nhttps://mirror.example.org/pub/movies/Some Film (2020)/\nhttps://mirror.example.org/pub/iso/debian-13.iso",
  });
  text.value = sessionStorage.getItem("batchdl.draft") || "";
  const check = h("div", { class: "help" });
  const badList = h("ul", { class: "bad-lines" });
  const name = h("input", { type: "text", placeholder: "Defaults to the first URL's name" });
  const out = h("input", { type: "text", placeholder: "/downloads" });
  const chips = folderChips(out, []);
  const start = h("input", { type: "checkbox", checked: true });
  const fileIn = h("input", { type: "file", accept: ".txt,text/plain", hidden: true });
  const submit = h("button", { type: "submit", class: "primary" }, "Start download");
  start.onchange = () => setText(submit, start.checked ? "Start download" : "Save as draft");

  fileIn.onchange = async () => {
    const f = fileIn.files[0];
    if (!f) return;
    const t = await f.text();
    text.value = (text.value.trim() ? text.value.replace(/\s*$/, "\n") : "") + t;
    fileIn.value = "";
    onInput();
  };
  let timer = null;
  async function onInput() {
    sessionStorage.setItem("batchdl.draft", text.value);
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (!text.value.trim()) { setText(check, "Paste file or folder URLs above."); badList.replaceChildren(); return; }
      try {
        const r = await api("/api/check_urls", { text: text.value });
        const folders = r.urls.filter((u) => u.endsWith("/")).length;
        setText(check, `${r.urls.length} URL(s): ${folders} folder(s), ${r.urls.length - folders} file(s)` + (r.bad.length ? ` · ${r.bad.length} line(s) are not valid URLs and will be skipped:` : ""));
        badList.replaceChildren(...r.bad.slice(0, 20).map((b) => h("li", {}, b)));
      } catch (e) { /* ignore while typing */ }
    }, 300);
  }
  text.addEventListener("input", onInput);
  onInput();

  const form = h("form", {
    class: "grid2", onsubmit: async (ev) => {
      ev.preventDefault();
      submit.disabled = true;
      try {
        const r = await api("/api/runs", { text: text.value, name: name.value, output_dir: out.value, start: start.checked });
        sessionStorage.removeItem("batchdl.draft");
        toast(`Run #${r.run_id} created with ${r.urls} URL(s)` + (r.bad.length ? `, ${r.bad.length} line(s) skipped` : ""));
        location.hash = `#/run/${r.run_id}`;
      } catch (e) { fail(e); } finally { submit.disabled = false; }
    },
  },
  h("div", { class: "panel pad" },
    h("label", { class: "field" }, h("span", {}, "URLs"), text, check, badList),
    h("div", { class: "btns" }, h("button", { type: "button", onclick: () => fileIn.click() }, "Load from a text file…"), fileIn)),
  h("div", { class: "panel pad" },
    h("label", { class: "field" }, h("span", {}, "Name"), name),
    h("label", { class: "field" }, h("span", {}, "Save to"),
      h("div", { class: "row" }, out, h("button", { type: "button", onclick: async () => { const p = await browseDialog(out.value); if (p) { out.value = p; out.dispatchEvent(new Event("input")); } } }, "Browse…")),
      chips.el,
      h("div", { class: "help" }, "Folder URLs are saved in a subfolder named after the folder, e.g. Save to/Show Name/Season 1/…")),
    h("label", { class: "check field" }, start, "Start downloading now"),
    h("div", { class: "btns" }, submit),
    h("div", { class: "help" }, "Files download in the order listed. A run keeps going in the background; you can close this page.")));

  main.replaceChildren(h("div", { class: "head" }, h("h1", {}, "New batch")), form);
  api("/api/config").then((c) => {
    if (!out.value) out.value = c.output_dir || "";
    chips.render(c.presets.folders);
  }).catch(() => {});
  text.focus();
  return {};
}

// ------------------------------------------------------------------ theme
const ACCENT_NAMES = { cyan: "Cyan", blue: "Blue", green: "Green", purple: "Purple", pink: "Pink", orange: "Orange" };
function applyTheme(theme, accent) {
  const root = document.documentElement;
  if (theme === "light" || theme === "dark") root.dataset.theme = theme; else delete root.dataset.theme;
  if (accent && accent !== "cyan") root.dataset.accent = accent; else delete root.dataset.accent;
  try { localStorage.setItem("batchdl.theme", JSON.stringify({ theme, accent })); } catch (e) { /* ignore */ }
}

// ------------------------------------------------------------------ presets
const baseName = (p) => (p || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop() || p;

async function saveFolderPreset(path, presets) {
  if (!path) { toast("Choose a folder first", true); return null; }
  const existing = presets.find((p) => p.path === path);
  const name = await promptDialog("Save folder", "Name", existing ? existing.name : baseName(path),
    { ok: "Save", help: path });
  if (name == null) return null;
  const clash = presets.find((p) => p.name.toLowerCase() === name.trim().toLowerCase() && p.path !== path);
  if (clash) {
    const ok = await confirmDialog("Replace saved folder?", `“${clash.name}” points to ${clash.path}. Replace it with ${path}?`, "Replace");
    if (!ok) return null;
  }
  try {
    const c = await api("/api/presets", { kind: "folders", action: "save", name, path });
    toast(`Saved “${name.trim()}”`);
    return c;
  } catch (e) { fail(e); return null; }
}

// Chips for the saved folders, used on the New batch page.
function folderChips(input, presets, onChange) {
  const box = h("div", { class: "chips" });
  function render(list) {
    presets = list;
    const cur = input.value.trim();
    box.replaceChildren(
      ...presets.map((p) => h("button", {
        type: "button", class: "chip" + (p.path === cur ? " on" : ""), title: p.path,
        onclick: () => { input.value = p.path; render(presets); },
      }, p.name)),
      ...(presets.some((p) => p.path === cur) || !cur ? [] : [h("button", {
          type: "button", class: "chip add", title: "Save this folder for next time",
          onclick: async () => { const c = await saveFolderPreset(cur, presets); if (c) { render(c.presets.folders); if (onChange) onChange(c); } },
        }, "+ Save folder")]));
  }
  input.addEventListener("input", () => render(presets));
  render(presets);
  return { el: box, render };
}

function settingsView() {
  const main = $("#main");
  const inputs = new Map();
  const errs = new Map();
  const saveBtn = h("button", { class: "primary" }, "Save settings");
  const status = h("span", { class: "sub" });
  let cfg = null;

  function fieldEl(f) {
    let input;
    const err = h("div", { class: "err" });
    errs.set(f.key, err);
    if (f.type === "bool") {
      input = h("input", { type: "checkbox", checked: f.value });
      inputs.set(f.key, () => input.checked);
      return h("div", { class: "field" }, h("label", { class: "check" }, input, f.label), h("div", { class: "help" }, f.help), err);
    }
    if (f.type === "choice") {
      input = h("select", {}, f.options.map((o) => h("option", { value: o }, o)));
      input.value = f.value;
    } else if (f.type === "headers") {
      input = h("textarea", { rows: 3, class: "short", placeholder: "Name: value (one per line)" });
      input.value = f.value;
    } else if (f.type === "secret") {
      input = h("input", { type: "password", autocomplete: "new-password", placeholder: f.set ? "•••••••• (saved – type to replace)" : "(not set)" });
      const clear = h("input", { type: "checkbox" });
      inputs.set(f.key, () => (clear.checked ? { clear: true } : input.value ? { value: input.value } : null));
      return h("label", { class: "field" }, h("span", {}, f.label), input,
        f.set ? h("label", { class: "check help" }, clear, "Clear the saved password") : null,
        h("div", { class: "help" }, f.help), err);
    } else if (f.type === "int" || f.type === "float") {
      input = h("input", { type: "number", min: "0", step: f.type === "int" ? "1" : "any" });
      input.value = f.value;
    } else {
      input = h("input", { type: "text" });
      input.value = f.value == null ? "" : f.value;
    }
    inputs.set(f.key, () => input.value);
    return h("label", { class: "field" }, h("span", {}, f.label), input, h("div", { class: "help" }, f.help), err);
  }

  function showErrors(e) {
    const es = (e.data && e.data.errors) || {};
    for (const [k, m] of Object.entries(es)) if (errs.get(k)) errs.get(k).textContent = m;
  }

  // Appearance: saved right away, for every browser that opens this batchdl.
  function appearancePanel(a) {
    const themeBtns = a.themes.map((t) => h("button", {
      type: "button", class: "seg" + (t === a.theme ? " on" : ""),
      onclick: () => setAppearance({ web_theme: t }),
    }, { auto: "Auto", light: "Light", dark: "Dark" }[t] || t));
    const swatches = a.accents.map((c) => h("button", {
      type: "button", class: "swatch" + (c === a.accent ? " on" : ""), "data-c": c,
      title: ACCENT_NAMES[c] || c, "aria-label": ACCENT_NAMES[c] || c,
      onclick: () => setAppearance({ web_accent: c }),
    }));
    return h("div", { class: "panel pad" }, h("h2", {}, "Appearance"),
      h("div", { class: "appearance" },
        h("div", { class: "field" }, h("span", { class: "lbl" }, "Theme"), h("div", { class: "segs" }, themeBtns),
          h("div", { class: "help" }, "Auto follows your device's light or dark setting.")),
        h("div", { class: "field" }, h("span", { class: "lbl" }, "Accent color"), h("div", { class: "swatches" }, swatches))),
      h("div", { class: "help" }, "Saved in batchdl's settings, so every browser and phone you use gets the same look."));
  }
  async function setAppearance(values) {
    try {
      const c = await api("/api/config", { values });
      applyTheme(c.appearance.theme, c.appearance.accent);
      cfg.appearance = c.appearance;
      $("#appearance-slot").replaceChildren(appearancePanel(c.appearance));
    } catch (e) { fail(e); }
  }

  // Output folders: the default, plus saved folders.
  function foldersPanel(c) {
    const out = h("input", { type: "text", placeholder: "(not set)" });
    out.value = c.output_dir || "";
    inputs.set("output_dir", () => out.value);
    const outErr = h("div", { class: "err" });
    errs.set("output_dir", outErr);
    const list = h("div", { class: "presets-list" });
    function renderList(folders) {
      cfg.presets.folders = folders;
      list.replaceChildren(...(folders.length ? folders.map((p) => h("div", { class: "preset-row" },
        h("div", { class: "grow" }, h("div", { class: "pname" }, p.name, p.path === c.output_dir ? h("span", { class: "badge small" }, "default") : null),
          h("div", { class: "ppath mono" }, p.path)),
        h("div", { class: "btns" },
          h("button", { type: "button", class: "small", onclick: () => { out.value = p.path; toast("Click Save settings to make it the default"); } }, "Use as default"),
          h("button", { type: "button", class: "small", onclick: () => renamePreset("folders", p.name) }, "Rename"),
          h("button", { type: "button", class: "small danger", onclick: () => deletePreset("folders", p.name) }, "Delete"))))
        : [h("div", { class: "help" }, "No saved folders yet. Saved folders show up as one-click choices on the New batch page.")]));
    }
    renderList(c.presets.folders);
    const addBtn = h("button", {
      type: "button", onclick: async () => {
        const p = await browseDialog(out.value);
        if (!p) return;
        const r = await saveFolderPreset(p, cfg.presets.folders);
        if (r) renderList(r.presets.folders);
      },
    }, "+ Add a folder…");
    foldersPanel.renderList = renderList;
    return h("div", { class: "panel pad" }, h("h2", {}, "Output folders"),
      h("label", { class: "field" }, h("span", {}, "Default output folder"),
        h("div", { class: "row" }, out, h("button", { type: "button", onclick: async () => { const p = await browseDialog(out.value); if (p) out.value = p; } }, "Browse…")),
        h("div", { class: "help" }, "Where new batches are saved unless you pick another folder."), outErr),
      h("div", { class: "field" }, h("span", { class: "lbl" }, "Saved folders"), list, h("div", { class: "btns" }, addBtn)));
  }

  // Preset bar for the Download or Connection and disk panel.
  function presetBar(group, fields) {
    const sel = h("select", { "aria-label": "Preset" });
    const applyBtn = h("button", { type: "button", class: "small" }, "Apply");
    const renameBtn = h("button", { type: "button", class: "small" }, "Rename");
    const delBtn = h("button", { type: "button", class: "small danger" }, "Delete");
    const saveAs = h("button", { type: "button", class: "small" }, "Save as preset…");
    const note = h("div", { class: "help" });
    const bar = h("div", { class: "preset-bar" }, h("div", { class: "row" }, sel, applyBtn, renameBtn, delBtn, saveAs), note);
    function render() {
      const list = cfg.presets[group];
      const active = cfg.active[group];
      const keep = sel.value;
      sel.replaceChildren(h("option", { value: "" }, list.length ? "Choose a preset…" : "No presets yet"),
        ...list.map((p) => h("option", { value: p.name }, p.name + (p.name === active ? "  ✓" : ""))));
      sel.value = list.some((p) => p.name === keep) ? keep : (active || "");
      sel.disabled = !list.length;
      const none = !sel.value;
      applyBtn.disabled = none || sel.value === active;
      renameBtn.disabled = none; delBtn.disabled = none;
      setText(note, active ? `These settings match the preset “${active}”.` : list.length ? "The saved settings don't match any preset." : "Save these settings as a preset to switch back to them later.");
    }
    sel.onchange = render;
    applyBtn.onclick = async () => {
      const name = sel.value;
      const ok = await confirmDialog(`Apply “${name}”?`, "This replaces the saved settings in this section. Unsaved changes on this page are lost.", "Apply");
      if (!ok) return;
      try { await api("/api/presets", { kind: group, action: "apply", name }); toast(`Applied “${name}”`); await load(); } catch (e) { fail(e); }
    };
    renameBtn.onclick = () => renamePreset(group, sel.value);
    delBtn.onclick = () => deletePreset(group, sel.value);
    saveAs.onclick = async () => {
      const name = await promptDialog("Save as preset", "Preset name", sel.value || "", {
        ok: "Save", help: "Saves the values shown in this section, including changes you haven't saved yet.",
      });
      if (name == null) return;
      const clash = cfg.presets[group].find((p) => p.name.toLowerCase() === name.trim().toLowerCase());
      if (clash && !(await confirmDialog("Replace preset?", `Replace the preset “${clash.name}” with these values?`, "Replace"))) return;
      const values = {};
      for (const f of fields) { const v = inputs.get(f.key)(); if (v !== null) values[f.key] = v; }
      for (const f of fields) errs.get(f.key).textContent = "";
      try {
        const c = await api("/api/presets", { kind: group, action: "save", name, values });
        cfg.presets = c.presets; cfg.active = c.active;
        sel.value = name.trim();
        refreshBars();
        toast(`Saved preset “${name.trim()}”`);
      } catch (e) { showErrors(e); fail(e); }
    };
    bars.push(render);
    render();
    return bar;
  }
  let bars = [];
  const refreshBars = () => bars.forEach((r) => r());

  async function renamePreset(kind, name) {
    const nn = await promptDialog("Rename", "New name", name, { ok: "Rename" });
    if (nn == null || nn.trim() === name) return;
    try {
      const c = await api("/api/presets", { kind, action: "rename", name, new_name: nn });
      cfg.presets = c.presets; cfg.active = c.active;
      if (kind === "folders") foldersPanel.renderList(c.presets.folders); else refreshBars();
    } catch (e) { fail(e); }
  }
  async function deletePreset(kind, name) {
    const ok = await confirmDialog(`Delete “${name}”?`, kind === "folders" ? "Only the shortcut is deleted; the folder and its files stay." : "The current settings stay as they are.", "Delete", true);
    if (!ok) return;
    try {
      const c = await api("/api/presets", { kind, action: "delete", name });
      cfg.presets = c.presets; cfg.active = c.active;
      if (kind === "folders") foldersPanel.renderList(c.presets.folders); else refreshBars();
    } catch (e) { fail(e); }
  }

  async function load() {
    const c = await api("/api/config");
    cfg = c;
    applyTheme(c.appearance.theme, c.appearance.accent);
    inputs.clear(); errs.clear(); bars = [];
    main.replaceChildren(
      h("div", { class: "head" }, h("h1", {}, "Settings")),
      h("div", { id: "appearance-slot" }, appearancePanel(c.appearance)),
      foldersPanel(c),
      h("div", { class: "settings-grid" },
        h("div", { class: "panel pad" }, h("h2", {}, "Download"), presetBar("download", c.download), c.download.map(fieldEl)),
        h("div", { class: "panel pad" }, h("h2", {}, "Connection and disk"), presetBar("connection", c.settings), c.settings.map(fieldEl))),
      h("div", { class: "savebar" }, status, saveBtn));
  }

  saveBtn.onclick = async () => {
    const values = {};
    for (const [k, get] of inputs) { const v = get(); if (v !== null) values[k] = v; }
    for (const e of errs.values()) e.textContent = "";
    saveBtn.disabled = true;
    try {
      await api("/api/config", { values });
      toast("Settings saved");
      await load();
    } catch (e) { showErrors(e); fail(e); } finally { saveBtn.disabled = false; }
  };
  load().catch(fail);
  return {};
}

function logView(params) {
  const main = $("#main");
  const runId = params.get("run");
  let tab = runId ? "events" : (sessionStorage.getItem("batchdl.logTab") || "events");
  const box = h("div", { class: "panel" });
  const info = h("div", { class: "panel pad" });
  const tabBtn = (id, label) => h("button", { class: "small" + (tab === id ? " on" : ""), onclick: () => { tab = id; sessionStorage.setItem("batchdl.logTab", id); draw(); } }, label);
  const tabs = h("div", { class: "tabs" });
  main.replaceChildren(
    h("div", { class: "head" }, runId ? h("a", { class: "btn", href: `#/run/${runId}` }, "←") : null,
      h("h1", {}, runId ? `Log for run #${runId}` : "Log")),
    tabs, box, info);
  let lastKey = "";
  function draw() {
    tabs.replaceChildren(tabBtn("events", runId ? "Run events" : "Events"), ...(runId ? [] : [tabBtn("daemon", "Daemon log")]));
    lastKey = "";
    refresh();
  }
  async function refresh() {
    const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
    if (tab === "daemon") {
      const lines = await api("/api/log?lines=400");
      const key = lines.length + (lines[lines.length - 1] || "");
      if (key === lastKey) return;
      lastKey = key;
      const pre = h("pre", { class: "log" }, lines.join("\n") || "(empty)");
      box.replaceChildren(pre);
      pre.scrollTop = pre.scrollHeight;
    } else {
      const evs = await api("/api/events?limit=500" + (runId ? `&run_id=${runId}` : ""));
      const key = evs.length + ":" + (evs.length ? evs[evs.length - 1].id : "");
      if (key === lastKey) return;
      lastKey = key;
      box.replaceChildren(...(evs.length ? evs.slice().reverse().map((e) => h("div", { class: "ev" },
        h("time", {}, fmtTime(e.ts)), h("span", { class: "lvl-" + e.level }, e.level),
        h("span", {}, e.run_id && !runId ? h("a", { href: `#/run/${e.run_id}` }, `#${e.run_id} `) : null, e.msg))) :
        [h("div", { class: "empty" }, "No events yet.")]));
    }
    if (atBottom && tab === "daemon") box.scrollTop = box.scrollHeight;
  }
  api("/api/info").then((i) => {
    info.replaceChildren(h("h2", {}, "About"),
      h("div", { class: "help" }, `batchdl ${i.version} · daemon pid ${i.pid} · up ${fmtUptime(i.uptime)} · web password ${i.password ? "on" : "off"}`),
      h("div", { class: "help mono" }, `Settings: ${i.config_dir}`), h("div", { class: "help mono" }, `Data and log: ${i.data_dir}`),
      h("div", { class: "help" }, h("a", { href: "https://github.com/AceCJM/batchdl", target: "_blank", rel: "noopener" }, "github.com/AceCJM/batchdl")));
  }).catch(() => {});
  draw();
  return { interval: 3000, refresh };
}

// ------------------------------------------------------------------ router
function route() {
  const raw = location.hash.replace(/^#\/?/, "") || "runs";
  const [path, query] = raw.split("?");
  const parts = path.split("/");
  const params = new URLSearchParams(query || "");
  document.title = "batchdl";
  let name = parts[0];
  if (name === "run" && /^\d+$/.test(parts[1] || "")) view = runView(Number(parts[1]));
  else if (name === "new") view = newView();
  else if (name === "history") view = runsView("history");
  else if (name === "settings") view = settingsView();
  else if (name === "log") view = logView(params);
  else { name = "runs"; view = runsView("active"); }
  for (const a of document.querySelectorAll("#nav a")) a.classList.toggle("on", a.dataset.view === (name === "run" ? "runs" : name));
  $("#main").focus({ preventScroll: true });
  tick();
}

window.addEventListener("hashchange", route);
api("/api/config").then((c) => applyTheme(c.appearance.theme, c.appearance.accent)).catch(() => {});
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") tick(); });
route();
