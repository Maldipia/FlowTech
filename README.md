# TYG Flow — `/flow`

A Claude Code slash command that edits a folder of raw clips into a brand reel:
opens on the strongest hook, cuts dead air, fillers and
retakes, applies the brand grade, reframes to 9:16, adds captions and the brand end
card, renders, verifies the file and logs a row to the brand's Google Sheet.

Render engines:
- **ffmpeg (default, free).** Fully automatic, no editor app needed.
- **DaVinci Resolve Studio (optional, `--engine resolve`).** Same plan, but builds an
  editable Resolve timeline you can tweak by hand. Needs the paid Studio version.
- **Free DaVinci Resolve, by hand.** Every run also writes `<run>.fcpxml` (plus `.edl` and the
  captions `.srt`) next to the plan. In free Resolve: File > Import > Timeline, pick the `.fcpxml`,
  and the same cuts, slow motion, story markers and music lane open as an editable timeline.
  The reel itself is still rendered by the free ffmpeg engine; the render log says so.

Phase 1 (this repo now): core edit, tested on SoleBlessing.

## How it works

```
clips/ ─► ingest (ffprobe) ─► transcribe (faster-whisper, local)
       ─► silence / filler / retake cut ─► hook finder ─► plan.json   ◄── --dry-run stops here
       ─► engine: ffmpeg_backend (trim → grade → 9:16 crop → concat + end card, one encode)
                  or resolve_bridge (project → import → timeline → grade → reframe → end card → render)
       ─► burn captions (brand style, safe zones) ─► ffprobe verify ─► Sheet row (always)
```

| Path | What |
|---|---|
| `.claude/commands/flow.md` | the `/flow` command: asks options, dry-runs, runs, writes post captions |
| `brands/<id>/brand.yaml` | one isolated config per brand (+ `grade.cube`, `logo.png`, `music/`) |
| `platforms.yaml` | formats, platform caption/hashtag limits, safe zones, edit styles, cut settings |
| `tygflow/plan.py` | builds the edit plan (all the logic, no Resolve) |
| `tygflow/ffmpeg_backend.py` | free render engine (default) |
| `tygflow/resolve_bridge.py` | optional Resolve Studio engine; the only module that talks to Resolve |
| `tygflow/pipeline.py` | run + error handler (every run logs, failures clean up Resolve) |
| `tests/` | pytest, Resolve mocked; synthetic SoleBlessing clips are generated on the fly |

## Setup (macOS)

