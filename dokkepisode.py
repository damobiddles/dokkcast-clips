#!/usr/bin/env python3
"""Episode edit: a light edit of a full episode plus branded clips.

    python dokkepisode.py prep ~/Videos/ep12.mp4     # transcript + suggested cuts -> output/ep12/
    python dokkepisode.py review ep12               # writes output/ep12/review.html to check suggestions
    python dokkepisode.py render ep12               # edited episode + clips in three shapes
    python dokkepisode.py render ep12 --only clips  # or --only episode

Everything for an episode lives in output/<name>/. The edit is driven by plan.json there:

    speakers  {"0": {"name": "Damien", "role": "Host"}}   who diarization speaker 0, 1... is
    cuts      [{"id", "s", "e", "kind", "note", "accept"}] seconds in the original video
    hook      {"s", "e", "note"}                           played before the episode starts
    clips     [{"id", "s", "e", "title", "note"}]          30-60 s highlights
    stats     [{"s", "e", "text", "sub"}]                  on-screen stat cards

prep fills cuts with pauses, fillers and stutters it can find from timings. The editorial
suggestions (awkward bits, repetition, hook, clips, stats) are added by Claude after reading
transcript.txt, and every cut can be accepted or ignored before rendering.
"""
import argparse, hashlib, json, re, shutil, subprocess, sys, time, wave
from pathlib import Path

import dokkclip
from dokkclip import ROOT, CommandFailed, media_problem, sh, load_brand, norm

SR = 48000


def work_dir(name):
    return ROOT / "output" / name


def probe(video):
    r = sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
            "stream=width,height,r_frame_rate:format=duration", "-of", "json", str(video)])
    j = json.loads(r.stdout)
    st = j["streams"][0]
    num, den = map(int, st["r_frame_rate"].split("/"))
    return {"w": st["width"], "h": st["height"], "fps": num / den, "fps_str": st["r_frame_rate"],
            "dur": float(j["format"]["duration"])}


def mmss(t):
    return f"{int(t // 60):02d}:{t % 60:04.1f}"


# ------------------------------------------------------------------------ prep
def prep(video, brand, speakers=2):
    name = Path(video).expanduser().stem  # the link's name, as the app gave it, not the file it points at
    video = Path(video).expanduser().resolve()
    wd = work_dir(name); wd.mkdir(parents=True, exist_ok=True)
    wav = wd / "audio16k.wav"
    if not wav.exists():
        print("extracting audio ...")
        sh(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(wav)])
    words_json, turns_json = wd / "words.json", wd / "turns.json"
    if not words_json.exists():
        print("transcribing (roughly a quarter of the episode's length) ...")
        dokkclip.transcribe(wav, words_json, brand["models"])
    if not turns_json.exists():
        print("working out who speaks when ...")
        dokkclip.diarize(wav, turns_json, brand["models"], speakers)
    words, turns = json.loads(words_json.read_text()), json.loads(turns_json.read_text())
    tag_speakers(words, turns)
    words_json.write_text(json.dumps(words, indent=1))
    write_transcript(words, wd / "transcript.txt")
    plan_json = wd / "plan.json"
    if plan_json.exists():
        print(f"kept existing {plan_json}")
    else:
        plan = {"video": str(video), "speakers": {str(s): {"name": "", "role": ""} for s in sorted({t["spk"] for t in turns})},
                "cuts": auto_cuts(words, brand["episode"]), "hook": None, "clips": [], "stats": []}
        plan_json.write_text(json.dumps(plan, indent=1))
        print(f"{len(plan['cuts'])} suggested cuts -> {plan_json}")
    print(f"transcript -> {wd / 'transcript.txt'}")


