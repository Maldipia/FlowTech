"""AI Creative Director: plain-language direction → Flow edit settings.

"Make it a luxury cinematic commercial, smooth not jumpy, warm, slow-motion
reveal, premium sound" becomes concrete settings (style, pace, motion,
transitions, colour, sound…) plus a short plan in words. Nothing renders
from here: the dashboard shows the plan, Pia approves, then the edit runs.

Uses Claude (claude-opus-5-5) when a credential is available: env
ANTHROPIC_API_KEY, the macOS Keychain (service "tygflow", account
ANTHROPIC_API_KEY), or an `ant auth login` profile. Without one, a
keyword reader gives a sensible plan offline, and says so.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from . import secrets
from .config import Brand, PlatformRules
from .looks import ADJUSTMENTS, LOOKS, PRESETS
from .sound import AMBIENCES

MODEL = "claude-opus-5-5"
STYLES = ("hook_first", "product_showcase", "cinematic", "dynamic", "aesthetic", "talking_head")
PACES = ("very_slow", "smooth", "balanced", "dynamic", "fast")
INTENSITIES = ("none", "subtle", "moderate", "strong")
GRADES = ("natural", "look", "cinematic")


def schema(rules: PlatformRules) -> dict[str, Any]:
    motions = list(rules.raw["motion"])
    transitions = list(rules.raw["transitions"])
    num = {"type": "integer"}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["summary", "plan", "settings", "watch_outs"],
        "properties": {
            "summary": {"type": "string", "description": "One sentence: the feel of this edit, in plain words"},
            "plan": {"type": "array", "items": {"type": "string"},
                     "description": "4-7 short steps in plain words, in story order (hook, reveal, desire, proof, CTA)"},
            "watch_outs": {"type": "array", "items": {"type": "string"},
                           "description": "Filming or footage tips that matter for this direction (e.g. film at 60fps)"},
            "settings": {
                "type": "object",
                "additionalProperties": False,
                "required": ["style", "pacing", "motion", "zoom", "transition", "transition_intensity", "grade",
                             "color_preset", "letterbox", "length", "adjust", "sound"],
                "properties": {
                    "style": {"type": "string", "enum": list(STYLES)},
                    "pacing": {"type": "string", "enum": list(PACES)},
                    "motion": {"type": "string", "enum": motions},
                    "zoom": {"type": "string", "enum": list(INTENSITIES)},
                    "transition": {"type": "string", "enum": transitions},
                    "transition_intensity": {"type": "string", "enum": list(INTENSITIES)},
                    "grade": {"type": "string", "enum": list(GRADES)},
                    "color_preset": {"type": "string", "enum": ["brand", *PRESETS]},
                    "letterbox": {"type": "boolean"},
                    "length": {"type": "integer", "enum": list(rules.allowed_lengths)},
                    "adjust": {"type": "object", "additionalProperties": False, "required": list(ADJUSTMENTS),
                               "properties": {k: num for k in ADJUSTMENTS}},
                    "sound": {"type": "object", "additionalProperties": False,
                              "required": ["music", "music_volume", "ambience", "whoosh", "impact", "asmr"],
                              "properties": {"music": {"type": "boolean"}, "music_volume": num,
                                             "ambience": {"type": "string", "enum": ["none", *AMBIENCES]},
                                             "whoosh": {"type": "boolean"}, "impact": {"type": "boolean"},
                                             "asmr": {"type": "boolean"}}},
                },
            },
        },
    }


SYSTEM = """You are the creative director for TYG Flow, an automatic reel editor used by Pia for her own brands.
Turn her direction into edit settings for ONE short vertical reel. Choose only from the allowed values.

How the settings behave:
- style: hook_first (talking/selling), product_showcase (demo), cinematic (calm 2-beat shots, push-ins),
  dynamic (fast beat cuts, whips), aesthetic (soft, glowy, long shots), talking_head (clean-up only).
- pacing: very_slow / smooth (the fix for "jumpy") / balanced / dynamic / fast.
- motion: camera feel inside each shot; zoom = push-in strength. static_product = no movement.
- transition + transition_intensity: subtle is the professional default; clean_cuts often look the most expensive.
  Do not put a transition on every cut unless she asks for it.
- grade: "look" uses the brand's own look or the colour_preset; "cinematic" adds film texture. color_preset "brand"
  keeps the brand's look.
