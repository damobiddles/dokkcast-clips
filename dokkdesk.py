#!/usr/bin/env python3
"""Send a finished episode from Offcuts straight to the Posting Desk: its clips, covers and captions,
into the brand kit's client library. No browser, no zip to pick.

    python dokkdesk.py "Jessica Wright"            # send (or send again: only new or changed files go up)
    python dokkdesk.py --check                     # is the admin key there, and does the desk accept it?

The desk's admin key is kept on this Mac in ~/.dokkcast/desk_key (Offcuts saves it from its settings),
or DESK_ADMIN_KEY in the environment. The desk's address is settings.json "desk_url" or DESK_URL,
else the Offcuts Posting Desk.

It sends what the episode's kit holds (output/<name>/kit, made by dokkpost.py finish), the same as adding
the episode's zip on the desk by hand, under the same episode name, so an episode added by hand before is
replaced rather than doubled. Which client it goes to: the one it's already with on the desk, else the brand
kit's "desk_client" (kit.json), else the client named after the brand kit (made if there isn't one).
What was sent is remembered in output/<name>/desk.json, so sending again uploads only what changed.

A video too big for the desk (it streams files of up to about 20 MB) is sent as a smaller copy, made here
with ffmpeg into output/<name>/desk/; the zip keeps the full-quality one.
"""
import argparse, json, os, re, shutil, subprocess, sys, time, unicodedata, uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from dokkclip import DEFAULT_KIT, KITS, ROOT, load_brand, read_kit

DESK_URL = "https://offcuts-posting-desk.netlify.app"
KEY_FILE = Path.home() / ".dokkcast" / "desk_key"
MAX = 19_900_000      # the desk streams a file back whole, up to 20 MB (desk/public/app.js MAX)
PART = 3 * 1024 * 1024  # bytes per upload request (the server takes up to about 4.5 MB)
ORDER = ["tiktok", "instagram", "youtube", "linkedin"]


class DeskError(Exception):
    pass


def settings():
    p = Path.home() / ".dokkcast" / "settings.json"
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        return {}


def desk_url():
    return (os.environ.get("DESK_URL") or settings().get("desk_url") or DESK_URL).rstrip("/")


def desk_key():
    k = os.environ.get("DESK_ADMIN_KEY")
    if not k and KEY_FILE.exists():
        k = KEY_FILE.read_text().strip()
    return k or None


def save_key(key):
    """Check a key against the desk, then keep it on this Mac, readable only by this user."""
    check(key)
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(key.strip())
    KEY_FILE.chmod(0o600)


def api(path, method="GET", body=None, kind="application/json", key=None, tries=3, raw=False):
    """One call to the desk's API, with the admin key; retried on a dropped connection or a server hiccup."""
    key = key or desk_key()
    if not key:
        raise DeskError("there's no Posting Desk admin key on this Mac yet: add it in Offcuts' settings")
    data = json.dumps(body).encode() if kind == "application/json" and body is not None else body
    for attempt in range(1, tries + 1):
        req = Request(desk_url() + path, data=data, method=method,
                      headers={"x-admin-key": key, "content-type": kind, "user-agent": "Offcuts"})
        try:
            with urlopen(req, timeout=120) as r:
                data = r.read()
                return data if raw else json.loads(data or b"{}")
        except HTTPError as e:
            try:
                msg = json.loads(e.read() or b"{}").get("error")
            except ValueError:
                msg = None
            if e.code == 404 and raw:
                return None
            if e.code == 403:
                raise DeskError("the Posting Desk didn't accept the admin key: check it in Offcuts' settings")
            if e.code < 500 or attempt == tries:
                raise DeskError(f"the Posting Desk said: {msg or e.code}")
        except (URLError, TimeoutError, ConnectionError) as e:
            if attempt == tries:
                raise DeskError(f"couldn't reach the Posting Desk ({getattr(e, 'reason', e)}): check the internet connection")
        time.sleep(2 * attempt)


def check(key=None):
    api("/api/admin", key=key)
    return True


