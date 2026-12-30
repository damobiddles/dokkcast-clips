#!/usr/bin/env python3
"""Clip branding: transcribe a clip, then render it with a show's logo, a branded
background and word-highlighted Manrope captions.

    python dokkclip.py all input/clip.mp4            # transcribe + render
    python dokkclip.py transcribe input/clip.mp4     # writes output/clip.words.json
    python dokkclip.py render input/clip.mp4         # uses output/clip.words.json
    python dokkclip.py render input/clip.mp4 --layout speaker   # follows whoever is talking

Branding lives in brand.json, and a brand kit (a folder in Brand kits) swaps in a client's
logo, colours, show and host. Words can come from any source: render only needs
a JSON list of {"w": "word", "s": start_seconds, "e": end_seconds}.
"""
import argparse, difflib, io, json, os, re, subprocess, sys, wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# Set up as the Offcuts app, the program sits in <Offcuts>/App with everything a person uses beside it:
# Source files (episode videos and music go in), Ready to post (a zip per episode comes out) and Working files.
STUDIO = ROOT.parent if ROOT.name == "App" else None
VIDEOS = STUDIO / "Source files" if STUDIO else Path("~/Movies/Dokkcast").expanduser()
READY = STUDIO / "Ready to post" if STUDIO else Path("~/Movies/Dokkcast").expanduser()
KITS = STUDIO / "Brand kits" if STUDIO else ROOT / "brand-kits"  # one folder per client: kit.json and a logo
DEFAULT_KIT = "The Dokkcast"
FILL_LOGO = {"scale": 0.55, "margin": 60}  # a filled frame's logo: this much smaller, in the top left corner
FOLLOW_FILL = True  # Follow speaker fills the whole portrait frame too (False: the old band across the middle)
LOGO_SIZE = 70  # a kit's logo, as a percentage of the layout's logo width, unless the kit sets "logo_size"
# Homebrew's ffmpeg-full has libass for captions and is not on PATH by default
for _d in ("/opt/homebrew/opt/ffmpeg-full/bin", "/usr/local/opt/ffmpeg-full/bin"):
    if Path(_d).is_dir():
        os.environ["PATH"] = _d + os.pathsep + os.environ["PATH"]
        break
# cairosvg looks up libcairo via ctypes, which doesn't search Homebrew's lib folder on Apple Silicon
if Path("/opt/homebrew/lib").is_dir():
    os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = os.pathsep.join(
        filter(None, [os.environ.get("DYLD_FALLBACK_LIBRARY_PATH"), "/opt/homebrew/lib", "/usr/local/lib", "/usr/lib"]))


class CommandFailed(SystemExit):
    """A tool command that failed. Uncaught it ends the program with its message, as sys.exit did;
    a caller that can carry on (e.g. with the next clip) catches it. .reason is one readable line."""
    def __init__(self, message, reason):
        super().__init__(message)
        self.reason = reason


def media_problem(path, min_dur=0.1):
    """Why a rendered audio or video file is no good (missing, empty, unreadable, too short), or None."""
    path = Path(path)
    if not path.is_file():
        return "no file was written"
    if path.stat().st_size == 0:
        return "the file came out empty (0 bytes)"
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    try:
        dur = float(r.stdout.strip())
    except ValueError:
        return "the file can't be read (" + (last_line(r.stderr) or "no duration") + ")"
    return f"the file is only {dur:.2f}s long" if dur < min_dur else None


def last_line(text):
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    return lines[-1][:300] if lines else ""


def sh(cmd, out=None, tries=None, **kw):
    """Run a command; stop with its error if it fails. With out (the file it writes), also check that file
    is a real, playable file, and run the command again if it isn't (tries: 2 by default), since ffmpeg on
    a busy Mac now and then leaves an empty file without saying why."""
    tries = tries or (2 if out else 1)
    for attempt in range(1, tries + 1):
        if out:
            Path(out).unlink(missing_ok=True)  # never mistake an old file for this run's
        r = subprocess.run(cmd, capture_output=True, text=True, **kw)
        problem = f"{Path(cmd[0]).name} stopped: {last_line(r.stderr) or f'exit code {r.returncode}'}" if r.returncode \
            else (f"{Path(out).name}: {media_problem(out)}" if out and media_problem(out) else None)
        if not problem:
            return r
        if attempt < tries:
            print(f"  {problem}; trying again ({attempt + 1} of {tries})", flush=True)
    raise CommandFailed(f"command failed: {' '.join(map(str, cmd))}\n{r.stderr[-2000:]}\n{problem}", problem)


