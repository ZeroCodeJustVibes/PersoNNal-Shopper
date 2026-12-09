"use strict";
// PersoNNal Shopper – vanilla JS single page app (no build step).

const $ = (sel, root = document) => root.querySelector(sel);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v, cur = "") => (v === null || v === undefined ? "–" : `${Number(v).toLocaleString("de-CH", { maximumFractionDigits: 2, minimumFractionDigits: v % 1 ? 2 : 0 })} ${cur}`.trim());
const budget = (lo, hi, cur) => (lo == null && hi == null ? "–" : lo == null ? `≤ ${money(hi, cur)}` : hi == null ? `≥ ${money(lo, cur)}` : `${money(lo)} – ${money(hi, cur)}`);
const ago = (iso) => {
  if (!iso) return "never";
  const d = (Date.now() - new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z")) / 1000;
  if (d < 0) return "in " + Math.round(-d / 60) + " min";
  if (d < 90) return "just now";
  if (d < 5400) return Math.round(d / 60) + " min ago";
  if (d < 172800) return Math.round(d / 3600) + " h ago";
  return Math.round(d / 86400) + " d ago";
};

async function api(path, opts = {}) {
  const res = await fetch("/api" + path, {
    method: opts.method || (opts.body ? "POST" : "GET"),
    headers: opts.body ? { "Content-Type": "application/json" } : {},
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch (_) {}
    toast("⚠️ " + msg);
    throw new Error(msg);
  }
  return res.json();
}

function toast(msg) {
  const el = document.createElement("div");
  el.textContent = msg;
  $("#toast").appendChild(el);
  setTimeout(() => el.remove(), 4000);
}

// ------------------------------------------------------------------ routing
const routes = {
  "": viewList,
  review: viewReview,
  tracking: viewTracking,
  alerts: viewAlerts,
  settings: viewSettings,
  sales: viewSales,
  item: viewItem,
};
let current = { name: "", arg: null };
let busy = false;
let dirtyWhileBusy = false;

async function render() {
  const [name, arg] = location.hash.replace(/^#\/?/, "").split("/");
  current = { name: name || "", arg };
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.nav === (name || "list")));
  const fn = routes[current.name] || viewList;
  busy = true;
  try { await fn(arg); } finally { busy = false; }
  refreshStatus();
}
window.addEventListener("hashchange", render);

// re-render on server events, but never while the user is typing in a field
let rerenderTimer = null;
function scheduleRerender() {
  clearTimeout(rerenderTimer);
  rerenderTimer = setTimeout(() => {
    const ae = document.activeElement;
    if (ae && ["INPUT", "TEXTAREA", "SELECT"].includes(ae.tagName) && ae.value) { dirtyWhileBusy = true; return; }
    if (current.name === "settings") return;
    if (current.name === "sales" && document.querySelector("#watch-form [name=url]")?.value) return;
    render();
  }, 600);
}
document.addEventListener("focusout", () => { if (dirtyWhileBusy) { dirtyWhileBusy = false; scheduleRerender(); } });

function connectEvents() {
  const es = new EventSource("/api/events");
  es.onmessage = (e) => {
    const ev = JSON.parse(e.data);
    if (ev.type === "alert") toast("🔔 " + ev.title);
    if (ev.type === "chat") { refreshChat(ev.item_id); return; }
    scheduleRerender();
  };
}

async function refreshStatus() {
  try {
    const s = await api("/status");
    $("#b-review").textContent = s.pending_reviews || "";
    $("#b-alerts").textContent = s.unread_alerts || "";
    $("#status").innerHTML = `
      <span class="pill ${s.ai ? "on" : "off"}" title="${esc(s.model)}">AI ${s.ai ? "on" : "off"}</span>
      <span class="pill ${s.notify.length ? "on" : "off"}">${s.notify.length ? "🔔 " + s.notify.join(", ") : "no alerts channel"}</span>
      <span class="pill" title="every ${s.interval_minutes} min">next check ${s.next_check ? ago(s.next_check) : "–"}</span>`;
  } catch (_) {}
}

// ------------------------------------------------------------------ shopping list
async function viewList() {
  const items = await api("/items");
  $("#view").innerHTML = `
    <h1>Shopping list</h1>
    <form class="card" id="add-form">
      <div class="grid cols-4">
        <label class="span-2">What do you need? *<input name="name" required placeholder="e.g. Cordless drill"></label>
        <label>Min price<input name="price_min" type="number" step="any" placeholder="0"></label>
        <label>Max price<input name="price_max" type="number" step="any" placeholder="200"></label>
        <label class="span-2">What is it for?<textarea name="purpose" placeholder="e.g. occasional DIY, drilling into concrete walls, hanging shelves"></textarea></label>
        <label class="span-2">Quality expectations<textarea name="quality" placeholder="e.g. mid-range brand, battery system I can reuse, quiet, good warranty"></textarea></label>
        <label>Region<select name="region"><option>CH</option><option>DE</option><option>AT</option></select></label>
        <label>Currency<select name="currency"><option>CHF</option><option>EUR</option></select></label>
        <label class="inline" style="align-self:end"><input type="checkbox" name="allow_used"> Second-hand OK</label>
        <label>Notes<input name="notes" placeholder="optional"></label>
      </div>
      <div class="row" style="margin-top:10px">
        <button class="primary" type="submit">Add & research with AI</button>
        <label class="inline small"><input type="checkbox" name="no_research"> just add (research later)</label>
      </div>
    </form>
    ${items.length ? `<div class="card"><table>
      <thead><tr><th>Item</th><th>Status</th><th>Budget</th><th>Candidates</th><th class="num">Best price now</th><th></th></tr></thead>
      <tbody>${items.map(itemRow).join("")}</tbody></table></div>` : `<div class="card empty">Your list is empty. Add the first thing you want to buy above.</div>`}`;
  const form = $("#add-form");
  api("/settings").then((st) => {
    form.region.value = st.default_region.value || "CH";
    form.currency.value = st.default_currency.value || "CHF";
  });
  form.region.addEventListener("change", () => { form.currency.value = form.region.value === "CH" ? "CHF" : "EUR"; });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(form);
    const body = {
      name: f.get("name"), purpose: f.get("purpose"), quality: f.get("quality"), notes: f.get("notes"),
      price_min: f.get("price_min") ? Number(f.get("price_min")) : null,
      price_max: f.get("price_max") ? Number(f.get("price_max")) : null,
      region: f.get("region"), currency: f.get("currency"), allow_used: !!f.get("allow_used"),
      research_now: !f.get("no_research"),
    };
    const it = await api("/items", { body });
    toast(body.research_now ? "Added, researching…" : "Added");
    location.hash = "#/item/" + it.id;
  });
}

