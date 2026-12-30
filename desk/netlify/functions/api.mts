// Posting Desk API: clients, their episodes and the clip files, all in Netlify Blobs.
// Each client has one private link (?c=...) that shows its own episodes and nothing of any other client.
//   GET    /api/state?c=<link>            one client's episodes (the client's private link)
//   GET    /api/state?e=<link>            one episode (the older per-episode links keep working)
//   GET    /api/state                     everything, for the admin
//   POST   /api/client                    {name}: a new client with its own link            admin
//   POST   /api/client/:id/newlink        a fresh client link (the old one stops working)   admin
//   PATCH  /api/client/:id                {name}: rename                                    admin
//   DELETE /api/client/:id                only once it has no episodes                      admin
//   PATCH  /api/episode/:id               {client}: which client the episode belongs to     admin
//   POST   /api/episode/:id/newlink       a fresh private link (the old one stops working)   admin
//   GET    /api/admin                     checks the admin key (header x-admin-key)
//   PUT    /api/file/:id/meta             {type, size, parts}      admin
//   PUT    /api/file/:id/part/:n          raw bytes (< 4 MB)       admin
//   PUT    /api/episode/:id               the episode's posts (+ client id, or clientName to file it by name)   admin
//   DELETE /api/episode/:id               episode and its files   admin
//   GET    /media/:id[?download=name]     a stored file, with Range support for video
//   GET    /api/rec                       every episode's record index (Offcuts' working files, kept online)   admin
//   GET    /api/rec/:ep                   one episode's index: {files: {path: {h, size, at}}}                  admin
//   GET    /api/rec/:ep/<path>            one record file, as Offcuts sent it (gzip)                         admin
//   PUT    /api/rec/:ep/<path>?h=<sha1>   store one record file (gzip, < 4 MB) and note it in the index      admin
//   DELETE /api/rec/:ep                   an episode's records                                               admin
//   /api/videos/...                       episode videos in Cloudflare R2, uploaded from the browser (../lib/videos.mts)  admin
import { getStore } from "@netlify/blobs"
import type { Config, Context } from "@netlify/functions"
import { videos } from "../lib/videos.mjs"

const store = () => getStore({ name: "desk", consistency: "strong" })
const SAFE = /^[A-Za-z0-9_-]{1,80}$/
const TYPES = new Set(["video/mp4", "video/quicktime", "image/png", "image/jpeg"])
const json = (data: unknown, status = 200) => Response.json(data, { status, headers: { "cache-control": "no-store" } })
const isAdmin = (req: Request) => {
  const key = Netlify.env.get("ADMIN_KEY") || "", got = req.headers.get("x-admin-key") || ""
  if (!key || got.length !== key.length) return false
  let diff = 0  // compare every character, so the time taken doesn't hint at the key
  for (let i = 0; i < key.length; i++) diff |= key.charCodeAt(i) ^ got.charCodeAt(i)
  return diff === 0
}
type Client = { id: string; name: string; share: string; createdAt?: string }
type Episode = { id: string; title?: string; share?: string; client?: string; files?: string[] } & Record<string, unknown>

async function all<T>(prefix: string): Promise<T[]> {
  const s = store()
  const list = await s.list({ prefix })
  return (await Promise.all(list.blobs.map(b => s.get(b.key, { type: "json" })))).filter(Boolean) as T[]
}
// what a client may see of an episode: never its links or the list of stored files
const shown = (ep: Episode) => { const { share, files, client, ...rest } = ep; return rest }

async function state(req: Request) {
  if (isAdmin(req)) {
    return json({ admin: true, clients: await all<Client>("client/"), episodes: await all<Episode>("ep/") })
  }
  const q = new URL(req.url).searchParams
  if (q.get("c")) {
    const client = await clientForLink(q.get("c"))
    if (!client) return json({ error: "This link doesn't open anything any more. Ask whoever sent it for a new one." }, 404)
    // filtered here on the server, so another client's episodes never reach the page
    const episodes = (await all<Episode>("ep/")).filter(ep => ep.client === client.id).map(shown)
    return json({ admin: false, client: { name: client.name }, episodes })
  }
  const ep = await episodeForLink(q.get("e"))
  if (!ep) return json({ error: "This link doesn't open an episode. Ask whoever sent it for a new one." }, 404)
  return json({ admin: false, episodes: [shown(ep)] })
}

