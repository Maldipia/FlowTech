"""AI B-roll: Claude writes brand shot prompts, Wan 2.2 makes 5-8 s vertical clips, Flow cuts them in.

Wan runs on a hosted API (Pia's Mac has no NVIDIA GPU):
  fal.ai (default)  key FAL_KEY             tiers "quality" (Wan 2.2 A14B) and "fast" (Wan 2.2 5B FastWan)
  Replicate         key REPLICATE_API_TOKEN tier  "replicate" (wan-2.2-t2v-fast / i2v-fast)
Keys come from env or the macOS Keychain (service "tygflow"), never from files in the repo.

Rules:
- Each brand reads only its own brands/<id>/broll.yaml (voices and looks never mix).
- AI clips are mood b-roll. They never stand in for the real product: no logos, brand names or
  readable text. A real pair, piece or dish goes in through image-to-video from Pia's own photo.
- Every clip is saved once in runs/ai_broll/<brand>/ with a .json sidecar (prompt, model, seed, cost)
  and reused when the same prompt comes back, so nothing is paid for twice.
- A dry run writes the prompts and the price estimate and spends nothing.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import yaml

from . import secrets
from .config import Brand, project_root
from .errors import FlowError

USD_PHP = float(os.environ.get("FLOW_USD_PHP", "58"))     # estimate only; fal/Replicate bill in USD
MAX_CLIPS = 4
MIN_SECONDS, MAX_SECONDS = 5, 8
DEFAULT_BUDGET_PHP = 150.0

# Prices checked 2026-12-15 on the model pages. fal bills A14B per video second at 16 fps.
TIERS: dict[str, dict[str, Any]] = {
    "quality": {"provider": "fal", "label": "Best quality (Wan 2.2 A14B)",
                "t2v": "fal-ai/wan/v2.2-a14b/text-to-video", "i2v": "fal-ai/wan/v2.2-a14b/image-to-video",
                "fps": 16, "per_second": {"720p": 0.08, "580p": 0.06, "480p": 0.04}},
    "fast": {"provider": "fal", "label": "Cheap draft (Wan 2.2 5B FastWan)",
             "t2v": "fal-ai/wan/v2.2-5b/text-to-video/fast-wan", "i2v": None,     # photo → quality tier
             "fps": 24, "per_video": {"720p": 0.025, "580p": 0.01875, "480p": 0.0125}},
    "replicate": {"provider": "replicate", "label": "Replicate (Wan 2.2 fast)",
                  "t2v": "wan-video/wan-2.2-t2v-fast", "i2v": "wan-video/wan-2.2-i2v-fast",
                  "fps": 16, "per_video": {"720p": 0.10, "480p": 0.05}},
}
KEY_NAMES = {"fal": "FAL_KEY", "replicate": "REPLICATE_API_TOKEN"}
NEGATIVE = ("logo, brand name, watermark, text, letters, subtitles, price tag, blurry, low quality, "
            "distorted hands, extra fingers, deformed, jpeg artifacts, flicker")


# ------------------------------------------------------------------ library

def library(brand: Brand) -> dict[str, Any]:
    """The brand's own shot library: brands/<id>/broll.yaml (never another brand's)."""
    path = brand.dir / "broll.yaml"
    if not path.exists():
        raise FlowError("ai_broll", f"{brand.name} has no AI b-roll library", hint=f"add {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not raw.get("shots"):
        raise FlowError("ai_broll", f"{path} has no shots")
    return raw


def frames_for(tier: str, seconds: float) -> int:
    t = TIERS[tier]
    s = max(MIN_SECONDS, min(MAX_SECONDS, float(seconds)))
    return max(17, min(161, int(round(s * t["fps"])) + 1))


def clip_seconds(tier: str, seconds: float) -> float:
    return round(frames_for(tier, seconds) / TIERS[tier]["fps"], 2)


def cost_usd(tier: str, seconds: float, resolution: str = "720p") -> float:
    t = TIERS[tier]
    if resolution not in (t.get("per_second") or t.get("per_video")):
        raise FlowError("ai_broll", f"{t['label']} has no {resolution}",
                        hint=f"use {', '.join(t.get('per_second') or t['per_video'])}")
    if "per_second" in t:
        return round(frames_for(tier, seconds) / 16 * t["per_second"][resolution], 4)
    return t["per_video"][resolution]


def estimate(tier: str, count: int, seconds: float, resolution: str = "720p") -> dict[str, Any]:
    one = cost_usd(tier, seconds, resolution)
    return {"tier": tier, "label": TIERS[tier]["label"], "clips": count, "seconds_each": clip_seconds(tier, seconds),
            "resolution": resolution, "usd_each": one, "usd_total": round(one * count, 4),
            "php_each": round(one * USD_PHP, 2), "php_total": round(one * count * USD_PHP, 2), "usd_php": USD_PHP}


def effective_tier(tier: str, image: bool) -> str:
    """A photo (image-to-video) needs a tier with an i2v model: the fast tier hands it to quality."""
    if tier not in TIERS:
        raise FlowError("ai_broll", f"unknown tier {tier!r}", hint=f"use {', '.join(TIERS)}")
    return "quality" if image and not TIERS[tier]["i2v"] else tier


def key_for(tier: str) -> str | None:
    return secrets.get(KEY_NAMES[TIERS[tier]["provider"]])


# ------------------------------------------------------------------ prompts

PROMPT_SYSTEM = """You write shot prompts for Wan 2.2, an AI video model, for Pia's own brand reels.
Each prompt makes ONE 5-8 second vertical (9:16) b-roll shot that a real editor would cut between her real footage.
Write each prompt in English, 25-60 words: subject, setting, light, camera move, lens feel, mood. One clear action.
Match this brand's own mood, camera and look only. Never borrow another brand's world.
Hard rules: no logos, brand names, swooshes/stripes, readable text, prices or watermarks. Never show the exact
product being sold (a specific sneaker model, a jewelry piece, a menu item): AI b-roll is mood, the real product comes
from Pia's own footage or photo. No recognisable real people or celebrities; keep faces out of close-ups.
If an image is given (image-to-video), describe only the motion and camera around the photo; keep the product as is."""


def prompt_schema(count: int) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": ["shots"],
            "properties": {"shots": {"type": "array", "minItems": count, "maxItems": count, "items": {
                "type": "object", "additionalProperties": False, "required": ["title", "prompt"],
                "properties": {"title": {"type": "string", "description": "2-4 words"},
                               "prompt": {"type": "string"}}}}}}


def _brand_brief(brand: Brand, lib: dict[str, Any]) -> str:
    r = brand.raw
    examples = "\n".join(f"- {s['title']}: {s['prompt']}" for s in lib["shots"][:4])
    return (f"Brand: {brand.name} ({r.get('what')}). Hook: {r.get('hook')}. Mood: {lib.get('mood')}. "
            f"Camera: {lib.get('camera')}. Avoid: {lib.get('avoid')}.\nThis brand's own example shots:\n{examples}")


def claude_prompts(brand: Brand, lib: dict[str, Any], count: int, idea: str | None, *, image: bool = False,
                   client=None) -> list[dict[str, str]]:
    import anthropic
    from .director import MODEL
    if client is None:
        key = os.environ.get("ANTHROPIC_API_KEY") or secrets.get("ANTHROPIC_API_KEY")
        client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
    ask = (f"Write {count} different shot prompt(s)." + (f" Pia's idea: {idea.strip()}" if idea and idea.strip() else
                                                       " Pick the shots that would lift this brand's reel most.")
           + (" Image-to-video: animate her product photo." if image else ""))
    resp = client.beta.messages.create(
        model=MODEL, max_tokens=4000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": prompt_schema(count)}},
        system=PROMPT_SYSTEM, messages=[{"role": "user", "content": _brand_brief(brand, lib) + "\n\n" + ask}])
    if resp.stop_reason in ("refusal", "max_tokens"):
        raise RuntimeError(f"Claude stopped ({resp.stop_reason})")
    raw = next(b.text for b in resp.content if b.type == "text")
    return [{"title": s["title"], "prompt": s["prompt"]} for s in json.loads(raw)["shots"][:count]]


def offline_prompts(lib: dict[str, Any], count: int, idea: str | None, seed: str = "") -> list[dict[str, str]]:
    shots = list(lib["shots"])
    start = int(hashlib.sha1(seed.encode()).hexdigest(), 16) % len(shots) if seed else 0
    out = []
    for i in range(count):
        s = dict(shots[(start + i) % len(shots)])
        if idea and idea.strip():
            s["prompt"] = f"{s['prompt']}, {idea.strip().rstrip('.')}"
        out.append({"title": s["title"], "prompt": s["prompt"]})
    return out


_BANNED = re.compile(r"\b(nike|jordan|adidas|new balance|puma|yeezy|gucci|cartier|tiffany|starbucks|logo|swoosh)\b",
                     re.I)


def clean(prompt: str, lib: dict[str, Any]) -> str:
    """Strip brand names a prompt must never carry, add the brand's camera feel and the 9:16 hint."""
    p = _BANNED.sub("", prompt)
    p = re.sub(r"\s{2,}", " ", p).strip(" ,.")
    if "vertical" not in p.lower():
        p += ", vertical 9:16 framing"
    return p


