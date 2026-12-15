"""Build the JSON edit plan. This is all of /flow's thinking; resolve_bridge
only executes it. `--dry-run` stops here, so the logic is testable anywhere."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import captions, cutlist, grade, hooks, ingest, media, transcribe
from .config import Brand, PlatformRules, RunOptions, project_root
from .errors import FlowError, PrereqError, step

PLAN_VERSION = 1
NINE_SIXTEEN_PLATFORMS = ("instagram_reels", "facebook_reels", "tiktok", "youtube_shorts")


@dataclass
class Analyzers:
    """Swappable for tests. Defaults call ffmpeg / faster-whisper."""
    silences: Callable[[Path, float, float], list[tuple[float, float]]] = media.silences
    energy: Callable[[Path], list[float]] = media.audio_energy
    transcribe: Callable[[Path, Path | None], dict] = transcribe.transcribe
    rgb: Callable[[Path, float], tuple[float, float, float]] = media.mean_rgb
    probe: Callable[[Path], list[ingest.Clip]] = ingest.scan
    intro_seconds: Callable[[Any], float] = field(default=None)  # type: ignore[assignment]
    beat: Callable[[Path], float | None] = field(default=None)  # type: ignore[assignment]

    def __post_init__(self):
        if self.beat is None:
            from .extras import beat_period
            self.beat = beat_period
        if self.intro_seconds is None:
            from .extras import intro_seconds
            self.intro_seconds = intro_seconds


def interleave(real: list, extra: list) -> list:
    """Spread extra (AI) clips evenly between the real ones; real footage always opens the reel."""
    out, n, m = list(real), len(real), len(extra)
    for j, c in enumerate(extra):
        out.insert(max(1, round((j + 1) * n / (m + 1))) + j, c)
    return out


def new_run_id(brand_id: str, runs_root: Path, today: dt.date | None = None) -> str:
    d = (today or dt.date.today()).strftime("%Y%m%d")
    base = runs_root / brand_id
    n = 1
    while (base / f"Flow_{brand_id}_{d}_{n}").exists():
        n += 1
    return f"Flow_{brand_id}_{d}_{n}"


def build(opts: RunOptions, brand: Brand, rules: PlatformRules, *, analyzers: Analyzers | None = None,
          dry_run: bool = True, run_id: str | None = None,
          progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    an = analyzers or Analyzers()
    say = progress or (lambda msg: None)
    runs_root = opts.out_dir or (project_root() / "runs")
    run_id = run_id or new_run_id(brand.id, runs_root)
    out_dir = runs_root / brand.id / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []
    style = rules.effective_style(opts.style, opts.pacing, opts.motion, opts.zoom, opts.transition,
                                  opts.transition_intensity)
    cut = rules.cut
    width, height = rules.frame(opts.format)
    fps = opts.fps or rules.default_fps

    say("Reading clips")
    with step("ingest"):
        clips = an.probe(opts.clips_dir)
        if opts.extra_clips:                 # AI b-roll (Wan 2.2): silent mood shots between the real ones
            ai = [ingest.probe(Path(p), i) for i, p in enumerate(opts.extra_clips, 1)]
            for c in ai:
                c.id = "ai" + c.id[1:]
            clips = interleave(clips, ai)
    clip_dicts = [c.to_dict() for c in clips]
    durations = {c.id: c.duration for c in clips}

    # -- transcripts
    transcripts: dict[str, dict] = {}
    need_words = opts.captions or opts.auto_hook or style["cut_retakes"] or style["cut_fillers"]
    if need_words:
        for i, c in enumerate(clips, 1):
            say(f"Transcribing clip {i} of {len(clips)}")
            if not c.has_audio:      # silent clip: nothing to hear, use it whole as b-roll
                warnings.append(f"{Path(c.path).name} has no sound: used as b-roll (no speech cuts)")
                transcripts[c.id] = transcribe.empty()
                continue
            try:
                with step("transcribe"):
                    transcripts[c.id] = an.transcribe(Path(c.path), out_dir / "transcripts")
            except PrereqError as exc:
                if not dry_run:
                    raise
                warnings.append(f"no transcript for {c.id} ({exc.message}); hooks use audio energy only")
                transcripts[c.id] = transcribe.empty()
            except FlowError as exc:
                if not transcribe.no_audio_error(exc):
                    raise
                # an audio track ffmpeg cannot decode (e.g. iPhone spatial audio): treat as silent
                c.has_audio = False
                warnings.append(f"{Path(c.path).name}: its sound could not be read, so it is used as silent b-roll")
                transcripts[c.id] = transcribe.empty()
        clip_dicts = [c.to_dict() for c in clips]
    have_words = any(transcribe.words(t) for t in transcripts.values())
    if opts.captions and not have_words:
        warnings.append("captions requested but no words were transcribed — captions skipped")

    # -- audio analysis
    say("Finding dead air, fillers and retakes")
    energy: dict[str, list[float]] = {}
    keeps: dict[str, list[tuple[float, float]]] = {}
    broll_ids: list[str] = []
    for c in clips:
        p = Path(c.path)
        with step("hooks"):
            energy[c.id] = an.energy(p) if c.has_audio else []
        with step("cutlist"):
            t = transcripts.get(c.id) or transcribe.empty()
            # b-roll (nature, product, ambience): no speech means "quiet" is the shot itself,
            # not dead air, so only clips with words get the silence cut
            broll = need_words and not transcribe.words(t)
            sil = an.silences(p, cut["silence_db"], cut["min_silence"]) \
                if (opts.cut_silence and style["cut_silence"] and c.has_audio and not broll) else []
            if broll and opts.cut_silence and c.has_audio:
                broll_ids.append(c.id)
            fill = cutlist.filler_ranges(t, brand.filler_words) if style["cut_fillers"] else []
            ret = cutlist.retake_ranges(t) if style["cut_retakes"] else []
            keeps[c.id] = cutlist.keep_ranges(c.duration, silences=sil, fillers=fill, retakes=ret,
                                              pad=cut["pad"], min_segment=cut["min_segment"])

    # -- hook
    say("Ranking hook moments")
    ranked: list[hooks.Hook] = []
    hook_tuple = None
    if opts.auto_hook and style["hook_first"]:
        with step("hooks"):
            ranked = hooks.rank(clip_dicts, transcripts, energy, keywords=brand.hook_keywords,
                                fillers=brand.filler_words, hook_seconds=cut["hook_seconds"],
                                allowed=keeps)
        if ranked:
            h = ranked[0]
            hook_tuple = (h.clip_id, h.start, h.end)

    # -- cut list
    end_card_s = float(brand["end_card"].get("seconds", 2.5)) if opts.end_card else 0.0
    intro_s = 0.0
    if opts.intro:
        with step("intro"):
            intro_s = an.intro_seconds(brand)
    if opts.engine == "resolve" and (opts.grade in ("cinematic", "look") or style.get("transition")
                                     or opts.letterbox or opts.stabilize or style.get("slowmo")):
        warnings.append("Resolve builds the cuts and the natural grade; brand looks, film look, dissolves, "
                        "slow motion, stabilising and bars are added by the free engine only")
    if broll_ids:
        warnings.append(f"no speech in {len(broll_ids)} clip(s), kept them whole (no silence cut)")
    # -- fit the length to the footage: never promise more than the clips hold
    tol = rules.cut["length_tolerance"]
    target = float(opts.length)
    usable = sum(b - a for r in keeps.values() for a, b in r) + end_card_s + intro_s
    if usable < target * (1 - tol):
        fits = [L for L in rules.allowed_lengths if L * (1 - tol) <= usable]
        target = float(max(fits)) if fits else round(usable, 3)
        warnings.append(f"the clips only have {usable:.0f}s of usable footage, so this is a "
                        f"{target:.0f}s reel instead of {opts.length}s (add more clips for a longer one)")
    # -- beat sync: with licensed music, shots last a whole number of beats
    music_plan: dict[str, Any] = {"enabled": opts.music, "track": opts.music_track}
    max_seg = style.get("max_segment_seconds")
    if opts.music:
        with step("music"):
            from . import extras
            tracks, _ = extras.licensed_tracks(brand)
            track = extras.pick_track(tracks, run_id, opts.music_track)
            music_plan.update(file=track["file"], path=track["path"])
            if style.get("beat_sync") and max_seg:
                beat = an.beat(Path(track["path"]))
                if beat:
                    max_seg = extras.beat_shot_length(float(max_seg), beat)
                    music_plan.update(beat=beat, bpm=round(60 / beat, 1), shot=max_seg)
    with step("cutlist"):
        segments, w = cutlist.build_edit([c.id for c in clips], keeps, target=target,
                                         end_card=end_card_s + intro_s, hook=hook_tuple,
                                         max_segment=max_seg,
                                         min_segment=cut["min_segment"])
        warnings += w
        if style.get("hold_first") or style.get("hold_last"):
            segments = cutlist.hold_shots(segments, first=float(style.get("hold_first") or 0),
                                          last=float(style.get("hold_last") or 0))
        if music_plan.get("beat"):
            segments = cutlist.snap_to_beats(segments, music_plan["beat"], durations)
        slowmo: list[str] = []
        if style.get("slowmo") and opts.engine == "ffmpeg":
            fast = {c.id for c in clips if c.fps >= 50
                    and not transcribe.words(transcripts.get(c.id) or transcribe.empty())}
            total_est = sum(x.length for x in segments) + end_card_s + intro_s
            segments = cutlist.apply_slowmo(segments, fast_clips=fast, total=total_est,
                                            max_shots=int(style.get("slowmo_shots") or 1))
            slowmo = [x.clip_id for x in segments if x.speed != 1.0]
            if not fast:
                warnings.append("no slow motion: none of the no-speech clips were filmed at 50 fps or more "
                                "(film at 60 fps for smooth slow-mo)")
        problems = cutlist.check(segments, durations)
        if problems:
            raise FlowError("cutlist", "; ".join(problems))
    body_len = sum(s.length for s in segments)
    total = body_len + end_card_s + intro_s

    # -- grade
    say("Planning the colour grade")
    grade_plan: dict[str, Any] = {"mode": opts.grade}
    with step("grade"):
        if opts.grade == "brand":
            grade_plan["lut"] = str(brand.lut_path)
        elif opts.grade in ("natural", "look", "cinematic"):
            grade_plan["cdl"] = {c.id: grade.natural_cdl(grade.sample_rgb(Path(c.path), c.duration, an.rgb))
                                 for c in clips}

    # -- captions
    say("Writing captions")
    cap_plan: dict[str, Any] = {"enabled": bool(opts.captions and have_words)}
    if cap_plan["enabled"]:
        with step("captions"):
            targets = [p for p in NINE_SIXTEEN_PLATFORMS if (brand["platforms"] or {}).get(p)] \
                if opts.format == "9:16" else []
            margins = captions.safe_margins(rules.platforms, targets)
            layout = captions.caption_layout(brand.caption_style, width, height, margins)
            for p in targets:
                bad = captions.violates_safe_zone(layout, width, height, rules.platforms[p]["safe_zone"])
                if bad:
                    raise FlowError("captions", f"caption box hits the {p} safe zone ({', '.join(bad)})",
                                    hint="lower caption_style.size or change position")
            cues = captions.build_cues(captions.map_words(segments, transcripts),
                                       max_chars=max(12, (layout["box_right"] - layout["box_left"])
                                                     // int(brand.caption_style["size"] * 0.55)))
            srt, ass = captions.write(cues, out_dir, brand.caption_style, width, height, layout)
            cap_plan.update(srt=str(srt), ass=str(ass), cues=len(cues), layout=layout,
                            safe_zone_platforms=targets)

    # -- record end card slot
    timeline = [s.to_dict() for s in segments]
    for t in timeline:
        t["story"] = cutlist.story_beat(t["rec_in"] + t["length"] / 2, total)
    if timeline:
        timeline[0]["story"] = "hook"     # the opening shot is always the hook, however long it is
    if opts.end_card:
        timeline.append({"clip_id": "endcard", "role": "endcard", "src_in": 0.0, "src_out": end_card_s,
                         "rec_in": round(body_len, 3), "rec_out": round(total, 3), "length": end_card_s})

    within = abs(total - target) <= target * tol + 1e-6
    if not within:
        warnings.append(f"edit is {total:.1f}s vs {target:.0f}s target (outside ±{int(tol * 100)}%)")

    plan = {
        "version": PLAN_VERSION,
        "run_id": run_id,
        "created": dt.datetime.now().isoformat(timespec="seconds"),
        "dry_run": dry_run,
        "brand": {"id": brand.id, "name": brand.name, "voice": brand["voice"], "hook": brand["hook"],
                  "cta": brand.cta, "accent": brand["accent"]},
        "options": {"style": opts.style, "grade": opts.grade, "format": opts.format, "length": opts.length,
                    "captions": opts.captions, "end_card": opts.end_card, "auto_hook": opts.auto_hook,
                    "cut_silence": opts.cut_silence, "after_render": opts.after_render,
                    "music": opts.music, "intro": opts.intro, "slot": opts.slot,
                    "letterbox": opts.letterbox, "pacing": opts.pacing, "stabilize": opts.stabilize,
                    "motion": opts.motion, "zoom": opts.zoom, "transition": opts.transition,
                    "transition_intensity": opts.transition_intensity, "color_preset": opts.color_preset,
                    "adjust": dict(opts.adjust), "protect_colors": opts.protect_colors,
                    "ai_broll": len(opts.extra_clips)},
        "frame": {"width": width, "height": height, "fps": fps},
        "out_dir": str(out_dir),
        "clips": clip_dicts,
        "hook": ranked[0].to_dict() if ranked else None,
        "hook_candidates": [h.to_dict() for h in ranked],
        "keep_ranges": {k: [list(r) for r in v] for k, v in keeps.items()},
        "timeline": timeline,
        "grade": grade_plan,
        "style": {"id": opts.style, "pacing": opts.pacing, "transition": style.get("transition") or "cut",
                  "transition_seconds": float(style.get("transition_seconds") or 0),
                  "transition_every": int(style.get("transition_every") or 1),
                  "push_in": bool(style.get("push_in")), "soft_look": bool(style.get("soft_look")),
                  "zoom": float(style.get("zoom") or 0), "push_out_every": int(style.get("push_out_every") or 0),
                  "drift": bool(style.get("drift")), "story_only": bool(style.get("story_only")),
                  "max_segment_seconds": max_seg, "slowmo": slowmo},
        "look": {"letterbox": opts.letterbox,
                 "name": (opts.color_preset or brand.look) if opts.grade in ("look", "cinematic") else None,
                 "stabilize": opts.stabilize, "adjust": dict(opts.adjust), "protect_colors": opts.protect_colors},
        "captions": cap_plan,
        "end_card": {"enabled": opts.end_card, "seconds": end_card_s, "cta": brand.cta,
                     "template": str(brand.end_card_template) if brand.end_card_template
                     and brand.end_card_template.exists() else None},
        "intro": {"enabled": opts.intro, "seconds": intro_s},
        "music": music_plan,
        "length": {"target": target, "requested": opts.length, "actual": round(total, 3),
                   "within_tolerance": within},
        "render": {"name": run_id, "format": "mp4", "codec": "H264",
                   "path": str(out_dir / f"{run_id}.mp4"),
                   "final": str(out_dir / f"{run_id}_final.mp4")},
        "transcript_text": {cid: " ".join(s["text"] for s in t.get("segments", []))
                            for cid, t in transcripts.items()},
        "warnings": warnings,
    }
    (out_dir / "plan.json").write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
    return plan


def validate_plan(plan: dict[str, Any]) -> list[str]:
    """Structural check used by tests and before touching Resolve."""
    problems = []
    for k in ("run_id", "brand", "frame", "clips", "timeline", "grade", "captions", "length", "render"):
        if k not in plan:
            problems.append(f"missing {k}")
    if problems:
        return problems
    clip_ids = {c["id"] for c in plan["clips"]}
    rec = 0.0
    for seg in plan["timeline"]:
        if seg["role"] != "endcard" and seg["clip_id"] not in clip_ids:
            problems.append(f"segment refers to unknown clip {seg['clip_id']}")
        if abs(seg["rec_in"] - rec) > 0.01:
            problems.append(f"timeline gap/overlap at {rec:.3f}s")
        rec = seg["rec_out"]
    if plan["timeline"] and plan["timeline"][0]["role"] not in ("hook", "body"):
        problems.append("timeline must start with footage")
    if plan["options"]["end_card"] and plan["timeline"][-1]["role"] != "endcard":
        problems.append("end card must be last")
    if plan["grade"]["mode"] == "brand" and not plan["grade"].get("lut"):
        problems.append("brand grade without a LUT")
    return problems
