"""Checks for the post captions /flow writes (Claude drafts them in the brand
voice; this module enforces the platform limits from platforms.yaml)."""

from __future__ import annotations

import re
from typing import Any

HASHTAG = re.compile(r"(?<![\w#])#[\wÀ-￿]+", re.UNICODE)


def hashtags(text: str) -> list[str]:
    return HASHTAG.findall(text)


def check_post(platform_id: str, rules: dict[str, Any], text: str, *, title: str | None = None) -> list[str]:
    """Return problems for one platform's post copy (empty list = OK)."""
    p = rules[platform_id]
    problems: list[str] = []
    tags = hashtags(text)
    lim = p.get("hashtags", {})
    if len(tags) > lim.get("max", 99):
        problems.append(f"{len(tags)} hashtags, max {lim['max']} on {p['label']}")
    if len(tags) < lim.get("min", 0):
        problems.append(f"{len(tags)} hashtags, min {lim['min']} on {p['label']}")
    if len(tags) != len({t.lower() for t in tags}):
        problems.append("duplicate hashtags")
    if len(text) > p.get("caption_max_chars", 10**9):
        problems.append(f"{len(text)} chars, max {p['caption_max_chars']} on {p['label']}")
    if p.get("must_end_with_question"):
        body = HASHTAG.sub("", text).rstrip()
        if not body.endswith("?"):
            problems.append(f"{p['label']} post should end with a question")
    if "title_max_chars" in p:
        if not title:
            problems.append(f"{p['label']} needs a title")
        elif len(title) > p["title_max_chars"]:
            problems.append(f"title is {len(title)} chars, max {p['title_max_chars']}")
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    if lines and HASHTAG.match(lines[0].strip()):
        problems.append("post must open with the hook, not hashtags")
    return problems