def load_brand(path, name=None):
    """brand.json, with a brand kit on top: the one in OFFCUTS_KIT (the app sets it), else the one the
    episode was made with (output/<name>/app.json "kit")."""
    brand = json.loads(Path(path).read_text())
    kit = os.environ.get("OFFCUTS_KIT")
    if not kit and name and (ROOT / "output" / name / "app.json").exists():
        kit = json.loads((ROOT / "output" / name / "app.json").read_text()).get("kit")
    if kit and (KITS / kit / "kit.json").exists():
        brand = apply_kit(brand, KITS / kit)
    return brand


def read_kit(d):
    """A brand kit: {"show", "logo" (a file in the kit folder), "colors": {"top", "bottom", "highlight", "text"},
    "host", "host_role", "about", "notes", "spellings"}. Only what's given changes."""
    k = json.loads((Path(d) / "kit.json").read_text())
    return dict(k, name=Path(d).name)


def logo_scale(k):
    """A kit's logo size (30 to 100 per cent of the layout's logo width) as a fraction."""
    try:
        return max(30, min(100, int(k.get("logo_size", LOGO_SIZE)))) / 100
    except (TypeError, ValueError):
        return LOGO_SIZE / 100


def apply_kit(brand, d):
    k = read_kit(d)
    c = k.get("colors", {})
    b = json.loads(json.dumps(brand))
    for key, ck in (("bg_top", "top"), ("bg_bottom", "bottom")):
        if c.get(ck):
            b["canvas"][key] = c[ck]
    if c.get("highlight"):
        b["captions"]["highlight"] = c["highlight"]
    if c.get("text"):
        b["captions"]["color"] = c["text"]
    logo = Path(d) / k["logo"] if k.get("logo") else None
    b["logo"]["file"] = str(logo) if logo and logo.is_file() else None  # no logo: the clips go without one
    b["logo"]["scale"] = logo_scale(k)
    pick = b.setdefault("pick", {})
    for f in ("show", "host", "host_role", "about", "notes"):
        if f in k:
            pick[f] = k[f]
    if "host" in k:  # a kit's host comes with their own job title, never another show's
        pick["host_role"] = k.get("host_role", "")
    # brand.json's spellings are The Dokkcast's own names (Marsden, udokk...): another show gets only its kit's
    own = b["episode"]["spellings"] if k["name"] == DEFAULT_KIT else {}
    b["episode"]["spellings"] = dict(own, **k.get("spellings", {}))
    show = k.get("show") or k["name"]
    b["show"] = {"name": show, "kicker": k.get("kicker") or show, "zip": k.get("zip") or f"{show} posts"}
    b["kit"] = k["name"]
    return b


def day_off(d, social):
    """True for a date in one of brand.json social "off" periods, e.g. ["12-24", "01-01"] for Christmas
    to New Year, every year (a period may run over the year's end)."""
    md = d.strftime("%m-%d")
    return any((a <= md <= b) if a <= b else (md >= a or md <= b) for a, b in social.get("off", []))


# ------------------------------------------------------------------ transcribe
def load_audio(video):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vn", "-ac", "1",
                          "-ar", "16000", "-f", "wav", "-"], capture_output=True, check=True).stdout
    w = wave.open(io.BytesIO(raw))
    return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


def chunk_bounds(x, sr=16000, target=24.0, limit=28.0):
    """Cut long audio at the quietest moment between `target` and `limit` seconds."""
    import numpy as np
    bounds, start, n = [], 0, len(x)
    hop = sr // 100
    while n - start > limit * sr:
        a, b = start + int(target * sr), start + int(limit * sr)
        env = np.array([np.abs(x[i:i + hop]).mean() for i in range(a, b, hop)])
        env = np.convolve(env, np.ones(10) / 10, mode="same")
        cut = a + int(env.argmin()) * hop
        bounds.append((start, cut))
        start = cut
    bounds.append((start, n))
    return bounds


