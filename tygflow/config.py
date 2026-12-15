"""Load and validate brand + platform config.

Each brand is isolated in brands/<id>/: its own brand.yaml, LUT, logo, music,
Sheet. Nothing here ever reads another brand's folder for a run.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .errors import ConfigError

BRAND_IDS = ("mhc", "tgb", "sb", "yani", "luntian", "aster")
GRADE_MODES = ("leave", "natural", "look", "cinematic", "brand")
PACING = ("style", "very_slow", "smooth", "balanced", "dynamic", "fast", "snappy")
INTENSITY = ("style", "none", "subtle", "moderate", "strong")
CAPTION_POSITIONS = ("lower_third", "center", "upper_third")
_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


def project_root() -> Path:
    env = os.environ.get("FLOW_ROOT")
    return Path(env).resolve() if env else Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- platforms

@dataclass(frozen=True)
class PlatformRules:
    raw: dict[str, Any]

    @property
    def formats(self) -> dict[str, dict[str, int]]:
        return self.raw["formats"]

    @property
    def platforms(self) -> dict[str, dict[str, Any]]:
        return self.raw["platforms"]

    @property
    def styles(self) -> dict[str, dict[str, Any]]:
        return self.raw["edit_styles"]

    @property
    def pacing(self) -> dict[str, dict[str, Any]]:
        return self.raw.get("pacing") or {}

    def effective_style(self, style: str, pacing: str = "style", motion: str = "style",
                        zoom: str = "style", transition: str = "style",
                        intensity: str = "style") -> dict[str, Any]:
        """The style's settings with pace, motion and transition choices applied on top.
        "style" for any of them keeps what the edit style itself does."""
        st = dict(self.styles[style])
        st.setdefault("zoom", 0.06 if st.get("push_in") else 0.0)
        over = dict(self.pacing.get(pacing) or {}) if pacing not in (None, "style") else {}
        lo = over.pop("min_segment_seconds", None)
        st.update(over)
        if lo is not None:
            st["max_segment_seconds"] = max(float(st.get("max_segment_seconds") or lo), float(lo))
        if motion not in (None, "style"):
            m = dict(self.raw.get("motion", {})[motion])
            m.pop("label", None)
            st.update(m)
        if zoom not in (None, "style"):
            st["zoom"] = round(float(st.get("zoom") or 0.06) * float(self.raw["zoom_intensity"][zoom]), 4)
            st["push_in"] = st["zoom"] > 0
        if transition not in (None, "style"):
            t = dict(self.raw.get("transitions", {})[transition])
            t.pop("label", None)
            st.update(t)
            if st["transition"] != "cut" and not st.get("transition_seconds"):
                st["transition_seconds"] = 0.3
        if intensity not in (None, "style") and st.get("transition") not in (None, "cut"):
            i = self.raw["transition_intensity"][intensity]
            if not i["every"]:
                st["transition"] = "cut"
            else:
                st["transition_every"], st["transition_seconds"] = i["every"], i["seconds"]
                if st["transition"] == "whip":                # a whip is always quick
                    st["transition_seconds"] = min(i["seconds"], 0.2)
        if st.get("transition") in (None, "cut"):
            st["transition"], st["transition_seconds"] = "cut", 0
        return st

    @property
    def cut(self) -> dict[str, Any]:
        return self.raw["cut"]

    @property
    def default_fps(self) -> int:
        return int(self.raw.get("default_fps", 30))

    @property
    def allowed_lengths(self) -> list[int]:
        return list(self.raw["allowed_lengths"])

    def frame(self, fmt: str) -> tuple[int, int]:
        if fmt not in self.formats:
            raise ConfigError(f"unknown format {fmt!r}", hint=f"use one of {list(self.formats)}")
        f = self.formats[fmt]
        return int(f["width"]), int(f["height"])


def load_platforms(root: Path | None = None) -> PlatformRules:
    path = (root or project_root()) / "platforms.yaml"
    if not path.exists():
        raise ConfigError(f"missing {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    for key in ("formats", "platforms", "edit_styles", "cut", "allowed_lengths"):
        if key not in raw:
            raise ConfigError(f"platforms.yaml is missing '{key}'")
    for pid, p in raw["platforms"].items():
        if p.get("format") not in raw["formats"]:
            raise ConfigError(f"platform {pid} has unknown format {p.get('format')!r}")
        h = p.get("hashtags") or {}
        if not (0 <= h.get("min", 0) <= h.get("max", -1)):
            raise ConfigError(f"platform {pid} hashtag limits are invalid: {h}")
        sz = p.get("safe_zone") or {}
        for side in ("top", "bottom", "left", "right"):
            if not isinstance(sz.get(side), int) or sz[side] < 0:
                raise ConfigError(f"platform {pid} safe_zone.{side} must be a non-negative int")
    return PlatformRules(raw)


# ------------------------------------------------------------------- brands

@dataclass
class Brand:
    id: str
    dir: Path
    raw: dict[str, Any] = field(repr=False)

    def __getitem__(self, key: str) -> Any:
        return self.raw[key]

    @property
    def name(self) -> str:
        return self.raw["name"]

    @property
    def cta(self) -> str | None:
        return (self.raw.get("end_card") or {}).get("cta")

    @property
    def caption_style(self) -> dict[str, Any]:
        return self.raw["caption_style"]

    @property
    def hook_keywords(self) -> list[str]:
        return [k.lower() for k in self.raw.get("hook_keywords", [])]

    @property
    def filler_words(self) -> list[str]:
        return [k.lower() for k in self.raw.get("filler_words", [])]

    def asset(self, rel: str | None) -> Path | None:
        return (self.dir / rel) if rel else None

    @property
    def look(self) -> str | None:
        """Name of the brand's colour look (tygflow.looks.LOOKS)."""
        return self.raw.get("look")

    @property
    def lut_path(self) -> Path | None:
        return self.asset((self.raw.get("grade") or {}).get("lut"))

    @property
    def logo_path(self) -> Path | None:
        return self.asset(self.raw.get("logo"))

    @property
    def end_card_template(self) -> Path | None:
        return self.asset((self.raw.get("end_card") or {}).get("template"))

    @property
    def sheet_id(self) -> str | None:
        return os.environ.get(f"FLOW_SHEET_ID_{self.id.upper()}") or self.raw.get("sheet_id")