Uses [uv](https://docs.astral.sh/uv/) for Python: on some macOS Tahoe setups `python -m venv`'s pip
bootstrap fails (`platform.mac_ver()` returns an empty string, which breaks pip's truststore).

1. `brew install uv git ffmpeg-full` (plain `ffmpeg` lacks libass/freetype for
   captions; tygflow finds keg-only `ffmpeg-full` by itself). Optional: `brew install --cask font-inter`.
2. Only for `--engine resolve`: DaVinci Resolve **Studio**, with Preferences → System → General →
   *External scripting using* → **Local**.
3. ```
   git clone https://github.com/Maldipia/FlowTech.git ~/tyg-flow && cd ~/tyg-flow
   uv venv --python 3.12 && source .venv/bin/activate
   uv pip install -r requirements-dev.txt
   ```
4. Secrets/IDs as env vars (see `.env.example`), service-account JSON outside the repo.
5. `python -m tygflow doctor` must print `"ok": true`
   (`python -m tygflow doctor --engine resolve` with Resolve open, for the Resolve engine).

## Use

**Dashboard:** double-click `Flow.command` in Finder (or run `python -m tygflow ui`). It opens
http://127.0.0.1:8765 in your browser: pick the brand and options, choose the clip folder,
click **Edit the video**, watch progress, play the result and see run history.

**Terminal:**

In Claude Code, from this folder: `/flow sb ~/Movies/sb-drop`

Or directly:

```
python -m tygflow run --brand sb --clips samples/sb --length 30 --grade natural --dry-run
python -m tygflow run --brand sb --clips samples/sb --length 30 --grade natural
python -m tygflow check-post --platform instagram_reels --file caption.txt
python -m tygflow brands
```

Outputs go to `runs/<brand>/Flow_<brand>_<date>_<n>/`: `plan.json`, `captions.srt/.ass`,
`endcard.mp4`, the Resolve render and `<run>_final.mp4` (captions burned in).
Every run also appends to `runs/flow_log.csv`; live runs append to the brand Sheet's
`Flow Log` tab.

## Captions, music, auto-post, batch, watch folder

- **Post caption + hashtags** for every run (`post.txt` / `post.json` in the run folder): Hook → Body (2–3 lines)
  → CTA → hashtags, in the brand's own voice from `brands/<id>/post.yaml`, one version per platform checked
  against `platforms.yaml` limits. Slots: Mon product, Wed lifestyle, Fri promo, Sun community (`--slot`).
  Every post uses the brand's top 3 hashtags (`hashtag_count` in post.yaml); Threads gets 1.
- **Licensed music** (`--music`): only tracks listed in `brands/<id>/music/licenses.yaml` with source, licence and
  proof are used; unlisted files are skipped. The bed ducks under the voice and fades out.
- **Brand intro** (`--intro`): `brands/<id>/intro.mp4` (under 3 s, set `intro: intro.mp4` in brand.yaml). Its
  time comes out of the reel length. The outro is the end card (`end_card.template` for a designed one).
- **Auto-post** (`--queue-post`, or **Queue to post** in the dashboard): hands the reel + captions to the brand's
  own n8n flow, which posts Instagram + Facebook Reels on the slot. Setup: [n8n/README.md](n8n/README.md).
- **Batch** (`python -m tygflow batch "<folder>"` or **Make all brands**): one sub-folder per brand id.
- **Watch folder** (`python -m tygflow watch` or **Watch Drive folder**): Google Drive for desktop syncs
  `My Drive/Flow Inbox`; drop a folder of clips into `Flow Inbox/sb/` and it is edited once it stops changing,
  then moved to `_done/` or `_failed/` with `flow_result.json`. An optional `flow.yaml` in that folder overrides
  options (e.g. `length: 15`, `slot: promo`, `music: true`).
- **Google Sheets log**: `python -m tygflow sheets-setup --brand sb` creates the `Flow Log`, `Post Queue` and
  `Flow Errors` tabs and writes a test row.

## Editing controls, sound and the AI Creative Director

- **Brand creative profiles** (`brands/<id>/brand.yaml`): `default_style`, `default_grade`, `default_pacing`,
  `default_motion`, `default_transition`, `default_transition_intensity`, `look`, `sound`. They fill the dashboard
  when you pick a brand; anything you change by hand wins. "All brands at once" uses each brand's own profile.
- **Editing pace** very_slow → fast, **motion style** + zoom, **transitions** + intensity (subtle = default),
  **colour presets** + fine-tune sliders. *Keep product colours true* (on by default) limits colour moves.
- **Slow motion** only from clips filmed at 50/60 fps (30 fps slow-mo looks choppy, so it is skipped).
- **Sound design**: bundled TYG-owned sounds in `sounds/` (`scripts/make_sounds.py`) and music in
  `brands/<id>/music/` (`scripts/make_music.py`). Add your own recordings to `brands/<id>/sfx/` with a
  `licenses.yaml` entry (`file, source, license, proof, role: whoosh | impact | ambience_garden …`).
- **AI Creative Director**: type what you want, get settings + a plan, preview it, then *Approve & edit*.
  It uses Claude (`claude-opus-5-5`) when you are signed in, and a keyword reader offline. Sign in once:
  `ant auth login` (or store a key: `security add-generic-password -s tygflow -a ANTHROPIC_API_KEY -w`).
- **Quality checks** run before every render (a fail stops it) and every run writes `render_log.json`
  with the engine that really rendered, all settings, timings, output and errors.

## Tests

```
python -m pytest -q
python scripts/n8n_live_test.py     # optional: runs the SB n8n flows in a real n8n vs mock Meta/Supabase
```

## Notes

- Captions are burned in with ffmpeg (styled ASS) after either engine renders. Resolve's
  documented API (README v21.0.4) has no SRT import call, and burn-in lets us place
  captions inside every platform's safe zone.
- Reframe on the ffmpeg engine is a centre crop; face-tracked crop is a later upgrade.
- Resolve engine: `startFrame`/`endFrame` in `AppendToTimeline` are treated as inclusive source frames;
  confirm on the first live run (the verify step checks the final duration).
- Brand grade preset names are placeholders until confirmed (`preset_confirmed: false`).
