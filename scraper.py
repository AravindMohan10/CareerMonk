"""
Fetch jobs from multiple public APIs: Greenhouse boards, Ashby boards, YC Work at a Startup,
and Ask HN: Who is hiring.

Planning is mandatory for production: ``load_scrape_plan`` calls Groq once on
``candidate_profile.md`` (see ``groq_scrape_plan.py``) to emit WAAS searches, optional
Greenhouse/Ashby employer slugs, and whether to include HN. Set ``SKIP_GROQ_PLAN=1``
only for offline tests (markdown heuristics).

After retrieval, optional Groq batching (``groq_signal_filter.py``) trims low-signal rows.
Use ``serve.py`` + ``/ws/scrape`` WebSocket for streaming events.

Sources align with ``models.Job.source``: greenhouse, ashby, yc, hackernews.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterator

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

from models import Job

load_dotenv()

logger = logging.getLogger(__name__)

USER_AGENT = (
    "CareerMonk/0.1 (+https://github.com; job aggregation for personal use; polite traffic)"
)

# Only if ``candidate_profile.md`` (or WAAS_SEARCH_QUERIES) yields nothing useful.
_FALLBACK_WAAS_QUERIES = ("startup", "software engineer")

_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$", re.I)
_DEFAULT_ASHBY_SLUGS = (
    "cursor",
    "linear",
    "replit",
    "supabase",
    "railway",
    "render",
)
_DEFAULT_LEVER_SLUGS = (
    "plaid",
)


# --- Candidate profile → search terms (no curated company/query lists in code) ---


def _read_profile_text(profile_path: str) -> str:
    try:
        return Path(profile_path).read_text(encoding="utf-8")
    except OSError as e:
        logger.warning("Could not read profile %s: %s", profile_path, e)
        return ""


def _extract_markdown_section(text: str, heading: str) -> str | None:
    """Body under ``## {heading}`` until the next ``## `` or EOF."""
    pat = rf"(?ms)^##\s*{re.escape(heading.strip())}\s*$(.*?)(?=^##\s|\Z)"
    m = re.search(pat, text)
    return m.group(1).strip() if m else None


def _extract_section_heading_startswith(text: str, prefix: str) -> str | None:
    """First section whose heading starts with ``prefix`` (e.g. ``Greenhouse boards``)."""
    prefix_l = prefix.strip().lower()
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not line.startswith("##"):
            continue
        title = line[2:].strip()
        if title.lower().startswith(prefix_l):
            body: list[str] = []
            for j in range(i + 1, len(lines)):
                if lines[j].startswith("## "):
                    break
                body.append(lines[j])
            return "\n".join(body).strip()
    return None


def _bullet_lines(section: str) -> list[str]:
    out: list[str] = []
    for line in section.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()
        elif line.startswith("-") and not line.startswith("--"):
            line = line[1:].strip()
        if line:
            out.append(line)
    return out


def greenhouse_tokens_from_profile(text: str) -> list[str]:
    """Parse optional ``## Greenhouse boards`` section — one token per bullet or comma-separated."""
    body = _extract_section_heading_startswith(text, "Greenhouse boards")
    if not body:
        return []
    tokens: list[str] = []
    for raw in body.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith(("- ", "* ")):
            s = s[2:].strip()
        elif s.startswith("-"):
            s = s[1:].strip()
        for part in s.split(","):
            t = part.strip().lower()
            if _TOKEN_RE.match(t):
                tokens.append(t)
    return list(dict.fromkeys(tokens))


def ashby_slugs_from_profile(text: str) -> list[str]:
    """Parse optional ``## Ashby boards`` section — one slug per bullet or comma-separated."""
    body = _extract_section_heading_startswith(text, "Ashby boards")
    if not body:
        return []
    slugs: list[str] = []
    for raw in body.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith(("- ", "* ")):
            s = s[2:].strip()
        elif s.startswith("-"):
            s = s[1:].strip()
        for part in s.split(","):
            t = part.strip().lower()
            if _TOKEN_RE.match(t):
                slugs.append(t)
    return list(dict.fromkeys(slugs))


