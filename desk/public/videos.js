// Episode videos for Offcuts: uploaded from the browser straight to Cloudflare R2 through short-lived signed
// links from the Desk (admin key only), in 64 MB pieces, four at a time. What has gone up is remembered in this
// browser, so choosing the same file again after a stop carries on instead of starting over.
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const local = {
  get(k) { try { return localStorage.getItem(k) || ""; } catch (e) { return ""; } },
  set(k, v) { try { v ? localStorage.setItem(k, v) : localStorage.removeItem(k); } catch (e) {} },
};
const S = { key: local.get("desk.key"), jobs: [], videos: [], unfinished: [], setup: null };
const PARALLEL = 4, TRIES = 5, BATCH = 20;

const size = n => n >= 1e9 ? (n / 1e9).toFixed(n >= 1e10 ? 0 : 1) + " GB" : n >= 1e6 ? Math.round(n / 1e6) + " MB" : Math.max(1, Math.round(n / 1e3)) + " KB";
const when = iso => { const d = new Date(iso); return isNaN(d) ? "" : d.toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }); };
const mins = s => s < 90 ? "under 2 min" : s < 3600 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " hours";
const say = t => { $("live").textContent = t; };
const notice = t => { $("notice").textContent = t; $("notice").hidden = !t; };
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function api(path, opts = {}) {
  const res = await fetch(path, Object.assign({}, opts, { headers: Object.assign({ "x-admin-key": S.key }, opts.headers || {}) }));
  let body = null; try { body = await res.json(); } catch (e) {}
  if (!res.ok) { const err = new Error((body && body.error) || `The Desk said ${res.status}.`); err.status = res.status; throw err; }
  return body;
}
const post = (what, body) => api("/api/videos/" + what, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });

// ---------- unlock
function showLocked() { $("key-panel").hidden = false; ["upload", "library", "setup"].forEach(id => $(id).hidden = true); }
$("key-form").onsubmit = async e => {
  e.preventDefault();
  S.key = $("key").value.trim();
  try { await api("/api/admin"); local.set("desk.key", S.key); $("key").value = ""; $("key-note").textContent = ""; $("key-panel").hidden = true; load(); }
  catch (err) { S.key = ""; $("key-note").textContent = err.status === 403 ? "That admin key isn't right." : err.message; $("key-note").className = "note err"; }
};
$("lock").onclick = () => {
  if (S.jobs.some(j => j.state === "up") && !confirm("An upload is running. Lock anyway? It stops, and carries on when you choose the file again.")) return;
  S.jobs.forEach(j => j.stop && j.stop());
  S.key = ""; local.set("desk.key", ""); showLocked();
};

// ---------- the library
async function load() {
  if (!S.key) return showLocked();
  try {
    const r = await api("/api/videos");
    S.setup = r.setup; S.videos = r.videos || []; S.unfinished = r.unfinished || [];
    notice("");
  } catch (e) {
    if (e.status === 403) { S.key = ""; local.set("desk.key", ""); showLocked(); $("key-note").textContent = "The admin key isn't right any more."; return; }
    notice(e.message);
  }
  $("setup").hidden = S.setup !== false;
  $("upload").hidden = $("library").hidden = !S.setup;
  renderLibrary();
}

function renderLibrary() {
  $("videos").innerHTML = S.videos.length ? S.videos.map((v, i) => `
    <div class="vid">
      <span class="name">${esc(v.name)}</span>
      <span class="meta">${size(v.size)} · ${esc(when(v.at))}</span>
      <button data-dl="${i}">Download</button>
      <button data-del="${i}" class="ghost">Delete</button>
    </div>`).join("") : `<div class="note">No videos yet.</div>`;
  const busy = new Set(S.jobs.filter(j => j.state === "up").map(j => j.uploadId));
  const open = S.unfinished.filter(u => !busy.has(u.uploadId));
  $("unfinished-wrap").hidden = !open.length;
  $("unfinished").innerHTML = open.map(u => `
    <div class="vid"><span class="name">${esc(u.name)}</span><span class="meta">started ${esc(when(u.at))}</span>
    <button data-abort="${esc(u.uploadId)}" data-key="${esc(u.key)}" class="ghost">Cancel</button></div>`).join("");
}