def on_desk(fid):
    """Is a file sent before still on the desk (not removed with its episode since)?"""
    try:
        with urlopen(Request(f"{desk_url()}/media/{fid}", headers={"range": "bytes=0-0", "user-agent": "Offcuts"}), timeout=30) as r:
            return r.status in (200, 206)
    except (HTTPError, URLError, TimeoutError, ConnectionError):
        return False


def slug(s):  # as the desk makes an episode's id from its zip name
    s = unicodedata.normalize("NFKD", str(s).lower())
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60] or "episode"


def read_kit_html(path):
    m = re.search(r"const D = (\{[\s\S]*?\});\s*\n\s*const NAMES", Path(path).read_text())
    if not m:
        raise DeskError("the episode's kit has no posts in it: make the kit again (Change and remake)")
    return json.loads(m.group(1))


def signature(f):
    st = f.stat()
    return [st.st_size, round(st.st_mtime, 3)]


def small_copy(src, dst):
    """A copy of a video that fits the desk: the bitrate worked out from its length, made smaller still if needed."""
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                               capture_output=True, text=True).stdout or 0) or 60
    dst.parent.mkdir(parents=True, exist_ok=True)
    budget = MAX * 0.92
    for squeeze in (1.0, 0.8, 0.6):
        kbps = max(400, int((budget * 8 / dur / 1000 - 128) * squeeze))
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-c:v", "libx264", "-preset", "medium",
                            "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.3)}k", "-bufsize", f"{kbps * 2}k",
                            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dst)],
                           capture_output=True, text=True)
        if r.returncode == 0 and dst.exists() and 0 < dst.stat().st_size <= MAX:
            return dst
    raise DeskError(f"couldn't make {src.name} small enough for the desk")


def upload(f, kind, progress=None):
    fid = uuid.uuid4().hex
    parts = []
    with open(f, "rb") as fh:
        n = 0
        while True:
            piece = fh.read(PART)
            if not piece:
                break
            api(f"/api/file/{fid}/part/{n}", "PUT", piece, "application/octet-stream")
            parts.append(len(piece))
            n += 1
            if progress:
                progress(len(piece))
    if not parts:
        raise DeskError(f"{f.name} is empty")
    api(f"/api/file/{fid}/meta", "PUT", {"type": kind, "size": sum(parts), "parts": parts})
    return fid