def norm(w):
    return re.sub(r"[^a-z0-9']", "", w.lower())


def transcribe(video, out_json, models):
    import sherpa_onnx
    x = load_audio(video)
    wd, cd = ROOT / models["whisper_dir"], ROOT / models["ctc_dir"]
    whisper = sherpa_onnx.OfflineRecognizer.from_whisper(
        encoder=str(wd / "small.en-encoder.int8.onnx"), decoder=str(wd / "small.en-decoder.int8.onnx"),
        tokens=str(wd / "small.en-tokens.txt"), num_threads=4, language="en", task="transcribe")
    ctc = sherpa_onnx.OfflineRecognizer.from_nemo_ctc(
        model=str(cd / "model.int8.onnx"), tokens=str(cd / "tokens.txt"), num_threads=4)

    words = []
    for a, b in chunk_bounds(x):
        seg, off = x[a:b], a / 16000
        s = whisper.create_stream(); s.accept_waveform(16000, seg); whisper.decode_stream(s)
        text = s.result.text.strip()
        s = ctc.create_stream(); s.accept_waveform(16000, seg); ctc.decode_stream(s)
        res = s.result
        # merge CTC sub-word tokens into timed words
        timed = []
        for tok, t in zip(res.tokens, res.timestamps):
            if tok.startswith(" ") or not timed:
                timed.append([tok.strip(), t + off])
            else:
                timed[-1][0] += tok
        words += align([w for w in text.split() if any(c.isalnum() for c in w)], timed, off, len(seg) / 16000 + off)
    words = fix_ends(words, len(x) / 16000)
    Path(out_json).write_text(json.dumps(words, indent=1))
    print(f"{len(words)} words -> {out_json}")
    return words


def align(text_words, timed, t0, t1):
    """Give Whisper's words (good text) the timings of the CTC words (good timing)."""
    a = [norm(w) for w in text_words]
    b = [norm(w) for w, _ in timed]
    start = [None] * len(text_words)
    for blk in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        for k in range(blk.size):
            start[blk.a + k] = timed[blk.b + k][1]
    # interpolate unmatched words between matched anchors
    anchors = [(-1, t0)] + [(i, s) for i, s in enumerate(start) if s is not None] + [(len(start), t1)]
    for (i0, s0), (i1, s1) in zip(anchors, anchors[1:]):
        for i in range(i0 + 1, i1):
            start[i] = s0 + (s1 - s0) * (i - i0) / (i1 - i0)
    out, last = [], t0
    for w, s in zip(text_words, start):
        s = max(s, last)
        out.append({"w": w, "s": round(s, 3), "e": round(s + 0.3, 3)})
        last = s
    return out


def fix_ends(words, dur):
    for i, w in enumerate(words):
        nxt = words[i + 1]["s"] if i + 1 < len(words) else dur
        w["e"] = round(min(max(nxt, w["s"] + 0.08), w["s"] + 0.6), 3)
    return words


# ----------------------------------------------------------------------- render
def hex_bgr(h):  # "#75C0FB" -> ASS "&HFBC075&"
    h = h.lstrip("#"); return f"&H{h[4:6]}{h[2:4]}{h[0:2]}&".upper()


def ass_time(t):
    cs = round(t * 100); return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def group_words(words, cap):
    groups, cur = [], []
    for w in words:
        cur.append(w)
        n = sum(len(x["w"]) + 1 for x in cur)
        if len(cur) >= cap["max_words"] or n >= cap["max_chars"] or re.search(r"[.?!]$", w["w"]) \
                or w.get("brk") or (w["e"] - w["s"] > 0 and re.search(r"[,;:]$", w["w"]) and len(cur) >= 3):
            groups.append(cur); cur = []
    if cur:
        groups.append(cur)
    return groups