function statusPill(it) {
  const st = it.researching ? "researching" : it.status;
  return `<span class="pill ${st}">${st === "researching" ? '<span class="spin">⟳</span> ' : ""}${st}</span>`;
}

function itemRow(it) {
  return `<tr>
    <td><a href="#/item/${it.id}"><b>${esc(it.name)}</b></a><div class="muted small">${esc(it.purpose).slice(0, 90)}</div></td>
    <td>${statusPill(it)} ${it.allow_used ? '<span class="pill used">used ok</span>' : ""}</td>
    <td class="small">${budget(it.price_min, it.price_max, it.currency)}</td>
    <td class="small">${it.counts.pending ? `<b>${it.counts.pending} to review</b> · ` : ""}${it.counts.approved} approved · ${it.counts.declined} declined</td>
    <td class="num">${it.best ? `<b>${money(it.best.price, it.currency)}</b><div class="muted small">${esc(it.best.candidate)} (${it.best.condition})</div>` : "–"}</td>
    <td class="num"><a href="#/item/${it.id}">open →</a></td></tr>`;
}

// ------------------------------------------------------------------ item detail
async function viewItem(id) {
  const it = await api("/items/" + id);
  const pending = it.candidates.filter((c) => c.status === "pending");
  const approved = it.candidates.filter((c) => c.status === "approved");
  const declined = it.candidates.filter((c) => c.status === "declined");
  $("#view").innerHTML = `
    <div class="row between"><h1>${esc(it.name)} ${statusPill(it)}</h1>
      <div class="row">
        <button id="edit-item">Edit</button>
        ${approved.length ? `<button id="check-item">↻ Check prices now</button>` : ""}
        <select id="item-status" title="Set status">
          ${["draft", "review", "tracking", "bought", "archived"].map((s) => `<option ${s === it.status ? "selected" : ""}>${s}</option>`).join("")}
        </select>
        <button class="bad" id="del-item">Delete</button>
      </div></div>
    <div class="card">
      <div class="grid cols-4 small">
        <div><div class="muted">For</div>${esc(it.purpose) || "–"}</div>
        <div><div class="muted">Quality</div>${esc(it.quality) || "–"}</div>
        <div><div class="muted">Budget</div>${budget(it.price_min, it.price_max, it.currency)}</div>
        <div><div class="muted">Region / second-hand</div>${esc(it.region)} · ${it.allow_used ? "used OK" : "new only"}</div>
      </div>
      ${it.research_summary ? `<div class="advice">${esc(it.research_summary)}</div>` : ""}
      ${it.last_error ? `<details><summary>Source notes / errors</summary><div class="err">${esc(it.last_error)}</div></details>` : ""}
      <div class="small muted" style="margin-top:6px">Last price check: ${ago(it.last_checked)}</div>
    </div>
    <div id="edit-slot"></div>
    ${it.candidates.length ? chatPanel(it.id, true) : ""}

    <div class="card">
      <div class="row"><b>Refine the search</b><span class="muted small">Tell the AI what you liked or didn't – declined products and their reasons are sent along automatically.</span></div>
      <div class="row" style="margin-top:8px">
        <input id="feedback" placeholder="e.g. prefer Bosch or Makita, must be brushless, max 1.5 kg" value="${esc(it.feedback)}" style="flex:1">
        <button class="primary" id="research" ${it.researching ? "disabled" : ""}>${it.researching ? '<span class="spin">⟳</span> Researching…' : (it.candidates.length ? "Search again" : "Start AI research")}</button>
      </div>
      <details style="margin-top:6px"><summary>Add a product manually</summary>
        <div class="row"><input id="m-title" placeholder="Product name, e.g. Makita DDF485Z" style="flex:2">
        <input id="m-url" placeholder="Shop URL (optional)" style="flex:2"><button id="m-add">Add & track</button></div>
      </details>
    </div>

    ${pending.length ? `<h2>To review (${pending.length})</h2>` + pending.map((c) => candCard(c, it)).join("") : ""}
    ${approved.length ? `<h2>Tracking (${approved.length})</h2>` + approved.map((c) => candCard(c, it)).join("") : ""}
    ${declined.length ? `<details><summary>Declined (${declined.length})</summary>${declined.map((c) => candCard(c, it)).join("")}</details>` : ""}
    ${!it.candidates.length && !it.researching ? `<div class="card empty">No candidates yet. Start the AI research above.</div>` : ""}`;

  $("#research").onclick = async () => {
    await api(`/items/${id}/research`, { body: { feedback: $("#feedback").value } });
    toast("Research started"); render();
  };
  $("#del-item").onclick = async () => {
    if (!confirm("Delete this item with all candidates and price history?")) return;
    await api("/items/" + id, { method: "DELETE" }); location.hash = "#/";
  };
  $("#item-status").onchange = async (e) => { await api("/items/" + id, { method: "PATCH", body: { status: e.target.value } }); render(); };
  const chk = $("#check-item");
  if (chk) chk.onclick = async () => { await api(`/items/${id}/check`, { body: {} }); toast("Checking prices… results appear live"); };
  $("#m-add").onclick = async () => {
    const title = $("#m-title").value.trim();
    if (!title) return;
    await api(`/items/${id}/candidates`, { body: { title, url: $("#m-url").value.trim(), approve: true } });
    toast("Added"); render();
  };
  $("#edit-item").onclick = () => editItemForm(it);
  bindCandidateActions(it);
  mountChats();
}