def send(name, quiet=False):
    """Send the episode's kit to the desk. Returns {"episode", "client", "link", "sent", "uploaded", "kept"}."""
    say = (lambda *a: None) if quiet else (lambda *a: print(*a, flush=True))
    wd = ROOT / "output" / name
    kit_dir = wd / "kit"
    if not (kit_dir / "kit.html").exists():
        raise DeskError("this episode has no posting kit yet: make the clips first")
    D = read_kit_html(kit_dir / "kit.html")
    zt = wd / "zip.txt"
    title = Path(zt.read_text().strip()).stem if zt.exists() else (D.get("episode") or name)
    ep_id = slug(title)
    shapes = D.get("shapes") or {}
    brand = load_brand(ROOT / "brand.json", name)
    kit_name = brand.get("kit") or DEFAULT_KIT
    try:
        client_name = read_kit(KITS / kit_name).get("desk_client") or kit_name
    except (OSError, ValueError):
        client_name = kit_name

    memo_f = wd / "desk.json"
    memo = json.loads(memo_f.read_text()) if memo_f.exists() else {}
    if memo.get("episode") not in (None, ep_id):
        memo = {}  # sent under another name before (the zip was renamed): start afresh
    have = memo.get("files", {})

    # what goes up: one video per post and shape, plus its cover
    jobs, posts = {}, []
    for p in D.get("posts", []):
        platforms = {}
        for pl in ORDER:
            rel = (p.get("files") or {}).get(pl)
            if not rel:
                continue
            shape = shapes.get(pl, "")
            cover = f"{p['dir']}/cover {shape}.png"
            jobs[rel] = "video/mp4"
            has_cover = (kit_dir / cover).exists()
            if has_cover:
                jobs[cover] = "image/png"
            platforms[pl] = {"shape": shape, "rel": rel, "coverRel": cover if has_cover else None,
                             "caption": (p.get("copy") or {}).get(pl, ""),
                             "title": (p.get("copy") or {}).get("youtube_title", "") if pl == "youtube" else ""}
        posts.append({"clip": str(p["clip"]), "title": p.get("title", ""), "when": p.get("when"), "platforms": platforms})
    if not jobs:
        raise DeskError("the kit has no videos in it (tidied away?): make the clips again first")

    todo = []
    for rel, kind in jobs.items():
        f = kit_dir / rel
        if not f.exists():
            continue
        sig = signature(f)
        if have.get(rel, {}).get("sig") == sig and have[rel].get("id") and on_desk(have[rel]["id"]):
            continue
        todo.append((rel, kind, f, sig))
    total = sum(f.stat().st_size for _, _, f, _ in todo) or 1
    sent = [0]
    last = [0.0]

    def progress(n):
        sent[0] += n
        if time.time() - last[0] > 5:
            last[0] = time.time()
            say(f"  {min(100, round(100 * sent[0] / total))}% uploaded")

    ids, failed = {}, {}
    for i, (rel, kind, f, sig) in enumerate(todo, 1):
        up = f
        if kind == "video/mp4" and f.stat().st_size > MAX:
            say(f"{rel}: {f.stat().st_size / 1e6:.0f} MB is too big for the desk, making a smaller copy ...")
            up = small_copy(f, wd / "desk" / rel)
        say(f"uploading {i} of {len(todo)}: {rel}")
        try:
            have[rel] = {"sig": sig, "id": upload(up, kind, progress)}
        except DeskError as e:
            if "admin key" in str(e):
                raise
            failed[rel] = str(e)
            have.pop(rel, None)
    for rel in jobs:
        if rel in have and (kit_dir / rel).exists():
            ids[rel] = have[rel]["id"]

    for p in posts:
        for x in p["platforms"].values():
            x["video"] = ids.get(x["rel"])
            if not x["video"]:
                x["missing"] = failed.get(x["rel"], "This video wasn't in the kit.")
            x["cover"] = ids.get(x["coverRel"]) if x["coverRel"] else None
            del x["rel"], x["coverRel"]
    doc = {"title": title, "episode": D.get("episode") or title, "tz": D.get("tz") or "Europe/London", "posts": posts,
           "files": sorted(set(ids.values())), "addedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "clientName": client_name}
    r = api(f"/api/episode/{ep_id}", "PUT", doc)
    link = f"{desk_url()}/?c={r['clientShare']}" if r.get("clientShare") else f"{desk_url()}/?e={r.get('share', '')}"
    memo = {"episode": ep_id, "title": title, "client": r.get("clientName"), "link": link,
            "sent": datetime.now().isoformat(timespec="seconds"), "files": {k: v for k, v in have.items() if k in jobs}}
    memo_f.write_text(json.dumps(memo, indent=1))
    shutil.rmtree(wd / "desk", ignore_errors=True)  # the smaller copies are on the desk now
    kept = len(ids) - (len(todo) - len(failed))
    say(f"{title} is on the Posting Desk{' for ' + r['clientName'] if r.get('clientName') else ''}: "
        f"{len(posts)} posts, {len(todo) - len(failed)} files uploaded, {kept} unchanged"
        + (f", {len(failed)} didn't upload (send again to retry)" if failed else ""))
    say(f"client link: {link}")
    if failed:
        raise DeskError(f"{len(failed)} file{'s' if len(failed) > 1 else ''} didn't upload: send to the desk again to retry")
    return dict(memo, uploaded=len(todo), kept=kept)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("name", nargs="?", help="the episode name (as in output/<name>)")
    p.add_argument("--check", action="store_true", help="check the admin key works")
    a = p.parse_args()
    try:
        if a.check or not a.name:
            check()
            print(f"the Posting Desk at {desk_url()} accepts the admin key")
        else:
            send(a.name)
    except DeskError as e:
        sys.exit(f"Posting Desk: {e}")


if __name__ == "__main__":
    main()