def write_prompts(brand: Brand, count: int, idea: str | None = None, *, image: bool = False, seed: str = "",
                  client=None, use_claude: bool | None = None) -> dict[str, Any]:
    from .director import credential_available
    lib = library(brand)
    count = max(1, min(MAX_CLIPS, int(count)))
    use = credential_available() if use_claude is None else use_claude
    note = None
    shots = None
    if use or client is not None:
        try:
            shots, source = claude_prompts(brand, lib, count, idea, image=image, client=client), "claude"
        except Exception as exc:  # noqa: BLE001 - never block on the prompt writer
            note = f"Claude was not reachable ({type(exc).__name__}), so these are the brand's library shots."
    if shots is None:
        shots, source = offline_prompts(lib, count, idea, seed), "library"
    for s in shots:
        s["prompt"] = clean(s["prompt"], lib)
        s["negative_prompt"] = NEGATIVE + ", " + str(lib.get("avoid") or "")
    return {"source": source, "note": note, "shots": shots}


# ---------------------------------------------------------------- providers

def _image_data_uri(path: Path) -> str:
    """Product photo → small JPEG data URI (long side 1280) so the request stays light."""
    from . import media
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "in.jpg"
        cmd = media.fix(["ffmpeg", "-y", "-v", "error", "-i", str(path), "-vf",
                         "scale='if(gt(iw,ih),min(1280,iw),-2)':'if(gt(iw,ih),-2,min(1280,ih))'",
                         "-frames:v", "1", "-q:v", "3", str(out)])
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0 or not out.exists():
            raise FlowError("ai_broll", f"could not read the photo {path.name}", hint="use a JPG or PNG")
        return "data:image/jpeg;base64," + base64.b64encode(out.read_bytes()).decode()


