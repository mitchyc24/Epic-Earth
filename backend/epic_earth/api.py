"""HTTP API for the website.

GET  /api/health
GET  /api/dates               dates NASA has photos for (newest first)
GET  /api/days/{date}         render status and video links for a day
POST /api/days/{date}/render  start rendering a day (no-op if already done/queued)
GET  /media/...               the videos, when stored locally
GET  /nasa/...                relay to NASA's EPIC service for the live player
                              (natural-colour date lists and photos only)
"""

from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from datetime import date

import httpx
from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import db
from .config import Settings, get_settings
from .epic_client import EpicClient
from .storage import LocalStorage, Storage, make_storage
from .worker import Worker

log = logging.getLogger(__name__)


# Paths the /nasa/ relay passes through, and how long browsers may cache them.
RELAY_PATHS = [
    (re.compile(r"api/natural/all"), 3600),
    (re.compile(r"api/natural/date/\d{4}-\d{2}-\d{2}"), 3600),
    (re.compile(r"archive/natural/\d{4}/\d{2}/\d{2}/(jpg|png)/epic_1b_\d{14}\.(jpg|png)"), 31536000),
]


def create_app(settings: Settings | None = None, client: EpicClient | None = None,
               storage: Storage | None = None, worker_render_fn=None,
               relay_transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    settings = settings or get_settings()
    client = client or EpicClient(settings.epic_base_url)
    storage = storage or make_storage(settings)
    database = db.Database(settings.database_url)
    worker = Worker(settings, database, storage, client,
                    **({"render_fn": worker_render_fn} if worker_render_fn else {}))

    relay = {"http": None}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        relay["http"] = httpx.AsyncClient(timeout=60, follow_redirects=True, transport=relay_transport,
                                          headers={"User-Agent": "epic-earth-relay/1.0"})
        if settings.run_worker:
            worker.start()
        yield
        worker.stop()
        await relay["http"].aclose()

    app = FastAPI(title="Epic Earth", version="1.0", lifespan=lifespan)
    app.state.settings, app.state.db, app.state.worker = settings, database, worker
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    async def available_dates() -> list[date]:
        try:
            return await run_in_threadpool(client.available_dates)
        except httpx.HTTPError as exc:
            log.warning("EPIC date list unavailable: %s", exc)
            raise HTTPException(503, "NASA's EPIC service is not responding; try again shortly")

    async def check_date(day: date) -> None:
        if day not in set(await available_dates()):
            raise HTTPException(404, f"NASA has no natural-colour photos for {day.isoformat()}")

    def describe(day: date, row: db.Render | None) -> dict:
        out = {"date": day.isoformat(), "status": "not_started", "progress": 0.0,
               "video": None, "web_video": None, "gif": None, "error": None,
               "frames": settings.frame_count, "fps": settings.fps,
               "duration_seconds": settings.duration_seconds}
        if row is None:
            return out
        out.update(status=row.status, progress=row.progress, error=row.error, image_count=row.image_count)
        if row.status == db.QUEUED:
            out["queue_position"] = database.queue_position(row)
        if row.status == db.DONE:
            out["video"] = {"url": storage.url(row.video_key), "bytes": row.video_bytes,
                            "size": settings.video_size}
            out["web_video"] = {"url": storage.url(row.web_video_key), "bytes": row.web_video_bytes,
                                "size": settings.web_video_size}
            out["gif"] = {"url": storage.url(row.gif_key), "bytes": row.gif_bytes, "size": settings.gif_size}
            out["first_image_at"] = row.first_image_at.isoformat() + "Z" if row.first_image_at else None
            out["last_image_at"] = row.last_image_at.isoformat() + "Z" if row.last_image_at else None
        return out

    @app.get("/api/health")
    async def health():
        return {"ok": True, "render_key": settings.render_key}

    @app.get("/api/dates")
    async def dates():
        ds = await available_dates()
        return {
            "latest": ds[0].isoformat() if ds else None,
            "earliest": ds[-1].isoformat() if ds else None,
            "dates": [d.isoformat() for d in ds],
        }

    @app.get("/api/days/{day}")
    async def get_day(day: date):
        row = await run_in_threadpool(database.get, day, settings.render_key)
        if row is None:
            await check_date(day)
        return describe(day, row)

    @app.post("/api/days/{day}/render")
    async def render(day: date):
        row = await run_in_threadpool(database.get, day, settings.render_key)
        if row is None or row.status == db.FAILED:
            await check_date(day)
            if await run_in_threadpool(database.queued_count) >= settings.max_queued_jobs:
                raise HTTPException(429, "The render queue is full; please try again in a few minutes")
            row, _ = await run_in_threadpool(database.enqueue, day, settings.render_key)
            worker.notify()
        return describe(day, row)

    @app.get("/nasa/{path:path}")
    async def nasa_relay(path: str):
        """Pass NASA's EPIC data through, so browsers may read the photos'
        pixels (NASA's image server sends no CORS headers). Only the paths
        the live player needs are allowed."""
        cache = None
        for pattern, max_age in RELAY_PATHS:
            if pattern.fullmatch(path):
                cache = max_age
                break
        if cache is None:
            raise HTTPException(404, "Not a relayed path")
        try:
            r = await relay["http"].get(f"{settings.epic_base_url}/{path}")
        except httpx.HTTPError:
            raise HTTPException(502, "NASA's EPIC service is not responding")
        if r.status_code != 200:
            raise HTTPException(r.status_code if r.status_code == 404 else 502, "NASA returned an error")
        return Response(
            content=r.content,
            media_type=r.headers.get("content-type", "application/octet-stream"),
            headers={"Cache-Control": f"public, max-age={cache}"},
        )

    if isinstance(storage, LocalStorage):
        app.mount("/media", StaticFiles(directory=storage.root), name="media")

    return app


def _app_from_env() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return create_app()
