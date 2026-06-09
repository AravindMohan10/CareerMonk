"""Application entrypoint."""

from __future__ import annotations

import argparse
import os
import sys


def main() -> None:
    p = argparse.ArgumentParser(description="CareerMonk")
    p.add_argument(
        "command",
        nargs="?",
        default="run",
        choices=("run", "scrape", "serve"),
        help="run: full daily pipeline; scrape: scrape only; serve: websocket server",
    )
    p.add_argument("--host", default="127.0.0.1", help="bind address (serve only)")
    p.add_argument("--port", type=int, default=8765, help="port (serve only)")
    p.add_argument(
        "--profile",
        default=os.getenv("CANDIDATE_PROFILE_PATH", "candidate_profile.md"),
        help="path to candidate_profile.md",
    )
    p.add_argument(
        "--no-filter",
        action="store_true",
        help="skip deterministic filter stage",
    )
    p.add_argument(
        "--max-age-days",
        type=int,
        default=int(os.getenv("MAX_JOB_AGE_DAYS", "14")),
        help="freshness window for posted_date",
    )
    p.add_argument(
        "--output-dir",
        default=os.getenv("OUTPUT_DIR", "outputs"),
        help="directory for daily apply list files",
    )
    p.add_argument(
        "--enrich-waas",
        action="store_true",
        help="fetch full YC job descriptions (slower, better eval quality)",
    )
    p.add_argument(
        "--evaluate",
        action="store_true",
        help="run Claude evaluation on top jobs (requires ANTHROPIC_API_KEY)",
    )
    p.add_argument(
        "--evaluate-limit",
        type=int,
        default=40,
        help="max jobs to send to evaluator",
    )
    args = p.parse_args()

    if args.command == "serve":
        import uvicorn

        os.environ.setdefault("CANDIDATE_PROFILE_PATH", args.profile)
        uvicorn.run("serve:app", host=args.host, port=args.port, reload=False)
        return

    if args.command == "run":
        from pipeline import run_daily_pipeline

        try:
            result = run_daily_pipeline(
                profile_path=args.profile,
                output_dir=args.output_dir,
                max_age_days=args.max_age_days,
                use_deterministic_filter=not args.no_filter,
                waas_enrich_descriptions=args.enrich_waas,
                evaluate=args.evaluate,
                evaluate_limit=args.evaluate_limit,
            )
        except RuntimeError as e:
            print(e, file=sys.stderr)
            print("Set GROQ_API_KEY in .env (or SKIP_GROQ_PLAN=1 for local dev).", file=sys.stderr)
            sys.exit(1)

        print(f"Scraped: {result.scraped_count}")
        print(f"After filter: {result.filtered_count}")
        print(f"Fresh (<= {args.max_age_days} days): {result.fresh_count}")
        print(f"Stale removed: {result.stale_count}")
        if result.filter_summary:
            print(f"Filter reasons: {result.filter_summary}")
        print(f"Run saved to DB with id={result.run_id}")
        print(f"Apply list:\n- {result.md_path}\n- {result.txt_path}")
        if result.evaluated_path:
            print(f"Evaluated list:\n- {result.evaluated_path}")
        return

    # Legacy scrape-only path
    from filter import (
        build_filter_config,
        filter_fresh_jobs,
        filter_jobs,
        passed_jobs,
        summarize_filter_results,
    )
    from formatter import write_daily_apply_files
    from scraper import scrape_all

    try:
        jobs = scrape_all(
            profile_path=args.profile,
            waas_enrich_descriptions=args.enrich_waas,
        )
    except RuntimeError as e:
        print(e, file=sys.stderr)
        sys.exit(1)

    final_jobs = jobs
    if not args.no_filter:
        profile_text = open(args.profile, "r", encoding="utf-8").read()
        cfg = build_filter_config(profile_text)
        filtered = filter_jobs(jobs, cfg)
        final_jobs = passed_jobs(filtered)
        print(f"Scraped jobs: {len(jobs)}")
        print(f"After deterministic filter: {len(final_jobs)}")
        print(f"Filter reason counts: {summarize_filter_results(filtered)}")
    else:
        print(f"Scraped jobs (filter skipped): {len(final_jobs)}")

    fresh_jobs, stale_jobs = filter_fresh_jobs(final_jobs, max_age_days=args.max_age_days)
    print(
        f"After freshness filter (<= {args.max_age_days} days): {len(fresh_jobs)} "
        f"(stale/unknown removed: {len(stale_jobs)})"
    )
    md_path, txt_path = write_daily_apply_files(fresh_jobs, output_dir=args.output_dir)
    print(f"Wrote apply list files:\n- {md_path}\n- {txt_path}")


if __name__ == "__main__":
    main()