def waas_queries_from_profile(text: str, max_queries: int = 24) -> list[str]:
    """
    Build Work at a Startup search strings from profile sections:

    - **What You're Looking For** — each bullet is a query.
    - **Skills** — split on commas / slashes / semicolons.
    - **Key Projects** — each bullet is a query (company/product context).

    Adds a few inferred phrases when the profile mentions AI/LLM/agents/founding.
    """
    if not text.strip():
        return list(_FALLBACK_WAAS_QUERIES)

    queries: list[str] = []
    seen: set[str] = set()

    def add(q: str) -> None:
        q = q.strip()
        if len(q) < 2 or len(q) > 120:
            return
        k = q.lower()
        if k in seen:
            return
        seen.add(k)
        queries.append(q)

    looking = _extract_markdown_section(text, "What You're Looking For")
    if looking:
        for bullet in _bullet_lines(looking):
            add(bullet)
            for chunk in re.split(r"[,;]", bullet):
                add(chunk.strip())

    skills_sec = _extract_markdown_section(text, "Skills")
    if skills_sec:
        for line in skills_sec.splitlines():
            line = line.strip()
            if line.startswith(("- ", "* ")):
                line = line[2:].strip()
            elif line.startswith("-"):
                line = line[1:].strip()
            for part in re.split(r"[,;/]", line):
                add(part.strip())

    projects = _extract_markdown_section(text, "Key Projects")
    if projects:
        for bullet in _bullet_lines(projects):
            add(bullet)

    low = text.lower()
    if any(x in low for x in ("llm", "large language")):
        add("LLM")
    if "agent" in low:
        add("agents")
    if "machine learning" in low or re.search(r"\bml\b", low):
        add("machine learning")
    if "founding" in low:
        add("founding engineer")
    if "early stage" in low or "seed" in low:
        add("startup")

    if len(queries) > max_queries:
        queries = queries[:max_queries]

    if not queries:
        logger.warning(
            "Profile produced no WAAS queries; using fallback %s",
            _FALLBACK_WAAS_QUERIES,
        )
        return list(_FALLBACK_WAAS_QUERIES)
    return queries