class FalProvider:
    """fal.ai queue REST API: submit → poll status_url → GET response_url (URLs come from the submit reply)."""
    name = "fal"

    def __init__(self, key: str, session=None, poll: float = 5.0, timeout: float = 900.0, sleep=time.sleep):
        import requests
        self.s = session or requests.Session()
        self.h = {"Authorization": f"Key {key}", "Content-Type": "application/json"}
        self.poll, self.timeout, self.sleep = poll, timeout, sleep

    def body(self, tier: str, shot: dict[str, Any], seconds: float, resolution: str, image: str | None) -> dict:
        b: dict[str, Any] = {"prompt": shot["prompt"], "negative_prompt": shot.get("negative_prompt", ""),
                             "num_frames": frames_for(tier, seconds), "frames_per_second": TIERS[tier]["fps"],
                             "resolution": resolution, "aspect_ratio": "9:16",
                             "enable_prompt_expansion": False, "enable_safety_checker": True,
                             "video_quality": "high"}
        if image:
            b["image_url"] = image
        if shot.get("seed") is not None:
            b["seed"] = int(shot["seed"])
        return b

    def generate(self, model: str, body: dict[str, Any]) -> dict[str, Any]:
        r = self.s.post(f"https://queue.fal.run/{model}", json=body, headers=self.h, timeout=60)
        if r.status_code in (401, 403):
            raise FlowError("ai_broll", "fal.ai refused the key", hint="check FAL_KEY in the Keychain")
        if r.status_code >= 300:
            raise FlowError("ai_broll", f"fal.ai answered {r.status_code}: {r.text[:200]}")
        sub = r.json()
        status_url, response_url = sub.get("status_url"), sub.get("response_url")
        if not status_url or not response_url:
            raise FlowError("ai_broll", f"fal.ai submit reply has no status_url/response_url: {str(sub)[:200]}")
        t0 = time.time()
        while True:
            st = self.s.get(status_url, headers=self.h, timeout=60)
            if st.status_code >= 400:
                raise FlowError("ai_broll", f"fal.ai status answered {st.status_code}: {st.text[:200]}")
            if (st.json() or {}).get("status") == "COMPLETED":
                break
            if time.time() - t0 > self.timeout:
                raise FlowError("ai_broll", "fal.ai took too long (15 min)", hint="try again, or use the fast tier")
            self.sleep(self.poll)
        res = self.s.get(response_url, headers=self.h, timeout=60)
        data = res.json() if res.content else {}
        url = ((data or {}).get("video") or {}).get("url")
        if res.status_code >= 300 or not url:     # a failed request also ends as COMPLETED
            detail = (data or {}).get("detail") or res.text[:200]
            raise FlowError("ai_broll", f"fal.ai could not make the clip: {detail}")
        return {"url": url, "seed": data.get("seed"), "request_id": sub.get("request_id")}

    def download(self, url: str, dest: Path) -> None:
        _download(self.s, url, dest)