def load_plan(wd):
    """plan.json, with any item given by word numbers ("w": [first, last], as numbered in
    transcript.txt) turned into times. Cuts run to the start of the next word."""
    plan = json.loads((wd / "plan.json").read_text())
    words = json.loads((wd / "words.json").read_text())

    def at(item, kind):
        if "w" not in item:
            return item
        a, b = item["w"]
        s, e = words[a]["s"], words[b]["e"]
        if kind == "cut":
            e = words[b + 1]["s"] if b + 1 < len(words) else e
        elif kind == "stat":
            e = max(e + 1.5, s + 5)
        else:  # hook, clip: a little air either side
            s, e = max(0, s - 0.15), e + 0.3
        return dict(item, s=round(s, 3), e=round(e, 3))
    plan["cuts"] = [at(c, "cut") for c in plan["cuts"]]
    plan["clips"] = [at(c, "clip") for c in plan.get("clips", [])]
    plan["stats"] = [at(c, "stat") for c in plan.get("stats", [])]
    if plan.get("hook"):
        plan["hook"] = at(plan["hook"], "clip")
    return plan


def fix_names(words, spellings):
    """Respell names the recogniser mishears ("doc cast" -> "Dokkcast"), merging words where needed."""
    out, i = [], 0
    while i < len(words):
        for heard, right in spellings.items():
            h = heard.split()
            got = words[i:i + len(h)]
            if len(got) == len(h) and [norm(w["w"]) for w in got] == h:
                tail = re.sub(r"^.*?([^\w']*)$", r"\1", got[-1]["w"])  # keep trailing punctuation
                out.append(dict(got[0], w=right + tail, e=got[-1]["e"]))
                i += len(h)
                break
        else:
            out.append(words[i]); i += 1
    return out


def tag_speakers(words, turns):
    for w in words:
        mid = (w["s"] + w["e"]) / 2
        best = min(turns, key=lambda t: 0 if t["s"] <= mid < t["e"] else min(abs(mid - t["s"]), abs(mid - t["e"])))
        w["spk"] = best["spk"]


def write_transcript(words, path):
    """One line per phrase: [index] mm:ss.s S<speaker>: text. Breaks at speaker changes and pauses."""
    lines, cur = [], []
    for i, w in enumerate(words):
        if cur and (w["spk"] != words[cur[0]]["spk"] or w["s"] - words[cur[-1]]["e"] > 0.6 or len(cur) >= 25):
            lines.append(cur); cur = []
        cur.append(i)
    if cur:
        lines.append(cur)
    out = [f"[{c[0]}] {mmss(words[c[0]]['s'])} S{words[c[0]]['spk']}: " + " ".join(words[i]["w"] for i in c) for c in lines]
    Path(path).write_text("\n".join(out) + "\n")


def auto_cuts(words, cfg):
    cuts = []
    fillers = set(cfg["fillers"])
    for i, w in enumerate(words):
        if i + 1 < len(words):
            gap = words[i + 1]["s"] - w["e"]
            if gap > cfg["pause_max"]:
                pad = cfg["pause_keep"] / 2
                cuts.append({"s": w["e"] + pad, "e": words[i + 1]["s"] - pad, "kind": "pause",
                             "note": f"{gap:.1f}s pause", "accept": True})
        if norm(w["w"]) in fillers:
            nxt = words[i + 1]["s"] if i + 1 < len(words) else w["e"]
            cuts.append({"s": w["s"], "e": min(w["e"], nxt), "kind": "filler", "note": f'"{w["w"]}"', "accept": True})
    # stutters: the same 1-4 words said twice in a row ("I think I think") -> drop the first
    i = 0
    while i < len(words):
        for n in (4, 3, 2, 1):
            a = [norm(x["w"]) for x in words[i:i + n]]
            b = [norm(x["w"]) for x in words[i + n:i + 2 * n]]
            if len(b) < n or a != b or not all(a):
                continue
            if n > 1 and words[i + n - 1]["w"][-1] in ".?!":  # "One page. One page with..." is deliberate
                continue
            if words[i + 2 * n - 1]["e"] - words[i]["s"] < 4:
                cuts.append({"s": words[i]["s"], "e": words[i + n]["s"], "kind": "repeat",
                             "note": "repeated: " + " ".join(x["w"] for x in words[i:i + n]), "accept": True})
                i += n - 1
                break
        i += 1
    cuts.sort(key=lambda c: c["s"])
    for k, c in enumerate(cuts, 1):
        c["id"], c["s"], c["e"] = k, round(c["s"], 3), round(c["e"], 3)
    return [c for c in cuts if c["e"] - c["s"] > 0.05]