function editItemForm(it) {
  $("#edit-slot").innerHTML = `<form class="card" id="edit-form"><div class="grid cols-4">
    <label class="span-2">Name<input name="name" value="${esc(it.name)}"></label>
    <label>Min price<input name="price_min" type="number" step="any" value="${it.price_min ?? ""}"></label>
    <label>Max price<input name="price_max" type="number" step="any" value="${it.price_max ?? ""}"></label>
    <label class="span-2">Purpose<textarea name="purpose">${esc(it.purpose)}</textarea></label>
    <label class="span-2">Quality<textarea name="quality">${esc(it.quality)}</textarea></label>
    <label>Region<select name="region">${["CH", "DE", "AT"].map((r) => `<option ${r === it.region ? "selected" : ""}>${r}</option>`).join("")}</select></label>
    <label>Currency<select name="currency">${["CHF", "EUR"].map((r) => `<option ${r === it.currency ? "selected" : ""}>${r}</option>`).join("")}</select></label>
    <label class="inline"><input type="checkbox" name="allow_used" ${it.allow_used ? "checked" : ""}> Second-hand OK</label>
    <label>Notes<input name="notes" value="${esc(it.notes)}"></label></div>
    <div class="row" style="margin-top:8px"><button class="primary">Save</button><button type="button" id="cancel-edit">Cancel</button></div></form>`;
  $("#cancel-edit").onclick = () => ($("#edit-slot").innerHTML = "");
  $("#edit-form").onsubmit = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    await api("/items/" + it.id, { method: "PATCH", body: {
      name: f.get("name"), purpose: f.get("purpose"), quality: f.get("quality"), notes: f.get("notes"),
      price_min: f.get("price_min") ? Number(f.get("price_min")) : null, price_max: f.get("price_max") ? Number(f.get("price_max")) : null,
      region: f.get("region"), currency: f.get("currency"), allow_used: !!f.get("allow_used") } });
    toast("Saved"); render();
  };
}

function list(text, cls) {
  const rows = String(text || "").split("\n").map((s) => s.trim()).filter(Boolean);
  return rows.length ? `<ul class="${cls}">${rows.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : "";
}

function candCard(c, it) {
  const st = c.stats;
  const cur = it.currency;
  const thumb = c.image_url ? `<img class="thumb" src="${esc(c.image_url)}" loading="lazy" referrerpolicy="no-referrer" onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'thumb-ph',textContent:'📦'}))">` : `<div class="thumb-ph">📦</div>`;
  const verdict = c.advice_verdict || (c.status === "approved" ? st.heuristic.verdict : "");
  const active = c.offers.filter((o) => o.active);
  return `<div class="card cand ${c.status}" data-cid="${c.id}">
    ${thumb}
    <div>
      <div class="row between">
        <h3><a href="${esc(c.link.url)}" target="_blank" rel="noopener noreferrer">${esc(c.title)}</a> ${verdict ? `<span class="pill ${verdict}">${verdict.toUpperCase()}</span>` : ""}</h3>
        <div class="row">
          ${c.status !== "declined" ? `<button data-act="ask" title="Ask the AI about this product">💬</button>` : ""}
          ${c.status === "pending" ? `<button class="ok" data-act="approve">✓ Approve</button><button class="bad" data-act="decline">✕ Decline</button>` : ""}
          ${c.status === "approved" ? `<button data-act="check">↻ Check</button><button data-act="advise">🤖 Advice</button><button data-act="reset" title="Back to review">↩</button>` : ""}
          ${c.status === "declined" ? `<span class="muted small">${esc(c.decline_reason)}</span><button data-act="reset">↩ Undo</button>` : ""}
        </div>
      </div>
      ${productLink(c.link)}
      ${c.reasoning ? `<div class="small">${esc(c.reasoning)}</div>` : ""}
      ${c.status !== "declined" ? `<div class="grid cols-2">${list(c.pros, "pros")}${list(c.cons, "cons")}</div>` : ""}
      <div class="stats">
        <div class="stat"><div class="v">${money(st.current_new, cur)}</div><div class="l">best new now</div></div>
        ${it.allow_used ? `<div class="stat"><div class="v" style="color:var(--used)">${money(st.current_used, cur)}</div><div class="l">best used now</div></div>` : ""}
        ${st.min_new != null ? `<div class="stat"><div class="v">${money(st.min_new, cur)}</div><div class="l">lowest seen</div></div>` : ""}
        ${st.avg_new_30d != null ? `<div class="stat"><div class="v">${money(st.avg_new_30d, cur)}</div><div class="l">30-day avg</div></div>` : ""}
        ${c.est_price_low || c.est_price_high ? `<div class="stat"><div class="v small">${money(c.est_price_low)} – ${money(c.est_price_high, cur)}</div><div class="l">AI estimate</div></div>` : ""}
      </div>
      ${c.status === "approved" ? `
        <div class="row small">
          <label class="inline">🎯 Alert at ≤ <input type="number" step="any" style="width:90px" data-field="target_price" value="${c.target_price ?? ""}" placeholder="${it.price_max ?? ""}"> ${cur} (new)</label>
          ${it.allow_used ? `<label class="inline">≤ <input type="number" step="any" style="width:90px" data-field="used_target_price" value="${c.used_target_price ?? ""}"> ${cur} (used)</label>` : ""}
          <label class="inline">Search query <input style="width:200px" data-field="search_query" value="${esc(c.search_query)}"></label>
        </div>
        ${chart(st, c)}
        ${c.advice ? `<div class="advice"><b>Advice</b> ${c.advice_at ? `<span class="muted small">(${ago(c.advice_at)})</span>` : ""}\n${esc(c.advice)}</div>` : `<div class="muted small">${esc(st.heuristic.reason)}</div>`}` : ""}
      ${c.offers.length ? `<details ${c.status !== "declined" ? "open" : ""}><summary>${active.length} offers${c.offers.length > active.length ? ` (+${c.offers.length - active.length} hidden)` : ""}</summary>${offerTable(c, it)}</details>` : `<div class="muted small">No offers found yet.</div>`}
      ${c.status === "approved" ? `<div class="row small" style="margin-top:6px"><input placeholder="Add a shop/listing URL to watch" data-new-offer style="flex:1"><select data-new-cond><option>new</option><option>used</option></select><button data-act="add-offer">+ Watch URL</button></div>` : ""}
    </div></div>`;
}

const LINK_KIND = {
  verified: ["ok", "price checked"],
  comparison: ["", "price comparison"],
  unverified: ["watch", "shop page, not checked"],
  search: ["", "no product page found yet"],
};
function productLink(link) {
  const [cls, hint] = LINK_KIND[link.kind] || ["", ""];
  return `<div class="row small" style="margin:4px 0">
    <a class="btn link-btn" href="${esc(link.url)}" target="_blank" rel="noopener noreferrer">🔗 ${esc(link.label)}</a>
    <span class="pill ${cls === "ok" ? "on" : cls}">${hint}</span></div>`;
}