async function clientForLink(link: string | null) {
  if (!link || !/^[A-Za-z0-9_-]{16,64}$/.test(link)) return null
  const s = store()
  const id = await s.get(`cshare/${link}`, { type: "text" })
  if (!id || !SAFE.test(id)) return null
  const c = await s.get(`client/${id}`, { type: "json" }) as Client | null
  return c && c.share === link ? c : null
}
async function makeClient(name: string) {
  const s = store()
  let cid = slug(name), n = 2
  while (await s.get(`client/${cid}`, { type: "text" })) cid = `${slug(name)}-${n++}`
  const client: Client = { id: cid, name, share: newLink(), createdAt: new Date().toISOString() }
  await s.set(`cshare/${client.share}`, cid)
  await s.setJSON(`client/${cid}`, client)
  return client
}
const slug = (t: string) => t.toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 50) || "client"

async function episodeForLink(link: string | null) {
  if (!link || !/^[A-Za-z0-9_-]{16,64}$/.test(link)) return null
  const s = store()
  const id = await s.get(`share/${link}`, { type: "text" })
  if (!id || !SAFE.test(id)) return null
  const ep = await s.get(`ep/${id}`, { type: "json" }) as { id: string; share?: string } | null
  return ep && ep.share === link ? ep : null
}

const newLink = () => {
  const a = new Uint8Array(18); crypto.getRandomValues(a)
  return btoa(String.fromCharCode(...a)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "")
}

async function media(req: Request, id: string) {
  const s = store()
  const meta = await s.get(`file/${id}/meta`, { type: "json" }) as { type: string; size: number; parts: number[] } | null
  if (!meta) return new Response("Not found", { status: 404 })
  const size = meta.size
  let start = 0, end = size - 1, status = 200
  const range = req.headers.get("range")
  const m = range && /bytes=(\d*)-(\d*)/.exec(range)
  if (m && (m[1] || m[2])) {
    if (m[1]) { start = +m[1]; end = m[2] ? Math.min(+m[2], size - 1) : size - 1 }
    else { start = Math.max(size - +m[2], 0) }
    if (start > end || start >= size) return new Response(null, { status: 416, headers: { "content-range": `bytes */${size}` } })
    status = 206
  }
  const headers: Record<string, string> = {
    "content-type": meta.type, "accept-ranges": "bytes", "content-length": String(end - start + 1),
    "cache-control": "private, max-age=31536000, immutable", "x-content-type-options": "nosniff",
  }
  if (status === 206) headers["content-range"] = `bytes ${start}-${end}/${size}`
  const dl = new URL(req.url).searchParams.get("download")
  if (dl) headers["content-disposition"] = `attachment; filename*=UTF-8''${encodeURIComponent(dl)}`
  // which stored parts cover start..end
  const offsets: [number, number, number][] = []
  let pos = 0
  meta.parts.forEach((len, n) => { if (pos + len > start && pos <= end) offsets.push([n, Math.max(start - pos, 0), Math.min(end - pos, len - 1)]); pos += len })
  const body = new ReadableStream({
    async pull(ctrl) {
      const next = offsets.shift()
      if (!next) return ctrl.close()
      const [n, a, b] = next
      const buf = await s.get(`file/${id}/${n}`, { type: "arrayBuffer" })
      if (!buf) return ctrl.error(new Error("missing part"))
      ctrl.enqueue(new Uint8Array(buf, a, b - a + 1))
    },
  })
  return new Response(body, { status, headers })
}