$("videos").onclick = async e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.dl) {
    const v = S.videos[+b.dataset.dl];
    b.disabled = true;
    try { const { url } = await post("link", { key: v.key, download: v.name }); location.href = url; }
    catch (err) { notice(err.message); }
    b.disabled = false;
  }
  if (b.dataset.del) {
    const v = S.videos[+b.dataset.del];
    if (b.dataset.sure !== "1") { b.dataset.sure = "1"; b.textContent = "Press again to delete"; b.classList.add("danger"); setTimeout(() => { if (b.isConnected) { b.dataset.sure = ""; b.textContent = "Delete"; b.classList.remove("danger"); } }, 4000); return; }
    b.disabled = true;
    try { await api("/api/videos?key=" + encodeURIComponent(v.key), { method: "DELETE" }); say(v.name + " deleted"); load(); }
    catch (err) { notice(err.message); b.disabled = false; }
  }
};
$("unfinished").onclick = async e => {
  const b = e.target.closest("button[data-abort]"); if (!b) return;
  b.disabled = true;
  try {
    await post("abort", { key: b.dataset.key, uploadId: b.dataset.abort });
    for (const k of Object.keys(localStorage)) if (k.startsWith("desk.vup:") && local.get(k).includes(b.dataset.abort)) local.set(k, "");
  } catch (err) { notice(err.message); }
  load();
};
$("refresh").onclick = load;

// ---------- uploading
const fileId = f => `desk.vup:${f.name}|${f.size}|${f.lastModified}`;
$("pick").onclick = () => $("file").click();
$("file").onchange = () => { [...$("file").files].forEach(add); $("file").value = ""; };
const drop = $("drop");
drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
drop.ondragleave = () => drop.classList.remove("over");
drop.ondrop = e => { e.preventDefault(); drop.classList.remove("over"); [...e.dataTransfer.files].forEach(add); };

function add(file) {
  if (!/^video\//.test(file.type) && !/\.(mov|mp4|m4v)$/i.test(file.name)) { notice(`${file.name} isn't a video.`); return; }
  if (S.jobs.some(j => j.file.name === file.name && j.file.size === file.size && j.state !== "done")) return;
  const job = { file, state: "wait", sent: 0, note: "Waiting", id: "j" + Math.random().toString(36).slice(2) };
  S.jobs.push(job);
  renderJobs();
  next();
}

function renderJobs() {
  $("jobs").innerHTML = S.jobs.map(j => `
    <div class="job" id="${j.id}">
      <div class="row"><span class="name">${esc(j.file.name)}</span><span class="note">${size(j.file.size)}</span>
        ${j.state === "up" ? `<button data-stop="${j.id}" class="ghost">Pause</button>` : ""}
        ${j.state === "paused" || j.state === "failed" ? `<button data-go="${j.id}">Carry on</button>` : ""}</div>
      <div class="progress"><i style="width:${(100 * j.sent / j.file.size).toFixed(1)}%"></i></div>
      <div class="note ${j.state === "failed" ? "err" : ""}">${esc(j.note)}</div>
    </div>`).join("");
}
function tick(j, now = j.sent) {
  const el = $(j.id); if (!el) return renderJobs();
  el.querySelector(".progress i").style.width = (100 * now / j.file.size).toFixed(1) + "%";
  el.querySelector(".note:last-child").textContent = j.note;
}
$("jobs").onclick = e => {
  const b = e.target.closest("button"); if (!b) return;
  const j = S.jobs.find(x => x.id === (b.dataset.stop || b.dataset.go)); if (!j) return;
  if (b.dataset.stop) { j.stop(); } else { j.state = "wait"; j.note = "Waiting"; renderJobs(); next(); }
};

function next() {
  if (S.jobs.some(j => j.state === "up")) return;
  const j = S.jobs.find(x => x.state === "wait");
  if (j) run(j);
}

let wake = null;
async function keepAwake(on) {
  try {
    if (on && !wake && navigator.wakeLock) { wake = await navigator.wakeLock.request("screen"); wake.onrelease = () => { wake = null; }; }
    if (!on && wake) { await wake.release(); wake = null; }
  } catch (e) {}
}
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && S.jobs.some(j => j.state === "up")) keepAwake(true); });
window.addEventListener("beforeunload", e => { if (S.jobs.some(j => j.state === "up")) { e.preventDefault(); e.returnValue = ""; } });

