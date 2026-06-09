"""
Mandatory Groq step: map ``candidate_profile.md`` → concrete scrape targets (high-signal planning).
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any

from groq import Groq

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$", re.I)

_DEFAULT_MODEL = "llama-3.1-8b-instant"


@dataclass
class ScrapePlan:
    """Targets produced before any HTTP scrape runs."""

    waas_search_queries: list[str]
    greenhouse_board_tokens: list[str]
    ashby_job_board_slugs: list[str]
    lever_company_slugs: list[str] | None = None
    include_hackernews: bool = True

    def __post_init__(self) -> None:
        if self.lever_company_slugs is None:
            self.lever_company_slugs = []


def _strip_json_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?\s*", "", t, count=1, flags=re.I)
        t = re.sub(r"\s*```\s*$", "", t, count=1)
    return t.strip()


def _validate_tokens(items: list[Any], label: str) -> list[str]:
    out: list[str] = []
    for x in items:
        t = str(x).strip().lower()
        if _TOKEN_RE.match(t):
            out.append(t)
    return list(dict.fromkeys(out))


def parse_scrape_plan_payload(data: Any) -> ScrapePlan:
    if not isinstance(data, dict):
        raise ValueError("plan must be a JSON object")

    raw_q = data.get("waas_search_queries") or data.get("waas_queries")
    if not isinstance(raw_q, list):
        raw_q = []
    waas = [str(x).strip() for x in raw_q if str(x).strip()]
    waas = list(dict.fromkeys(waas))
    waas = [q for q in waas if 2 <= len(q) <= 120][:28]

    gh = _validate_tokens(data.get("greenhouse_board_tokens") or data.get("greenhouse_tokens") or [], "greenhouse")
    ash = _validate_tokens(data.get("ashby_job_board_slugs") or data.get("ashby_boards") or [], "ashby")

    inc_hn = data.get("include_hackernews")
    if inc_hn is None:
        include_hn = True
    else:
        include_hn = bool(inc_hn)

    return ScrapePlan(
        waas_search_queries=waas,
        greenhouse_board_tokens=gh,
        ashby_job_board_slugs=ash,
        include_hackernews=include_hn,
    )


def groq_build_scrape_plan(profile_markdown: str, model: str | None = None) -> ScrapePlan:
    """
    Single Groq call → structured plan. Requires ``GROQ_API_KEY``.

    Raises on missing key, empty response, invalid JSON, or unusable plan (no queries).
    """
    key = os.getenv("GROQ_API_KEY")
    if not key:
        raise RuntimeError("GROQ_API_KEY is not set")

    md = profile_markdown.strip()
    if not md:
        raise ValueError("candidate profile is empty")

    mdl = model or os.getenv("GROQ_SCRAPE_MODEL", _DEFAULT_MODEL)
    client = Groq(api_key=key)

    user_prompt = f"""You plan a multi-source job scrape for ONE candidate (any profession — engineer, designer, PM, data, ops, etc.). Output applies to everyone: derive targets only from their profile.

Return ONE JSON object ONLY (no markdown fences, no commentary) with exactly these keys:

1) "waas_search_queries": array of 12-20 **specific** search strings (2-7 words each) for Y Combinator "Work at a Startup" job search. Avoid useless one-word queries like "jobs". Cover role titles, seniority, domain, stack, location hints (e.g. remote SF), and stage (seed, early-stage) **only as implied by the profile**.

2) "greenhouse_board_tokens": array of lowercase Greenhouse board tokens ONLY if the profile has an explicit section like "Target companies", "Greenhouse boards", or clear wording like "I want to apply to X". Do NOT infer from previous employers, project names, school names, or generic mentions. Token = path segment in https://job-boards.greenhouse.io/{{token}}/ — otherwise [].

3) "ashby_job_board_slugs": array of **Ashby public job board slugs** only for explicitly targeted employers (same explicit-rule as above). Do NOT infer from background history. If none explicit, [].

4) "include_hackernews": boolean — true only if monthly "Ask HN: Who is hiring?" comments would plausibly help this candidate (usually tech-heavy job seekers); false if they are clearly non-tech-only or sources would be noise.

Candidate profile (markdown):
---
{md[:14000]}
---
"""

    completion = client.chat.completions.create(
        model=mdl,
        messages=[
            {"role": "system", "content": "You reply with compact valid JSON only. No prose."},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.15,
        max_tokens=1400,
    )
    text = (completion.choices[0].message.content or "").strip()
    if not text:
        raise RuntimeError("empty Groq scrape plan response")

    payload = json.loads(_strip_json_fence(text))
    plan = parse_scrape_plan_payload(payload)

    if not plan.waas_search_queries:
        raise RuntimeError(
            "Groq returned no waas_search_queries — refine candidate_profile.md or retry"
        )

    logger.info(
        "Groq scrape plan: %d WAAS queries, %d Greenhouse tokens, %d Ashby boards, HN=%s",
        len(plan.waas_search_queries),
        len(plan.greenhouse_board_tokens),
        len(plan.ashby_job_board_slugs),
        plan.include_hackernews,
    )
    return plan


def groq_plan_scrape_terms(profile_markdown: str, model: str | None = None) -> tuple[list[str], list[str]]:
    """Backward-compatible: WAAS queries + Greenhouse tokens only."""
    p = groq_build_scrape_plan(profile_markdown, model=model)
    return p.waas_search_queries, p.greenhouse_board_tokens