def load_brand(brand_id: str, root: Path | None = None) -> Brand:
    if brand_id not in BRAND_IDS:
        raise ConfigError(f"unknown brand {brand_id!r}", hint=f"use one of {', '.join(BRAND_IDS)}")
    bdir = (root or project_root()) / "brands" / brand_id
    path = bdir / "brand.yaml"
    if not path.exists():
        raise ConfigError(f"missing {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    validate_brand(brand_id, raw)
    return Brand(id=brand_id, dir=bdir, raw=raw)


def validate_brand(brand_id: str, raw: dict[str, Any]) -> None:
    required = ("id", "name", "voice", "hook", "accent", "grade", "end_card",
                "caption_style", "platforms", "hook_keywords")
    missing = [k for k in required if k not in raw]
    if missing:
        raise ConfigError(f"brand {brand_id}: missing keys {missing}")
    if raw["id"] != brand_id:
        raise ConfigError(f"brand folder {brand_id} holds config for {raw['id']!r} — brands must stay isolated")
    if not _HEX.match(str(raw["accent"])):
        raise ConfigError(f"brand {brand_id}: accent {raw['accent']!r} is not #RRGGBB")
    cs = raw["caption_style"]
    for k in ("font", "size", "color", "position"):
        if k not in cs:
            raise ConfigError(f"brand {brand_id}: caption_style.{k} is required")
    if cs["position"] not in CAPTION_POSITIONS:
        raise ConfigError(f"brand {brand_id}: caption_style.position must be one of {CAPTION_POSITIONS}")
    for k in ("color", "outline_color"):
        if k in cs and not _HEX.match(str(cs[k])):
            raise ConfigError(f"brand {brand_id}: caption_style.{k} is not #RRGGBB")
    if not isinstance(raw["hook_keywords"], list) or not raw["hook_keywords"]:
        raise ConfigError(f"brand {brand_id}: hook_keywords must be a non-empty list")
    secretish = re.compile(r"(token|secret|password|api[_-]?key|private[_-]?key)", re.I)
    for key in _walk_keys(raw):
        if secretish.search(key):
            raise ConfigError(f"brand {brand_id}: key {key!r} looks like a secret — secrets live in env vars, never in brand.yaml")


def _walk_keys(d: Any) -> list[str]:
    out: list[str] = []
    if isinstance(d, dict):
        for k, v in d.items():
            out.append(str(k))
            out.extend(_walk_keys(v))
    return out


# -------------------------------------------------------------- run options

@dataclass
class RunOptions:
    brand: str
    clips_dir: Path
    style: str = "hook_first"
    grade: str = "natural"
    format: str = "9:16"
    length: int = 30
    captions: bool = True
    end_card: bool = True
    auto_hook: bool = True
    cut_silence: bool = True
    after_render: str = "export"
    out_dir: Path | None = None
    fps: int | None = None
    engine: str = "ffmpeg"          # ffmpeg (free, default) | resolve (needs Studio)
    letterbox: bool = False         # thin cinema bars top + bottom (footage only)
    music: bool = False             # licensed bed from brands/<id>/music (licenses.yaml)
    music_track: str | None = None  # file or title; default = picked per run
    intro: bool = False             # prepend brands/<id>/intro.mp4
    slot: str | None = None         # product | lifestyle | promo | community (default: brand's)
    write_post: bool = True         # write post.json/post.txt captions + hashtags
    queue_post: bool = False        # hand the reel to the brand's n8n flow after render
    pacing: str = "style"           # style | very_slow | smooth | balanced | dynamic | fast
    stabilize: bool = False         # steady shaky handheld clips (ffmpeg deshake)
    motion: str = "style"           # style | smooth_cinematic | dynamic_movement | luxury_slowmo | ...
    zoom: str = "style"             # style | none | subtle | moderate | strong (push-in amount)
    transition: str = "style"       # style | clean_cuts | cross_dissolve | smooth_motion | whip | speed_ramp | minimal
    transition_intensity: str = "style"   # style | none | subtle | moderate | strong
    color_preset: str | None = None # any name in tygflow.looks.LOOKS (default: the brand's own look)
    adjust: dict[str, float] = field(default_factory=dict)  # exposure, contrast, saturation, temperature,
                                    # highlights, shadows, vignette, grain: -100..100 (0 = untouched)
    protect_colors: bool = True     # keep product colours true (vibrance, limited temperature)
    sound: dict[str, Any] = field(default_factory=dict)   # tygflow.sound.DEFAULTS keys: volumes, ambience,
                                    # whoosh, impact, asmr, voiceover, ducking
    ai_broll: int = 0               # AI b-roll clips (Wan 2.2) to make and cut in, 0 = off, max 4
    ai_broll_tier: str = "quality"  # quality (Wan A14B, fal) | fast (Wan 5B, fal) | replicate
    ai_broll_seconds: int = 5       # 5-8 s per clip
    ai_broll_idea: str | None = None    # Pia's words for the shots (Claude writes the prompts)
    ai_broll_image: Path | None = None  # her product photo → image-to-video (the real product, animated)
    ai_broll_budget: float = 150.0  # pesos per reel; the step refuses to go over it
    ai_broll_shots: list[dict[str, Any]] | None = None  # prompts Pia approved in the preview (used as is)
    extra_clips: list[Path] = field(default_factory=list)   # filled by the AI b-roll step


def brand_defaults(brand: Brand) -> dict[str, Any]:
    """The brand's own editing identity: style, grade, pacing, bars and music."""
    style = brand.raw.get("default_style", "hook_first")
    grade = brand.raw.get("default_grade", "natural")
    if grade == "look" and not brand.look:
        grade = "natural"
    has_music = False
    try:
        from .extras import licensed_tracks
        has_music = bool(licensed_tracks(brand)[0])
    except Exception:  # noqa: BLE001 - music is optional
        pass
    return {"style": style, "grade": grade, "pacing": brand.raw.get("default_pacing", "style"),
            "motion": brand.raw.get("default_motion", "style"),
            "transition": brand.raw.get("default_transition", "style"),
            "transition_intensity": brand.raw.get("default_transition_intensity", "style"),
            "letterbox": style == "cinematic",
            "music": has_music and style in ("cinematic", "dynamic", "aesthetic"),
            "sound": dict(brand.raw.get("sound") or {})}


def validate_run(opts: RunOptions, brand: Brand, rules: PlatformRules) -> None:
    if opts.style not in rules.styles:
        raise ConfigError(f"unknown edit style {opts.style!r}", hint=f"use one of {list(rules.styles)}")
    if opts.grade not in GRADE_MODES:
        raise ConfigError(f"unknown grade {opts.grade!r}", hint=f"use one of {GRADE_MODES}")
    if opts.motion not in ("style", *rules.raw.get("motion", {})):
        raise ConfigError(f"unknown motion style {opts.motion!r}", hint=f"use one of {list(rules.raw.get('motion', {}))}")
    if opts.zoom not in INTENSITY or opts.transition_intensity not in INTENSITY:
        raise ConfigError("zoom and transition intensity must be one of " + ", ".join(INTENSITY))
    if opts.transition not in ("style", *rules.raw.get("transitions", {})):
        raise ConfigError(f"unknown transition {opts.transition!r}",
                          hint=f"use one of {list(rules.raw.get('transitions', {}))}")
    from .looks import ADJUSTMENTS, LOOKS
    if opts.color_preset and opts.color_preset not in LOOKS:
        raise ConfigError(f"unknown colour preset {opts.color_preset!r}", hint=f"use one of {list(LOOKS)}")
    bad = [k for k, v in opts.adjust.items() if k not in ADJUSTMENTS or not -100 <= float(v) <= 100]
    if bad:
        raise ConfigError(f"bad colour adjustment(s): {bad}", hint=f"use {ADJUSTMENTS} from -100 to 100")
    from .sound import validate as _sound_problems
    sp = _sound_problems(opts.sound)
    if sp:
        raise ConfigError("; ".join(sp))
    if opts.pacing not in PACING:
        raise ConfigError(f"unknown pacing {opts.pacing!r}", hint=f"use one of {PACING}")
    if opts.grade == "look" and not (brand.look or opts.color_preset):
        raise ConfigError(f"{brand.name} has no brand look set", hint="set look: in brand.yaml, or use --grade natural")
    rules.frame(opts.format)
    if opts.length not in rules.allowed_lengths:
        raise ConfigError(f"length {opts.length}s not allowed", hint=f"use one of {rules.allowed_lengths}")
    if opts.engine not in ("ffmpeg", "resolve"):
        raise ConfigError(f"engine must be ffmpeg or resolve, got {opts.engine!r}")
    if opts.after_render not in ("export", "metricool"):
        raise ConfigError(f"after_render must be export or metricool, got {opts.after_render!r}")
    if opts.after_render == "metricool":
        raise ConfigError("Metricool queue is Phase 2", hint="use --after-render export for now")
    if opts.grade == "brand":
        lut = brand.lut_path
        if not lut or not lut.exists():
            raise ConfigError(
                f"brand look needs {lut} but the LUT file is missing",
                hint="drop the brand .cube there, or run with --grade natural",
            )
    if opts.end_card and not brand.cta and not brand.end_card_template:
        raise ConfigError(
            f"{brand.name} has no end-card CTA yet [ASK PIA]",
            hint=f"set end_card.cta in brands/{brand.id}/brand.yaml, or run with --no-end-card",
        )
    if opts.slot is not None and opts.slot not in ("product", "lifestyle", "promo", "community"):
        raise ConfigError(f"unknown slot {opts.slot!r}", hint="use product, lifestyle, promo or community")
    if opts.queue_post and not opts.write_post:
        raise ConfigError("queue_post needs write_post (the captions go with the reel)")
    if opts.ai_broll:
        from .broll import MAX_CLIPS, MAX_SECONDS, MIN_SECONDS, TIERS
        if not 0 <= int(opts.ai_broll) <= MAX_CLIPS:
            raise ConfigError(f"AI b-roll is 0 to {MAX_CLIPS} clips per reel")
        if opts.ai_broll_tier not in TIERS:
            raise ConfigError(f"unknown AI b-roll tier {opts.ai_broll_tier!r}", hint=f"use one of {list(TIERS)}")
        if not MIN_SECONDS <= int(opts.ai_broll_seconds) <= MAX_SECONDS:
            raise ConfigError(f"AI b-roll clips are {MIN_SECONDS}-{MAX_SECONDS} seconds")
        if opts.ai_broll_image and not Path(opts.ai_broll_image).is_file():
            raise ConfigError(f"product photo {opts.ai_broll_image} not found")
    if not opts.clips_dir.is_dir():
        raise ConfigError(f"clip folder {opts.clips_dir} does not exist")