def make_ass(words, brand, path, dur, y):
    W, H = brand["canvas"]["width"], brand["canvas"]["height"]
    cap = brand["captions"]
    base, hi = hex_bgr(cap["color"]), hex_bgr(cap["highlight"])
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0", "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
        "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
        f"Style: Cap,{cap['font_family']},{cap['size']},{base},{base},&H00000000&,&H80000000&,0,0,0,0,100,100,0,0,1,"
        f"{cap['outline']},{cap['shadow']},5,{cap['margin_x']},{cap['margin_x']},0,1", "",
        "[Events]", "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text"]
    groups = group_words(words, cap)
    for gi, g in enumerate(groups):
        gend = g[-1]["e"] + 0.2
        if gi + 1 < len(groups):
            gend = min(gend, groups[gi + 1][0]["s"])
        for i, w in enumerate(g):
            s = w["s"]
            e = g[i + 1]["s"] if i + 1 < len(g) else gend
            if e <= s:
                continue
            text = " ".join((f"{{\\c{hi}}}{x['w']}{{\\c{base}}}" if j == i else x["w"]) for j, x in enumerate(g))
            lines.append(f"Dialogue: 0,{ass_time(s)},{ass_time(min(e, dur))},Cap,,0,0,0,,{{\\an5\\pos({W // 2},{y})}}{text}")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def make_background(brand, path):
    from PIL import Image
    c = brand["canvas"]; W, H = c["width"], c["height"]
    top = tuple(int(c["bg_top"][i:i + 2], 16) for i in (1, 3, 5))
    bot = tuple(int(c["bg_bottom"][i:i + 2], 16) for i in (1, 3, 5))
    col = Image.new("RGB", (1, H))
    col.putdata([tuple(round(top[k] + (bot[k] - top[k]) * y / (H - 1)) for k in range(3)) for y in range(H)])
    col.resize((W, H)).save(path)


def make_logo(brand, path):
    """The logo as a PNG at the layout's width (an SVG, PNG or JPEG); False when the brand has none."""
    if not brand["logo"].get("file"):
        return False
    f, w = ROOT / brand["logo"]["file"], max(8, round(brand["logo"]["width"] * brand["logo"].get("scale", LOGO_SIZE / 100)))
    if f.suffix.lower() == ".svg":
        import cairosvg
        cairosvg.svg2png(url=str(f), write_to=str(path), output_width=w)
    else:
        from PIL import Image
        im = Image.open(f).convert("RGBA")
        im.resize((w, max(1, round(im.height * w / im.width))), Image.LANCZOS).save(path)
    return True


def detect_crop(video):
    """Find the picture band inside a letterboxed frame. Only vertical bars are
    trimmed: dark studio backdrops at the sides would otherwise be cropped off."""
    # some files list the stream twice (e.g. 4K camera files), so take the first value
    wid = int(sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width",
                  "-of", "csv=p=0", str(video)]).stdout.split()[0])
    r = sh(["ffmpeg", "-i", str(video), "-t", "10", "-vf", "cropdetect=limit=24:round=2:reset=0",
            "-f", "null", "-"])
    m = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", r.stderr)
    if not m:
        sys.exit("could not detect picture area; set layout.crop in brand.json as 'w:h:x:y'")
    _, h, _, y = m[-1]
    return f"{wid}:{h}:0:{y}"


# ---------------------------------------------------------------- speaker follow
def diarize(video, out_json, models, speakers=2):
    """Who speaks when -> [{"s", "e", "spk"}]. Needs the pyannote + embedding models."""
    import sherpa_onnx
    d = ROOT / models["diar_dir"]
    cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=str(d / "sherpa-onnx-pyannote-segmentation-3-0/model.int8.onnx")), num_threads=4),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(d / "emb.onnx"), num_threads=4),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=speakers),
        min_duration_on=0.3, min_duration_off=0.4)
    res = sherpa_onnx.OfflineSpeakerDiarization(cfg).process(load_audio(video)).sort_by_start_time()
    turns = [{"s": round(r.start, 2), "e": round(r.end, 2), "spk": r.speaker} for r in res]
    Path(out_json).write_text(json.dumps(turns, indent=1))
    print(f"{len(turns)} speaker turns -> {out_json}")
    return turns