async function run(j) {
  const f = j.file;
  j.state = "up"; j.note = "Starting"; renderJobs(); keepAwake(true);
  let stopped = false;
  const controllers = new Set();
  j.stop = () => { stopped = true; controllers.forEach(c => c.abort()); };
  try {
    // carry on from before, if this browser started this same file and the upload is still open
    let saved = null; try { saved = JSON.parse(local.get(fileId(f)) || "null"); } catch (e) {}
    let done = {};
    if (saved) {
      try { (await post("uploaded", { key: saved.key, uploadId: saved.uploadId })).parts.forEach(p => { if (p.size === Math.min(saved.partSize, f.size - (p.n - 1) * saved.partSize)) done[p.n] = p.etag; }); }
      catch (e) { if (e.status === 403) throw e; saved = null; done = {}; }
    }
    if (!saved) {
      saved = await post("start", { name: f.name, size: f.size, type: f.type || (/\.mov$/i.test(f.name) ? "video/quicktime" : "video/mp4") });
      local.set(fileId(f), JSON.stringify({ key: saved.key, uploadId: saved.uploadId, partSize: saved.partSize }));
    }
    j.uploadId = saved.uploadId;
    renderLibrary();
    const ps = saved.partSize, count = Math.ceil(f.size / ps);
    const partLen = n => Math.min(ps, f.size - (n - 1) * ps);
    const todo = [];
    for (let n = 1; n <= count; n++) if (!done[n]) todo.push(n); else j.sent += partLen(n);
    const urls = {};
    const urlFor = async (n, fresh) => {
      if (!urls[n] || fresh) {
        const want = fresh ? [n] : todo.filter(x => !urls[x] && !done[x]).slice(0, BATCH);
        if (!want.includes(n)) want.unshift(n);
        Object.assign(urls, (await post("parts", { key: saved.key, uploadId: saved.uploadId, parts: want.slice(0, BATCH) })).urls);
      }
      return urls[n];
    };
    const t0 = Date.now(), base = j.sent;
    const progress = {};
    const show = () => {
      const now = j.sent + Object.values(progress).reduce((a, b) => a + b, 0);
      const rate = (now - base) / Math.max(1, (Date.now() - t0) / 1000);
      j.note = `${size(now)} of ${size(f.size)}` + (rate > 0 && now > base ? ` · ${size(rate)}/s · about ${mins((f.size - now) / rate)} left` : "");
      tick(j, now);
    };
    const putPart = (url, n, blob) => new Promise((resolve, reject) => {
      const x = new XMLHttpRequest();  // XHR, for upload progress within a 64 MB piece
      const c = { abort: () => x.abort() }; controllers.add(c);
      x.open("PUT", url);
      x.upload.onprogress = e => { progress[n] = e.loaded; show(); };
      x.onload = () => { controllers.delete(c); x.status >= 200 && x.status < 300 ? resolve(x.getResponseHeader("ETag")) : reject(Object.assign(new Error("R2 said " + x.status), { status: x.status })); };
      x.onerror = () => { controllers.delete(c); reject(new Error("network")); };
      x.onabort = () => { controllers.delete(c); reject(new Error("stopped")); };
      x.send(blob);
    });
    let i = 0;
    const worker = async () => {
      while (!stopped && i < todo.length) {
        const n = todo[i++];
        for (let t = 1; ; t++) {
          try {
            const etag = await putPart(await urlFor(n, t > 1), n, f.slice((n - 1) * ps, (n - 1) * ps + partLen(n)));
            if (!etag) throw Object.assign(new Error("Cloudflare R2 doesn't show the Desk each piece's ETag: its CORS settings need ExposeHeaders ETag."), { fatal: true });
            done[n] = etag; delete progress[n]; j.sent += partLen(n); show();
            break;
          } catch (e) {
            delete progress[n];
            if (stopped || e.fatal || e.status === 403 && t > 2 || t >= TRIES) throw e;
            j.note = "Connection hiccup: trying that piece again"; tick(j);
            await sleep(1500 * t * t);
          }
        }
      }
    };
    await Promise.all(Array.from({ length: Math.min(PARALLEL, todo.length || 1) }, worker));
    if (stopped) throw new Error("stopped");
    j.note = "Finishing"; tick(j);
    await post("complete", { key: saved.key, uploadId: saved.uploadId, parts: Object.entries(done).map(([n, etag]) => ({ n: +n, etag })) });
    local.set(fileId(f), "");
    j.state = "done"; j.sent = f.size; j.note = "Uploaded"; say(f.name + " uploaded");
  } catch (e) {
    if (e.message === "stopped" || stopped) { j.state = "paused"; j.note = `Paused at ${size(j.sent)}. Carry on whenever you like, even after closing this page (choose the same file again).`; }
    else if (e.status === 403 && e.message && !/R2/.test(e.message)) { j.state = "failed"; j.note = "The admin key isn't right any more: lock, unlock, then choose the file again."; }
    else { j.state = "failed"; j.note = (e.message === "network" ? "The connection dropped." : e.message) + " What's gone up is kept: press Carry on."; }
  }
  j.stop = null;
  renderJobs();
  if (!S.jobs.some(x => x.state === "up" || x.state === "wait")) keepAwake(false);
  load();
  next();
}

load();
