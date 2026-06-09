"""
Second-pass Groq filter: drop obvious low-signal postings vs the candidate profile.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from groq import Groq

from models import Job

logger = logging.getLogger(__name__)

_DEFAULT_MODEL = "llama-3.1-8b-instant"
_BATCH = 35
_DESC_SNIPPET = 380


def _strip_json_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?\s*", "", t, count=1, flags=re.I)
        t = re.sub(r"\s*```\s*$", "", t, count=1)
    return t.strip()


def groq_filter_high_signal(
    profile_markdown: str,
    jobs: list[Job],
    *,
    max_jobs: int = 180,
    model: str | None = None,
) -> list[Job]:
    """Keep only postings Groq judges high-signal for this profile (batched)."""
    key = os.getenv("GROQ_API_KEY")
    if not key or not jobs:
        return jobs

    md = profile_markdown.strip()
    if not md:
        return jobs

    if len(jobs) > max_jobs:
        logger.warning(
            "Signal filter: only evaluating first %s of %s jobs (cap)",
            max_jobs,
            len(jobs),
        )

    subset = jobs[:max_jobs]
    mdl = model or os.getenv("GROQ_SCRAPE_MODEL", _DEFAULT_MODEL)
    client = Groq(api_key=key)

    keep_idx: set[int] = set()

    for start in range(0, len(subset), _BATCH):
        chunk = subset[start : start + _BATCH]
        lines: list[str] = []
        for i, j in enumerate(chunk):
            num = start + i + 1
            desc = (j.description or "")[:_DESC_SNIPPET].replace("\n", " ")
            lines.append(f"{num}. [{j.source}] {j.company} | {j.title}\n   {desc}")

        user = f"""Candidate profile (markdown):
---
{md[:6000]}
---

Numbered job postings below. Return JSON only: {{"keep": [1, 4, 7, ...]}} listing numbers of postings that are plausible **high-signal** matches for this candidate (role fit, stage, stack, location/sponsorship hints when clear). Omit spam, unrelated roles, obvious conflicts with what they want to avoid, empty junk, or clear seniority mismatch.

Postings:
{chr(10).join(lines)}
"""

        try:
            completion = client.chat.completions.create(
                model=mdl,
                messages=[
                    {
                        "role": "system",
                        "content": 'Reply with JSON only: {"keep": [positive integers]}',
                    },
                    {"role": "user", "content": user},
                ],
                temperature=0.1,
                max_tokens=900,
            )
            text = (completion.choices[0].message.content or "").strip()
            payload: Any = json.loads(_strip_json_fence(text))
            raw_keep = payload.get("keep") if isinstance(payload, dict) else []
            if not isinstance(raw_keep, list):
                raw_keep = []
            for x in raw_keep:
                try:
                    n = int(x)
                except (TypeError, ValueError):
                    continue
                gi = n - 1
                if 0 <= gi < len(subset):
                    keep_idx.add(gi)
        except Exception as e:
            logger.warning("Signal filter batch %s-%s failed (%s); keeping whole batch", start, start + len(chunk), e)
            keep_idx.update(range(start, start + len(chunk)))

    order = sorted(keep_idx)
    return [subset[i] for i in order]