class ReplicateProvider:
    """Replicate predictions API for official models: POST models/<owner>/<name>/predictions, poll urls.get."""
    name = "replicate"

    def __init__(self, key: str, session=None, poll: float = 5.0, timeout: float = 900.0, sleep=time.sleep):
        import requests
        self.s = session or requests.Session()
        self.h = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        self.poll, self.timeout, self.sleep = poll, timeout, sleep

    def body(self, tier: str, shot: dict[str, Any], seconds: float, resolution: str, image: str | None) -> dict:
        inp: dict[str, Any] = {"prompt": shot["prompt"], "num_frames": frames_for(tier, seconds),
                               "frames_per_second": 16, "resolution": resolution, "aspect_ratio": "9:16",
                               "interpolate_output": True}
        if image:
            inp["image"] = image
        if shot.get("seed") is not None:
            inp["seed"] = int(shot["seed"])
        return {"input": inp}

    def generate(self, model: str, body: dict[str, Any]) -> dict[str, Any]:
        r = self.s.post(f"https://api.replicate.com/v1/models/{model}/predictions", json=body,
                        headers={**self.h, "Prefer": "wait=60"}, timeout=90)
        if r.status_code in (401, 403):
            raise FlowError("ai_broll", "Replicate refused the token", hint="check REPLICATE_API_TOKEN")
        if r.status_code >= 300:
            raise FlowError("ai_broll", f"Replicate answered {r.status_code}: {r.text[:200]}")
        p = r.json()
        t0 = time.time()
        while p.get("status") not in ("succeeded", "failed", "canceled"):
            if time.time() - t0 > self.timeout:
                raise FlowError("ai_broll", "Replicate took too long (15 min)")
            self.sleep(self.poll)
            p = self.s.get(p["urls"]["get"], headers=self.h, timeout=60).json()
        if p["status"] != "succeeded" or not p.get("output"):
            raise FlowError("ai_broll", f"Replicate could not make the clip: {p.get('error') or p['status']}")
        out = p["output"]
        return {"url": out[0] if isinstance(out, list) else out, "seed": None, "request_id": p.get("id")}

    def download(self, url: str, dest: Path) -> None:
        _download(self.s, url, dest)


