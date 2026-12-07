"""Ready-to-post captions for each reel, in the brand's own voice.

Copy comes only from brands/<id>/post.yaml (brand isolation: one brand's
words never reach another brand's post). Structure is always
Hook -> Body (2-3 lines) -> specific CTA -> hashtags, then one version per
platform trimmed to that platform's limits (platforms.yaml) and checked with
copyrules.check_post. Slots follow the cadence Mon product, Wed lifestyle,
Fri promo, Sun community.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import yaml

from . import copyrules
from .config import Brand, PlatformRules
from .errors import ConfigError

SLOTS = ("product", "lifestyle", "promo", "community")
SLOT_DAY = {"product": 0, "lifestyle": 2, "promo": 4, "community": 6}   # Mon, Wed, Fri, Sun
TAG_COUNT = 3                    # Pia, 2026-12-07: "just use 3" hashtags on every post (IG caps at 5)
QUOTE_MAX = 90


def slot_from_label(label: str | None) -> str:
    """'Mon · Product' -> 'product'."""
    low = (label or "").lower()
    for s in SLOTS:
        if s in low:
            return s
    return "product"


def load_copy(brand: Brand) -> dict[str, Any]:
    path = brand.dir / "post.yaml"
    if not path.exists():
        raise ConfigError(f"{brand.name} has no post copy yet", hint=f"add brands/{brand.id}/post.yaml")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    validate_copy(brand.id, raw)
    return raw


def validate_copy(brand_id: str, raw: dict[str, Any]) -> None:
    slots = raw.get("slots") or {}
    for s in SLOTS:
        c = slots.get(s)
        if not c:
            raise ConfigError(f"brand {brand_id}: post.yaml is missing slot {s!r}")
        for k in ("hooks", "body", "cta", "question"):
            if not c.get(k):
                raise ConfigError(f"brand {brand_id}: post.yaml slot {s}.{k} is empty")
        if not 2 <= len(c["body"]) <= 3:
            raise ConfigError(f"brand {brand_id}: slot {s} body must be 2-3 lines")
        if not c["question"].rstrip().endswith("?"):
            raise ConfigError(f"brand {brand_id}: slot {s} question must end with '?'")
    tags = raw.get("hashtags") or {}
    allt = list(tags.get("core") or []) + list(tags.get("pool") or [])
    if len(allt) < TAG_COUNT:
        raise ConfigError(f"brand {brand_id}: post.yaml needs at least {TAG_COUNT} hashtags")
    for t in allt:
        if not re.fullmatch(r"#[\wÀ-￿]+", t):
            raise ConfigError(f"brand {brand_id}: bad hashtag {t!r}")
    if len({t.lower() for t in allt}) != len(allt):
        raise ConfigError(f"brand {brand_id}: duplicate hashtags in post.yaml")


def _pick(options: list[str], seed: str) -> str:
    h = int(hashlib.sha1(seed.encode("utf-8")).hexdigest(), 16)
    return options[h % len(options)]


def clean_quote(text: str | None) -> str | None:
    if not text:
        return None
    t = re.sub(r"\s+", " ", text).strip().strip("\"'“”")
    if len(t) < 8 or len(t) > QUOTE_MAX:
        return None
    return t[0].upper() + t[1:]


def compose(brand: Brand, rules: PlatformRules, *, slot: str, run_id: str,
            hook_text: str | None = None, copy: dict[str, Any] | None = None) -> dict[str, Any]:
    if slot not in SLOTS:
        raise ConfigError(f"unknown slot {slot!r}", hint=f"use one of {SLOTS}")
    copy = copy or load_copy(brand)
    c = copy["slots"][slot]
    hook = _pick(c["hooks"], run_id + slot)
    body = list(c["body"][:3])
    quote = clean_quote(hook_text)
    if quote and len(body) < 3:
        body.insert(0, f"“{quote}”")
    tags_cfg = copy["hashtags"]
    tags = list(tags_cfg.get("core") or []) + list(tags_cfg.get("pool") or [])
    count = int(copy.get("hashtag_count", TAG_COUNT))
    tags = tags[:count]                   # core tags first, so these are the brand's top 3
    master_tags = tags

    def text(n_tags: int, *, lines: list[str] | None = None, cta: str | None = c["cta"],
             ending: str | None = None) -> str:
        parts = [hook, "\n".join(lines if lines is not None else body)]
        if cta:
            parts.append(cta)
        if ending:
            parts.append(ending)
        if n_tags:
            parts.append(" ".join(tags[:n_tags]))
        return "\n\n".join(parts)

    out: dict[str, Any] = {"brand": brand.id, "slot": slot, "hook": hook, "body": body, "cta": c["cta"],
                           "hashtags": master_tags, "master": text(len(master_tags)), "platforms": {},
                           "problems": {}}
    enabled = brand["platforms"] or {}
    for pid, p in rules.platforms.items():
        if not enabled.get(pid):
            continue
        lim = p.get("hashtags", {})
        n = min(lim.get("max", 5), len(tags))
        title = None
        if p.get("must_end_with_question"):           # Threads: short, ends with a question
            cap = text(n, lines=body[:1], cta=None, ending=c["question"])
        else:
            cap = text(n)
        if "title_max_chars" in p:
            title = copy.get("youtube_title", "{hook}").format(hook=hook.rstrip(" .!🔥✨"), brand=brand.name)
            title = title[: p["title_max_chars"]]
        cap = cap[: p.get("caption_max_chars", len(cap))]
        entry = {"caption": cap}
        if title:
            entry["title"] = title
        out["platforms"][pid] = entry
        probs = copyrules.check_post(pid, rules.platforms, cap, title=title)
        if probs:
            out["problems"][pid] = probs
    if len(master_tags) != count:
        out["problems"]["master"] = [f"{len(master_tags)} hashtags, want {count}"]
    return out


def write(post: dict[str, Any], out_dir: Path) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    j = out_dir / "post.json"
    j.write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# {post['brand']} · {post['slot']}", "", "## Master post", "", post["master"], ""]
    for pid, e in post["platforms"].items():
        lines += [f"## {pid}", ""]
        if e.get("title"):
            lines += [f"Title: {e['title']}", ""]
        lines += [e["caption"], ""]
    t = out_dir / "post.txt"
    t.write_text("\n".join(lines), encoding="utf-8")
    return {"json": str(j), "txt": str(t)}
