"""Deterministic job filtering based on candidate profile."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone

from models import FilterResult, Job


@dataclass
class FilterConfig:
    preferred_locations: tuple[str, ...]
    must_have_title_patterns: tuple[re.Pattern[str], ...]
    exclude_title_patterns: tuple[re.Pattern[str], ...]
    avoid_text_patterns: tuple[re.Pattern[str], ...]
    positive_text_patterns: tuple[re.Pattern[str], ...]
    min_description_chars: int = 80


def _extract_markdown_section(text: str, heading: str) -> str:
    pat = rf"(?ms)^##\s*{re.escape(heading.strip())}\s*$(.*?)(?=^##\s|\Z)"
    m = re.search(pat, text)
    return m.group(1).strip() if m else ""


def _bullet_lines(section: str) -> list[str]:
    out: list[str] = []
    for line in section.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith(("- ", "* ")):
            s = s[2:].strip()
        elif s.startswith("-"):
            s = s[1:].strip()
        if s:
            out.append(s)
    return out


def build_filter_config(profile_markdown: str) -> FilterConfig:
    looking_for = _extract_markdown_section(profile_markdown, "What You're Looking For").lower()
    avoid = _extract_markdown_section(profile_markdown, "What to Avoid").lower()

    preferred_locations = ("remote", "san francisco", "sf", "bay area")
    if "nyc" in looking_for:
        preferred_locations = preferred_locations + ("new york", "nyc")

    must_have_titles = (
        re.compile(r"\b(ai|ml|machine learning|llm|research)\s+engineer\b", re.I),
        re.compile(r"\bfounding\s+engineer\b", re.I),
        re.compile(r"\bsoftware\s+engineer\b", re.I),
        re.compile(r"\b(full[\s-]?stack|backend|platform)\s+engineer\b", re.I),
        re.compile(r"\bmember of technical staff\b", re.I),
    )
    exclude_titles = (
        re.compile(r"\b(account executive|sales|business development)\b", re.I),
        re.compile(r"\brecruit(ing|er)\b", re.I),
        re.compile(r"\b(marketing|growth|content)\b", re.I),
        re.compile(r"\b(legal counsel|attorney|finance|accountant)\b", re.I),
        re.compile(r"\b(customer support|success manager)\b", re.I),
    )

    avoid_patterns: list[re.Pattern[str]] = []
    if "devops" in avoid:
        avoid_patterns.append(re.compile(r"\b(devops|sre|site reliability|kubernetes ops)\b", re.I))
    if "enterprise" in avoid:
        avoid_patterns.append(re.compile(r"\benterprise software|fortune 500|legacy enterprise\b", re.I))

    positive_patterns = (
        re.compile(r"\b(ai|ml|machine learning|llm|agents?|inference|model)\b", re.I),
        re.compile(r"\b(seed|series a|early[\s-]?stage|startup|founding)\b", re.I),
    )

    return FilterConfig(
        preferred_locations=preferred_locations,
        must_have_title_patterns=must_have_titles,
        exclude_title_patterns=exclude_titles,
        avoid_text_patterns=tuple(avoid_patterns),
        positive_text_patterns=positive_patterns,
    )


def _passes_location(job: Job, cfg: FilterConfig) -> bool:
    text = f"{job.title}\n{job.description}".lower()
    if "remote" in text:
        return True
    return any(loc in text for loc in cfg.preferred_locations[1:])


def filter_jobs(jobs: list[Job], cfg: FilterConfig) -> list[FilterResult]:
    out: list[FilterResult] = []
    seen: set[str] = set()

    for job in jobs:
        key = job.url.split("#", 1)[0].strip().lower()
        if not job.title.strip() or not job.company.strip() or not key:
            out.append(FilterResult(job=job, passes_filter=False, reason="missing_required_fields"))
            continue
        if len((job.description or "").strip()) < cfg.min_description_chars:
            out.append(FilterResult(job=job, passes_filter=False, reason="description_too_short"))
            continue
        if key in seen:
            out.append(FilterResult(job=job, passes_filter=False, reason="duplicate_url"))
            continue
        seen.add(key)

        title = job.title.lower()
        haystack = f"{job.title}\n{job.description}".lower()

        if any(p.search(title) for p in cfg.exclude_title_patterns):
            out.append(FilterResult(job=job, passes_filter=False, reason="role_mismatch_non_target_function"))
            continue
        if not any(p.search(title) for p in cfg.must_have_title_patterns):
            out.append(FilterResult(job=job, passes_filter=False, reason="role_mismatch_non_engineering"))
            continue
        if not _passes_location(job, cfg):
            out.append(FilterResult(job=job, passes_filter=False, reason="location_mismatch"))
            continue
        if any(p.search(haystack) for p in cfg.avoid_text_patterns):
            out.append(FilterResult(job=job, passes_filter=False, reason="avoid_signal_match"))
            continue
        if not any(p.search(haystack) for p in cfg.positive_text_patterns):
            out.append(FilterResult(job=job, passes_filter=False, reason="no_ai_or_startup_signal"))
            continue

        out.append(FilterResult(job=job, passes_filter=True, reason="passed"))

    return out


def passed_jobs(results: list[FilterResult]) -> list[Job]:
    return [r.job for r in results if r.passes_filter]


def summarize_filter_results(results: list[FilterResult]) -> dict[str, int]:
    return dict(Counter((r.reason or "unknown") for r in results))


def _parse_posted_date(value: str) -> date | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        pass
    try:
        # Common case from scrapers: YYYY-MM-DD
        return datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def filter_fresh_jobs(jobs: list[Job], max_age_days: int = 14) -> tuple[list[Job], list[Job]]:
    """
    Split jobs into fresh and stale buckets using ``posted_date``.

    Unknown/invalid dates are treated as stale to avoid surfacing old links.
    """
    today = datetime.now(timezone.utc).date()
    fresh: list[Job] = []
    stale: list[Job] = []

    for job in jobs:
        posted = _parse_posted_date(job.posted_date)
        if posted is None:
            stale.append(job)
            continue
        age = (today - posted).days
        if 0 <= age <= max_age_days:
            fresh.append(job)
        else:
            stale.append(job)
    return fresh, stale