# --------------------------------------------------------------------- suggest
def suggest(name, path):
    """Merge editorial suggestions (speakers, cuts, hook, clips, stats) into plan.json.
    Re-running with the same file replaces the earlier editorial cuts rather than adding twice."""
    wd = work_dir(name)
    plan = json.loads((wd / "plan.json").read_text())
    new = json.loads(Path(path).expanduser().read_text())
    for spk, who in new.get("speakers", {}).items():
        plan["speakers"].setdefault(spk, {}).update({k: v for k, v in who.items() if v})
    cuts = [c for c in plan["cuts"] if c["kind"] in ("pause", "filler", "repeat")]
    nid = max((c["id"] for c in cuts), default=0)
    for k, c in enumerate(new.get("cuts", []), nid + 1):
        cuts.append(dict({"kind": "edit", "accept": False}, **c, id=k))
    plan["cuts"] = cuts
    for key in ("hook", "clips", "stats"):
        if key in new:
            plan[key] = new[key]
    (wd / "plan.json").write_text(json.dumps(plan, indent=1))
    print(f"{len(new.get('cuts', []))} editorial cuts, {len(plan['clips'])} clips, {len(plan['stats'])} stat cards -> {wd / 'plan.json'}")
    review(name)


# ---------------------------------------------------------------------- review
def review(name):
    wd = work_dir(name)
    plan = load_plan(wd)
    words = json.loads((wd / "words.json").read_text())

    def text(s, e):
        return " ".join(w["w"] for w in words if s - 0.01 <= w["s"] < e)

    def ctx(s, e):
        before = " ".join(w["w"] for w in words if s - 6 <= w["s"] < s - 0.01)
        after = " ".join(w["w"] for w in words if e <= w["s"] < e + 6)
        return before, after
    data = dict(plan, cuts=[dict(c, text=text(c["s"], c["e"]), ctx=ctx(c["s"], c["e"])) for c in plan["cuts"]],
                clips=[dict(c, text=text(c["s"], c["e"])) for c in plan.get("clips", [])],
                samples={s: next(([t["s"], t["e"]] for t in json.loads((wd / "turns.json").read_text())
                                  if str(t["spk"]) == s and t["e"] - t["s"] > 4), None) for s in plan["speakers"]},
                video_url=Path(plan["video"]).as_uri())
    if plan.get("hook"):
        data["hook"] = dict(plan["hook"], text=text(plan["hook"]["s"], plan["hook"]["e"]))
    html = (ROOT / "assets" / "review.html").read_text().replace("/*PLAN*/null", json.dumps(data))
    (wd / "review.html").write_text(html)
    print(f"open {wd / 'review.html'} in a browser")


# ---------------------------------------------------------------------- render
def keep_segments(cuts, start, end):
    """The parts of [start, end] that survive the accepted cuts."""
    segs, t = [], start
    for c in sorted((c for c in cuts if c.get("accept")), key=lambda c: c["s"]):
        if c["e"] <= t or c["s"] >= end:
            continue
        if c["s"] > t:
            segs.append((t, c["s"]))
        t = max(t, c["e"])
    if t < end:
        segs.append((t, end))
    return [(a, b) for a, b in segs if b - a > 0.04]


def mapper(segs, offset=0.0):
    """Original time -> edited time, None if the moment was cut."""
    starts, acc = [], offset
    for a, b in segs:
        starts.append(acc); acc += b - a

    def f(t):
        for (a, b), o in zip(segs, starts):
            if a <= t <= b:
                return o + t - a
        return None
    return f


def kept_pieces(s, e, segs):
    """The parts of original span s..e that survive the cuts, as (a, b) in original time."""
    return [(max(s, a), min(e, b)) for a, b in segs if min(e, b) > max(s, a)]