function offerTable(c, it) {
  return `<table class="small"><thead><tr><th>Where</th><th>Title</th><th class="num">Price</th><th>Checked</th><th></th></tr></thead><tbody>
    ${c.offers.map((o) => `<tr class="${o.active ? "" : "inactive"}">
      <td><b>${esc(o.shop || o.source)}</b><div class="muted">${esc(o.source)}${o.condition === "used" ? ' <span class="pill used">used</span>' : ""}${o.location ? " · " + esc(o.location) : ""}</div></td>
      <td><a href="${esc(o.url)}" target="_blank" rel="noopener noreferrer">${esc(o.title || o.url).slice(0, 110)}</a>${o.error ? `<div class="err">${esc(o.error)}</div>` : ""}${o.available === false ? '<div class="err">out of stock</div>' : ""}</td>
      <td class="num"><b>${money(o.price, o.currency)}</b>${o.currency && o.currency !== it.currency && o.effective_price ? `<div class="muted">≈ ${money(o.effective_price, it.currency)}</div>` : ""}</td>
      <td class="muted">${ago(o.last_checked)}</td>
      <td class="num"><button data-offer="${o.id}" data-active="${o.active ? 0 : 1}" title="${o.active ? "Hide" : "Show"}">${o.active ? "hide" : "show"}</button></td></tr>`).join("")}
    </tbody></table>`;
}

function chart(st, c) {
  const n = st.history.new, u = st.history.used;
  const all = [...n, ...u];
  if (all.length < 2) return `<div class="muted small">Price chart appears after a few checks.</div>`;
  const dates = [...new Set(all.map((p) => p[0]))].sort();
  const vals = all.map((p) => p[1]).concat(c.target_price ? [c.target_price] : []);
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (lo === hi) { lo *= 0.95; hi *= 1.05; }
  const W = 1000, H = 200, L = 40, B = 18, T = 8;
  const x = (d) => L + (dates.length === 1 ? 0 : (dates.indexOf(d) / (dates.length - 1)) * (W - L - 6));
  const y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
  const path = (s) => s.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join("");
  const ticks = [lo, (lo + hi) / 2, hi];
  return `<svg class="chart" viewBox="0 0 ${W} ${H}">
    ${ticks.map((t) => `<line class="axis" x1="${L}" x2="${W}" y1="${y(t)}" y2="${y(t)}"/><text x="2" y="${y(t) + 3}">${Math.round(t)}</text>`).join("")}
    <text x="${L}" y="${H - 4}">${dates[0]}</text><text x="${W - 4}" y="${H - 4}" text-anchor="end">${dates[dates.length - 1]}</text>
    ${c.target_price ? `<line class="target" x1="${L}" x2="${W}" y1="${y(c.target_price)}" y2="${y(c.target_price)}"/>` : ""}
    ${n.length ? `<path class="new" d="${path(n)}"/>` : ""}${u.length ? `<path class="used" d="${path(u)}"/>` : ""}
  </svg><div class="muted small">— new (daily lowest) ${u.length ? "· - - used" : ""} ${c.target_price ? "· ··· target" : ""}</div>`;
}

function bindCandidateActions(it) {
  document.querySelectorAll(".cand").forEach((card) => {
    const cid = card.dataset.cid;
    card.querySelectorAll("[data-act]").forEach((b) => (b.onclick = async () => {
      const act = b.dataset.act;
      if (act === "ask") {
        const title = card.querySelector("h3 a").textContent;
        askAbout(it.id, `Why did you pick ${title}? How does it compare to the other candidates for what I need it for?`);
        return;
      }
      if (act === "decline") {
        const reason = prompt("Why not? (helps the AI refine the next search)", "");
        if (reason === null) return;
        await api(`/candidates/${cid}/decline`, { body: { reason } });
      } else if (act === "advise") {
        b.disabled = true; b.innerHTML = '<span class="spin">⟳</span> thinking…';
        try { await api(`/candidates/${cid}/advise`, { body: {} }); } finally { b.disabled = false; }
      } else if (act === "add-offer") {
        const url = card.querySelector("[data-new-offer]").value.trim();
        if (!url) return;
        await api(`/candidates/${cid}/offers`, { body: { url, condition: card.querySelector("[data-new-cond]").value } });
      } else {
        await api(`/candidates/${cid}/${act}`, { body: {} });
        if (act === "approve") toast("Approved – first price check running (incl. second-hand if enabled)");
        if (act === "check") toast("Checking… results appear live");
      }
      render();
    }));
    card.querySelectorAll("[data-field]").forEach((inp) => (inp.onchange = async () => {
      const v = inp.value.trim();
      const val = inp.dataset.field === "search_query" ? v : (v === "" ? null : Number(v));
      await api(`/candidates/${cid}`, { method: "PATCH", body: { [inp.dataset.field]: val } });
      toast("Saved");
    }));
    card.querySelectorAll("[data-offer]").forEach((b) => (b.onclick = async () => {
      await api(`/offers/${b.dataset.offer}`, { method: "PATCH", body: { active: b.dataset.active === "1" } });
      render();
    }));
  });
}

// ------------------------------------------------------------------ review chat
const openChats = new Set();      // item ids whose chat panel is expanded (survives re-renders)
const chatDrafts = {};            // unsent text per item

const SUGGESTIONS = [
  "Why did you pick these products?",
  "What are the main differences between them?",
  "Which one would you buy for my use case, and why?",
  "Are there cheaper alternatives that are almost as good?",
];

function md(text) {
  // tiny, safe markdown: **bold**, `code`, "- " bullet runs, paragraphs
  const inline = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>");
  const bullet = /^\s*(?:[-*•]|\d+[.)]) /;
  return String(text || "").split(/\n{2,}/).map((block) => {
    let html = "", para = [], items = [];
    const flush = () => {
      if (para.length) html += `<p>${para.map(inline).join("<br>")}</p>`;
      if (items.length) html += `<ul>${items.map((l) => `<li>${inline(l)}</li>`).join("")}</ul>`;
      para = []; items = [];
    };
    for (const line of block.split("\n")) {
      if (bullet.test(line)) { if (para.length) flush(); items.push(line.replace(bullet, "")); }
      else { if (items.length) flush(); para.push(line); }
    }
    flush();
    return html;
  }).join("");
}