def _download(session, url: str, dest: Path) -> None:
    r = session.get(url, timeout=300, stream=True)
    if r.status_code >= 300:
        raise FlowError("ai_broll", f"could not download the clip ({r.status_code})")
    tmp = dest.with_suffix(".part")
    with tmp.open("wb") as f:
        for chunk in r.iter_content(1 << 20):
            f.write(chunk)
    tmp.replace(dest)


def provider_for(tier: str, key: str, **kw) -> Any:
    return {"fal": FalProvider, "replicate": ReplicateProvider}[TIERS[tier]["provider"]](key, **kw)


# ---------------------------------------------------------------- generate

def library_dir(brand_id: str) -> Path:
    """runs/ai_broll/<brand>/: outside git, and the dashboard can play files under runs/."""
    return project_root() / "runs" / "ai_broll" / brand_id


def shot_key(tier: str, shot: dict[str, Any], seconds: float, resolution: str, image: str | None) -> str:
    h = hashlib.sha256(json.dumps([tier, shot["prompt"], shot.get("negative_prompt"), frames_for(tier, seconds),
                                   resolution, hashlib.sha256((image or "").encode()).hexdigest()]).encode())
    return h.hexdigest()[:16]


def generate(brand: Brand, shots: list[dict[str, Any]], *, tier: str = "quality", seconds: float = 5,
             resolution: str = "720p", image_path: Path | None = None, budget_php: float = DEFAULT_BUDGET_PHP,
             provider=None, progress: Callable[[str], None] | None = None,
             probe: Callable[[Path], Any] | None = None) -> dict[str, Any]:
    """Make (or reuse) one clip per shot. Returns {clips: [...], spent_usd, reused}. Never goes over budget."""
    say = progress or (lambda m: None)
    tier = effective_tier(tier, bool(image_path))
    if len(shots) > MAX_CLIPS:
        raise FlowError("ai_broll", f"at most {MAX_CLIPS} AI clips per reel")
    est = estimate(tier, len(shots), seconds, resolution)
    if est["php_total"] > budget_php:
        raise FlowError("ai_broll", f"{len(shots)} clips would cost about ₱{est['php_total']:.0f}, over the "
                                    f"₱{budget_php:.0f} budget", hint="fewer clips, shorter clips or the fast tier")
    t = TIERS[tier]
    out_dir = library_dir(brand.id)
    out_dir.mkdir(parents=True, exist_ok=True)
    image = _image_data_uri(image_path) if image_path else None
    model = t["i2v"] if image else t["t2v"]
    done, spent, reused = [], 0.0, 0
    for i, shot in enumerate(shots, 1):
        key = shot_key(tier, shot, seconds, resolution, image)
        mp4, meta = out_dir / f"{key}.mp4", out_dir / f"{key}.json"
        if mp4.exists() and meta.exists():
            say(f"AI b-roll {i} of {len(shots)}: reusing “{shot['title']}” (already paid for)")
            done.append({**json.loads(meta.read_text(encoding="utf-8")), "path": str(mp4), "reused": True})
            reused += 1
            continue
        if provider is None:
            k = key_for(tier)
            if not k:
                name = KEY_NAMES[t["provider"]]
                raise FlowError("ai_broll", f"no {t['provider']} key yet",
                                hint=f"security add-generic-password -s tygflow -a {name} -w 'YOUR_KEY'")
            provider = provider_for(tier, k)
        say(f"AI b-roll {i} of {len(shots)}: making “{shot['title']}” with Wan 2.2 (about 1-3 min)")
        body = provider.body(tier, shot, seconds, resolution, image)
        res = provider.generate(model, body)
        provider.download(res["url"], mp4)
        if probe is not None:
            try:
                probe(mp4)
            except FlowError as exc:
                mp4.unlink(missing_ok=True)
                raise FlowError("ai_broll", f"the clip from {t['provider']} is unreadable ({exc.message})") from exc
        cost = cost_usd(tier, seconds, resolution)
        spent += cost
        info = {"brand": brand.id, "title": shot["title"], "prompt": shot["prompt"],
                "negative_prompt": shot.get("negative_prompt"), "tier": tier, "provider": t["provider"],
                "model": model, "image_to_video": bool(image), "seconds": clip_seconds(tier, seconds),
                "resolution": resolution, "seed": res.get("seed"), "request_id": res.get("request_id"),
                "usd": cost, "php": round(cost * USD_PHP, 2),
                "created": dt.datetime.now().isoformat(timespec="seconds"), "ai_generated": True}
        meta.write_text(json.dumps(info, indent=2, ensure_ascii=False), encoding="utf-8")
        done.append({**info, "path": str(mp4), "reused": False})
    return {"clips": done, "spent_usd": round(spent, 4), "spent_php": round(spent * USD_PHP, 2), "reused": reused,
            "estimate": est}


