// A small S3 client for Cloudflare R2 (or any S3-compatible store), with AWS Signature Version 4 done by hand
// on WebCrypto, so the Desk needs no extra packages. Only what the Desk uses: multipart uploads, listing,
// deleting, and presigned links that let the browser (upload) or the Mac (download) talk to R2 directly,
// so big videos never pass through the Desk's functions.

export type S3Config = { endpoint: string; bucket: string; accessKeyId: string; secretAccessKey: string; region?: string }

const enc = new TextEncoder()
const hex = (buf: ArrayBuffer) => [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("")
const sha256 = async (data: string | Uint8Array<ArrayBuffer>) =>
  hex(await crypto.subtle.digest("SHA-256", typeof data === "string" ? enc.encode(data) : data))
async function hmac(key: ArrayBuffer | Uint8Array<ArrayBuffer>, data: string) {
  const k = await crypto.subtle.importKey("raw", key, { name: "HMAC", hash: "SHA-256" }, false, ["sign"])
  return crypto.subtle.sign("HMAC", k, enc.encode(data))
}
// RFC 3986, as S3 wants it: everything but A-Z a-z 0-9 - _ . ~ is percent-encoded
export const uriEncode = (s: string) =>
  encodeURIComponent(s).replace(/[!'()*]/g, c => "%" + c.charCodeAt(0).toString(16).toUpperCase())
const amzDate = (d: Date) => d.toISOString().replace(/[-:]/g, "").replace(/\.\d{3}/, "")

async function signingKey(secret: string, day: string, region: string) {
  let k = await hmac(enc.encode("AWS4" + secret), day)
  for (const part of [region, "s3", "aws4_request"]) k = await hmac(k, part)
  return k
}

/** Sign one request (Authorization header, or the address itself when presign is set). */
export async function sign(cfg: S3Config, o: {
  method: string; key?: string; query?: Record<string, string>; body?: string; presign?: number; now?: Date; bucketInPath?: boolean
}) {
  const region = cfg.region || "auto"
  const base = new URL(cfg.endpoint)
  const path = (o.bucketInPath === false ? "" : "/" + uriEncode(cfg.bucket))
    + (o.key ? "/" + o.key.split("/").map(uriEncode).join("/") : (o.bucketInPath === false ? "/" : ""))
  const now = o.now || new Date()
  const stamp = amzDate(now), day = stamp.slice(0, 8)
  const scope = `${day}/${region}/s3/aws4_request`
  const query: Record<string, string> = { ...(o.query || {}) }
  const host = base.host
  let payload = o.presign ? "UNSIGNED-PAYLOAD" : await sha256(o.body || "")
  const headers: Record<string, string> = { host }
  if (o.presign) {
    Object.assign(query, {
      "X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": `${cfg.accessKeyId}/${scope}`,
      "X-Amz-Date": stamp, "X-Amz-Expires": String(o.presign), "X-Amz-SignedHeaders": "host",
    })
  } else {
    headers["x-amz-content-sha256"] = payload
    headers["x-amz-date"] = stamp
  }
  const qs = Object.keys(query).sort().map(k => `${uriEncode(k)}=${uriEncode(query[k])}`).join("&")
  const names = Object.keys(headers).sort()
  const canonical = [o.method, path, qs, names.map(n => `${n}:${headers[n].trim()}\n`).join(""), names.join(";"), payload].join("\n")
  const toSign = ["AWS4-HMAC-SHA256", stamp, scope, await sha256(canonical)].join("\n")
  const signature = hex(await hmac(await signingKey(cfg.secretAccessKey, day, region), toSign))
  const url = `${base.origin}${path}${qs ? "?" + qs : ""}`
  if (o.presign) return { url: `${url}${qs ? "&" : "?"}X-Amz-Signature=${signature}`, headers: {} as Record<string, string> }
  const { host: _h, ...rest } = headers
  return {
    url,
    headers: { ...rest, authorization: `AWS4-HMAC-SHA256 Credential=${cfg.accessKeyId}/${scope}, SignedHeaders=${names.join(";")}, Signature=${signature}` },
  }
}

export class S3Error extends Error {
  status: number; code: string
  constructor(status: number, code: string, msg: string) { super(msg); this.status = status; this.code = code }
}

async function call(cfg: S3Config, method: string, key: string | undefined, query: Record<string, string> = {}, body?: string) {
  const { url, headers } = await sign(cfg, { method, key, query, body })
  const r = await fetch(url, { method, headers: body ? { ...headers, "content-type": "application/xml" } : headers, body })
  const text = await r.text()
  if (!r.ok) {
    const code = tag(text, "Code") || String(r.status)
    throw new S3Error(r.status, code, `${code}: ${tag(text, "Message") || r.statusText}`)
  }
  return text
}

const unxml = (s: string) => s.replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&")
const xmlEscape = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;")
export const tag = (xml: string, name: string) => { const m = xml.match(new RegExp(`<${name}>([\\s\\S]*?)</${name}>`)); return m ? unxml(m[1]) : "" }
const blocks = (xml: string, name: string) => [...xml.matchAll(new RegExp(`<${name}>([\\s\\S]*?)</${name}>`, "g"))].map(m => m[1])

export async function createMultipart(cfg: S3Config, key: string, type: string) {
  const { url, headers } = await sign(cfg, { method: "POST", key, query: { uploads: "" } })
  // content-type is not signed: R2 and S3 accept it alongside a header signature that leaves it out
  const r = await fetch(url, { method: "POST", headers: { ...headers, "content-type": type } })
  const text = await r.text()
  if (!r.ok) throw new S3Error(r.status, tag(text, "Code"), `${tag(text, "Code")}: ${tag(text, "Message") || r.statusText}`)
  return tag(text, "UploadId")
}

export const partUrl = (cfg: S3Config, key: string, uploadId: string, n: number, expires = 3600) =>
  sign(cfg, { method: "PUT", key, query: { partNumber: String(n), uploadId }, presign: expires }).then(s => s.url)

export const getUrl = (cfg: S3Config, key: string, expires = 6 * 3600, download?: string) =>
  sign(cfg, { method: "GET", key, presign: expires,
    query: download ? { "response-content-disposition": `attachment; filename="${download.replace(/["\\\r\n]/g, "")}"` } : {} }).then(s => s.url)

export async function listParts(cfg: S3Config, key: string, uploadId: string) {
  const out: { n: number; etag: string; size: number }[] = []
  let marker = ""
  for (;;) {
    const xml = await call(cfg, "GET", key, { uploadId, "max-parts": "1000", ...(marker ? { "part-number-marker": marker } : {}) })
    for (const b of blocks(xml, "Part")) out.push({ n: +tag(b, "PartNumber"), etag: tag(b, "ETag"), size: +tag(b, "Size") })
    if (tag(xml, "IsTruncated") !== "true") return out
    marker = tag(xml, "NextPartNumberMarker")
    if (!marker) return out
  }
}

export async function completeMultipart(cfg: S3Config, key: string, uploadId: string, parts: { n: number; etag: string }[]) {
  const body = "<CompleteMultipartUpload>" + parts.sort((a, b) => a.n - b.n)
    .map(p => `<Part><PartNumber>${p.n}</PartNumber><ETag>${xmlEscape(p.etag)}</ETag></Part>`).join("") + "</CompleteMultipartUpload>"
  const xml = await call(cfg, "POST", key, { uploadId }, body)
  if (/<Error>/.test(xml)) throw new S3Error(500, tag(xml, "Code"), `${tag(xml, "Code")}: ${tag(xml, "Message")}`)
  return tag(xml, "ETag")
}

export const abortMultipart = (cfg: S3Config, key: string, uploadId: string) => call(cfg, "DELETE", key, { uploadId })
export const deleteObject = (cfg: S3Config, key: string) => call(cfg, "DELETE", key)

export async function listObjects(cfg: S3Config, prefix: string) {
  const out: { key: string; size: number; at: string }[] = []
  let token = ""
  for (;;) {
    const xml = await call(cfg, "GET", undefined, { "list-type": "2", prefix, ...(token ? { "continuation-token": token } : {}) })
    for (const b of blocks(xml, "Contents")) out.push({ key: tag(b, "Key"), size: +tag(b, "Size"), at: tag(b, "LastModified") })
    token = tag(xml, "NextContinuationToken")
    if (tag(xml, "IsTruncated") !== "true" || !token) return out
  }
}

export async function listUploads(cfg: S3Config, prefix: string) {
  const xml = await call(cfg, "GET", undefined, { uploads: "", prefix })
  return blocks(xml, "Upload").map(b => ({ key: tag(b, "Key"), uploadId: tag(b, "UploadId"), at: tag(b, "Initiated") }))
}
