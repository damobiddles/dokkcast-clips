// Posting Desk: a private library of each client's clips, captions and covers, to download and post anywhere.
// A client's link (?c=...) shows that client's episodes and nothing of anyone else's; the server does the filtering.
// The older per-episode links (?e=...) still open their one episode. With the admin key: every client, episode and upload.
const NAMES = { tiktok: "TikTok", instagram: "Instagram", youtube: "YouTube Shorts", linkedin: "LinkedIn" };
const ORDER = ["tiktok", "instagram", "youtube", "linkedin"];
const MAX = 19900000;            // a file is streamed back whole, and the server streams at most 20 MB
const PART = 3 * 1024 * 1024;    // upload size per request (the server takes up to about 4.5 MB)
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const local = {
  get(k) { try { return localStorage.getItem(k) || ""; } catch (e) { return ""; } },
  set(k, v) { try { v ? localStorage.setItem(k, v) : localStorage.removeItem(k); } catch (e) {} },
};
const q = new URLSearchParams(location.search);
const clean = v => (v || "").replace(/[^A-Za-z0-9_-]/g, "");
const CLIENT_LINK = clean(q.get("c")), EP_LINK = clean(q.get("e"));
const LINKED = !!(CLIENT_LINK || EP_LINK);
const clientUrl = share => location.origin + "/?c=" + encodeURIComponent(share);
const S = { clients: [], episodes: [], client: null, admin: false, loaded: false, err: "", key: local.get("desk.key"), busy: false,
            view: local.get("desk.view"), ep: "" };

const media = id => "/media/" + encodeURIComponent(id);
const slug = s => String(s).toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60) || "episode";
const newId = () => (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2) + Date.now()).replace(/[^a-zA-Z0-9]/g, "");
const niceDate = iso => { const d = new Date(iso); return isNaN(d) ? "" : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }); };
const byClip = (a, b) => (parseInt(a.clip) || 0) - (parseInt(b.clip) || 0) || String(a.clip).localeCompare(String(b.clip));
const newest = (a, b) => String(b.addedAt || "").localeCompare(String(a.addedAt || ""));

async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (S.key && !LINKED) headers["x-admin-key"] = S.key;
  const res = await fetch(path, Object.assign({}, opts, { headers }));
  let body = null; try { body = await res.json(); } catch (e) {}
  if (!res.ok) { const err = new Error((body && body.error) || `The server said ${res.status}.`); err.status = res.status; throw err; }
  return body;
}
const send = (path, method, body) => api(path, { method, headers: { "content-type": "application/json" }, body: JSON.stringify(body || {}) });

async function load() {
  if (!LINKED && !S.key) { S.loaded = true; render(); return; }
  try {
    const st = await api("/api/state" + (CLIENT_LINK ? "?c=" + CLIENT_LINK : EP_LINK ? "?e=" + EP_LINK : ""));
    S.admin = !!st.admin && !LINKED;
    S.client = st.client || null;
    S.clients = (st.clients || []).sort((a, b) => a.name.localeCompare(b.name));
    S.episodes = (st.episodes || []).sort(newest);
    S.err = "";
    if (S.offline) { S.offline = false; showNotice(""); }
  } catch (e) {
    if (S.loaded && e.status !== 404 && e.status !== 403) { S.offline = true; showNotice("Couldn't refresh. Check your connection."); return; }
    S.err = e.status === 404 ? "This link doesn't open anything any more. Ask whoever sent it for a new one."
          : e.status === 403 ? "The admin key isn't right any more. Lock, then unlock again."
          : "The clips couldn't load. Check your connection and reload.";
    if (e.status === 404) S.episodes = [];
  }
  S.loaded = true;
  if (S.busy) return;
  render();
  // the minute's refresh mustn't undo a half-done change in Manage (an open dropdown, a "press again", a rename)
  const a = $("admin");
  const busyHere = a.contains(document.activeElement) && /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName);
  if (!busyHere && !a.querySelector("[data-armed='1'], .renaming")) renderAdmin();
}
function showNotice(text) { const n = $("notice"); n.textContent = text; n.hidden = !text; }

// ---------- the library
function libraryEpisodes() {
  if (!S.admin) return S.episodes;
  if (S.view === "none") return S.episodes.filter(e => !e.client || !S.clients.some(c => c.id === e.client));
  return S.episodes.filter(e => e.client === S.view);
}