def approved(brand: Brand, shots: list[dict[str, Any]]) -> dict[str, Any]:
    """Shots Pia approved in the preview, re-checked (no brand names, her brand's avoid list)."""
    lib = library(brand)
    out = []
    for s in shots[:MAX_CLIPS]:
        if not str(s.get("prompt") or "").strip():
            continue
        out.append({"title": str(s.get("title") or "AI shot")[:40], "prompt": clean(str(s["prompt"]), lib),
                    "negative_prompt": NEGATIVE + ", " + str(lib.get("avoid") or "")})
    if not out:
        raise FlowError("ai_broll", "the approved shots have no prompts")
    return {"source": "approved", "note": None, "shots": out}


def run_step(brand: Brand, *, count: int, tier: str, seconds: float, idea: str | None, image_path: Path | None,
             budget_php: float, dry_run: bool, seed: str = "", resolution: str = "720p", shots=None, provider=None,
             client=None, use_claude: bool | None = None, progress=None, probe=None) -> dict[str, Any]:
    """The pipeline's AI b-roll step. Dry run: prompts + estimate, nothing spent.
    `shots` = prompts already approved in the preview; they are made exactly as approved."""
    say = progress or (lambda m: None)
    tier = effective_tier(tier, bool(image_path))
    if shots:
        p = approved(brand, shots)
    else:
        say("Writing AI b-roll shot prompts")
        p = write_prompts(brand, count, idea, image=bool(image_path), seed=seed or (idea or ""), client=client,
                          use_claude=use_claude)
    est = estimate(tier, len(p["shots"]), seconds, resolution)
    out = {"source": p["source"], "note": p["note"], "shots": p["shots"], "estimate": est, "clips": [],
           "spent_usd": 0.0, "spent_php": 0.0}
    if dry_run:
        return out
    gen = generate(brand, p["shots"], tier=tier, seconds=seconds, resolution=resolution, image_path=image_path,
                   budget_php=budget_php, provider=provider, progress=say, probe=probe)
    out.update(clips=gen["clips"], spent_usd=gen["spent_usd"], spent_php=gen["spent_php"], reused=gen["reused"])
    return out