export default async (req: Request, context: Context) => {
  const url = new URL(req.url)
  const parts = url.pathname.split("/").filter(Boolean)  // ["api", ...] or ["media", id]
  const s = store()
  try {
    if (parts[0] === "media" && parts[1] && SAFE.test(parts[1]) && req.method === "GET") return await media(req, parts[1])
    const [, what, id, sub, n] = parts
    if (what === "state" && req.method === "GET") return await state(req)
    if (!isAdmin(req)) return json({ error: "That admin key isn't right." }, 403)
    if (what === "admin" && req.method === "GET") return json({ ok: true })
    if (what === "file" && id && SAFE.test(id) && req.method === "PUT") {
      if (sub === "meta") {
        // only what the desk serves, so a stored file can never come back as a web page
        const meta = await req.json().catch(() => null) as { type?: unknown; size?: unknown; parts?: unknown } | null
        const parts = Array.isArray(meta?.parts) ? meta.parts : []
        if (!meta || typeof meta.type !== "string" || !TYPES.has(meta.type) || !parts.length || parts.length > 1000
            || !parts.every(n => Number.isInteger(n) && n > 0) || parts.reduce((a: number, b: number) => a + b, 0) !== meta.size)
          return json({ error: "That file's details aren't right." }, 400)
        await s.setJSON(`file/${id}/meta`, { type: meta.type, size: meta.size, parts })
        return json({ ok: true })
      }
      if (sub === "part" && /^\d{1,3}$/.test(n || "")) { await s.set(`file/${id}/${+n}`, await req.arrayBuffer()); return json({ ok: true }) }
    }
    if (what === "rec") return await records(req, parts.slice(2))
    if (what === "videos") return await videos(req, parts.slice(2), k => Netlify.env.get(k))
    if (what === "client") {
      if (!id && req.method === "POST") {
        const name = String((await req.json().catch(() => ({})))?.name || "").trim().slice(0, 80)
        if (!name) return json({ error: "Give the client a name." }, 400)
        return json({ ok: true, client: await makeClient(name) })
      }
      if (!id || !SAFE.test(id)) return json({ error: "not found" }, 404)
      const old = await s.get(`client/${id}`, { type: "json" }) as Client | null
      if (!old) return json({ error: "That client isn't on the desk." }, 404)
      if (sub === "newlink" && req.method === "POST") {
        await s.delete(`cshare/${old.share}`)
        const share = newLink()
        await s.set(`cshare/${share}`, id)
        await s.setJSON(`client/${id}`, { ...old, share })
        return json({ ok: true, share })
      }
      if (!sub && req.method === "PATCH") {
        const name = String((await req.json().catch(() => ({})))?.name || "").trim().slice(0, 80)
        if (!name) return json({ error: "Give the client a name." }, 400)
        await s.setJSON(`client/${id}`, { ...old, name })
        return json({ ok: true })
      }
      if (!sub && req.method === "DELETE") {
        if ((await all<Episode>("ep/")).some(ep => ep.client === id))
          return json({ error: "Move or remove this client's episodes first." }, 409)
        await s.delete(`cshare/${old.share}`)
        await s.delete(`client/${id}`)
        return json({ ok: true })
      }
    }
    if (what === "episode" && id && SAFE.test(id)) {
      if (!sub && req.method === "PATCH") {
        const old = await s.get(`ep/${id}`, { type: "json" }) as Episode | null
        if (!old) return json({ error: "not found" }, 404)
        const client = String((await req.json().catch(() => ({})))?.client || "")
        if (client && !(SAFE.test(client) && await s.get(`client/${client}`, { type: "text" }))) return json({ error: "That client isn't on the desk." }, 400)
        await s.setJSON(`ep/${id}`, { ...old, client: client || undefined })
        return json({ ok: true })
      }
      if (sub === "newlink" && req.method === "POST") {
        const old = await s.get(`ep/${id}`, { type: "json" }) as { share?: string } | null
        if (!old) return json({ error: "not found" }, 404)
        if (old.share) await s.delete(`share/${old.share}`)
        const share = newLink()
        await s.set(`share/${share}`, id)
        await s.setJSON(`ep/${id}`, { ...old, share })
        return json({ ok: true, share })
      }
      if (req.method === "PUT") {
        const doc = await req.json().catch(() => null)
        if (!doc || typeof doc !== "object" || !Array.isArray(doc.posts)) return json({ error: "That episode has no posts in it." }, 400)
        if (typeof doc.title !== "string" || !doc.title.trim()) return json({ error: "That episode has no name." }, 400)
        const old = await s.get(`ep/${id}`, { type: "json" }) as Episode | null
        // never let one client's episode replace another's that happens to share the id
        if (old && old.title && doc.title && old.title !== doc.title)
          return json({ error: `"${old.title}" is already on the desk under this name. Rename the zip, or remove that episode first.` }, 409)
        const share = old?.share || newLink()  // adding an episode again keeps its link
        await s.set(`share/${share}`, id)
        // whose episode it is: as chosen, else as before, else the client named after the brand kit (made if new)
        let client = doc.client && SAFE.test(String(doc.client)) && await s.get(`client/${doc.client}`, { type: "text" }) ? String(doc.client) : old?.client
        if (!client && typeof doc.clientName === "string" && doc.clientName.trim()) {
          const name = doc.clientName.trim().slice(0, 80)
          const found = (await all<Client>("client/")).find(c => c.name.toLowerCase() === name.toLowerCase())
          client = found?.id || (await makeClient(name)).id
        }
        delete doc.clientName
        await s.setJSON(`ep/${id}`, { ...doc, id, share, client })
        // the files of the version this replaces, now unused (before, an episode with a client kept them forever)
        const keep = new Set(doc.files || [])
        for (const f of old?.files || []) if (!keep.has(f)) await deleteFile(f)
        const owner = client ? await s.get(`client/${client}`, { type: "json" }) as Client | null : null
        if (owner) return json({ ok: true, share, client: owner.id, clientName: owner.name, clientShare: owner.share })
        return json({ ok: true, share })
      }
      if (req.method === "DELETE") {
        const old = await s.get(`ep/${id}`, { type: "json" }) as { files?: string[]; share?: string } | null
        for (const f of old?.files || []) await deleteFile(f)
        if (old?.share) await s.delete(`share/${old.share}`)
        const t = await s.list({ prefix: `tick/${id}~` })  // from when the desk had Posted ticks
        await Promise.all(t.blobs.map(b => s.delete(b.key)))
        await s.delete(`ep/${id}`)
        return json({ ok: true })
      }
    }
    return json({ error: "not found" }, 404)
  } catch (e) {
    console.error(e)
    return json({ error: "Something went wrong on the server. Try again." }, 500)
  }
}