function chatPanel(itemId, open) {
  return `<details class="card chat" data-chat="${itemId}" ${open ? "open" : ""}>
    <summary><b>💬 Ask the AI about these suggestions</b> <span class="muted small" data-chat-count></span></summary>
    <div class="chat-log" data-chat-log><div class="muted small">Loading…</div></div>
    <div class="chat-suggest" data-chat-suggest></div>
    <form class="chat-form" data-chat-form>
      <textarea rows="2" placeholder="Why this one? What's the difference between A and B? Show me lighter options…  (Enter = send, Shift+Enter = new line)"></textarea>
      <div class="col"><button class="primary">Send</button><button type="button" data-chat-clear class="small" title="Delete this conversation">Clear</button></div>
    </form>
  </details>`;
}

function mountChats() {
  document.querySelectorAll("[data-chat]").forEach((panel) => {
    const id = Number(panel.dataset.chat);
    const ta = panel.querySelector("textarea");
    ta.value = chatDrafts[id] || "";
    ta.oninput = () => (chatDrafts[id] = ta.value);
    ta.onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); panel.querySelector("[data-chat-form]").requestSubmit(); } };
    panel.ontoggle = () => { panel.open ? openChats.add(id) : openChats.delete(id); if (panel.open) loadChat(panel); };
    panel.querySelector("[data-chat-form]").onsubmit = async (e) => {
      e.preventDefault();
      const message = ta.value.trim();
      if (!message) return;
      await api(`/items/${id}/chat`, { body: { message } });
      ta.value = ""; chatDrafts[id] = "";
      loadChat(panel);
    };
    panel.querySelector("[data-chat-clear]").onclick = async () => {
      if (!confirm("Delete this conversation? The next research run will no longer see it.")) return;
      await api(`/items/${id}/chat`, { method: "DELETE" });
      loadChat(panel);
    };
    loadChat(panel);
  });
}

async function loadChat(panel) {
  const id = Number(panel.dataset.chat);
  const data = await api(`/items/${id}/chat`);
  const log = panel.querySelector("[data-chat-log]");
  const n = data.messages.filter((m) => m.role !== "event").length;
  panel.querySelector("[data-chat-count]").textContent = n ? `(${n} messages)` : "";
  if (!panel.open) return;
  log.innerHTML = data.messages.map((m) => {
    if (m.role === "event") return `<div class="chat-event">${esc(m.content)} <span>${ago(m.created_at)}</span></div>`;
    const acts = (m.actions || []).map((a, i) => `<button class="${a.applied ? "" : "primary"} small" data-chat-act="${m.id}:${i}" ${a.applied ? "disabled" : ""}
        title="${esc(a.feedback || a.reason || "")}">${a.applied ? "✓ " : ""}${esc(a.label || ACTION_LABEL[a.type] || a.type)}</button>`).join("");
    return `<div class="msg ${m.role} ${m.error ? "error" : ""}">${m.role === "user" ? esc(m.content).replace(/\n/g, "<br>") : md(m.content)}
      ${acts ? `<div class="row" style="margin-top:6px">${acts}</div>` : ""}</div>`;
  }).join("") + (data.pending ? `<div class="msg assistant"><span class="spin">⟳</span> thinking… <span class="muted small">(can take a minute with web search)</span></div>` : "")
    || `<div class="muted small">${data.ai ? "Ask anything about the suggested products. The conversation is kept for this item and the AI takes it into account when you search again." : "Configure an AI provider in Settings to chat."}</div>`;
  log.scrollTop = log.scrollHeight;
  const sug = panel.querySelector("[data-chat-suggest]");
  sug.innerHTML = !data.messages.length && data.ai ? SUGGESTIONS.map((q) => `<button type="button" class="chip">${esc(q)}</button>`).join("") : "";
  sug.querySelectorAll(".chip").forEach((b) => (b.onclick = () => { const ta = panel.querySelector("textarea"); ta.value = b.textContent; panel.querySelector("[data-chat-form]").requestSubmit(); }));
  panel.querySelector("[data-chat-form] button.primary").disabled = data.pending || !data.ai;
  log.querySelectorAll("[data-chat-act]").forEach((b) => (b.onclick = async () => {
    const [mid, idx] = b.dataset.chatAct.split(":");
    b.disabled = true;
    try {
      const a = await api(`/items/${id}/chat/${mid}/actions/${idx}`, { body: {} });
      toast(a.type === "refine" ? "New research started – results appear live" : "Done");
    } catch (_) { b.disabled = false; }
    loadChat(panel);
  }));
}

const ACTION_LABEL = { refine: "🔎 Search again with this", approve: "✓ Approve", decline: "✕ Decline", set_target: "🎯 Set target price" };

function refreshChat(itemId) {
  document.querySelectorAll(`[data-chat="${itemId}"]`).forEach((p) => loadChat(p));
}

function askAbout(itemId, question) {
  const panel = document.querySelector(`[data-chat="${itemId}"]`);
  if (!panel) return;
  panel.open = true; openChats.add(itemId);
  const ta = panel.querySelector("textarea");
  ta.value = question; chatDrafts[itemId] = question;
  panel.scrollIntoView({ behavior: "smooth", block: "start" });
  ta.focus();
}

// ------------------------------------------------------------------ review (all pending)
async function viewReview() {
  const items = (await api("/items")).filter((i) => i.counts.pending || i.researching);
  if (!items.length) {
    $("#view").innerHTML = `<h1>Review</h1><div class="card empty">Nothing to review. 🎉</div>`;
    return;
  }
  const details = await Promise.all(items.map((i) => api("/items/" + i.id)));
  $("#view").innerHTML = `<h1>Review AI suggestions</h1>` + details.map((it) => `
    <h2><a href="#/item/${it.id}">${esc(it.name)}</a> ${statusPill(it)} <span class="muted small">${budget(it.price_min, it.price_max, it.currency)}</span></h2>
    ${chatPanel(it.id, openChats.has(it.id))}
    ${it.candidates.filter((c) => c.status === "pending").map((c) => candCard(c, it)).join("") || '<div class="card muted">Researching…</div>'}
    <div class="row small"><a href="#/item/${it.id}">Refine the search for this item →</a></div>`).join("");
  details.forEach((it) => bindCandidateActions(it));
  mountChats();
}

