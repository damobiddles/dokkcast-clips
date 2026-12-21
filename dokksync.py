#!/usr/bin/env python3
"""Keep Offcuts' records on the Posting Desk, so the Desk holds the master copy and any Mac can carry on.

    python dokksync.py push "Jessica Wright"      # send what changed in that episode's working files
    python dokksync.py push --all                 # every episode, the brand kits and the settings
    python dokksync.py pull --all                 # on a new Mac: bring everything back from the Desk
    python dokksync.py pull "Jessica Wright"      # one episode
    python dokksync.py status                     # what the Desk holds

What goes up is what can't be made again without redoing work: each episode's transcript, speakers, picks,
captions, framing, dates, covers and desk link (output/<name>/, without videos, audio or in-between files),
the brand kits ("_kits") and the settings files ("_settings": brand.json, final-cut.config.json and Offcuts'
settings.json). Keys are never sent. Files go gzipped, only when their contents changed, to the Desk's admin-only
records API (/api/rec), with the same admin key as dokkdesk.py.

pull only writes files this Mac doesn't have, unless --overwrite: it never replaces local work by surprise.
Offcuts pushes after every step when the Desk key is set.
"""
import argparse, gzip, hashlib, os, sys, threading
from fnmatch import fnmatch
from pathlib import Path
from urllib.parse import quote

import dokkdesk
from dokkbackup import SKIP
from dokkclip import KITS, ROOT

OUT = ROOT / "output"
LIMIT = 4_300_000  # the Desk takes up to about 4.4 MB a file, gzipped
_lock = threading.Lock()


def settings_files():
    return {"brand.json": ROOT / "brand.json", "final-cut.config.json": ROOT / "final-cut.config.json",
            "settings.json": Path.home() / ".dokkcast" / "settings.json"}


def local_files(ep):
    """{relative path: Path} of what an episode (or "_kits", "_settings") keeps on the Desk."""
    if ep == "_settings":
        return {k: v for k, v in settings_files().items() if v.is_file()}
    base = KITS if ep == "_kits" else OUT / ep
    out = {}
    if not base.is_dir():
        return out
    for root, dirs, files in os.walk(base, followlinks=True):
        dirs[:] = [d for d in dirs if not any(fnmatch(d, p) for p in SKIP)]
        for f in files:
            if not any(fnmatch(f, p) for p in SKIP):
                path = Path(root) / f
                out[path.relative_to(base).as_posix()] = path
    return out


def target(ep, rel):
    """Where a file from the Desk goes on this Mac; None for anything that would land outside its folder."""
    parts = rel.split("/")
    if not rel or any(x in ("", ".", "..") for x in parts) or ep in ("", ".", "..") or "/" in ep:
        return None
    if ep == "_settings":
        return settings_files().get(rel)
    return (KITS if ep == "_kits" else OUT / ep) / rel


def sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def url(ep, rel=None):
    return "/api/rec/" + quote(ep, safe="") + ("/" + "/".join(quote(p, safe="") for p in rel.split("/")) if rel else "")


def push(ep, quiet=False):
    """Send the files of one episode (or "_kits", "_settings") whose contents changed. Returns how many went up."""
    say = (lambda *a: None) if quiet else (lambda *a: print(*a, flush=True))
    remote = (dokkdesk.api(url(ep)) or {}).get("files", {})
    sent, skipped = 0, []
    for rel, path in sorted(local_files(ep).items()):
        try:
            h = sha1(path)
        except FileNotFoundError:
            continue
        if remote.get(rel, {}).get("h") == h:
            continue
        body = gzip.compress(path.read_bytes(), 6)
        if len(body) > LIMIT:
            skipped.append(rel)
            continue
        dokkdesk.api(url(ep, rel) + f"?h={h}", "PUT", body, "application/gzip")
        sent += 1
    say(f"{ep}: {sent} file{'s' if sent != 1 else ''} sent to the Desk"
        + (f", {len(skipped)} too big to keep there ({', '.join(skipped[:3])})" if skipped else ""))
    return sent


def episodes_here():
    return sorted(p.parent.name for p in OUT.glob("*/app.json"))


def push_all(quiet=False):
    with _lock:
        for ep in ["_settings", "_kits", *episodes_here()]:
            push(ep, quiet)


def push_soon(name=None):
    """Push in the background (the app calls this after each step); quiet, and never stops the app.
    name: one episode; "" for only the brand kits and settings; None for everything."""
    if not dokkdesk.desk_key():
        return

    def go():
        try:
            with _lock:
                for ep in ["_settings", "_kits"] + ([name] if name else [] if name == "" else episodes_here()):
                    push(ep, quiet=True)
        except Exception as e:  # offline, or the Desk said no: the next push catches up
            print(f"records: {e}", file=sys.stderr)
    threading.Thread(target=go, daemon=True).start()


def pull(ep, overwrite=False, quiet=False):
    say = (lambda *a: None) if quiet else (lambda *a: print(*a, flush=True))
    remote = (dokkdesk.api(url(ep)) or {}).get("files", {})
    got, kept = 0, []
    for rel, meta in sorted(remote.items()):
        dst = target(ep, rel)
        if dst is None:
            continue
        if dst.exists():
            if sha1(dst) == meta.get("h"):
                continue
            if not overwrite:
                kept.append(rel)
                continue
        data = dokkdesk.api(url(ep, rel), raw=True)
        if data is None:
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(gzip.decompress(data))
        got += 1
    say(f"{ep}: {got} file{'s' if got != 1 else ''} brought back"
        + (f"; {len(kept)} differ here and were left as they are (--overwrite to replace)" if kept else ""))
    return got


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["push", "pull", "status"])
    p.add_argument("name", nargs="?", help="the episode (as in output/<name>)")
    p.add_argument("--all", action="store_true", help="every episode, the brand kits and the settings")
    p.add_argument("--overwrite", action="store_true", help="pull: replace files that differ here")
    a = p.parse_args()
    try:
        if a.command == "status":
            for ix in sorted(dokkdesk.api("/api/rec").get("episodes", []), key=lambda x: x["ep"]):
                print(f"{ix['ep']}: {len(ix.get('files', {}))} files")
        elif a.command == "push":
            push_all() if a.all or not a.name else [push(x) for x in ("_settings", "_kits", a.name)]
        else:
            names = [x["ep"] for x in dokkdesk.api("/api/rec").get("episodes", [])] if a.all or not a.name else [a.name]
            for ep in sorted(names, key=lambda x: (not x.startswith("_"), x)):
                pull(ep, a.overwrite)
    except dokkdesk.DeskError as e:
        sys.exit(f"records: {e}")


if __name__ == "__main__":
    main()
