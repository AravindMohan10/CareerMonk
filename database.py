"""SQLite persistence for scrape runs and shortlisted jobs."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from models import Job


def _db_path() -> Path:
    raw = os.getenv("DATABASE_PATH", "data/careermonk.db")
    return Path(raw)


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_date TEXT NOT NULL,
                profile_path TEXT NOT NULL,
                scraped_count INTEGER NOT NULL,
                filtered_count INTEGER NOT NULL,
                fresh_count INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                company TEXT NOT NULL,
                description TEXT NOT NULL,
                url TEXT NOT NULL,
                source TEXT NOT NULL,
                posted_date TEXT NOT NULL,
                UNIQUE(run_id, url),
                FOREIGN KEY (run_id) REFERENCES runs(id)
            );

            CREATE INDEX IF NOT EXISTS idx_jobs_url ON jobs(url);
            """
        )


def save_run(
    profile_path: str,
    scraped_count: int,
    filtered_count: int,
    fresh_jobs: list[Job],
) -> int:
    init_db()
    now = datetime.now(timezone.utc).isoformat()
    day = datetime.now(timezone.utc).date().isoformat()
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO runs (run_date, profile_path, scraped_count, filtered_count, fresh_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (day, profile_path, scraped_count, filtered_count, len(fresh_jobs), now),
        )
        run_id = int(cur.lastrowid)
        for job in fresh_jobs:
            conn.execute(
                """
                INSERT OR IGNORE INTO jobs
                (run_id, title, company, description, url, source, posted_date)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    job.title,
                    job.company,
                    job.description,
                    job.url,
                    job.source,
                    job.posted_date,
                ),
            )
        conn.commit()
        return run_id


def list_recent_runs(limit: int = 10) -> list[dict]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, run_date, profile_path, scraped_count, filtered_count, fresh_count, created_at
            FROM runs
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def jobs_for_run(run_id: int) -> list[Job]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT title, company, description, url, source, posted_date
            FROM jobs
            WHERE run_id = ?
            ORDER BY source, company, title
            """,
            (run_id,),
        ).fetchall()
    return [Job(**dict(r)) for r in rows]


def export_run_json(run_id: int, path: str | Path) -> Path:
    payload = {
        "run_id": run_id,
        "jobs": [j.model_dump() for j in jobs_for_run(run_id)],
    }
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return out