def load_scrape_plan(profile_path: str):
    """
    Build scrape targets — **normally requires Groq** (see ``groq_build_scrape_plan``).

    Set ``SKIP_GROQ_PLAN=1`` only for offline development (markdown heuristics; no Ashby/Groq).
    """
    from groq_scrape_plan import ScrapePlan, groq_build_scrape_plan

    skip = os.getenv("SKIP_GROQ_PLAN", "").strip().lower() in ("1", "true", "yes")
    use_profile_tokens = os.getenv("USE_PROFILE_BOARD_TOKENS", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    allow_groq_board_tokens = os.getenv("ALLOW_GROQ_BOARD_TOKENS", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    text = _read_profile_text(profile_path)
    explicit_gh = greenhouse_tokens_from_profile(text)
    explicit_ash = ashby_slugs_from_profile(text)
    default_ashby = os.getenv("USE_DEFAULT_ASHBY_BOARDS", "true").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    default_lever = os.getenv("USE_DEFAULT_LEVER_BOARDS", "true").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    if skip:
        logger.warning(
            "SKIP_GROQ_PLAN active — heuristic queries only (not for production pipelines)"
        )
        return ScrapePlan(
            waas_search_queries=waas_queries_from_profile(text),
            greenhouse_board_tokens=(explicit_gh if use_profile_tokens else []),
            ashby_job_board_slugs=(
                list(dict.fromkeys([*explicit_ash, *_DEFAULT_ASHBY_SLUGS]))
                if default_ashby
                else (explicit_ash if use_profile_tokens else [])
            ),
            lever_company_slugs=list(_DEFAULT_LEVER_SLUGS) if default_lever else [],
            include_hackernews=True,
        )
    plan = groq_build_scrape_plan(text)
    # Never infer company boards from profile history by default.
    # Keep Groq board tokens only when explicitly allowed.
    if not allow_groq_board_tokens:
        plan.greenhouse_board_tokens = []
        plan.ashby_job_board_slugs = []
    if use_profile_tokens:
        extra_gh = explicit_gh
        extra_ash = explicit_ash
        plan.greenhouse_board_tokens = list(
            dict.fromkeys([*plan.greenhouse_board_tokens, *extra_gh])
        )
        plan.ashby_job_board_slugs = list(
            dict.fromkeys([*plan.ashby_job_board_slugs, *extra_ash])
        )
    if default_ashby:
        plan.ashby_job_board_slugs = list(
            dict.fromkeys([*plan.ashby_job_board_slugs, *_DEFAULT_ASHBY_SLUGS])
        )
    plan.lever_company_slugs = list(_DEFAULT_LEVER_SLUGS) if default_lever else []
    return plan


def resolve_scrape_terms(profile_path: str) -> tuple[list[str], list[str]]:
    """Thin helper: WAAS queries + Greenhouse tokens (standalone fetchers call ``load_scrape_plan`` via this)."""
    p = load_scrape_plan(profile_path)
    return p.waas_search_queries, p.greenhouse_board_tokens


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9"})
    return s


def html_to_text(html: str) -> str:
    if not html or not html.strip():
        return ""
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(separator="\n")
    lines = [ln.strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _iso_from_ts(ts: int | float | None) -> str:
    if ts is None:
        return datetime.now(timezone.utc).date().isoformat()
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).date().isoformat()


def _iso_from_greenhouse_date(s: str | None) -> str:
    if not s:
        return datetime.now(timezone.utc).date().isoformat()
    # e.g. "2025-04-01T12:00:00.000Z"
    try:
        if s.endswith("Z"):
            s = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        return dt.date().isoformat()
    except ValueError:
        return datetime.now(timezone.utc).date().isoformat()


# --- Greenhouse ---


def fetch_greenhouse_jobs(
    board_tokens: list[str] | None = None,
    profile_path: str | None = None,
    session: requests.Session | None = None,
) -> list[Job]:
    """Pull open roles from Greenhouse Job Board API with full HTML descriptions."""
    if board_tokens is None:
        pp = profile_path or os.getenv("CANDIDATE_PROFILE_PATH") or "candidate_profile.md"
        _, board_tokens = resolve_scrape_terms(pp)
    if not board_tokens:
        logger.info(
            "Skipping Greenhouse: no tokens (set GREENHOUSE_BOARD_TOKENS or add "
            "## Greenhouse boards to %s)",
            profile_path or os.getenv("CANDIDATE_PROFILE_PATH") or "candidate_profile.md",
        )
        return []

    sess = session or _session()
    out: list[Job] = []

    for token in board_tokens:
        url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
        try:
            r = sess.get(url, timeout=45)
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            logger.warning("Greenhouse board %r failed: %s", token, e)
            continue

        jobs = data.get("jobs") or []
        company_guess = token.replace("-", " ").title()
        for j in jobs:
            title = (j.get("title") or "").strip()
            company = (j.get("company_name") or company_guess).strip()
            abs_url = (j.get("absolute_url") or "").strip()
            if not title or not abs_url:
                continue
            desc_html = (j.get("content") or "") if isinstance(j.get("content"), str) else ""
            description = html_to_text(desc_html) or title
            posted = _iso_from_greenhouse_date(j.get("first_published") or j.get("updated_at"))
            out.append(
                Job(
                    title=title,
                    company=company,
                    description=description,
                    url=abs_url,
                    source="greenhouse",
                    posted_date=posted,
                )
            )
        time.sleep(0.15)

    return out


# --- Ashby (public posting API) ---


def fetch_ashby_jobs(
    board_slugs: list[str] | None = None,
    session: requests.Session | None = None,
) -> list[Job]:
    """
    ``GET https://api.ashbyhq.com/posting-api/job-board/{{slug}}`` — public JSON job boards.
    """
    if not board_slugs:
        return []

    sess = session or _session()
    out: list[Job] = []

    for slug in board_slugs:
        url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
        try:
            r = sess.get(url, timeout=45)
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            logger.warning("Ashby board %r failed: %s", slug, e)
            continue

        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            continue

        brand = slug.replace("-", " ").title()
        for j in jobs:
            if not isinstance(j, dict) or not j.get("isListed", True):
                continue
            title = (j.get("title") or "").strip()
            ju = (j.get("jobUrl") or j.get("applyUrl") or "").strip()
            if not title or not ju:
                continue
            plain = (j.get("descriptionPlain") or "").strip()
            html_desc = (j.get("descriptionHtml") or "").strip()
            description = plain or html_to_text(html_desc) or title
            team = (j.get("team") or "").strip()
            loc = (j.get("location") or "").strip()
            if team or loc:
                description = f"{description}\nTeam: {team}\nLocation: {loc}".strip()
            pub = j.get("publishedAt") or ""
            posted = (
                _iso_from_greenhouse_date(str(pub))
                if pub
                else datetime.now(timezone.utc).date().isoformat()
            )
            out.append(
                Job(
                    title=title,
                    company=brand,
                    description=description,
                    url=ju,
                    source="ashby",
                    posted_date=posted,
                )
            )
        time.sleep(0.12)

    return out


# --- Lever (public postings API) ---


def fetch_lever_jobs(
    company_slugs: list[str] | None = None,
    session: requests.Session | None = None,
) -> list[Job]:
    """
    ``GET https://api.lever.co/v0/postings/{company}?mode=json``.
    Only companies using Lever public postings are returned.
    """
    if not company_slugs:
        return []
    sess = session or _session()
    out: list[Job] = []

    for slug in company_slugs:
        url = f"https://api.lever.co/v0/postings/{slug}"
        try:
            r = sess.get(url, params={"mode": "json"}, timeout=45)
            r.raise_for_status()
            payload = r.json()
        except Exception as e:
            logger.warning("Lever board %r failed: %s", slug, e)
            continue

        if not isinstance(payload, list):
            continue
        brand = slug.replace("-", " ").title()
        for j in payload:
            if not isinstance(j, dict):
                continue
            title = (j.get("text") or "").strip()
            ju = (j.get("hostedUrl") or "").strip()
            if not title or not ju:
                continue
            cats = j.get("categories") or {}
            loc = cats.get("location", "") if isinstance(cats, dict) else ""
            team = cats.get("team", "") if isinstance(cats, dict) else ""
            desc = (j.get("descriptionPlain") or "").strip()
            if not desc:
                desc = html_to_text((j.get("description") or "").strip())
            desc = f"{desc}\nTeam: {team}\nLocation: {loc}".strip()
            posted_ms = j.get("createdAt")
            posted = _iso_from_ts(int(posted_ms) / 1000) if isinstance(posted_ms, (int, float)) else datetime.now(timezone.utc).date().isoformat()
            out.append(
                Job(
                    title=title,
                    company=brand,
                    description=desc or title,
                    url=ju,
                    source="lever",
                    posted_date=posted,
                )
            )
        time.sleep(0.12)
    return out


# --- YC Work at a Startup ---


def _parse_inertia_json(html: str) -> dict[str, Any] | None:
    m = re.search(r'data-page="([^"]+)"', html)
    if not m:
        return None
    raw = html_lib.unescape(m.group(1))
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _waas_list_payload_to_job(p: dict[str, Any]) -> Job:
    jid = p.get("id")
    title = (p.get("title") or "").strip()
    company = (p.get("companyName") or "").strip()
    apply_url = (p.get("applyUrl") or "").strip()
    url = f"https://www.workatastartup.com/jobs/{jid}" if jid else apply_url
    parts = [
        title,
        f"Company: {company}",
        p.get("companyOneLiner") or "",
        f"Role type: {p.get('roleType') or ''}",
        f"Location: {p.get('location') or ''}",
        f"Salary: {p.get('salary') or ''}",
    ]
    description = "\n".join(x for x in parts if x)
    return Job(
        title=title or "Untitled",
        company=company or "Unknown",
        description=description,
        url=url,
        source="yc",
        posted_date=datetime.now(timezone.utc).date().isoformat(),
    )


def _fetch_waas_job_detail(job_id: int, session: requests.Session) -> str | None:
    url = f"https://www.workatastartup.com/jobs/{job_id}"
    try:
        r = session.get(url, timeout=45)
        r.raise_for_status()
    except Exception as e:
        logger.debug("WAAS detail %s: %s", job_id, e)
        return None
    page = _parse_inertia_json(r.text)
    if not page:
        return None
    job = page.get("props", {}).get("job") or {}
    html_desc = job.get("descriptionHtml") or ""
    return html_to_text(html_desc) if html_desc else None


def fetch_yc_waas_jobs(
    search_queries: list[str] | None = None,
    max_pages_per_query: int = 4,
    enrich_descriptions: bool = False,
    max_detail_fetches: int = 120,
    profile_path: str | None = None,
    session: requests.Session | None = None,
) -> list[Job]:
    """
    Search YC Work at a Startup via ``/jobs/search`` (same endpoint as the site).

    Search strings come from ``resolve_scrape_terms`` (Groq + profile when configured),
    unless overridden by ``WAAS_SEARCH_QUERIES`` or ``search_queries``.

    Multiple queries + pagination improve recall. Optional detail fetch pulls full
    ``descriptionHtml`` for up to ``max_detail_fetches`` roles (caps HTTP load).
    """
    if search_queries is not None:
        queries = list(search_queries)
    else:
        pp = profile_path or os.getenv("CANDIDATE_PROFILE_PATH") or "candidate_profile.md"
        queries = load_scrape_plan(pp).waas_search_queries
    sess = session or _session()
    seen: set[int] = set()
    rows: list[dict[str, Any]] = []

    for q in queries:
        for page in range(1, max_pages_per_query + 1):
            try:
                r = sess.get(
                    "https://www.workatastartup.com/jobs/search",
                    params={"q": q, "page": page},
                    timeout=45,
                )
                r.raise_for_status()
                payload = r.json()
            except Exception as e:
                logger.warning("WAAS search q=%r page=%s failed: %s", q, page, e)
                break
            jobs = payload.get("jobs") or []
            if not jobs:
                break
            for j in jobs:
                jid = j.get("id")
                if isinstance(jid, int) and jid not in seen:
                    seen.add(jid)
                    rows.append(j)
            time.sleep(0.12)

    jobs_out = [_waas_list_payload_to_job(j) for j in rows]

    if enrich_descriptions and jobs_out:
        id_by_url = {}
        for j, raw in zip(jobs_out, rows):
            jid = raw.get("id")
            if isinstance(jid, int):
                id_by_url[j.url] = jid

        to_fetch = list(id_by_url.items())[:max_detail_fetches]

        def fetch_one(item: tuple[str, int]) -> tuple[str, str | None]:
            _, jid = item
            return item[0], _fetch_waas_job_detail(jid, sess)

        with ThreadPoolExecutor(max_workers=8) as ex:
            futures = {ex.submit(fetch_one, x): x[0] for x in to_fetch}
            desc_map: dict[str, str | None] = {}
            for fut in as_completed(futures):
                url_key = futures[fut]
                try:
                    u, text = fut.result()
                    desc_map[u] = text
                except Exception as e:
                    logger.debug("WAAS enrich failed for %s: %s", url_key, e)

        for j in jobs_out:
            richer = desc_map.get(j.url)
            if richer:
                j.description = richer

    return jobs_out


# --- Ask HN: Who is hiring ---


def discover_hiring_story_id(sess: requests.Session | None = None) -> int | None:
    """Latest monthly ``Ask HN: Who is hiring?`` story (Algolia by date)."""
    sess = sess or _session()
    try:
        # ``/search`` ranks by relevance and may surface unrelated old threads.
        r = sess.get(
            "https://hn.algolia.com/api/v1/search_by_date",
            params={
                "tags": "story",
                "query": "Ask HN: Who is hiring",
                "hitsPerPage": 40,
            },
            timeout=30,
        )
        r.raise_for_status()
        hits = r.json().get("hits") or []
    except Exception as e:
        logger.warning("Algolia hiring thread lookup failed: %s", e)
        return None

    pat = re.compile(r"^Ask HN:\s*Who is hiring\??(\s|$)", re.I)
    for h in hits:
        title = (h.get("title") or "").strip()
        oid = h.get("objectID") or h.get("story_id")
        if pat.match(title) and oid:
            try:
                return int(oid)
            except (TypeError, ValueError):
                continue
    return None


def _hn_comment_to_job(comment: dict[str, Any]) -> Job | None:
    raw = comment.get("text") or ""
    if not raw or len(raw) < 40:
        return None
    text = html_to_text(raw)
    if len(text) < 40:
        return None

    cid = comment.get("id")
    url = f"https://news.ycombinator.com/item?id={cid}" if cid else ""

    first_line = text.split("\n", 1)[0].strip()
    looks_structured = "|" in first_line
    looks_hiring = bool(
        re.search(
            r"\b(hiring|remote|onsite|full[\s-]?time|engineer|developer|founding)\b",
            text,
            re.I,
        )
    )
    if not looks_structured and not looks_hiring:
        return None

    company = "Unknown"
    title_guess = "See thread"
    if "|" in first_line:
        parts = [p.strip() for p in first_line.split("|")]
        company = parts[0] or company
        if len(parts) > 1:
            title_guess = parts[1]

    posted = _iso_from_ts(comment.get("time"))
    return Job(
        title=title_guess[:200],
        company=company[:200],
        description=text[:15000],
        url=url,
        source="hackernews",
        posted_date=posted,
    )


def fetch_hn_hiring_jobs(
    story_id: int | None = None,
    max_comments: int = 450,
    session: requests.Session | None = None,
) -> list[Job]:
    """Top-level comments on the monthly hiring thread (HN Firebase API)."""
    sess = session or _session()
    sid = story_id or discover_hiring_story_id(sess)
    if not sid:
        logger.warning("Could not resolve HN hiring story id")
        return []

    try:
        r = sess.get(f"https://hacker-news.firebaseio.com/v0/item/{sid}.json", timeout=30)
        r.raise_for_status()
        story = r.json()
    except Exception as e:
        logger.warning("HN story %s fetch failed: %s", sid, e)
        return []

    kids = story.get("kids") or []
    if not isinstance(kids, list):
        return []

    kids = kids[:max_comments]

    def load_item(oid: int) -> dict[str, Any] | None:
        try:
            rr = sess.get(f"https://hacker-news.firebaseio.com/v0/item/{oid}.json", timeout=25)
            rr.raise_for_status()
            return rr.json()
        except Exception:
            return None

    out: list[Job] = []
    with ThreadPoolExecutor(max_workers=24) as ex:
        futs = [ex.submit(load_item, int(k)) for k in kids if k is not None]
        for fut in as_completed(futs):
            item = fut.result()
            if not item or item.get("type") != "comment" or item.get("deleted"):
                continue
            if item.get("parent") != sid:
                continue
            job = _hn_comment_to_job(item)
            if job:
                out.append(job)
            time.sleep(0)

    return out


# --- Aggregate ---


def _dedupe_jobs(jobs: list[Job]) -> list[Job]:
    seen: set[str] = set()
    out: list[Job] = []
    for j in jobs:
        key = j.url.split("#", 1)[0].strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(j)
    return out


def scrape_all(
    include_greenhouse: bool = True,
    include_yc: bool = True,
    include_ashby: bool = True,
    include_lever: bool = True,
    include_hackernews: bool | None = None,
    waas_enrich_descriptions: bool = False,
    profile_path: str = "candidate_profile.md",
    signal_filter: bool = True,
    max_signal_filter_jobs: int = 180,
    session: requests.Session | None = None,
) -> list[Job]:
    """
    Collect jobs from enabled sources, dedupe, then optionally run a **Groq signal filter**
    (set ``SKIP_SIGNAL_FILTER=1`` to keep the full raw deduped set).

    Scrape targets always come from ``load_scrape_plan`` (Groq), except when
    ``SKIP_GROQ_PLAN=1`` for development.
    """
    sess = session or _session()
    plan = load_scrape_plan(profile_path)
    use_hn = plan.include_hackernews if include_hackernews is None else include_hackernews

    all_jobs: list[Job] = []

    if include_greenhouse:
        all_jobs.extend(
            fetch_greenhouse_jobs(
                board_tokens=plan.greenhouse_board_tokens,
                profile_path=profile_path,
                session=sess,
            )
        )
    if include_ashby:
        all_jobs.extend(fetch_ashby_jobs(plan.ashby_job_board_slugs, session=sess))
    if include_lever:
        all_jobs.extend(fetch_lever_jobs(plan.lever_company_slugs, session=sess))
    if include_yc:
        all_jobs.extend(
            fetch_yc_waas_jobs(
                search_queries=plan.waas_search_queries,
                enrich_descriptions=waas_enrich_descriptions,
                profile_path=profile_path,
                session=sess,
            )
        )
    if use_hn:
        all_jobs.extend(fetch_hn_hiring_jobs(session=sess))

    deduped = _dedupe_jobs(all_jobs)

    skip_sf = os.getenv("SKIP_SIGNAL_FILTER", "").strip().lower() in ("1", "true", "yes")
    if signal_filter and not skip_sf:
        from groq_signal_filter import groq_filter_high_signal

        text = _read_profile_text(profile_path)
        return groq_filter_high_signal(
            text,
            deduped,
            max_jobs=max_signal_filter_jobs,
        )
    return deduped


def iter_scrape_events(
    profile_path: str = "candidate_profile.md",
    *,
    include_greenhouse: bool = True,
    include_yc: bool = True,
    include_ashby: bool = True,
    include_lever: bool = True,
    include_hackernews: bool | None = None,
    waas_enrich_descriptions: bool = False,
    signal_filter: bool = True,
    max_signal_filter_jobs: int = 180,
    session: requests.Session | None = None,
) -> Iterator[dict[str, Any]]:
    """
    Stream scrape progress for WebSocket clients: ``plan``, per-job ``job`` (raw), then
    ``jobs_final`` after optional signal filtering.
    """
    sess = session or _session()
    plan = load_scrape_plan(profile_path)
    use_hn = plan.include_hackernews if include_hackernews is None else include_hackernews

    yield {"type": "plan", "plan": asdict(plan)}

    raw_jobs: list[Job] = []

    if include_greenhouse:
        for job in fetch_greenhouse_jobs(
            board_tokens=plan.greenhouse_board_tokens,
            profile_path=profile_path,
            session=sess,
        ):
            raw_jobs.append(job)
            yield {"type": "job", "phase": "raw", "job": job.model_dump()}

    if include_ashby:
        for job in fetch_ashby_jobs(plan.ashby_job_board_slugs, session=sess):
            raw_jobs.append(job)
            yield {"type": "job", "phase": "raw", "job": job.model_dump()}

    if include_lever:
        for job in fetch_lever_jobs(plan.lever_company_slugs, session=sess):
            raw_jobs.append(job)
            yield {"type": "job", "phase": "raw", "job": job.model_dump()}

    if include_yc:
        for job in fetch_yc_waas_jobs(
            search_queries=plan.waas_search_queries,
            enrich_descriptions=waas_enrich_descriptions,
            profile_path=profile_path,
            session=sess,
        ):
            raw_jobs.append(job)
            yield {"type": "job", "phase": "raw", "job": job.model_dump()}

    if use_hn:
        for job in fetch_hn_hiring_jobs(session=sess):
            raw_jobs.append(job)
            yield {"type": "job", "phase": "raw", "job": job.model_dump()}

    deduped = _dedupe_jobs(raw_jobs)
    yield {"type": "deduped", "count": len(deduped)}

    skip_sf = os.getenv("SKIP_SIGNAL_FILTER", "").strip().lower() in ("1", "true", "yes")
    if signal_filter and not skip_sf:
        from groq_signal_filter import groq_filter_high_signal

        text = _read_profile_text(profile_path)
        final = groq_filter_high_signal(
            text,
            deduped,
            max_jobs=max_signal_filter_jobs,
        )
        yield {"type": "signal_filter", "before": len(deduped), "after": len(final)}
    else:
        final = deduped

    yield {"type": "jobs_final", "jobs": [j.model_dump() for j in final]}
    yield {"type": "done", "total_high_signal": len(final)}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    jobs = scrape_all(waas_enrich_descriptions=False)
    logger.info("Total jobs scraped (deduped): %s", len(jobs))
    for j in jobs[:15]:
        print(f"[{j.source}] {j.company} — {j.title}")
        print(f"  {j.url}")
