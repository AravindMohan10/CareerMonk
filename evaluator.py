from __future__ import annotations

import json
import os
import re

from anthropic import Anthropic

from models import EvaluationScore, Job


def _strip_json_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?\s*", "", t, count=1, flags=re.I)
        t = re.sub(r"\s*```\s*$", "", t, count=1)
    return t.strip()


class BatchEvaluatorAgent:
    def __init__(self, profile_path: str = "candidate_profile.md"):
        key = os.getenv("ANTHROPIC_API_KEY")
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        self.client = Anthropic(api_key=key)

        with open(profile_path, "r", encoding="utf-8") as f:
            self.candidate_profile = f.read()

    def evaluate_batch(self, jobs: list[Job]) -> list[EvaluationScore]:
        if not jobs:
            return []

        jobs_text = "\n".join(
            [
                f"{i + 1}. {j.company} - {j.title}\n{j.description[:500]}"
                for i, j in enumerate(jobs)
            ]
        )

        response = self.client.messages.create(
            model=os.getenv("ANTHROPIC_EVAL_MODEL", "claude-sonnet-4-20250514"),
            max_tokens=4000,
            system=[
                {
                    "type": "text",
                    "text": (
                        "You are a job fit evaluator.\n\n"
                        f"Candidate Profile:\n{self.candidate_profile}"
                    ),
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[
                {
                    "role": "user",
                    "content": f"""Evaluate these jobs for fit:

{jobs_text}

For EACH job, respond with JSON only:
[
  {{
    "company": "name",
    "category": "Strong Fit|Fit|Stretch|Avoid",
    "score": 85,
    "tech_match": "Excellent|Good|Partial|Missing",
    "stage_match": "Perfect|Good|Suboptimal",
    "ownership_level": "High|Medium|Low",
    "reasons": ["reason1"],
    "red_flags": ["flag1"],
    "next_action": "Apply now|Apply with care|Skip"
  }}
]""",
                }
            ],
        )

        raw = (response.content[0].text or "").strip()
        data = json.loads(_strip_json_fence(raw))
        return [EvaluationScore(**item) for item in data]