// ------------------------------------------------------------------ tracking overview
async function viewTracking() {
  const items = (await api("/items")).filter((i) => i.status === "tracking");
  if (!items.length) {
    $("#view").innerHTML = `<h1>Tracking</h1><div class="card empty">Approve candidates to start tracking prices.</div>`;
    return;
  }
  const details = await Promise.all(items.map((i) => api("/items/" + i.id)));
  $("#view").innerHTML = `<div class="row between"><h1>Tracking</h1><button id="run-all">↻ Check everything now</button></div>
    <div class="card"><table><thead><tr><th>Item / product</th><th>Verdict</th><th class="num">Best new</th><th class="num">Best used</th><th class="num">Lowest seen</th><th class="num">Target</th><th>Offers</th></tr></thead><tbody>
    ${details.map((it) => it.candidates.filter((c) => c.status === "approved").map((c) => {
      const st = c.stats, v = c.advice_verdict || st.heuristic.verdict;
      const hit = st.current_new != null && c.target_price && st.current_new <= c.target_price;
      return `<tr><td><a href="#/item/${it.id}"><b>${esc(it.name)}</b></a><div class="small"><a href="${esc(c.link.url)}" target="_blank" rel="noopener noreferrer">${esc(c.title)} ↗</a></div></td>
        <td><span class="pill ${v}">${v.toUpperCase()}</span></td>
        <td class="num" ${hit ? 'style="color:var(--ok);font-weight:700"' : ""}>${money(st.current_new, it.currency)}</td>
        <td class="num" style="color:var(--used)">${it.allow_used ? money(st.current_used, it.currency) : "–"}</td>
        <td class="num">${money(st.min_new, it.currency)}</td>
        <td class="num">${money(c.target_price || it.price_max, it.currency)}</td>
        <td class="small">${c.offers.filter((o) => o.active).length} · ${ago(it.last_checked)}</td></tr>`;
    }).join("")).join("")}</tbody></table></div>`;
  $("#run-all").onclick = async () => { await api("/worker/run", { body: {} }); toast("Worker started"); };
}

// ------------------------------------------------------------------ alerts
async function viewAlerts() {
  const alerts = await api("/alerts");
  const icon = { sale: "🏷️", target_hit: "🎯", price_drop: "📉", new_used: "♻️", back_in_stock: "📦", info: "ℹ️" };
  $("#view").innerHTML = `<div class="row between"><h1>Alerts</h1><button id="mark-read">Mark all read</button></div>
    ${alerts.length ? `<div class="card"><table><tbody>${alerts.map((a) => `<tr class="alert-row ${a.read ? "" : "unread"}">
      <td>${icon[a.kind] || "🔔"}</td>
      <td><b>${esc(a.title)}</b>${a.message ? `<div class="muted small" style="white-space:pre-wrap">${esc(a.message)}</div>` : ""}</td>
      <td class="small">${a.url ? `<a href="${esc(a.url)}" target="_blank" rel="noopener noreferrer">open offer</a>` : ""} ${a.item_id ? `· <a href="#/item/${a.item_id}">item</a>` : ""}</td>
      <td class="small muted">${ago(a.created_at)}${a.sent ? " · sent" : ""}</td></tr>`).join("")}</tbody></table></div>`
      : `<div class="card empty">No alerts yet. You'll be notified when a target price is hit, a price drops, or a matching used listing appears.</div>`}`;
  $("#mark-read").onclick = async () => { await api("/alerts/read", { body: {} }); render(); };
}

// ------------------------------------------------------------------ settings
async function viewSettings() {
  const s = await api("/settings");
  const field = (k, label, help = "", type = "text") => {
    const f = s[k];
    if (f.kind === "bool") return `<label class="inline"><input type="checkbox" name="${k}" ${f.value ? "checked" : ""}> ${label}</label>`;
    return `<label>${label}<input name="${k}" type="${f.kind === "secret" ? "password" : type}" value="${esc(f.value)}" placeholder="${f.kind === "secret" && f.set ? "(set)" : ""}">${help ? `<span class="small">${help}</span>` : ""}</label>`;
  };
  $("#view").innerHTML = `<h1>Settings</h1>
    <form id="settings-form">
      <div class="card"><h3>AI provider</h3><div class="grid cols-2" style="margin-top:8px">
        <label>Use<select name="ai_provider">
          <option value="openrouter" ${s.ai_provider.value === "openrouter" ? "selected" : ""}>OpenRouter (API key, pay per use)</option>
          <option value="claude_code" ${s.ai_provider.value === "claude_code" ? "selected" : ""}>Claude Code (your Claude Pro/Max subscription)</option>
        </select></label>
        <div class="small muted" style="align-self:end">Claude Code mode runs your local <code>claude</code> CLI headless. Requests count against your subscription's usage limits, never API billing.</div>
        ${field("ai_web_search", "Let the AI search the web during research (recommended)")}
        <div class="row"><button type="button" id="test-ai">Test AI connection</button><span class="small muted">save first</span></div>
      </div></div>
      <div class="card" data-provider="claude_code"><h3>Claude Code (subscription)</h3><div class="grid cols-2" style="margin-top:8px">
        ${field("claude_code_path", "Path to the claude CLI", "default: claude (from PATH)")}
        ${field("claude_code_oauth_token", "OAuth token (optional)", "Only needed if this app can't use your normal login (server, Docker): run <code>claude setup-token</code> and paste it here.")}
        ${field("claude_code_model", "Research & advice model", "alias (sonnet, opus, haiku) or full model id")}
        ${field("claude_code_cheap_model", "Model for background filtering", "e.g. haiku")}
        ${field("claude_code_background", "Also use it for background tasks (listing filter, sale-deal rating). Turn off to save usage; keyword matching is used instead.")}
      </div></div>
      <div class="card" data-provider="openrouter"><h3>OpenRouter</h3><div class="grid cols-2" style="margin-top:8px">
        ${field("openrouter_api_key", "OpenRouter API key", 'Get one at openrouter.ai/keys')}
        ${field("ai_model", "Research model", "Any OpenRouter model id, e.g. anthropic/claude-opus-5.5")}
        ${field("ai_cheap_model", "Cheap model for filtering listings", "e.g. anthropic/claude-haiku-5.5")}
      </div></div>
      <div class="card"><h3>Search backend</h3>
        <p class="small muted">Finds many more shops than the comparison sites alone. Each hit is opened and its price read from the product page. The free web search needs no setup; the others are optional extras, results are merged.</p>
        <div style="margin-top:8px">${field("free_search", "Free web search (Bing, DuckDuckGo, Google, … – no key needed)")}</div>
        <div class="grid cols-3" style="margin-top:8px">
        ${field("searxng_url", "SearXNG URL (free, self-hosted)", "optional, only if you run one; JSON format must be enabled")}
        ${field("brave_api_key", "Brave Search API key", "free tier at api-dashboard.search.brave.com")}
        ${field("serpapi_key", "SerpAPI key (Google Shopping)", "serpapi.com, adds shop prices directly")}
        ${field("search_max_results", "Results per search", "", "number")}
        ${field("search_discovery_hours", "Look for new shops every (hours)", "per tracked candidate", "number")}
        </div>
        <div class="row" style="margin-top:8px"><button type="button" id="test-search">Test search</button><span class="small muted">save first</span></div></div>
      <div class="card"><h3>Defaults & worker</h3><div class="grid cols-4" style="margin-top:8px">
        ${field("default_region", "Default region (CH/DE/AT)")}
        ${field("default_currency", "Default currency")}
        ${field("check_interval_minutes", "Check interval (minutes)", "", "number")}
        ${field("price_drop_alert_percent", "Price drop alert (%)", "", "number")}
      </div></div>
      <div class="card"><h3>Notifications</h3><div class="grid cols-2" style="margin-top:8px">
        ${field("telegram_bot_token", "Telegram bot token", "Create a bot with @BotFather")}
        ${field("telegram_chat_id", "Telegram chat id", "Message your bot, then open api.telegram.org/bot&lt;token&gt;/getUpdates")}
        ${field("ntfy_url", "ntfy topic URL (alternative)", "e.g. https://ntfy.sh/your-secret-topic")}
        ${field("public_base_url", "Public URL of this app", "used for links in notifications")}
      </div>
      <div class="row" style="margin-top:8px"><button type="button" id="test-notify">Send test notification</button></div></div>
      <button class="primary">Save settings</button>
    </form>`;
  const prov = $("#settings-form").elements.ai_provider;
  const showProvider = () => document.querySelectorAll("[data-provider]").forEach((c) => (c.style.display = c.dataset.provider === prov.value ? "" : "none"));
  prov.onchange = showProvider; showProvider();
  $("#settings-form").onsubmit = async (e) => {
    e.preventDefault();
    const body = {};
    for (const [k, f] of Object.entries(s)) {
      const el = e.target.elements[k];
      if (!el) continue;
      body[k] = f.kind === "bool" ? el.checked : el.value;
    }
    await api("/settings", { method: "PUT", body });
    toast("Saved"); render();
  };
  $("#test-ai").onclick = async (e) => {
    e.target.disabled = true; e.target.textContent = "testing…";
    try { const r = await api("/settings/test-ai", { body: {} }); toast(`✅ ${r.model} answered: ${r.reply}`); }
    finally { e.target.disabled = false; e.target.textContent = "Test AI connection"; }
  };
  $("#test-search").onclick = async (e) => {
    e.target.disabled = true; e.target.textContent = "searching…";
    try {
      const r = await api("/settings/test-search", { body: {} });
      toast(`${r.results ? "✅" : "⚠️"} ${r.results} results via ${r.providers.join(", ")}` + (r.errors.length ? ` – ${r.errors.join("; ")}` : ""));
    } finally { e.target.disabled = false; e.target.textContent = "Test search"; }
  };
  $("#test-notify").onclick = async () => { const r = await api("/settings/test-notify", { body: {} }); toast("Sent via " + (r.sent.join(", ") || "nothing – check settings")); };
}

