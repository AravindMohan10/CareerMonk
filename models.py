# models.py
from pydantic import BaseModel
from datetime import datetime
from typing import Optional

class Job(BaseModel):
    title: str
    company: str
    description: str
    url: str
    source: str  # "greenhouse", "ashby", "lever", "yc", "hackernews"
    posted_date: str

class FilterResult(BaseModel):
    job: Job
    passes_filter: bool
    reason: Optional[str] = None

class EvaluationScore(BaseModel):
    company: str
    category: str  # "Strong Fit" / "Fit" / "Stretch" / "Avoid"
    score: int
    tech_match: str
    stage_match: str
    ownership_level: str
    reasons: list[str]
    red_flags: list[str]
    next_action: str

class Evaluation(BaseModel):
    job: Job
    evaluation: EvaluationScore