def load_audio48(video):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", str(SR),
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def splice(x, segs, xfade=0.012):
    """Join audio segments with short crossfades so cuts don't click."""
    import numpy as np
    n = int(xfade * SR)
    out = np.zeros(0, dtype=np.float32)
    for a, b in segs:
        seg = x[int(a * SR):int(b * SR)].copy()
        if len(out) >= n and len(seg) >= n:
            ramp = np.linspace(0, 1, n, dtype=np.float32)
            seg[:n] = seg[:n] * ramp + out[-n:] * (1 - ramp)
            out = out[:-n]
        out = np.concatenate([out, seg])
    return out


def write_wav(x, path):
    import numpy as np
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


def video_trim(segs, fps):
    """select filter keeping only the given original-time segments, with continuous timestamps."""
    def tree(terms):  # ffmpeg rejects a flat sum of more than ~100 terms; a balanced tree is fine
        if len(terms) == 1:
            return terms[0]
        mid = len(terms) // 2
        return f"({tree(terms[:mid])}+{tree(terms[mid:])})"
    expr = tree([f"between(t,{a:.3f},{b:.3f})" for a, b in segs])
    return f"select='{expr}',setpts=N/({fps})/TB"


def music_track(cfg, dur, beds, work, track=None, offset=0.0):
    """A music bed of length dur, audible only inside beds [(s, e)], or None if no music is set up.
    track overrides the first file in cfg["dir"]; offset starts that far into the track."""
    mdir = ROOT / cfg["dir"]
    tracks = [Path(track).expanduser()] if track else (
        sorted(p for p in mdir.glob("*") if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".aac", ".flac")) if mdir.exists() else [])
    if not tracks or not beds or not tracks[0].exists():
        return None
    if offset:  # wrap the start point so it always lands inside the track
        length = float(sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(tracks[0])]).stdout)
        offset %= max(length - 5, 1)
    f = cfg["fade"]
    gain = "+".join(f"clip((t-{s:.2f})/{f},0,1)*clip(({e:.2f}-t)/{f},0,1)" for s, e in beds)
    out = work / "music.wav"
    sh(["ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-ss", f"{offset:.2f}", "-i", str(tracks[0]), "-t", f"{dur:.3f}", "-af",
        f"aresample={SR},pan=mono|c0=0.5*c0+0.5*c1,loudnorm=I=-16:TP=-2,volume={cfg['level_db']}dB,"
        f"volume='min(1,{gain})':eval=frame", "-ac", "1", str(out)], out=out)
    return out


def finish_audio(voice_wav, music_wav, cfg, out, duck=6):
    """Clean the voice; duck the music under it (duck = compressor ratio, 1 = no ducking)."""
    if music_wav:
        fc = (f"[0:a]{cfg['audio']},asplit[v][key];[1:a][key]sidechaincompress=threshold=0.02:ratio={duck}:"
              f"attack=20:release=400[m];[v][m]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[out]")
        sh(["ffmpeg", "-y", "-v", "error", "-i", str(voice_wav), "-i", str(music_wav), "-filter_complex", fc,
            "-map", "[out]", "-ar", str(SR), str(out)], out=out)
    else:
        sh(["ffmpeg", "-y", "-v", "error", "-i", str(voice_wav), "-af", cfg["audio"], "-ar", str(SR), str(out)], out=out)