// ------------------------------------------------------------------ sale radar
let dealFilter = "relevant";

async function viewSales() {
  const [watches, deals, st, presets, items] = await Promise.all([
    api("/sales/watches"), api("/sales/deals?show=" + dealFilter), api("/settings"), api("/sales/presets"), api("/items")]);
  const have = new Set(watches.map((w) => w.url));
  const threshold = st.sale_relevance_threshold.value;
  const openItems = items.filter((i) => !["bought", "archived"].includes(i.status));
  $("#view").innerHTML = `
    <div class="row between"><h1>Sale radar</h1>
      <div class="row"><button id="rescore" title="Re-rate all deals against the current list and profile">🤖 Re-rate deals</button><button id="check-sales">↻ Scan all now</button></div></div>
    <p class="muted">Scans shop sale pages and flags deals with a big discount that fit your shopping list <i>or</i> things the list suggests you'd like.</p>

    <div class="card"><h3>What interests me</h3>
      <div class="grid cols-4" style="margin-top:8px">
        <label class="span-4">Interest profile (optional, helps the AI): activities, sizes, gender, favourite and no-go brands
          <textarea id="interests" placeholder="e.g. hiking & ski touring in the Alps, via ferrata. Men, size M/L, shoes EU 43. Like Arc'teryx, Mammut, Patagonia. No cotton, no running gear.">${esc(st.sale_interests.value)}</textarea></label>
        <label>Alert when AI relevance ≥<input id="threshold" type="number" min="0" max="100" value="${threshold}"></label>
        <label>Scan interval (minutes)<input id="sale-interval" type="number" min="15" value="${st.sale_check_interval_minutes.value}"></label>
        <div class="row span-2" style="align-self:end"><button class="primary" id="save-interests">Save</button>
          <span class="muted small">Your shopping list (${openItems.length} open items) is always taken into account.</span></div>
      </div></div>

    <div class="card"><h3>Watched sale pages</h3>
      ${watches.length ? `<table class="small" style="margin-top:6px"><thead><tr><th>Shop</th><th class="num">Min. discount</th><th class="num">Pages</th><th>Last scan</th><th class="num">Deals</th><th></th></tr></thead><tbody>
      ${watches.map((w) => `<tr class="${w.enabled ? "" : "inactive"}" data-wid="${w.id}">
        <td><b>${esc(w.name)}</b> ${w.render_js ? '<span class="pill">JS</span>' : ""}<div><a href="${esc(w.url)}" target="_blank" rel="noopener noreferrer">${esc(w.url)}</a></div>
          ${w.last_error ? `<div class="err">${esc(w.last_error)}</div>` : ""}</td>
        <td class="num"><input type="number" min="0" max="95" value="${w.min_discount}" data-wf="min_discount" style="width:70px"> %</td>
        <td class="num"><input type="number" min="1" max="20" value="${w.max_pages}" data-wf="max_pages" style="width:60px"></td>
        <td>${ago(w.last_checked)}</td>
        <td class="num">${w.qualifying} ≥ ${w.min_discount}%<div class="muted">${w.deals} on sale</div></td>
        <td class="num"><button data-wa="check">↻</button> <button data-wa="toggle">${w.enabled ? "pause" : "resume"}</button>
          <button data-wa="js" title="Render the page with a headless browser (needs Playwright)">${w.render_js ? "plain HTML" : "render JS"}</button> <button class="bad" data-wa="delete">✕</button></td></tr>`).join("")}
      </tbody></table>` : `<p class="muted">No sale pages watched yet.</p>`}
      <div class="row" style="margin-top:10px"><span class="small muted">Quick add:</span>
        ${presets.filter((p) => !have.has(p.url)).map((p) => `<button data-preset='${esc(JSON.stringify(p))}'>+ ${esc(p.name)}</button>`).join("") || '<span class="small muted">all presets added</span>'}</div>
      <form id="watch-form" class="row" style="margin-top:8px">
        <input name="name" placeholder="Shop name" style="width:150px" required>
        <input name="url" placeholder="Sale page URL, e.g. https://www.shop.ch/sale/" style="flex:1" required>
        <label class="inline small">min <input name="min_discount" type="number" value="30" style="width:60px">%</label>
        <button>+ Watch</button></form>
    </div>

    <div class="row between"><h2>Deals</h2>
      <div class="row small">
        ${[["relevant", `For me (≥ ${threshold})`], ["all", "All above min. discount"], ["dismissed", "Dismissed"]].map(([k, l]) =>
          `<button data-filter="${k}" class="${dealFilter === k ? "primary" : ""}">${l}</button>`).join("")}
      </div></div>
    ${deals.length ? `<div class="deals">${deals.map((d) => dealCard(d, openItems)).join("")}</div>`
      : `<div class="card empty">${watches.length ? (dealFilter === "relevant" ? "No deals matching your interests right now. Check “All” to see everything above the discount bar." : "Nothing here.") : "Add a sale page above to start."}</div>`}`;

  $("#save-interests").onclick = async () => {
    await api("/settings", { method: "PUT", body: { sale_interests: $("#interests").value,
      sale_relevance_threshold: $("#threshold").value, sale_check_interval_minutes: $("#sale-interval").value } });
    toast("Saved – use “Re-rate deals” to apply the new profile to existing deals"); render();
  };
  $("#rescore").onclick = async () => { await api("/sales/rescore", { body: {} }); toast("Re-rating deals… results appear live"); };
  $("#check-sales").onclick = async () => { await api("/sales/check", { body: {} }); toast("Scanning sale pages…"); };
  document.querySelectorAll("[data-preset]").forEach((b) => (b.onclick = async () => {
    const p = JSON.parse(b.dataset.preset);
    await api("/sales/watches", { body: { ...p, min_discount: 30 } });
    toast(`Watching ${p.name} – first scan running`); render();
  }));
  $("#watch-form").onsubmit = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    await api("/sales/watches", { body: { name: f.get("name"), url: f.get("url"), min_discount: Number(f.get("min_discount") || 30) } });
    e.target.reset(); toast("Added – first scan running"); render();
  };
  document.querySelectorAll("[data-wid]").forEach((row) => {
    const wid = row.dataset.wid;
    const w = watches.find((x) => String(x.id) === wid);
    row.querySelectorAll("[data-wa]").forEach((b) => (b.onclick = async () => {
      const a = b.dataset.wa;
      if (a === "check") { await api(`/sales/watches/${wid}/check`, { body: {} }); toast("Scanning…"); return; }
      if (a === "delete") { if (!confirm(`Stop watching ${w.name}?`)) return; await api(`/sales/watches/${wid}`, { method: "DELETE" }); }
      if (a === "toggle") await api(`/sales/watches/${wid}`, { method: "PATCH", body: { enabled: !w.enabled } });
      if (a === "js") await api(`/sales/watches/${wid}`, { method: "PATCH", body: { render_js: !w.render_js } });
      render();
    }));
    row.querySelectorAll("[data-wf]").forEach((inp) => (inp.onchange = async () => {
      await api(`/sales/watches/${wid}`, { method: "PATCH", body: { [inp.dataset.wf]: Number(inp.value) } });
      toast("Saved"); render();
    }));
  });
  document.querySelectorAll("[data-filter]").forEach((b) => (b.onclick = () => { dealFilter = b.dataset.filter; render(); }));
  document.querySelectorAll("[data-did]").forEach((card) => {
    const did = card.dataset.did;
    card.querySelector("[data-da=dismiss]").onclick = async () => { await api(`/sales/deals/${did}/dismiss`, { body: {} }); render(); };
    card.querySelector("[data-da=track]").onclick = async () => {
      const sel = card.querySelector("select");
      const r = await api(`/sales/deals/${did}/track`, { body: { item_id: sel && sel.value ? Number(sel.value) : null } });
      toast("Added to your list and tracking"); location.hash = "#/item/" + r.item_id;
    };
  });
}