function render() {
  $("admin-toggle").hidden = LINKED;
  $("view").hidden = !S.admin;
  if (!LINKED && !S.key) {
    $("h1").textContent = "Posting Desk"; $("eps-nav").innerHTML = ""; $("help-btn").hidden = true;
    $("list").dataset.sig = "";
    $("list").innerHTML = `<div class="empty"><b>Open the link you were sent</b>Each client has their own private link. Ask whoever sent you here for it.</div>`;
    return;
  }
  $("help-btn").hidden = false;
  if (S.admin) {  // whose library the admin is looking at
    if (!S.view || (S.view !== "none" && !S.clients.some(c => c.id === S.view))) S.view = S.clients[0] ? S.clients[0].id : "none";
    const loose = S.episodes.filter(e => !e.client || !S.clients.some(c => c.id === e.client)).length;
    $("view").innerHTML = S.clients.map(c => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("") +
      (loose || !S.clients.length ? `<option value="none">No client yet (${loose})</option>` : "");
    $("view").value = S.view;
  }
  const title = S.client ? S.client.name : S.admin ? "Posting Desk" : LINKED && !S.loaded ? "" : (S.episodes[0] || {}).title || "Posting Desk";
  $("h1").textContent = title;
  document.title = title === "Posting Desk" ? title : title + " · Posting Desk";

  const eps = libraryEpisodes();
  if (!eps.some(e => e.id === S.ep)) S.ep = eps[0] ? eps[0].id : "";
  const nav = $("eps-nav");
  nav.innerHTML = eps.length > 1 ? eps.map(e => `<button class="tab" data-ep="${esc(e.id)}" aria-pressed="${e.id === S.ep}">${esc(e.title)}
      <span class="n" aria-label="${(e.posts || []).length} clips">${(e.posts || []).length}</span></button>`).join("") : "";
  nav.querySelectorAll("[data-ep]").forEach(b => b.onclick = () => { S.ep = b.dataset.ep; render(); window.scrollTo({ top: 0, behavior: "smooth" }); });
  const on = nav.querySelector('[aria-pressed="true"]'); if (on) on.scrollIntoView({ block: "nearest", inline: "nearest" });

  const list = $("list");
  if (!S.loaded) { list.innerHTML = `<div class="skel" aria-label="Loading the clips"><i></i><i></i></div>`.repeat(2); return; }
  if (S.err) { list.dataset.sig = ""; list.innerHTML = `<div class="empty"><b>Something's not right</b>${esc(S.err)}</div>`; return; }
  if (!eps.length) {
    list.dataset.sig = "";
    list.innerHTML = S.admin ? `<div class="empty"><b>Nothing here yet</b>Add an episode zip under Manage, or move an episode to this client.</div>`
                             : `<div class="empty"><b>No clips yet</b>New episodes appear here as soon as they're added.</div>`;
    return;
  }
  const ep = eps.find(e => e.id === S.ep);
  // keep a playing video playing: only rebuild when something visible changed
  const sig = JSON.stringify([ep.id, ep.addedAt, (ep.posts || []).length]);
  if (sig === list.dataset.sig) return;
  list.dataset.sig = sig;
  const head = document.createElement("div"); head.className = "ep-head";
  head.innerHTML = `<h2>${esc(ep.title)}</h2><span class="note">${(ep.posts || []).length} clip${(ep.posts || []).length === 1 ? "" : "s"}${ep.addedAt ? " · added " + esc(niceDate(ep.addedAt)) : ""}</span>`;
  list.replaceChildren(head, ...[...(ep.posts || [])].sort(byClip).map(p => clipCard(ep, p)));
  list.classList.remove("in"); void list.offsetWidth; list.classList.add("in");
}

function clipCard(e, p) {
  const pls = ORDER.filter(pl => p.platforms && p.platforms[pl]);
  const d = document.createElement("article");
  d.className = "clip";
  d.innerHTML = `<div class="pv"></div><div class="info"><div class="clip-head"><span class="num">Clip ${esc(p.clip)}</span><h3>${esc(p.title || "")}</h3></div><div class="pls"></div></div>`;
  // one preview and download per shape: TikTok, Instagram and YouTube share the portrait clip
  const shapes = [...new Set(pls.map(pl => p.platforms[pl].shape || pl))];
  const pv = d.querySelector(".pv"), rows = d.querySelector(".pls");
  const name = sh => `${e.title} clip ${p.clip} ${sh}`.replace(/[\\/:*?"<>|]+/g, " ");
  const showShape = sh => {
    const pl = pls.find(k => (p.platforms[k].shape || k) === sh && p.platforms[k].video) || pls.find(k => (p.platforms[k].shape || k) === sh);
    const x = p.platforms[pl];
    pv.dataset.shape = sh;
    pv.innerHTML = (x.video ? `<video controls preload="none" playsinline src="${media(x.video)}"${x.cover ? ` poster="${media(x.cover)}"` : ""}></video>`
        : `<div class="missing">${esc(x.missing || "This video isn't on the desk.")}</div>`) +
      (shapes.length > 1 ? `<div class="seg" role="group" aria-label="Shape">${shapes.map(s => `<button data-shape="${esc(s)}" aria-pressed="${s === sh}">${esc(s[0].toUpperCase() + s.slice(1))}</button>`).join("")}</div>` : "") +
      `<div class="dl">${x.video ? `<a class="btn primary" href="${media(x.video)}?download=${encodeURIComponent(name(sh) + ".mp4")}" download>Download video</a>` : ""}
        ${x.cover ? `<a class="btn" href="${media(x.cover)}?download=${encodeURIComponent(name(sh) + " cover.png")}" download>Cover</a>` : ""}</div>`;
    pv.querySelectorAll("[data-shape]").forEach(b => b.onclick = () => showShape(b.dataset.shape));
    rows.querySelectorAll(".shape").forEach(b => b.classList.toggle("on", b.dataset.shape === sh));
  };
  for (const pl of pls) rows.appendChild(platformRow(p, pl, showShape));
  showShape(shapes[0]);
  return d;
}

function platformRow(p, pl, showShape) {
  const x = p.platforms[pl], sh = x.shape || pl;
  const r = document.createElement("div");
  r.className = "pl";
  r.innerHTML = `<div class="pl-head"><span class="pname">${esc(NAMES[pl] || pl)}</span>
      ${x.shape ? `<button class="shape" data-shape="${esc(sh)}" title="Show the ${esc(sh)} video">${esc(x.shape)}</button>` : ""}
      <span class="spacer"></span>
      ${pl === "youtube" && x.title ? `<button class="c-title">Copy title</button>` : ""}
      <button class="c-cap">Copy caption</button></div>
    ${pl === "youtube" && x.title ? `<div class="yt">${esc(x.title)}</div>` : ""}
    <div class="cap">${esc(x.caption || "")}</div>
    <button class="more" hidden>Show all</button>`;
  const cap = r.querySelector(".cap"), more = r.querySelector(".more");
  requestAnimationFrame(() => { if (cap.scrollHeight > cap.clientHeight + 2) more.hidden = false; });
  more.onclick = () => { cap.classList.toggle("open"); more.textContent = cap.classList.contains("open") ? "Show less" : "Show all"; };
  r.querySelector(".c-cap").onclick = ev => copy(ev.currentTarget, x.caption || "");
  const ct = r.querySelector(".c-title"); if (ct) ct.onclick = ev => copy(ev.currentTarget, x.title || "");
  const sb = r.querySelector(".shape"); if (sb) sb.onclick = () => showShape(sh);
  return r;
}

async function copy(btn, text) {
  let ok = true;
  try { await navigator.clipboard.writeText(text); }
  catch (e) {
    const t = document.createElement("textarea"); t.value = text; t.style.position = "fixed"; t.style.opacity = "0";
    document.body.appendChild(t); t.select(); try { ok = document.execCommand("copy"); } catch (e2) { ok = false; } t.remove();
  }
  flash(btn, ok ? "Copied" : "Select and copy it by hand");
}
function flash(btn, msg, ms = 1400) {
  if (!btn.dataset.label) btn.dataset.label = btn.textContent;
  btn.textContent = msg; btn.classList.add("done-msg");
  $("live").textContent = msg;
  clearTimeout(btn._t); btn._t = setTimeout(() => { btn.textContent = btn.dataset.label; btn.classList.remove("done-msg"); }, ms);
}
// a button that needs a second press within 4 seconds, for things that can't be undone
function armed(btn, warn, label) {
  if (btn.dataset.armed === "1") return true;
  btn.dataset.armed = "1"; btn.textContent = warn;
  setTimeout(() => { btn.dataset.armed = ""; btn.textContent = label; }, 4000);
  return false;
}

// ---------- admin: unlock, clients, episodes
$("admin-toggle").onclick = () => {
  const panel = S.key ? $("admin") : $("key-panel");
  panel.hidden = !panel.hidden;
  $("admin-toggle").setAttribute("aria-expanded", String(!panel.hidden));
  if (!S.key && !panel.hidden) $("key").focus();
};
$("key-form").onsubmit = async ev => {
  ev.preventDefault();
  S.key = $("key").value.trim();
  try { await api("/api/admin"); local.set("desk.key", S.key); $("key-panel").hidden = true; $("admin").hidden = false; $("key").value = ""; $("key-note").textContent = ""; load(); }
  catch (e) { S.key = ""; $("key-note").textContent = e.status === 403 ? "That admin key isn't right." : e.message; $("key-note").className = "note err"; }
};
$("lock").onclick = () => { S.key = ""; S.admin = false; local.set("desk.key", ""); $("admin").hidden = true; load(); };
$("view").onchange = ev => { S.view = ev.target.value; local.set("desk.view", S.view); render(); };
$("add").onclick = () => $("zip").click();
$("zip").onchange = ev => { const f = ev.target.files[0]; if (f) addZip(f); };
$("client-form").onsubmit = async ev => {
  ev.preventDefault();
  const name = $("client-name").value.trim(); if (!name) return;
  $("client-note").textContent = "";
  try { const r = await send("/api/client", "POST", { name }); $("client-name").value = ""; S.view = r.client.id; local.set("desk.view", S.view); $("client-name").blur(); load(); }
  catch (e) { $("client-note").textContent = e.message; }
};

let zipping = null;
const zipLib = () => zipping || (zipping = new Promise((ok, no) => {
  if (window.JSZip) return ok();
  const t = document.createElement("script"); t.src = "jszip.min.js"; t.onload = ok;
  t.onerror = () => { zipping = null; no(new Error("Couldn't load the zip reader. Check your connection and try again.")); };
  document.head.appendChild(t);
}));
function readKit(html) {
  const m = html.match(/const D = (\{[\s\S]*?\});\s*\n\s*const NAMES/);
  if (!m) throw new Error("This zip's kit.html doesn't have the posts in it. Make the kit again in Offcuts and try once more.");
  return JSON.parse(m[1]);
}

async function uploadFile(blob, type, onPart) {
  const id = newId(), parts = [];
  for (let off = 0, n = 0; off < blob.size; off += PART, n++) {
    const piece = blob.slice(off, off + PART);
    let tries = 0;
    for (;;) {
      try { await api(`/api/file/${id}/part/${n}`, { method: "PUT", headers: { "content-type": "application/octet-stream" }, body: piece }); break; }
      catch (e) { if (++tries >= 3 || e.status === 403) throw e; await new Promise(r => setTimeout(r, 1500 * tries)); }
    }
    parts.push(piece.size); onPart && onPart(piece.size);
  }
  await api(`/api/file/${id}/meta`, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ type, size: blob.size, parts }) });
  return id;
}

