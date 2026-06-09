# CareerMonk

CareerMonk is a small Python pipeline that finds jobs from multiple public sources, filters them against your profile, and writes a daily apply list.

It is profile driven. You edit one markdown file, run one command, and get fresh links in `outputs/`.

## What it does

1. Reads `candidate_profile.md`
2. Uses Groq to build search targets (role, stack, stage, location hints)
3. Scrapes jobs from:
   - YC Work at a Startup
   - Ashby public boards
   - Lever public boards
   - Hacker News monthly hiring thread
   - Greenhouse boards only when you explicitly list them in profile
4. Runs deterministic filters (role, location, avoid list, freshness)
5. Saves run history in SQLite
6. Writes daily files:
   - `outputs/apply_list_YYYY-MM-DD.md`
   - `outputs/apply_list_YYYY-MM-DD.txt`
7. Optional Claude evaluation with `--evaluate`

## Quick start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Set keys in `.env`:

- `GROQ_API_KEY` (required for normal runs)
- `ANTHROPIC_API_KEY` (only if you use `--evaluate`)

Copy and edit your profile:

```bash
cp profile.example.md candidate_profile.md
```

Run the full pipeline:

```bash
python main.py run
```

Useful flags:

```bash
python main.py run --enrich-waas
python main.py run --evaluate --evaluate-limit 30
python main.py run --max-age-days 7
python main.py run --no-filter
```

## WebSocket mode

For live event streaming:

```bash
python main.py serve --host 127.0.0.1 --port 8765
```

Connect to:

`ws://127.0.0.1:8765/ws/scrape?profile_path=candidate_profile.md`

Events include `plan`, raw `job`, `jobs_final`, and `done`.

## Project layout

- `candidate_profile.md` your preferences
- `groq_scrape_plan.py` Groq planning step
- `scraper.py` source fetchers
- `filter.py` deterministic filtering and freshness checks
- `groq_signal_filter.py` optional Groq signal pass during scrape
- `pipeline.py` end to end orchestration
- `database.py` SQLite run storage
- `formatter.py` daily output files
- `evaluator.py` Claude fit scoring
- `serve.py` WebSocket server
- `main.py` CLI entrypoint

## Environment toggles

Production defaults are on. Use these only for local debugging:

- `SKIP_GROQ_PLAN=1` skip Groq planning
- `SKIP_SIGNAL_FILTER=1` skip Groq signal pass in scraper
- `USE_PROFILE_BOARD_TOKENS=1` allow explicit profile board sections
- `ALLOW_GROQ_BOARD_TOKENS=1` allow Groq inferred company board tokens
- `USE_DEFAULT_ASHBY_BOARDS=true` include startup Ashby board set
- `USE_DEFAULT_LEVER_BOARDS=true` include startup Lever board set

## Notes

- Freshness uses `posted_date` and defaults to 14 days (`MAX_JOB_AGE_DAYS`).
- If a posting has unknown date, it is treated as stale.
- The product is built for any role type, not only engineering. Your profile controls the search plan.
- Fine tuning is expected: profile wording, filter rules, and board lists all affect output quality.

## Daily workflow

```bash
source .venv/bin/activate
python main.py run --enrich-waas
```

Open:

- `outputs/apply_list_<today>.md` for grouped links
- `outputs/apply_list_<today>.txt` for plain copy/paste list