function dealCard(d, items) {
  const sc = d.score;
  const cls = sc == null ? "" : sc >= 80 ? "buy" : sc >= 50 ? "watch" : "";
  return `<div class="card deal" data-did="${d.id}">
    <div class="deal-img">${d.image_url ? `<img src="${esc(d.image_url)}" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">` : "🏷️"}
      <span class="deal-badge">−${Math.round(d.discount)}%</span></div>
    <div class="muted small">${esc(d.shop)}${d.brand ? " · " + esc(d.brand) : ""}</div>
    <a href="${esc(d.url)}" target="_blank" rel="noopener noreferrer"><b>${esc(d.title)}</b></a>
    <div class="row"><span class="deal-price">${money(d.price, d.currency)}</span>${d.old_price ? `<s class="muted">${money(d.old_price, d.currency)}</s>` : ""}</div>
    ${sc != null ? `<div class="small"><span class="pill ${cls}">${sc}/100</span> ${esc(d.reason)}</div>` : '<div class="small muted">not rated yet</div>'}
    ${d.item_name ? `<div class="small">🛒 matches <b>${esc(d.item_name)}</b></div>` : ""}
    <div class="row small" style="margin-top:6px">
      ${d.item_name ? "" : `<select style="flex:1"><option value="">as new item</option>${items.map((i) => `<option value="${i.id}">→ ${esc(i.name)}</option>`).join("")}</select>`}
      <button data-da="track">+ Track</button><button data-da="dismiss">${d.dismissed ? "restore" : "dismiss"}</button></div>
  </div>`;
}

render();
connectEvents();
setInterval(refreshStatus, 60000);
