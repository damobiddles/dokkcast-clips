#!/usr/bin/env python3
"""Back up everything Offcuts can't make again to a cloud-synced folder, so a lost or broken Mac loses nothing.

    python dokkbackup.py            # back up now
    python dokkbackup.py --where    # where the backup goes

Offcuts runs this by itself when it opens and after each step of an episode. It copies:

    Brand kits/        every client's kit.json and logo
    Ready to post/     every finished episode's zip (the clips, covers and captions)
    Working files/     each episode's transcript, speakers, picks, captions, framing, dates and desk link
                       (not its videos or audio: the zip has the clips, and the rest is made again from the source)
    App settings/      brand.json, final-cut.config.json and Offcuts' own settings.json

It never deletes from the backup, so a cancelled episode or a tidied zip stays there. The keys (Claude,
Posting Desk, Auphonic) are not copied: keep those in a password manager.

The backup goes to settings.json "backup_dir" if set, else "Offcuts backup" in iCloud Drive, else in Google
Drive (My Drive), whichever this Mac has. The episode videos in Source files are too big for this: keep the
originals wherever they were recorded or edited, or in Google Drive.

To carry on on another Mac: set up Offcuts there (App/setup.sh and scripts/make_app.sh), then copy Brand kits,
Ready to post and Working files from the backup into its Offcuts folder, and the App settings files back into
App/ (settings.json into ~/.dokkcast/). Put the episode videos back in Source files to remake any clips.
"""
import argparse, json, os, shutil, sys, threading
from fnmatch import fnmatch
from datetime import datetime
from pathlib import Path

from dokkclip import KITS, READY, ROOT, STUDIO

OUT = ROOT / "output"  # in the app, a link to <Offcuts>/Working files
STATE = Path.home() / ".dokkcast" / "backup.json"
SKIP = ["*.mp4", "*.mov", "*.m4a", "*.wav", ".work", "desk", ".DS_Store"]  # remade from the source video or held in the zip
_lock = threading.Lock()


def settings():
    p = Path.home() / ".dokkcast" / "settings.json"
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        return {}


def destination():
    """The backup folder, or None when this Mac has no cloud-synced folder to put it in."""
    if settings().get("backup_dir"):
        return Path(settings()["backup_dir"]).expanduser()
    icloud = Path.home() / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
    if icloud.is_dir():
        return icloud / "Offcuts backup"
    cloud = Path.home() / "Library" / "CloudStorage"
    for d in sorted(cloud.glob("GoogleDrive-*")) if cloud.is_dir() else []:
        for mine in ("My Drive", "Mijn Drive", "Mon Drive"):
            if (d / mine).is_dir():
                return d / mine / "Offcuts backup"
    return None


def status():
    try:
        st = json.loads(STATE.read_text()) if STATE.exists() else {}
    except ValueError:
        st = {}
    dest = destination()
    return dict(st, where=str(dest) if dest else None)


def _save(**kw):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(dict(status(), **kw), indent=1))


def copy_tree(src, dst, skip=()):
    """Copy what's new or changed from src into dst (by size and time, so an unchanged 500 MB zip isn't copied
    again); nothing in dst is ever deleted. Links are followed, so the backup holds real files."""
    if not src.is_dir():
        return 0
    copied = 0
    for root, dirs, files in os.walk(src, followlinks=True):
        dirs[:] = [d for d in dirs if not any(fnmatch(d, p) for p in skip)]
        out = dst / Path(root).relative_to(src)
        out.mkdir(parents=True, exist_ok=True)
        for f in files:
            if any(fnmatch(f, p) for p in skip):
                continue
            a, b = Path(root) / f, out / f
            try:
                sa = a.stat()
                if b.exists() and b.stat().st_size == sa.st_size and b.stat().st_mtime >= sa.st_mtime - 1:
                    continue
                shutil.copy2(a, b)
                copied += 1
            except FileNotFoundError:  # gone mid-copy (e.g. an episode being made): the next backup gets it
                continue
    return copied


def backup(quiet=False):
    """Back up now. Returns the folder it went to; raises RuntimeError with a plain reason if it couldn't."""
    dest = destination()
    if not dest:
        _save(error="this Mac has no iCloud Drive or Google Drive folder to back up to", at=None)
        raise RuntimeError("this Mac has no iCloud Drive or Google Drive folder to back up to: "
                           "turn on iCloud Drive, or set backup_dir in ~/.dokkcast/settings.json")
    with _lock:  # one backup at a time; a second asks while one runs simply waits for it
        try:
            dest.mkdir(parents=True, exist_ok=True)
            copy_tree(KITS, dest / "Brand kits")
            copy_tree(READY, dest / "Ready to post")
            copy_tree(OUT, dest / "Working files", SKIP)
            conf = dest / "App settings"
            conf.mkdir(exist_ok=True)
            for f in (ROOT / "brand.json", ROOT / "final-cut.config.json", Path.home() / ".dokkcast" / "settings.json"):
                if f.is_file():
                    shutil.copy2(f, conf / f.name)
            (dest / "About this backup.txt").write_text(
                f"Offcuts backup, last made {datetime.now():%A %d %B %Y at %H:%M}.\n\n" + __doc__.split("\n\n", 1)[1])
        except (OSError, RuntimeError) as e:
            _save(error=str(e))
            raise RuntimeError(str(e))
        _save(at=datetime.now().isoformat(timespec="seconds"), error=None)
    if not quiet:
        print(f"backed up to {dest}")
    return dest


def backup_soon():
    """Back up in the background (the app calls this after each step); a failure is kept for the app to show."""
    def go():
        try:
            backup(quiet=True)
        except RuntimeError:
            pass
    threading.Thread(target=go, daemon=True).start()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--where", action="store_true", help="say where the backup goes")
    a = p.parse_args()
    if a.where:
        print(destination() or "nowhere: this Mac has no iCloud Drive or Google Drive folder")
        return
    if not STUDIO:
        print("note: not set up as the Offcuts app, so only this folder's output/ and brand-kits/ are backed up")
    try:
        backup()
    except RuntimeError as e:
        sys.exit(f"backup: {e}")


if __name__ == "__main__":
    main()
