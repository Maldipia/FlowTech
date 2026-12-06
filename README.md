# TYG Flow — `/flow`

A Claude Code slash command that edits a folder of raw clips into a brand reel:
opens on the strongest hook, cuts dead air, fillers and
retakes, applies the brand grade, reframes to 9:16, adds captions and the brand end
card, renders, verifies the file and logs a row to the brand's Google Sheet.

Render engines:
- **ffmpeg (default, free).** Fully automatic, no editor app needed.
- **DaVinci Resolve Studio (optional, `--engine resolve`).** Same plan, but builds an
  editable Resolve timeline you can tweak by hand. Needs the paid Studio version.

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

## Tests

```
python -m pytest -q
```

## Notes

- Captions are burned in with ffmpeg (styled ASS) after either engine renders. Resolve's
  documented API (README v21.0.4) has no SRT import call, and burn-in lets us place
  captions inside every platform's safe zone.
- Reframe on the ffmpeg engine is a centre crop; face-tracked crop is a later upgrade.
- Resolve engine: `startFrame`/`endFrame` in `AppendToTimeline` are treated as inclusive source frames;
  confirm on the first live run (the verify step checks the final duration).
- Brand grade preset names are placeholders until confirmed (`preset_confirmed: false`).