def card_png(brand, path, width, title, sub, accent=True):
    """A lower-third style card: navy rounded box, accent bar, title and subtitle in Manrope."""
    from PIL import Image, ImageDraw, ImageFont
    u = width / 1920
    big = ImageFont.truetype(str(ROOT / "assets/fonts/Manrope-800.ttf"), round(54 * u))
    small = ImageFont.truetype(str(ROOT / "assets/fonts/Manrope-700.ttf"), round(34 * u))
    pad, bar = round(30 * u), round(10 * u)
    tw = max(big.getlength(title), small.getlength(sub) if sub else 0)
    w = round(tw + 2 * pad + bar + pad * 0.6)
    h = round(pad * 2 + 62 * u + (46 * u if sub else 0))
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    top = tuple(int(brand["canvas"]["bg_top"][i:i + 2], 16) for i in (1, 3, 5))
    hi = tuple(int(brand["captions"]["highlight"][i:i + 2], 16) for i in (1, 3, 5))
    d.rounded_rectangle([0, 0, w - 1, h - 1], radius=round(18 * u), fill=top + (225,))
    if accent:
        d.rounded_rectangle([pad * 0.6, pad, pad * 0.6 + bar, h - pad], radius=bar // 2, fill=hi + (255,))
    x = pad * 0.6 + bar + pad
    d.text((x, pad - 6 * u), title, font=big, fill=(255, 255, 255, 255))
    if sub:
        d.text((x, pad + 62 * u), sub, font=small, fill=hi + (255,))
    img.save(path)
    return w, h


def overlay_chain(cards, info, start_label, out_label):
    """ffmpeg filters placing each card PNG (inputs from index start) with a fade, in edited time."""
    parts, cur = [], start_label
    for k, c in enumerate(cards):
        a, b = c["s"], c["e"]
        parts.append(f"[{c['input']}:v]format=rgba,fade=t=in:st={a:.2f}:d=0.35:alpha=1,"
                     f"fade=t=out:st={b - 0.35:.2f}:d=0.35:alpha=1[c{k}]")
        nxt = f"o{k}" if k + 1 < len(cards) else out_label
        parts.append(f"[{cur}][c{k}]overlay={c['x']}:{c['y']}:enable='between(t,{a:.2f},{b:.2f})'[{nxt}]")
        cur = nxt
    return parts


def lower_thirds(plan, turns, fwd, secs, after):
    """Name card the first time each named speaker talks for a while, after the hook."""
    out = []
    for spk, who in plan["speakers"].items():
        if not who.get("name"):
            continue
        for t in turns:
            if str(t["spk"]) == spk and t["e"] - t["s"] >= min(secs, 3):
                s = fwd(t["s"] + 0.5)
                late = fwd(t["e"] - 3)
                if s is not None and late is not None and s < after <= late:
                    s = after  # their turn runs on past the hook: show the card as the episode starts
                if s is not None and s >= after:
                    out.append({"s": s, "e": s + secs, "title": who["name"], "sub": who.get("role", "")})
                    break
    return sorted(out, key=lambda c: c["s"])


def render_episode(name, brand):
    wd = work_dir(name); work = wd / ".work"; work.mkdir(parents=True, exist_ok=True)
    plan = load_plan(wd)
    video, cfg = Path(plan["video"]), brand["episode"]
    info = probe(video)
    turns = json.loads((wd / "turns.json").read_text())
    segs = keep_segments(plan["cuts"], 0, info["dur"])
    hook = plan.get("hook")
    hook_segs = keep_segments(plan["cuts"], hook["s"], hook["e"]) if hook else []
    hook_len = sum(b - a for a, b in hook_segs)
    fwd = mapper(segs, hook_len)
    body_len = sum(b - a for a, b in segs)
    total = hook_len + body_len
    print(f"episode {mmss(info['dur'])} -> {mmss(total)} ({len(segs) - 1} cuts, hook {hook_len:.0f}s)")

    print("audio: splicing, cleaning, music ...")
    x = load_audio48(video)
    import numpy as np
    write_wav(np.concatenate([splice(x, hook_segs), splice(x, segs)]) if hook_segs else splice(x, segs), work / "voice.wav")
    m = cfg["music"]
    beds = [(0, hook_len + m["intro_seconds"]), (total - m["outro_seconds"], total)]
    music = music_track(m, total, beds, work)
    if not music:
        print(f"  no music: put a track in {ROOT / m['dir']} to get intro/outro beds")
    finish_audio(work / "voice.wav", music, cfg, work / "mix.wav")

    cards = []
    for c in lower_thirds(plan, turns, fwd, cfg["lower_third_seconds"], hook_len + 2):
        cards.append(dict(c, kind="name"))
    for st in plan.get("stats", []):
        s, e = fwd(st["s"]), fwd(st["e"])
        if s is not None:
            cards.append({"s": s, "e": e or s + 6, "title": st["text"], "sub": st.get("sub", ""), "kind": "stat"})
    margin = round(info["w"] * 0.045)
    for k, c in enumerate(cards):
        png = work / f"card{k}.png"
        w, h = card_png(brand, png, info["w"], c["title"], c["sub"])
        c.update(png=png, input=3 + k, x=margin if c["kind"] == "name" else info["w"] - w - margin,
                 y=info["h"] - h - round(info["h"] * 0.09) if c["kind"] == "name" else round(info["h"] * 0.08))

    inputs = ["-i", str(video)]
    if hook_segs:  # seek to the hook rather than decoding the whole file twice
        inputs += ["-ss", f"{hook['s']:.3f}", "-t", f"{hook['e'] - hook['s']:.3f}", "-i", str(video)]
    else:
        inputs += ["-f", "lavfi", "-i", "nullsrc=s=16x16:d=0.1"]
    inputs += ["-i", str(work / "mix.wav")]
    for c in cards:
        inputs += ["-loop", "1", "-framerate", info["fps_str"], "-t", f"{total:.3f}", "-i", str(c["png"])]
    fc = [f"[0:v]{video_trim(segs, info['fps'])}[body]"]
    if hook_segs:
        local = [(a - hook["s"], b - hook["s"]) for a, b in hook_segs]
        fc += [f"[1:v]{video_trim(local, info['fps'])}[hook]", "[hook][body]concat=n=2:v=1:a=0[base]"]
    else:
        fc += ["[body]null[base]"]
    fc += overlay_chain(cards, info, "base", "out") if cards else ["[base]null[out]"]
    out = wd / f"{name}_edited.mp4"
    print(f"video: rendering {len(cards)} overlays (this is the long step) ...")
    sh(["ffmpeg", "-y", "-v", "error", "-stats", *inputs, "-filter_complex", ";".join(fc), "-map", "[out]", "-map", "2:a",
        *cfg["video"], "-pix_fmt", "yuv420p", "-r", info["fps_str"], "-c:a", "aac", "-b:a", "192k",
        "-t", f"{total:.3f}", "-movflags", "+faststart", str(out)])
    print(f"edited episode -> {out}")


def framing(clip, shape, layout, speakers):
    """How a clip sits in one shape: plan.json clip "frame" {shape: {"mode": "fill"|"fit"|"auto", "x": 0..1}},
    chosen on the review page. Unset, a one-person clip fills the frame and a two-person one follows whoever's
    talking. Returns the layout to render with and the fill position (None for the layout's own framing)."""
    fr = (clip.get("frame") or {}).get(shape) or {}
    mode = fr.get("mode") or ("fill" if speakers < 2 else "auto")
    if layout == "speaker" and (speakers < 2 or mode != "auto"):
        layout = "wide"  # following needs two people; fit and fill keep the picture still
    return layout, ({"x": fr.get("x", 0.5)} if mode == "fill" else None)


# Bump when a change to the rendering itself should remake clips that were already made.
RENDER_VERSION = 1


def clip_fingerprint(clip, n, segs, plan, mcfg, brand, video):
    """Everything a clip's videos depend on. A clip whose videos exist and whose fingerprint is unchanged
    isn't made again, so Retry after a failure carries on from the clip that failed."""
    music = plan.get("music")
    stamp = lambda f: [str(f), Path(f).stat().st_mtime, Path(f).stat().st_size] if f and Path(f).exists() else str(f)
    keys = ("clips", "layouts", "canvas", "captions", "logo", "episode", "show")
    return hashlib.sha1(json.dumps({
        "v": RENDER_VERSION, "clip": {k: v for k, v in clip.items() if k != "skip"}, "n": n, "segs": segs, "speakers": plan.get("speakers"),
        "spellings": plan.get("spellings"), "music": stamp(music), "mcfg": mcfg, "video": stamp(video),
        "brand": {k: brand.get(k) for k in keys}, "logo_file": stamp(brand.get("logo", {}).get("file")),
    }, sort_keys=True, default=str).encode()).hexdigest()


def render_clips(name, brand, only_id=None, force=False):
    wd = work_dir(name); cdir = wd / "clips"; work = wd / ".work"
    cdir.mkdir(parents=True, exist_ok=True); work.mkdir(parents=True, exist_ok=True)
    plan = load_plan(wd)
    video, cfg = Path(plan["video"]), brand["episode"]
    if not video.exists():
        sys.exit(f"the episode video isn't at {video} any more: put it back in Source files and press Retry")
    info = probe(video)
    words = json.loads((wd / "words.json").read_text())
    turns = json.loads((wd / "turns.json").read_text())
    # music under the clips: plan.json "music" (set with render --music) or the episode track, quieter than on the episode
    mcfg = dict(cfg["music"], **brand["clips"].get("music", {}))
    if plan.get("music_db") is not None:  # the level picked with the slider on posts.html
        mcfg["level_db"] = plan["music_db"]
    if plan.get("music") and not Path(plan["music"]).exists():
        sys.exit(f"the music track isn't at {plan['music']} any more: put it back in Source files and press Retry")
    todo = [(n, c) for n, c in enumerate(plan.get("clips", []))
            if (c["id"] == only_id if only_id else not c.get("skip"))]
    x, failed, made, kept, t0 = None, [], 0, 0, time.time()
    for k, (n, clip) in enumerate(todo, 1):
        stem = f"{name}_clip{clip['id']}"
        segs = keep_segments(plan["cuts"], clip["s"], clip["e"])
        outs = [cdir / f"{stem}_{shape}.mp4" for shape in brand["clips"]["formats"]]
        done = cdir / f"{stem}.done"
        fp = clip_fingerprint(clip, n, segs, plan, mcfg, brand, video)
        if not force and done.exists() and done.read_text().strip() == fp and not any(media_problem(o) for o in outs):
            print(f"clip {clip['id']} ({k} of {len(todo)}) already made and unchanged, kept", flush=True)
            kept += 1
            continue
        done.unlink(missing_ok=True)
        print(f"clip {clip['id']} ({k} of {len(todo)}) '{clip.get('title', '')}' ...", flush=True)
        try:
            if x is None:
                x = load_audio48(video)
            render_clip(name, brand, clip, n, segs, plan, mcfg, info, words, turns, x, video, cdir, work)
        except CommandFailed as e:
            failed.append((clip, e.reason))
            print(f"clip {clip['id']} failed: {e.reason}\n{e.code}", flush=True)
            continue
        done.write_text(fp + "\n")
        made += 1
        left = len(todo) - k
        if left and made:
            per = (time.time() - t0) / made
            print(f"  about {max(1, round(per * left / 60))} min left for the other {left}", flush=True)
    if kept:
        print(f"{kept} clip{'s' if kept > 1 else ''} kept from before; {made} made now")
    if failed:
        # the last line is what Offcuts shows on the episode card
        sys.exit("couldn't make " + "; ".join(f"clip {c['id']} ({why})" for c, why in failed)
                 + ". The other clips are kept: press Retry to try just these again.")


def render_clip(name, brand, clip, n, segs, plan, mcfg, info, words, turns, x, video, cdir, work):
    cfg = brand["episode"]
    stem = f"{name}_clip{clip['id']}"
    fwd = mapper(segs)
    dur = sum(b - a for a, b in segs)
    write_wav(splice(x, segs), work / "clip_voice.wav")
    # each clip starts somewhere else in the track so they don't all open on the same bars
    music = music_track(mcfg, dur, [(0, dur)], work, plan.get("music"), offset=n * mcfg.get("offset_step", 30)) \
        if mcfg.get("on", True) else None
    finish_audio(work / "clip_voice.wav", music, cfg, work / "clip_mix.wav", mcfg.get("duck_ratio", 6))
    src = work / f"{stem}.mov"
    # seek to the clip rather than decoding the episode from the start up to it (minutes, for a late clip);
    # ffmpeg's accurate seek starts the timestamps at lo, so the kept segments shift by lo too
    lo = max(0.0, segs[0][0] - 1.0)
    local = [(a - lo, b - lo) for a, b in segs]
    sh(["ffmpeg", "-y", "-v", "error", "-ss", f"{lo:.3f}", "-t", f"{segs[-1][1] - lo + 1:.3f}", "-i", str(video),
        "-i", str(work / "clip_mix.wav"), "-filter_complex",
        f"[0:v]{video_trim(local, info['fps'])}[v]", "-map", "[v]", "-map", "1:a", "-c:v", "libx264", "-crf", "14",
        "-preset", "fast", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-t", f"{dur:.3f}", str(src)], out=src)
    cw, aside = [], 0
    for w in words:
        # sound notes from the transcriber, e.g. "(laughs)" or "[static]", never go on screen; one left
        # unclosed ends after a few words rather than hiding the rest of the captions
        if aside or re.match(r"[(\[]", w["w"]):
            aside = 0 if re.search(r"[)\]][.,!?]*$", w["w"]) or aside >= 5 else aside + 1
            continue
        # a word straddling a join keeps only its surviving piece; mostly-cut words are dropped so they don't flash
        ps = kept_pieces(w["s"], w["e"], segs)
        if not ps or sum(b - a for a, b in ps) < 0.5 * max(w["e"] - w["s"], 0.01):
            continue
        a, b = max(ps, key=lambda q: q[1] - q[0])
        cw.append({"w": w["w"], "s": round(fwd(a), 3), "e": round(fwd(b), 3)})
    # the show's spellings, then this episode's own (plan.json "spellings", e.g. a guest's name)
    cw = dokkclip.fix_ends(fix_names(cw, dict(cfg["spellings"], **plan.get("spellings", {}))), dur)
    (cdir / f"{stem}.words.json").write_text(json.dumps(cw, indent=1))
    ct = []
    for t in turns:
        # map each surviving piece, so a turn whose start or end was cut still steers the camera
        for a, b in kept_pieces(t["s"], t["e"], segs):
            a, b = round(fwd(a), 2), round(fwd(b), 2)
            if ct and ct[-1]["spk"] == t["spk"] and a - ct[-1]["e"] < 0.05:
                ct[-1]["e"] = b
            elif b > a:
                ct.append({"s": a, "e": b, "spk": t["spk"]})
    (cdir / f"{stem}.turns.json").write_text(json.dumps(ct or [{"s": 0, "e": dur, "spk": 0}], indent=1))
    for shape, layout in brand["clips"]["formats"].items():
        layout, frame = framing(clip, shape, layout, len({t["spk"] for t in ct}))
        dokkclip.render(src, cdir / f"{stem}.words.json", cdir / f"{stem}_{shape}.mp4", brand, work / "clip",
                        layout, turns_json=cdir / f"{stem}.turns.json", frame=frame)
    src.unlink(missing_ok=True)  # the in-between copy, often a few hundred MB
    print(f"clip {clip['id']} '{clip.get('title', '')}' ({dur:.0f}s) done", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["prep", "suggest", "review", "render"])
    p.add_argument("target", help="prep: the episode video; review/render: the episode name (file name without .mp4)")
    p.add_argument("file", nargs="?", help="suggest: JSON with editorial suggestions")
    p.add_argument("--only", choices=["episode", "clips"])
    p.add_argument("--clip", type=int, help="render just this clip id")
    p.add_argument("--music", help="render: music file to put under the clips (remembered in plan.json)")
    p.add_argument("--force", action="store_true", help="render: make every clip again, even ones already made and unchanged")
    p.add_argument("--speakers", type=int, default=2, help="prep: how many people talk in the episode")
    p.add_argument("--brand", default=str(ROOT / "brand.json"))
    a = p.parse_args()
    brand = load_brand(a.brand, Path(a.target).stem)
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found: run ./setup.sh first")
    if a.command == "prep":
        prep(a.target, brand, a.speakers)
    elif a.command == "suggest":
        suggest(Path(a.target).stem, a.file)
    elif a.command == "review":
        review(Path(a.target).stem)
    else:
        name = Path(a.target).stem
        if a.music:
            pj = work_dir(name) / "plan.json"
            pl = json.loads(pj.read_text())
            pl["music"] = str(Path(a.music).expanduser().resolve())
            pj.write_text(json.dumps(pl, indent=1))
        if a.only != "clips" and not a.clip:
            render_episode(name, brand)
        if a.only != "episode":
            render_clips(name, brand, a.clip, a.force)


if __name__ == "__main__":
    main()