def estimate_sides(video, band, turns, fps=5):
    """Which speaker sits left/right? The one whose turns coincide with more motion on the right.
    Reads the picture as a stream, so a whole episode needs no more memory than a clip."""
    import numpy as np
    cw, ch, cx, cy = band
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(video), "-vf",
                             f"crop={cw}:{ch}:{cx}:{cy},fps={fps},scale=160:90,format=gray", "-f", "rawvideo", "-"],
                            stdout=subprocess.PIPE)
    shares, prev, size = [], None, 160 * 90
    while True:
        buf = proc.stdout.read(size * 200)
        if len(buf) < size:
            break
        f = np.frombuffer(buf[:len(buf) // size * size], dtype=np.uint8).reshape(-1, 90, 160).astype(np.int16)
        if prev is not None:
            f = np.concatenate([prev[None], f])
        d = np.abs(np.diff(f, axis=0))
        left, right = d[:, :, :80].mean((1, 2)), d[:, :, 80:].mean((1, 2))
        shares.append(right / (left + right + 1e-6))
        prev = f[-1]
    proc.wait()
    share = np.concatenate(shares) if shares else np.zeros(0)
    t = (np.arange(len(share)) + 1) / fps
    spks = sorted({x["spk"] for x in turns})
    on = {spk: np.zeros(len(share), bool) for spk in spks}
    for x in turns:  # which frames each speaker talks in
        on[x["spk"]][np.searchsorted(t, x["s"]):np.searchsorted(t, x["e"])] = True
    count = sum(m.astype(int) for m in on.values()) if on else np.zeros(len(share), int)
    score = {}
    for spk in spks:
        only = on[spk] & (count == 1)  # frames where just this speaker talks
        score[spk] = float(share[only].mean()) if only.any() else 0.5
    order = sorted(score, key=score.get)
    return {spk: ("left" if k < len(order) / 2 else "right") for k, spk in enumerate(order)}, score


def talkers(turns, s, e, share=0.15):
    """The speakers who really talk between s and e: at least this share of it, so a stray "yeah" (or a
    voice the speaker detection mixed up) doesn't make a solo stretch a conversation."""
    secs = {}
    for t in turns:
        secs[t["spk"]] = secs.get(t["spk"], 0) + max(0, min(e, t["e"]) - max(s, t["s"]))
    total = sum(secs.values()) or 1
    return sorted(k for k, v in secs.items() if v > 0 and v / total >= share) or sorted(k for k, v in secs.items() if v > 0)[:1]


def episode_sides(video, turns, cache):
    """Which speaker sits on which side, worked out once over the whole episode (more to go on than one
    clip, where one speaker may barely talk) and kept in cache (the episode's sides.json)."""
    cache = Path(cache)
    if cache.exists():
        try:
            return {int(k): v for k, v in json.loads(cache.read_text()).items()}
        except (ValueError, AttributeError):
            pass
    band = detect_crop(video)
    sides, score = estimate_sides(video, tuple(map(int, band.split(":"))), turns)
    print("speaker sides:", sides, {k: round(v, 2) for k, v in score.items()})
    cache.write_text(json.dumps({str(k): v for k, v in sides.items()}))
    return sides


def camera_runs(turns, min_hold, step=0.1):
    """Collapse turns into a list of (start_time, speaker) camera cuts, ignoring brief interjections."""
    end = max(t["e"] for t in turns)
    seq, cur = [], turns[0]["spk"]
    for i in range(int(end / step) + 1):
        t = i * step
        act = [x for x in turns if x["s"] <= t < x["e"]]
        if act:
            cur = max(act, key=lambda x: x["s"])["spk"]
        seq.append(cur)
    runs = []  # [start, spk, length]
    for i, spk in enumerate(seq):
        if runs and runs[-1][1] == spk:
            runs[-1][2] += step
        else:
            runs.append([i * step, spk, step])
    changed = True
    while changed and len(runs) > 1:  # absorb runs shorter than min_hold
        changed = False
        for k, r in enumerate(runs):
            if r[2] < min_hold:
                if k == 0:
                    runs[1][0], runs[1][2] = r[0], runs[1][2] + r[2]
                else:
                    runs[k - 1][2] += r[2]
                del runs[k]
                changed = True
                break
        merged = []
        for r in runs:
            if merged and merged[-1][1] == r[1]:
                merged[-1][2] += r[2]
            else:
                merged.append(r)
        runs = merged
    return [(r[0], r[1]) for r in runs]


def pan_expression(runs, xs, lead, pan):
    """ffmpeg expression for crop x(t): holds on a speaker, eases to the next one."""
    x0, terms = xs[runs[0][1]], []
    for (t, spk), (_, prev) in zip(runs[1:], runs):
        dx = xs[spk] - xs[prev]
        if dx:
            u = f"clip((t-{max(0, t - lead):.3f})/{pan},0,1)"
            terms.append(f"{dx:.1f}*pow({u},2)*(3-2*{u})")
    return f"{x0:.1f}" + "".join(f"+{t}" for t in terms)


X264 = ["-c:v", "libx264", "-crf", "18", "-preset", "medium"]
# the Mac's own video encoder: several times faster than x264, at a bitrate that keeps a 1080x1920 clip crisp
VIDEOTOOLBOX = ["-c:v", "h264_videotoolbox", "-b:v", "8M", "-maxrate", "12M", "-bufsize", "16M", "-profile:v", "high"]
_hw = {}


def encoder(brand):
    """How the finished clips are encoded: brand.json clips "encoder": "auto" (the Mac's hardware encoder
    where ffmpeg has it, else x264), "hardware" or "x264"."""
    mode = brand.get("clips", {}).get("encoder", "auto")
    if mode == "x264" or sys.platform != "darwin":
        return X264
    if "vt" not in _hw:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True)
        _hw["vt"] = "h264_videotoolbox" in r.stdout
    return VIDEOTOOLBOX if _hw["vt"] else X264


def layout_brand(brand, L):
    """A layout may override canvas size, caption and logo settings (e.g. square, landscape)."""
    b = json.loads(json.dumps(brand))
    for k in ("canvas", "captions", "logo"):
        b[k].update(L.get(k, {}))
    return b


def render(video, words_json, out_mp4, brand, work, layout="wide", turns_json=None, frame=None, sides=None):
    """frame {"x": 0..1}: fill the whole canvas with the picture, its centre at x across it (set by dragging
    the preview on the review page), instead of the layout's own framing."""
    work.mkdir(parents=True, exist_ok=True)
    words = json.loads(Path(words_json).read_text())
    L = brand["layouts"][layout]
    brand = layout_brand(brand, L)
    c = brand["canvas"]
    W, H = c["width"], c["height"]
    dur = float(sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)]).stdout)
    fps = sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate",
              "-of", "csv=p=0", str(video)]).stdout.split()[0]  # keep the source's frame rate (first, if listed twice)
    try:
        n, _, d = fps.partition("/")
        ok = 10 < float(n) / float(d or 1) <= 61
    except ValueError:
        ok = False
    fps = fps if ok else "24000/1001"  # odd ones (variable-rate phone video) get the old film rate
    band = L["crop"] if L["crop"] != "auto" else detect_crop(video)
    bw, bh, bx, by = map(int, band.split(":"))
    if frame is not None:
        ww = min(bw, round(bh * W / H / 2) * 2)  # the canvas shape at the picture's full height
        x0 = bx + max(0, min(bw - ww, round(float(frame.get("x", 0.5)) * bw - ww / 2)))
        vid_h = round(bh * W / ww / 2) * 2
        vid_y = (H - vid_h) // 2
        vfilter = f"crop={ww}:{bh}:{x0}:{by},scale={W}:{vid_h}:flags=lanczos"
        cap = brand["captions"]  # over the picture rather than the plain background: an outline keeps them readable
        cap["outline"], cap["shadow"] = max(cap.get("outline", 0), 4), max(cap.get("shadow", 0), 3)
        # the logo goes smaller into the top corner, off the speaker's head
        brand["logo"]["width"] = round(brand["logo"]["width"] * FILL_LOGO["scale"])
    elif L["follow"]:
        ww = min(bw, round(bh * W / H / 2) * 2) if FOLLOW_FILL else L["window_width"]
        turns_json = Path(turns_json) if turns_json else ROOT / "output" / f"{Path(video).stem}.turns.json"
        turns = json.loads(turns_json.read_text()) if turns_json.exists() else diarize(video, turns_json, brand["models"])
        sides = sides or L["speaker_sides"]
        if sides == "auto":
            sides, score = estimate_sides(video, (bw, bh, bx, by), turns)
            print("speaker sides (auto):", sides, {k: round(v, 2) for k, v in score.items()})
        sides = {int(k): v for k, v in sides.items()}
        xs = {spk: max(0, min(bw - ww, round(L["speaker_x"][side] * bw - ww / 2))) for spk, side in sides.items()}
        runs = camera_runs(turns, L["min_hold"])
        print("camera cuts:", [(round(t, 1), s) for t, s in runs])
        xexpr = pan_expression(runs, xs, L["lead"], L["pan_seconds"])
        vid_h = round(bh * W / ww / 2) * 2
        vid_y = (H - vid_h) // 2 if FOLLOW_FILL else L["video_center_y"] - vid_h // 2
        vfilter = f"crop={ww}:{bh}:x='{xexpr}':y={by},scale={W}:{vid_h}:flags=lanczos"
        if FOLLOW_FILL:  # over the picture, like Fill: outlined captions, the logo smaller in the corner
            cap = brand["captions"]
            cap["outline"], cap["shadow"] = max(cap.get("outline", 0), 4), max(cap.get("shadow", 0), 3)
            brand["logo"]["width"] = round(brand["logo"]["width"] * FILL_LOGO["scale"])
    else:
        vid_h = round(bh * W / bw / 2) * 2
        vid_y = (H - vid_h) // 2 + L["video_y_offset"]
        vfilter = f"crop={bw}:{bh}:{bx}:{by},scale={W}:{vid_h}:flags=lanczos"
    bg, logo, ass = work / "bg.png", work / "logo.png", work / "captions.ass"
    make_background(brand, bg); make_ass(words, brand, ass, dur, L["captions_center_y"])
    fonts = (ROOT / "assets/fonts").as_posix()
    fc = f"[0:v]{vfilter}[v];[1:v][v]overlay=0:{vid_y}[a];"
    inputs = ["-i", str(video), "-loop", "1", "-i", str(bg)]
    if make_logo(brand, logo):
        from PIL import Image
        if frame is not None or (L["follow"] and FOLLOW_FILL):
            lx, logo_y = FILL_LOGO["margin"], FILL_LOGO["margin"]
        else:
            lx, logo_y = L.get("logo_x", "(W-w)/2"), L["logo_center_y"] - Image.open(logo).height // 2
        fc += f"[a][2:v]overlay={lx}:{logo_y}[a2];"
        inputs += ["-loop", "1", "-i", str(logo)]
    else:
        fc += "[a]null[a2];"
    fc += f"[a2]subtitles={ass.as_posix()}:fontsdir={fonts}[out]"
    cmd = lambda enc: ["ffmpeg", "-y", "-v", "error"] + inputs + [
        "-filter_complex", fc, "-map", "[out]", "-map", "0:a?", "-t", f"{dur}", *enc,
        "-pix_fmt", "yuv420p", "-r", fps, "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out_mp4)]
    enc = encoder(brand)
    try:
        sh(cmd(enc), out=out_mp4, tries=None if enc == X264 else 1)  # a hardware failure goes straight to x264
    except CommandFailed as e:
        if enc == X264:
            raise
        print(f"  the Mac's video encoder didn't manage it ({e.reason}); using the slower one", flush=True)
        sh(cmd(X264), out=out_mp4)
    print(f"rendered -> {out_mp4}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["transcribe", "render", "all"])
    p.add_argument("video")
    p.add_argument("--layout", default="wide", help="wide (whole shot) or speaker (follows who is talking)")
    p.add_argument("--brand", default=str(ROOT / "brand.json"))
    p.add_argument("--words", help="word-timing JSON (default: output/<name>.words.json)")
    p.add_argument("--out", help="output mp4 (default: output/<name>_<layout>.mp4)")
    a = p.parse_args()
    brand, video = load_brand(a.brand), Path(a.video)
    outdir = ROOT / "output"; outdir.mkdir(exist_ok=True)
    words = Path(a.words) if a.words else outdir / f"{video.stem}.words.json"
    if a.command in ("transcribe", "all"):
        transcribe(video, words, brand["models"])
    if a.command in ("render", "all"):
        out = Path(a.out) if a.out else outdir / f"{video.stem}_{a.layout}.mp4"
        render(video, words, out, brand, outdir / ".work", a.layout)


if __name__ == "__main__":
    main()
