# Offcuts

Turns a podcast episode into a month of social posts: short captioned clips in portrait (TikTok,
Instagram, YouTube Shorts) and square (LinkedIn), a cover graphic for each, the captions to post with
them, a posting calendar and one zip to share. Made by MBMS Podcast Studio; each client or show has
its own brand kit. Everything runs on the Mac it's on, and the video never leaves it.

## On the Mac

Everything lives in one folder, `~/Offcuts` (macOS won't let the app open Desktop, Documents or Downloads):

    Source files/      episode videos and music tracks (Choose… opens here)
    Ready to post/     one zip per finished episode: clips, covers and captions
    Brand kits/        one folder per client or show: kit.json and its logo
    Working files/     each episode's workings; the app looks after it
    App/               this repository, with its .venv and models (output/ links to ../Working files)
    Offcuts            the launcher
    Where things are.txt

Set up once from `App/`: `./setup.sh` (ffmpeg, Python packages, ~700 MB of models), then
`scripts/make_app.sh` for the Offcuts app and launcher. Offcuts is a small local web app on
http://127.0.0.1:8765 that Chrome can also install as an app; it answers only its own pages.

## An episode, start to finish

1. **New episode:** choose the video, a music track and the brand kit, add the guest's name and job, Start.
2. **Transcribe** (about 10 minutes): Whisper for the words, a CTC model for the timing, a diarization
   model for who speaks when.
3. **Pick clips:** Claude chooses 30 to 60 second clips and writes the captions for each platform.
   By default the app pauses here for Claude in chat; it can also use Claude Code on the Mac or the API.
4. **Review:** each clip plays with the brand's logo, colours and captions over it, in each shape.
   Choose how it's framed (Fill and drag, Whole shot, or Follow speaker for two people), set the music
   level, edit the captions and dates, tick Approve, then **Save and make the clips**.
5. **Make** (about a minute and a half a clip; the card shows which clip it's on and the time left): renders the approved clips with music, the covers, the kit and the zip.
   Every file is checked as it's made and made again once if it comes out empty or unreadable. If a clip
   still fails, the others carry on, the card names the clip and why, and **Retry** makes only what's
   missing or changed (`dokkepisode.py render <name> --only clips --force` remakes them all).
6. **Calendar:** each day's post with its captions to copy and videos to drag in. Tick Posted; once all
   are posted, **Tidy up** deletes the videos from Working files and keeps the zip.

7. **Posting Desk:** with the desk's admin key added once (New episode, Posting Desk), each finished episode
   goes straight onto the Posting Desk in its brand kit's client library, and the card has **Copy client link**.
   **Send to the desk again** after a remake uploads only what changed (`dokkdesk.py <name>` by hand).

An episode card can also **Change brand** (no new transcription) or **Cancel project** (its working
files go to the Bin; the video stays in Source files).

## If the Mac is lost

Offcuts backs itself up (`dokkbackup.py`) when it opens and after every step, to "Offcuts backup" in iCloud Drive
(or Google Drive, or settings.json `backup_dir`): Brand kits, Ready to post, each episode's Working files without
its videos (transcript, picks, captions, framing, dates, desk link) and the settings files. Nothing is deleted from
the backup. The New episode page shows when it last ran. Not in the backup: the episode videos in Source files
(keep the originals elsewhere) and the keys (Claude, Posting Desk, Auphonic: keep them in a password manager).

On a new Mac: clone this repository into `~/Offcuts/App`, run `./setup.sh` and `scripts/make_app.sh`, then copy
Brand kits, Ready to post and Working files from the backup into `~/Offcuts`, brand.json and final-cut.config.json
into `App/`, and settings.json into `~/.dokkcast/`. Add the keys again in Offcuts. Every episode, its calendar and
its desk link are back; to remake clips, put the episode video back in Source files.

The Posting Desk keeps a second, online copy of the same records (`dokksync.py`): once the Desk key is set,
Offcuts sends each episode's working files (no videos or audio), the brand kits and the settings files to the
Desk after every step, only what changed. On a new Mac, instead of copying from the backup, add the Desk key and
run `python dokksync.py pull --all` (it only writes files the Mac doesn't have; `--overwrite` replaces ones that
differ). `python dokksync.py status` lists what the Desk holds.

## Episode videos online (Posting Desk → Episode videos)

The Desk's admin page `/videos.html` (Manage → Episode videos) uploads an episode video from any browser
straight to Cloudflare R2, in 64 MB pieces, four at a time, through signed links that last an hour. The video never
passes through the Desk's functions. If an upload stops, choosing the same file again carries on from the pieces
already up. Videos can be downloaded or deleted there. Only the admin key opens it.

Set-up, once:
1. Cloudflare → R2: create the bucket `offcuts-videos`.
2. The bucket's Settings → CORS policy:

        [{"AllowedOrigins": ["https://offcuts-posting-desk.netlify.app"], "AllowedMethods": ["PUT", "GET"],
          "AllowedHeaders": ["*"], "ExposeHeaders": ["ETag"], "MaxAgeSeconds": 3600}]

3. R2 → Manage API tokens → Create API token: Object Read & Write, for `offcuts-videos` only.
4. Netlify → offcuts-posting-desk → Environment variables: `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`,
   `R2_SECRET_ACCESS_KEY` (and `R2_BUCKET` if the bucket has another name). Then redeploy.

Until then the page says video storage isn't connected. The keys only ever live in Netlify.

## Brand kits

A kit is a folder with `kit.json` and a logo (SVG, PNG or JPEG), made and edited in the app:

    {"show": "The Acme Show", "logo": "logo.png",
     "colors": {"top": "#101010", "bottom": "#303030", "highlight": "#00FF88", "text": "#FFFFFF"},
     "host": "", "host_role": "", "about": "a podcast about small business", "notes": "",
     "spellings": {"acme fun": "ACME Fun"}}

It goes on top of `brand.json`: background, caption colours, logo, show name on the covers and zip, and
what Claude is told when it picks clips (with style examples only from the same kit's episodes). Its
spellings fix names the transcriber mishears; brand.json's own spellings are The Dokkcast's and apply
only to that kit. The app passes the kit to every tool in `OFFCUTS_KIT`; run by hand, a tool uses the
kit in the episode's `app.json`.

## The tools

The app runs these; each also works on its own from `App/` with `.venv/bin/python`.

| Tool | Does |
|---|---|
| `dokkapp.py` | the Offcuts app: episodes, review, calendar, brand kits |
| `dokkepisode.py prep <video>` | transcript, speakers and plan.json in output/<name>/ |
| `dokkpick.py <name>` | Claude picks the clips and writes copy.json |
| `dokkpost.py plan / review / apply / finish <name>` | posting dates, the review page, saved choices, make everything |
| `dokkepisode.py render <name> --only clips` | the clips, framed as chosen on the review page |
| `dokkgraphics.py <name>` | cover graphics per clip and shape |
| `dokkpost.py kit / zip <name>` | the posting kit folder and its zip |
| `dokkdesk.py <name>` | send the finished episode to the Posting Desk (only new or changed files) |
| `dokksync.py push/pull/status` | keep each episode's records, the brand kits and settings on the Posting Desk |
| `dokkclip.py` | the shared rendering: captions, logo, background, layouts |

Layouts, caption style, music level and posting days and times are in `brand.json`. `dokkepisode.py`
can still make a full-length edit (`review`, then `render` without `--only clips`), and `dokkpost.py
schedule` can post through Postiz, but neither is part of the routine.

## Final Cut: the full episode, before Offcuts

`finalcut.py` turns the raw camera files into the finished full-length episode and puts it in
Offcuts' Source files folder (brief: `docs/final-cut-brief.md`). One folder per episode, with
`main.*`, `intro.*`, `intro-music.wav` and optionally `outro.*` (otherwise the show's shared outro
from `final-cut.config.json`):

    python finalcut.py "~/Offcuts/Final Cut/Episodes/<episode>"          # runs, or carries on
    python finalcut.py <episode> --go                    # after checking the cuts in the Auphonic Editor
    python finalcut.py <episode> --retakes 1,3           # cut those retakes (all / none) and carry on
    python finalcut.py <episode> --excerpt 10:00-12:30 --music both     # a short test, both music modes

It needs the Auphonic command line tool (https://auphonic.com/cli) and `AUPHONIC_API_KEY=...` in
`.env` next to the app (never committed). Settings, including the Auphonic preset, music mode and
levels, zoom on cuts and the review pauses, are in `final-cut.config.json`.