async function addZip(file) {
  const up = $("up"), bar = $("bar"), note = $("upnote");
  const say = (t, err) => { note.textContent = t; note.className = "note" + (err ? " err" : ""); };
  up.hidden = false; bar.style.width = "0%"; $("add").disabled = true; S.busy = true;
  try {
    say("Opening the zip…");
    await zipLib();
    const zip = await JSZip.loadAsync(file);
    const kits = Object.keys(zip.files).filter(n => /(^|\/)kit\.html$/.test(n) && !/__MACOSX/.test(n)).sort((a, b) => a.length - b.length);
    if (!kits.length) throw new Error("There's no kit.html in this zip. Choose an episode zip from Ready to post.");
    const root = kits[0].slice(0, -"kit.html".length);
    const D = readKit(await zip.file(kits[0]).async("string"));
    const title = file.name.replace(/\.zip$/i, "") || D.episode;
    const epId = slug(title);  // the zip name carries the show, so two clients' "Episode 1" don't collide
    const shapes = D.shapes || {};

    const jobs = new Map(), byShape = {};  // zip path -> content type; one video per post and shape
    const posts = (D.posts || []).map(p => {
      const platforms = {};
      for (const pl of ORDER) {
        const given = p.files && p.files[pl];
        if (!given) continue;
        const shape = shapes[pl] || "";
        const cover = `${p.dir}/cover ${shape}.png`, desk = `${p.dir}/${shape}-desk.mp4`, key = `${p.dir}|${shape}`;
        const rel = byShape[key] || (zip.file(root + desk) ? desk : given);
        byShape[key] = rel;
        jobs.set(rel, "video/mp4");
        const hasCover = !!zip.file(root + cover);
        if (hasCover) jobs.set(cover, "image/png");
        platforms[pl] = { shape, rel, coverRel: hasCover ? cover : null,
                          caption: (p.copy || {})[pl] || "", title: pl === "youtube" ? (p.copy || {}).youtube_title || "" : "" };
      }
      return { clip: String(p.clip), title: p.title || "", when: p.when, platforms };
    });

    // sizes first, so the progress bar moves with the bytes
    const files = [];
    for (const [rel, type] of jobs) { const f = zip.file(root + rel); files.push({ rel, type, f, size: f ? f._data.uncompressedSize || 0 : 0 }); }
    const total = files.reduce((a, x) => a + x.size, 0) || 1;
    let sent = 0;
    const ids = {}, failed = {};
    for (const [i, x] of files.entries()) {
      say(`Uploading file ${i + 1} of ${files.length}…`);
      if (!x.f) { failed[x.rel] = "This video wasn't in the zip."; continue; }
      const b = new Blob([await x.f.async("blob")], { type: x.type });
      if (b.size > MAX) { failed[x.rel] = `This video is ${(b.size / 1e6).toFixed(0)} MB, too big for the desk. Post it from the episode zip.`; sent += x.size; continue; }
      try { ids[x.rel] = await uploadFile(b, x.type, n => { sent += n; bar.style.width = Math.min(100, Math.round(100 * sent / total)) + "%"; }); }
      catch (e) { if (e.status === 403) throw new Error("The admin key isn't right any more. Press Lock, then unlock again."); failed[x.rel] = "This file didn't upload. Add the episode again to retry."; }
    }
    bar.style.width = "100%";
    for (const p of posts) for (const x of Object.values(p.platforms)) {
      x.video = ids[x.rel] || null; if (!x.video) x.missing = failed[x.rel];
      x.cover = x.coverRel ? ids[x.coverRel] || null : null;
      delete x.rel; delete x.coverRel;
    }
    say("Saving the posts…");
    await api(`/api/episode/${epId}`, { method: "PUT", headers: { "content-type": "application/json" },
      body: JSON.stringify({ title, episode: D.episode || title, tz: D.tz || "Europe/London", posts, files: Object.values(ids), addedAt: new Date().toISOString(),
              client: $("add-client").value || undefined }) });
    const bad = Object.keys(failed).length;
    if ($("add-client").value) { S.view = $("add-client").value; local.set("desk.view", S.view); }
    say(`${title} is on the desk: ${posts.length} posts${bad ? `. ${bad} file${bad > 1 ? "s" : ""} couldn't be uploaded, and their posts say so` : ""}. It's in its client's library.`, !!bad);
  } catch (err) {
    say(err && err.message ? err.message : "That zip couldn't be read. Try again.", true);
  }
  S.busy = false; $("add").disabled = false; $("zip").value = "";
  load();
}

function renderAdmin() {
  if (!S.admin) return;
  const add = $("add-client"), was = add.value || S.view;
  add.innerHTML = S.clients.map(c => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("") + `<option value="">No client yet</option>`;
  add.value = S.clients.some(c => c.id === was) ? was : S.clients[0] ? S.clients[0].id : "";
  const count = id => S.episodes.filter(e => e.client === id).length;
  $("clients").innerHTML = S.clients.length ? "" : `<div class="note">No clients yet. Add one below, then add episodes to it.</div>`;
  for (const c of S.clients) {
    const row = document.createElement("div"); row.className = "eprow";
    row.innerHTML = `<span class="name"><b>${esc(c.name)}</b><br><span class="note">${count(c.id)} episode${count(c.id) === 1 ? "" : "s"}</span></span>
      <button class="primary c-link">Copy link</button><a class="btn" href="${esc(clientUrl(c.share))}" target="_blank" rel="noopener">Open ↗</a>
      <button class="ren">Rename</button><button class="n-link">New link</button><button class="rm">Remove</button>`;
    row.querySelector(".c-link").onclick = ev => copy(ev.currentTarget, clientUrl(c.share));
    row.querySelector(".ren").onclick = () => {
      const label = row.querySelector(".name");
      label.classList.add("renaming");
      label.innerHTML = `<form class="row"><input type="text" value="${esc(c.name)}" aria-label="Client name" maxlength="80"><button class="primary" type="submit">Save</button><button type="button" class="ghost">Cancel</button></form>`;
      const f = label.querySelector("form"), input = f.querySelector("input");
      input.focus(); input.select();
      f.querySelector(".ghost").onclick = () => { label.classList.remove("renaming"); renderAdmin(); };
      f.onsubmit = async ev => {
        ev.preventDefault();
        const name = input.value.trim();
        if (name && name !== c.name) { try { await send(`/api/client/${c.id}`, "PATCH", { name }); } catch (e) { $("client-note").textContent = e.message; } }
        label.classList.remove("renaming"); load();
      };
    };
    row.querySelector(".n-link").onclick = async ev => {
      const b = ev.currentTarget;
      if (!armed(b, "Old link stops working. Press again", "New link")) return;
      b.disabled = true;
      try { await send(`/api/client/${c.id}/newlink`, "POST"); } catch (e) { $("client-note").textContent = "Couldn't make a new link. Try again."; }
      b.dataset.armed = ""; load();
    };
    row.querySelector(".rm").onclick = async ev => {
      const b = ev.currentTarget;
      if (count(c.id)) { flash(b, "Move or remove its episodes first", 2500); return; }
      if (!armed(b, "Press again to remove", "Remove")) return;
      try { await send(`/api/client/${c.id}`, "DELETE"); } catch (e) { $("client-note").textContent = e.message; }
      b.dataset.armed = ""; load();
    };
    $("clients").appendChild(row);
  }
  const box = $("eps");
  if (!S.episodes.length) { box.innerHTML = `<div class="note">No episodes on the desk yet.</div>`; return; }
  box.replaceChildren(...S.episodes.map(e => {
    const row = document.createElement("div"); row.className = "eprow";
    const known = S.clients.some(c => c.id === e.client);
    row.innerHTML = `<span class="name"><b>${esc(e.title)}</b><br><span class="note">${(e.posts || []).length} clip${(e.posts || []).length === 1 ? "" : "s"}${e.addedAt ? ", added " + esc(niceDate(e.addedAt)) : ""}</span></span>
      <label class="note">Client <select class="mv" aria-label="Client for ${esc(e.title)}">${S.clients.map(c => `<option value="${esc(c.id)}" ${c.id === e.client ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
        <option value="" ${known ? "" : "selected"}>No client yet</option></select></label>
      <button class="rm">Remove</button>`;
    row.querySelector(".mv").onchange = async ev => {
      ev.target.disabled = true;
      try { await send(`/api/episode/${e.id}`, "PATCH", { client: ev.target.value }); } catch (er) { $("client-note").textContent = er.message; }
      ev.target.blur(); load();
    };
    row.querySelector(".rm").onclick = async ev => {
      const b = ev.currentTarget;
      if (!armed(b, "Press again to remove", "Remove")) return;
      b.disabled = true; b.textContent = "Removing…";
      try { await api(`/api/episode/${e.id}`, { method: "DELETE" }); b.dataset.armed = ""; load(); }
      catch (er) { b.disabled = false; b.dataset.armed = ""; b.textContent = "Couldn't remove it. Try again"; }
    };
    return row;
  }));
}

// ---------- help and start
$("help-btn").onclick = () => { const h = $("help"); h.hidden = !h.hidden; $("help-btn").setAttribute("aria-expanded", String(!h.hidden)); };
$("help-close").onclick = () => { $("help").hidden = true; $("help-btn").setAttribute("aria-expanded", "false"); };
document.addEventListener("keydown", ev => { if (ev.key === "Escape" && !$("help").hidden) $("help-close").click(); });
render();
load();
setInterval(() => { if (!document.hidden && !S.busy) load(); }, 60000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
