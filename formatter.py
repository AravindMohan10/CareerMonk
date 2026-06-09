"""Format and persist daily apply lists."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from models import Evaluation, Job


def _group_by_source(jobs: list[Job]) -> dict[str, list[Job]]:
    grouped: dict[str, list[Job]] = defaultdict(list)
    for job in jobs:
        grouped[job.source].append(job)
    return dict(grouped)


def write_daily_apply_files(
    jobs: list[Job],
    output_dir: str = "outputs",
    prefix: str = "apply_list",
) -> tuple[Path, Path]:
    """
    Write today's shortlisted jobs to markdown + plaintext link list.

    Returns ``(md_path, txt_path)``.
    """
    day = datetime.now(timezone.utc).date().isoformat()
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    md_path = out / f"{prefix}_{day}.md"
    txt_path = out / f"{prefix}_{day}.txt"

    grouped = _group_by_source(jobs)
    ordered_sources = sorted(grouped.keys())

    md_lines = [
        f"# Apply List ({day})",
        "",
        f"Total jobs: {len(jobs)}",
        "",
    ]
    for src in ordered_sources:
        md_lines.append(f"## {src} ({len(grouped[src])})")
        md_lines.append("")
        for j in grouped[src]:
            md_lines.append(f"- **{j.company}** - {j.title}")
            md_lines.append(f"  - Posted: {j.posted_date}")
            md_lines.append(f"  - Apply: {j.url}")
        md_lines.append("")

    txt_lines = [f"Apply links for {day}", ""]
    for i, j in enumerate(jobs, start=1):
        txt_lines.append(f"{i}. {j.company} - {j.title}")
        txt_lines.append(j.url)
        txt_lines.append("")

    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    txt_path.write_text("\n".join(txt_lines), encoding="utf-8")
    return md_path, txt_path


def write_evaluated_apply_file(
    evaluations: list[Evaluation],
    output_dir: str = "outputs",
    prefix: str = "evaluated_apply_list",
) -> Path:
    day = datetime.now(timezone.utc).date().isoformat()
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{prefix}_{day}.md"

    ranked = sorted(evaluations, key=lambda e: e.evaluation.score, reverse=True)
    lines = [f"# Evaluated Apply List ({day})", "", f"Total: {len(ranked)}", ""]
    for item in ranked:
        ev = item.evaluation
        job = item.job
        lines.append(f"## {ev.category} ({ev.score}) - {job.company}")
        lines.append(f"- Role: {job.title}")
        lines.append(f"- Source: {job.source}")
        lines.append(f"- Posted: {job.posted_date}")
        lines.append(f"- Next action: {ev.next_action}")
        lines.append(f"- Apply: {job.url}")
        if ev.reasons:
            lines.append(f"- Why: {', '.join(ev.reasons[:3])}")
        if ev.red_flags:
            lines.append(f"- Flags: {', '.join(ev.red_flags[:3])}")
        lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")
    return path

