"""End-to-end daily job pipeline."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from database import save_run
from filter import (
    build_filter_config,
    filter_fresh_jobs,
    filter_jobs,
    passed_jobs,
    summarize_filter_results,
)
from formatter import write_daily_apply_files, write_evaluated_apply_file
from models import Evaluation, Job
from scraper import scrape_all


@dataclass
class PipelineResult:
    scraped_count: int
    filtered_count: int
    fresh_count: int
    stale_count: int
    run_id: int
    md_path: Path
    txt_path: Path
    evaluated_path: Path | None
    filter_summary: dict[str, int]


def run_daily_pipeline(
    profile_path: str = "candidate_profile.md",
    *,
    output_dir: str = "outputs",
    max_age_days: int = 14,
    use_deterministic_filter: bool = True,
    waas_enrich_descriptions: bool = False,
    evaluate: bool = False,
    evaluate_limit: int = 40,
) -> PipelineResult:
    profile_text = Path(profile_path).read_text(encoding="utf-8")

    scraped = scrape_all(
        profile_path=profile_path,
        waas_enrich_descriptions=waas_enrich_descriptions,
        signal_filter=os.getenv("SKIP_SIGNAL_FILTER", "").strip().lower()
        not in ("1", "true", "yes"),
    )
    scraped_count = len(scraped)

    working = scraped
    summary: dict[str, int] = {}
    if use_deterministic_filter:
        cfg = build_filter_config(profile_text)
        results = filter_jobs(working, cfg)
        working = passed_jobs(results)
        summary = summarize_filter_results(results)

    filtered_count = len(working)
    fresh, stale = filter_fresh_jobs(working, max_age_days=max_age_days)

    run_id = save_run(
        profile_path=profile_path,
        scraped_count=scraped_count,
        filtered_count=filtered_count,
        fresh_jobs=fresh,
    )

    md_path, txt_path = write_daily_apply_files(fresh, output_dir=output_dir)

    evaluated_path: Path | None = None
    if evaluate and fresh and os.getenv("ANTHROPIC_API_KEY"):
        from evaluator import BatchEvaluatorAgent

        agent = BatchEvaluatorAgent(profile_path=profile_path)
        to_eval = fresh[:evaluate_limit]
        scores = agent.evaluate_batch(to_eval)
        evaluations = [
            Evaluation(job=job, evaluation=score)
            for job, score in zip(to_eval, scores, strict=False)
        ]
        evaluated_path = write_evaluated_apply_file(
            evaluations,
            output_dir=output_dir,
        )

    return PipelineResult(
        scraped_count=scraped_count,
        filtered_count=filtered_count,
        fresh_count=len(fresh),
        stale_count=len(stale),
        run_id=run_id,
        md_path=md_path,
        txt_path=txt_path,
        evaluated_path=evaluated_path,
        filter_summary=summary,
    )