// Offcuts' records: each episode's transcript, picks, captions and settings (plus "_kits" and "_settings"), so the
// Desk holds the master copy and any Mac can carry on. Admin only; never served to a client link.
type RecIndex = { ep: string; files: Record<string, { h: string; size: number; at: string }> }
const recName = (s: string) => s.length > 0 && s.length <= 120 && !/[\/\x00-\x1f]/.test(s) && s !== "." && s !== ".."
const recPath = (p: string[]) => p.length > 0 && p.length <= 6 && p.join("/").length <= 400 && p.every(recName)

async function records(req: Request, rest: string[]) {
  const s = store()
  let seg: string[]
  try { seg = rest.map(decodeURIComponent) } catch { return json({ error: "bad path" }, 400) }
  const [ep, ...path] = seg
  if (!ep) {
    if (req.method !== "GET") return json({ error: "not found" }, 404)
    return json({ episodes: await all<RecIndex>("recidx/") })
  }
  if (!recName(ep)) return json({ error: "That episode name can't be stored." }, 400)
  const idxKey = `recidx/${ep}`
  if (!path.length) {
    if (req.method === "GET") return json((await s.get(idxKey, { type: "json" })) || { ep, files: {} })
    if (req.method === "DELETE") {
      const list = await s.list({ prefix: `rec/${ep}/` })
      await Promise.all(list.blobs.map(b => s.delete(b.key)))
      await s.delete(idxKey)
      return json({ ok: true })
    }
    return json({ error: "not found" }, 404)
  }
  if (!recPath(path)) return json({ error: "That file name can't be stored." }, 400)
  const key = `rec/${ep}/${path.join("/")}`
  if (req.method === "GET") {
    const buf = await s.get(key, { type: "arrayBuffer" })
    if (!buf) return json({ error: "not found" }, 404)
    return new Response(buf, { headers: { "content-type": "application/gzip", "cache-control": "no-store" } })
  }
  if (req.method === "PUT") {
    const h = new URL(req.url).searchParams.get("h") || ""
    if (!/^[0-9a-f]{40}$/.test(h)) return json({ error: "Send the file's sha1 as ?h=." }, 400)
    const body = await req.arrayBuffer()
    if (!body.byteLength || body.byteLength > 4_400_000) return json({ error: "That file is empty or too big for the records." }, 400)
    await s.set(key, body)
    const idx = ((await s.get(idxKey, { type: "json" })) || { ep, files: {} }) as RecIndex
    idx.files[path.join("/")] = { h, size: body.byteLength, at: new Date().toISOString() }
    await s.setJSON(idxKey, idx)
    return json({ ok: true })
  }
  return json({ error: "not found" }, 404)
}

async function deleteFile(id: string) {
  if (!SAFE.test(id)) return
  const s = store()
  const all = await s.list({ prefix: `file/${id}/` })
  await Promise.all(all.blobs.map(b => s.delete(b.key)))
}

export const config: Config = { path: ["/api/*", "/media/*"] }
