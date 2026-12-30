// Episode videos for Offcuts, kept in Cloudflare R2 (bucket offcuts-videos) rather than on the Mac.
// The browser uploads straight to R2 in big pieces through short-lived signed links, so a 20 GB video never
// passes through the Desk, and an upload that stops (lid closed, Wi-Fi dropped) carries on from where it got to.
// Every route here is admin-only (the caller checks the key). R2's keys live only in Netlify's environment:
//   R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, and R2_BUCKET (default offcuts-videos)
//   GET    /api/videos                     {setup, videos: [{key, name, size, at}], unfinished: [{key, name, uploadId, at}]}
//   POST   /api/videos/start               {name, size, type} -> {key, uploadId, partSize, parts}
//   POST   /api/videos/parts               {key, uploadId, parts: [n...]} -> {urls: {n: url}}   (an hour each)
//   POST   /api/videos/uploaded            {key, uploadId} -> {parts: [{n, etag, size}]}           (to carry on)
//   POST   /api/videos/complete            {key, uploadId, parts: [{n, etag}]}
//   POST   /api/videos/abort               {key, uploadId}
//   POST   /api/videos/link                {key, download?} -> {url}   (six hours: for the Mac to fetch, or to watch)
//   DELETE /api/videos?key=videos/...
import * as s3 from "./s3.mjs"

const PREFIX = "videos/"
const MIN_PART = 64 * 1024 * 1024  // 64 MB pieces: few enough requests, small enough to retry cheaply
const MAX_PARTS = 9000             // R2 and S3 allow 10,000
const MAX_SIZE = 500 * 1024 ** 3   // 500 GB, far beyond any episode
const json = (data: unknown, status = 200) => Response.json(data, { status, headers: { "cache-control": "no-store" } })

export function config(env: (k: string) => string | undefined): s3.S3Config | null {
  const account = env("R2_ACCOUNT_ID"), id = env("R2_ACCESS_KEY_ID"), secret = env("R2_SECRET_ACCESS_KEY")
  if (!account || !id || !secret) return null
  const endpoint = env("R2_ENDPOINT") || `https://${account}.r2.cloudflarestorage.com`  // R2_ENDPOINT: only for testing
  return { endpoint, bucket: env("R2_BUCKET") || "offcuts-videos", accessKeyId: id, secretAccessKey: secret, region: "auto" }
}

export const partSize = (size: number) => Math.max(MIN_PART, Math.ceil(size / MAX_PARTS / (1024 * 1024)) * 1024 * 1024)

// "Jess Wright – full ep.MOV" -> videos/2026-12-30-jess-wright-full-ep-3f9a.mov : readable, and never clashes
export function newKey(name: string, now = new Date()) {
  const ext = (name.match(/\.([A-Za-z0-9]{1,5})$/)?.[1] || "mp4").toLowerCase()
  const stem = name.replace(/\.[^.]*$/, "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "")
    .toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "video"
  const rand = [...crypto.getRandomValues(new Uint8Array(3))].map(b => b.toString(16).padStart(2, "0")).join("")
  return `${PREFIX}${now.toISOString().slice(0, 10)}-${stem}-${rand}.${ext}`
}
const okKey = (k: unknown): k is string => typeof k === "string" && k.startsWith(PREFIX) && k.length < 200 && /^videos\/[a-z0-9.-]+$/.test(k)
const okId = (u: unknown): u is string => typeof u === "string" && u.length > 0 && u.length < 1024
const nameOf = (key: string) => key.slice(PREFIX.length)

export async function videos(req: Request, rest: string[], env: (k: string) => string | undefined) {
  const cfg = config(env)
  const [what] = rest
  if (!cfg) {
    if (!what && req.method === "GET") return json({ setup: false, videos: [], unfinished: [] })
    return json({ error: "Video storage isn't set up yet: the Desk needs its Cloudflare R2 keys." }, 503)
  }
  try {
    if (!what && req.method === "GET") {
      const [list, open] = await Promise.all([s3.listObjects(cfg, PREFIX), s3.listUploads(cfg, PREFIX)])
      return json({
        setup: true,
        videos: list.filter(v => v.size > 0).sort((a, b) => b.at.localeCompare(a.at)).map(v => ({ ...v, name: nameOf(v.key) })),
        unfinished: open.map(u => ({ ...u, name: nameOf(u.key) })),
      })
    }
    if (!what && req.method === "DELETE") {
      const key = new URL(req.url).searchParams.get("key")
      if (!okKey(key)) return json({ error: "That isn't one of the Desk's videos." }, 400)
      await s3.deleteObject(cfg, key)
      return json({ ok: true })
    }
    if (req.method !== "POST") return json({ error: "not found" }, 404)
    const b = await req.json().catch(() => ({})) as Record<string, unknown>
    if (what === "start") {
      const name = String(b.name || "").slice(0, 200), size = Number(b.size), type = String(b.type || "")
      if (!name || !Number.isInteger(size) || size <= 0 || size > MAX_SIZE) return json({ error: "That file's details aren't right." }, 400)
      if (type && !/^video\//.test(type)) return json({ error: "Only video files go here." }, 400)
      const key = newKey(name)
      const uploadId = await s3.createMultipart(cfg, key, type || "video/mp4")
      const ps = partSize(size)
      return json({ key, uploadId, partSize: ps, parts: Math.ceil(size / ps) })
    }
    if (!okKey(b.key)) return json({ error: "That isn't one of the Desk's videos." }, 400)
    const key = b.key
    if (what === "link") {
      const download = b.download ? String(b.download).slice(0, 200) : undefined
      return json({ url: await s3.getUrl(cfg, key, 6 * 3600, download) })
    }
    if (!okId(b.uploadId)) return json({ error: "That upload isn't known." }, 400)
    const uploadId = b.uploadId
    if (what === "parts") {
      const ns = Array.isArray(b.parts) ? b.parts : []
      if (!ns.length || ns.length > 50 || !ns.every(n => Number.isInteger(n) && n >= 1 && n <= 10000))
        return json({ error: "Ask for 1 to 50 pieces at a time." }, 400)
      const urls: Record<string, string> = {}
      for (const n of ns as number[]) urls[n] = await s3.partUrl(cfg, key, uploadId, n)
      return json({ urls })
    }
    if (what === "uploaded") return json({ parts: await s3.listParts(cfg, key, uploadId) })
    if (what === "complete") {
      const parts = Array.isArray(b.parts) ? b.parts as { n: unknown; etag: unknown }[] : []
      if (!parts.length || parts.length > 10000 || !parts.every(p => Number.isInteger(p?.n) && typeof p?.etag === "string" && (p.etag as string).length < 200))
        return json({ error: "That upload's pieces aren't right." }, 400)
      await s3.completeMultipart(cfg, key, uploadId, parts as { n: number; etag: string }[])
      return json({ ok: true, key })
    }
    if (what === "abort") { await s3.abortMultipart(cfg, key, uploadId); return json({ ok: true }) }
    return json({ error: "not found" }, 404)
  } catch (e) {
    if (e instanceof s3.S3Error) {
      const msg = e.code === "NoSuchUpload" ? "That upload has gone (finished, cancelled or too old): start it again."
        : e.code === "NoSuchBucket" ? `R2 has no bucket called ${cfg.bucket}.`
        : e.code === "InvalidAccessKeyId" || e.code === "SignatureDoesNotMatch" || e.status === 403 ? "Cloudflare R2 didn't accept the Desk's keys."
        : `Cloudflare R2 said: ${e.message}`
      return json({ error: msg }, e.status === 404 ? 404 : 502)
    }
    throw e
  }
}
