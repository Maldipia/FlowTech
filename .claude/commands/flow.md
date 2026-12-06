---
description: Edit a folder of clips into a brand reel (TYG Flow; free ffmpeg engine, optional DaVinci Resolve Studio)
argument-hint: "[brand] [clip folder] [--dry-run]"
allowed-tools: Bash(python -m tygflow:*), Bash(python3 -m tygflow:*), Read, Write, AskUserQuestion
---

# /flow — TYG Flow editor

You drive the `tygflow` Python package in this repo. Arguments: `$ARGUMENTS`

## 1. Check the machine (first run of the session)

Run `python -m tygflow doctor`. If `ok` is false, STOP and tell Pia exactly what to fix,
in plain steps, from the report (ffmpeg-full or faster-whisper missing, a filter missing).
Do not work around a failed check. The default engine is the free ffmpeg one; only if Pia
asks for Resolve, use `--engine resolve` here and in step 4 (needs Resolve Studio open with
scripting set to Local).

## 2. Ask the options (skip any already given in the arguments)

Ask in one go, with these defaults pre-selected:

| Option | Choices | Default |
|---|---|---|
| Brand | mhc · tgb · sb · yani · luntian · aster | from arguments |
| Clip folder | path | from arguments |
| Edit style | hook_first · product_showcase · talking_head | hook_first |
| Color grade | leave · natural · brand (needs `brands/<id>/grade.cube`) | natural |
| Format | 9:16 · 4:5 · 1:1 · 16:9 | 9:16 |
| Length | 15 · 30 · 45 · 60 | 30 |
| Captions | on · off | on |
| End card | on · off | on |
| After render | export (Metricool queue is Phase 2) | export |

## 3. Dry run first, always

```
python -m tygflow run --brand <id> --clips "<folder>" --style <s> --grade <g> --format <f> --length <n> [--no-captions] [--no-end-card] --dry-run
```

Read `plan.json` from the printed `plan_path`. Show Pia, briefly:
- the hook (text, clip, time, why it scored),
- the cut count and final length vs target,
- every warning.

If the result has `"status": "failed"`, show `error.step`, `error.message` and `error.hint` and stop.

## 4. Live run (after Pia says go)

Same command without `--dry-run`. Report the final file path, the `verify` block
(frame size, fps, duration) and the Sheets log result. If `log.sheet_error` is set,
say the row was saved locally only and why.

## 5. Write the post captions (you, in the brand voice)

Use the transcript text in `plan.json` (`transcript_text`) and the hook. Write one post
per enabled platform for this brand (`brands/<id>/brand.yaml` → `platforms`).

Structure: **Hook line → body (2–3 lines) → one specific CTA → hashtags.**
Platform limits override the old 5–10 hashtag rule:
IG Reels max 5 · FB Reels 3–5 · TikTok 3–5 · YT Shorts 2–3 + title ≤100 chars ·
Threads 1 topic tag, ≤500 chars, ends with a question · FB feed 3–5.

Brand voice — use ONLY the chosen brand's row, never mix:

| Brand | Voice | Hook angle | CTA |
|---|---|---|---|
| mhc | Taglish, practical, motherly | savings + delivery | [ASK PIA] |
| tgb | Taglish, aspirational | dream piece + layaway | "10% monthly, pwede na!" |
| sb | English/Taglish, hype | drop + COD | "LEGIT. FRESH. YOURS." |
| yani | Tagalog-forward, cozy | food + ambiance | [ASK PIA] |
| luntian | English/Taglish, lifestyle | nature escape + value | [ASK PIA] |
| aster | English/Taglish, Gen Z | style + affordability | [ASK PIA] |

Never invent prices, sizes, stock or terms that are not in the transcript or brand config.

Check each draft before showing it:
```
python -m tygflow check-post --platform <platform_id> --file <draft.txt> [--title "<yt title>"]
```
Fix and re-check until `ok` is true. Save all drafts to `<out_dir>/post_captions.md`.

## Rules
- Brand isolation: one brand per run; never read another brand's folder.
- Secrets only in env vars (`FLOW_GOOGLE_SA_JSON`, `FLOW_SHEET_ID_<BRAND>`), never in files or git.
- Every run logs a row (the CLI does this; never skip it).
- Never claim a render is done unless `status` is `success` and `verify.ok` is true.