- adjust: each -100..100, 0 = untouched. Keep colour moves small (within +-30) so real product colours stay true:
  sneakers, clothes, gold and food must look like the real thing.
- sound: music_volume 0-150 (100 normal, about 50-70 under talking); asmr boosts the clip's own pours/sizzles.
- Slow motion happens automatically only with 60fps footage; mention that in watch_outs if she asks for slow-mo.
Keep the brand identity (voice, look) unless she explicitly asks to change it. Write the summary, plan and
watch_outs in short, plain English a non-editor understands."""


def _brand_context(brand: Brand) -> str:
    r = brand.raw
    return (f"Brand: {brand.name} ({r.get('what')}). Voice: {r.get('voice')}. Hook: {r.get('hook')}. "
            f"Own look: {brand.look}. Default style {r.get('default_style')}, pace {r.get('default_pacing')}, "
            f"motion {r.get('default_motion')}, transitions {r.get('default_transition')} "
            f"({r.get('default_transition_intensity')}).")


def credential_available() -> bool:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    if secrets.get("ANTHROPIC_API_KEY"):
        return True
    return Path("~/.config/anthropic").expanduser().is_dir()     # `ant auth login` profile


def ask_claude(text: str, brand: Brand, rules: PlatformRules, *, client=None) -> dict[str, Any]:
    import anthropic

    if client is None:
        key = os.environ.get("ANTHROPIC_API_KEY") or secrets.get("ANTHROPIC_API_KEY")
        client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
    resp = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema(rules)}},
        system=SYSTEM,
        messages=[{"role": "user", "content": _brand_context(brand) + "\n\nPia's direction:\n" + text.strip()}],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined this direction; try rewording it")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("the plan was cut off; try a shorter direction")
    raw = next(b.text for b in resp.content if b.type == "text")
    return json.loads(raw)


# ---------------------------------------------------------------- offline reader

_RULES: list[tuple[str, str, dict[str, Any]]] = [
    ("smooth", r"\bjump(y|ing)\b|\bsmooth\b|\bcalm\b|not (so )?fast", {"pacing": "smooth", "transition": "cross_dissolve",
                                                              "transition_intensity": "subtle"}),
    ("very slow", r"very slow|atmospher|dreamy", {"pacing": "very_slow", "style": "aesthetic"}),
    ("fast", r"\bfast\b|energetic|hype|quick cuts|tiktok", {"pacing": "fast", "style": "dynamic", "transition": "whip"}),
    ("luxury", r"luxur|elegan|premium|high.?end", {"style": "cinematic", "motion": "luxury_slowmo", "zoom": "subtle",
                                         "color_preset": "luxury_champagne"}),
    ("cinematic", r"cinematic|film|movie", {"style": "cinematic", "grade": "cinematic", "letterbox": True}),
    ("travel", r"travel|tour|walkthrough|escape|cabin|stay", {"motion": "cinematic_travel", "color_preset": "forest_green"}),
    ("fashion", r"fashion|outfit|editorial|lookbook", {"motion": "fashion_film", "color_preset": "clean_editorial"}),
    ("demo", r"demo|how to|tutorial|problem|solution", {"style": "product_showcase", "motion": "static_product",
                                                "transition": "clean_cuts"}),
    ("lifestyle", r"lifestyle|natural|everyday", {"motion": "natural_lifestyle", "color_preset": "natural_commercial"}),
    ("slow motion", r"slow.?mo|slow motion", {"motion": "luxury_slowmo"}),
    ("warm", r"warm|golden|sunset|cozy|cosy", {"color_preset": "warm_cinematic"}),
    ("moody", r"moody|dark|night", {"color_preset": "moody_dark"}),
    ("green", r"green|forest|garden|nature", {"color_preset": "forest_green"}),
    ("clean cuts", r"clean cut|no transition|simple cut", {"transition": "clean_cuts", "transition_intensity": "none"}),
    ("whip", r"whip", {"transition": "whip"}),
    ("dissolve", r"dissolve|fade", {"transition": "cross_dissolve"}),
    ("speed ramp", r"speed.?ramp", {"transition": "speed_ramp"}),
    ("cinema bars", r"bars|letterbox|widescreen", {"letterbox": True}),
]


def offline(text: str, brand: Brand, rules: PlatformRules) -> dict[str, Any]:
    t = text.lower()
    r = brand.raw
    st: dict[str, Any] = {"style": r.get("default_style", "cinematic"), "pacing": r.get("default_pacing", "balanced"),
                          "motion": r.get("default_motion", "smooth_cinematic"), "zoom": "moderate",
                          "transition": r.get("default_transition", "cross_dissolve"),
                          "transition_intensity": r.get("default_transition_intensity", "subtle"),
                          "grade": "look", "color_preset": "brand", "letterbox": False, "length": 15,
                          "adjust": {k: 0 for k in ADJUSTMENTS},
                          "sound": {"music": True, "music_volume": 60, "ambience": "none",
                                    "whoosh": False, "impact": False, "asmr": False}}
    if st["pacing"] not in PACES:
        st["pacing"] = "balanced"
    hits = []
    for label, pat, val in _RULES:
        if re.search(pat, t):
            st.update(val)
            hits.append(label)
    s = st["sound"]
    if re.search(r"asmr|pour|sizzl|crunch|sensory", t):
        s["asmr"] = True
    if re.search(r"whoosh|swoosh", t):
        s["whoosh"] = True
    if re.search(r"impact|boom|hit|bass", t):
        s["impact"] = True
    if re.search(r"premium sound|sound design", t):
        s["impact"] = True
        s["whoosh"] = st["transition"] not in ("clean_cuts",)
    for amb in AMBIENCES:
        if amb in t or (amb == "garden" and "bird" in t) or (amb == "cafe" and "café" in t):
            s["ambience"] = amb
    if re.search(r"no music|without music", t):
        s["music"] = False
    if "warm" in t:
        st["adjust"]["temperature"] = 15
    if re.search(r"bright|airy", t):
        st["adjust"]["exposure"] = 10
    m = re.search(r"\b(10|15|30|45|60)\s*(s|sec|second)", t)
    if m:
        st["length"] = int(m.group(1))
    elif re.search(r"\b20\s*(s|sec|second)", t):
        st["length"] = 15
    plan = ["Open on the strongest shot and let it breathe for about 2 seconds",
            "Reveal the product or place with a gentle push-in",
            "Build desire with close details" + (", one hero shot in slow motion" if "slowmo" in st["motion"] else ""),
            "Show proof: people using it, enjoying it, or the full look",
            "End on the hero shot, then the brand CTA"]
    watch = ["Film 60fps clips if you want real slow motion"] if "slow" in t else []
    return {"summary": "Offline plan from your words (" + (", ".join(hits) or "brand defaults")
            + "). Add a Claude key for a smarter director.",
            "plan": plan, "watch_outs": watch, "settings": st}


def to_options(settings: dict[str, Any]) -> dict[str, Any]:
    """Director settings → dashboard / RunOptions keys."""
    s = dict(settings)
    snd = dict(s.pop("sound", {}) or {})
    music = bool(snd.pop("music", True))
    if snd.get("ambience") == "none":
        snd["ambience"] = None
    preset = s.pop("color_preset", "brand")
    adjust = {k: max(-100, min(100, int(v))) for k, v in (s.pop("adjust", {}) or {}).items() if int(v)}
    out = {**s, "music": music, "sound": snd, "adjust": adjust,
           "color_preset": None if preset in (None, "brand") else preset}
    if out["color_preset"] and out["color_preset"] not in LOOKS:
        out["color_preset"] = None
    return out


def direct(text: str, brand: Brand, rules: PlatformRules, *, client=None, use_claude: bool | None = None) -> dict[str, Any]:
    """Return {source, summary, plan, watch_outs, options}. Falls back to the offline reader on any API problem."""
    if not text or not text.strip():
        raise ValueError("tell the director what you want first")
    use = credential_available() if use_claude is None else use_claude
    note = None
    if use or client is not None:
        try:
            res = ask_claude(text, brand, rules, client=client)
            return {"source": "claude", **{k: res[k] for k in ("summary", "plan", "watch_outs")},
                    "options": to_options(res["settings"])}
        except Exception as exc:  # noqa: BLE001 - never block the edit on the director
            note = f"Claude was not reachable ({type(exc).__name__}: {str(exc)[:120]}), so this is the offline plan."
    res = offline(text, brand, rules)
    if note:
        res["summary"] = note + " " + res["summary"]
    return {"source": "offline", **{k: res[k] for k in ("summary", "plan", "watch_outs")},
            "options": to_options(res["settings"])}
