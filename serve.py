"""
WebSocket + HTTP entry: stream scrape events as they are produced (see ``iter_scrape_events``).
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

logger = logging.getLogger(__name__)

app = FastAPI(title="CareerMonk", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ALLOW_ORIGINS", "*").split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _next_event(it: Any) -> dict[str, Any] | None:
    try:
        return next(it)
    except StopIteration:
        return None


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.websocket("/ws/scrape")
async def ws_scrape(websocket: WebSocket) -> None:
    await websocket.accept()
    profile_path = (
        websocket.query_params.get("profile_path")
        or os.getenv("CANDIDATE_PROFILE_PATH")
        or "candidate_profile.md"
    )
    from scraper import iter_scrape_events

    it = iter_scrape_events(profile_path=profile_path)
    try:
        while True:
            ev = await asyncio.to_thread(_next_event, it)
            if ev is None:
                break
            await websocket.send_json(ev)
    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
    except Exception as e:
        logger.exception("WebSocket scrape error")
        try:
            await websocket.send_json({"type": "error", "message": str(e)})
        except Exception:
            pass
        raise
