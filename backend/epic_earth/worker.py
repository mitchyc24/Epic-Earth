"""Background worker: takes queued days from the database and renders them."""

from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import time
from pathlib import Path

from . import db
from .config import Settings
from .epic_client import EpicClient
from .renderer import NotEnoughImages, RenderOutput, render_day
from .storage import Storage

log = logging.getLogger(__name__)


def media_keys(day, render_key: str) -> dict[str, str]:
    base = f"{render_key}/{day:%Y/%m/%d}"
    return {
        "video": f"{base}/epic-earth-{day.isoformat()}-full.mp4",
        "web_video": f"{base}/epic-earth-{day.isoformat()}.mp4",
        "gif": f"{base}/epic-earth-{day.isoformat()}.gif",
    }


class Worker:
    def __init__(self, settings: Settings, database: db.Database, storage: Storage, client: EpicClient,
                 render_fn=render_day):
        self.settings = settings
        self.db = database
        self.storage = storage
        self.client = client
        self.render_fn = render_fn
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        for i in range(max(1, self.settings.worker_concurrency)):
            t = threading.Thread(target=self._loop, name=f"render-worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(timeout)

    def notify(self) -> None:
        """Something was queued; check now rather than at the next poll."""
        self._wake.set()

    def _loop(self) -> None:
        last_sweep = 0.0
        while not self._stop.is_set():
            if time.monotonic() - last_sweep > 60:
                n = self.db.requeue_stale()
                if n:
                    log.info("re-queued %d interrupted render(s)", n)
                last_sweep = time.monotonic()
            job = self.db.claim_next()
            if job is None:
                self._wake.wait(timeout=5.0)
                self._wake.clear()
                continue
            self.run_job(job)

    def run_job(self, job: db.Render) -> None:
        s = self.settings
        log.info("rendering %s (%s)", job.day, job.render_key)
        last = {"at": 0.0, "stage": None}

        def progress(stage: str, fraction: float) -> None:
            now = time.monotonic()
            # Don't hammer the database, but always record a change of stage.
            if now - last["at"] > 1.0 or stage != last["stage"]:
                self.db.update(job.id, status=stage, progress=round(min(fraction, 0.999), 4))
                last.update(at=now, stage=stage)

        workdir = Path(tempfile.mkdtemp(prefix=f"epic-{job.day}-", dir=s.data_dir))
        try:
            out: RenderOutput = self.render_fn(job.day, self.client, s, workdir, progress)
            keys = media_keys(job.day, job.render_key)
            self.storage.put(out.video_path, keys["video"], "video/mp4")
            self.storage.put(out.web_video_path, keys["web_video"], "video/mp4")
            self.storage.put(out.gif_path, keys["gif"], "image/gif")
            self.db.update(
                job.id,
                status=db.DONE,
                progress=1.0,
                error=None,
                image_count=out.image_count,
                first_image_at=out.first_image_at.replace(tzinfo=None),
                last_image_at=out.last_image_at.replace(tzinfo=None),
                video_key=keys["video"],
                video_bytes=out.video_path.stat().st_size,
                web_video_key=keys["web_video"],
                web_video_bytes=out.web_video_path.stat().st_size,
                gif_key=keys["gif"],
                gif_bytes=out.gif_path.stat().st_size,
                finished_at=db.utcnow(),
            )
            log.info("finished %s", job.day)
        except NotEnoughImages as exc:
            self.db.update(job.id, status=db.FAILED, error=str(exc), finished_at=db.utcnow())
        except Exception as exc:  # keep the worker alive whatever happens
            log.exception("render of %s failed", job.day)
            self.db.update(job.id, status=db.FAILED, error=f"{type(exc).__name__}: {exc}"[:2000],
                           finished_at=db.utcnow())
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
