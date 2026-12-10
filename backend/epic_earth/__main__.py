"""Command line.

    python -m epic_earth serve                      run the API (and worker)
    python -m epic_earth render 2024-06-01 -o out/  render one day to a folder
    python -m epic_earth worker                     run only the render worker
"""

from __future__ import annotations

import argparse
import logging
import shutil
import time
from datetime import date
from pathlib import Path

from .config import get_settings


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="epic_earth")
    sub = p.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve")
    sv.add_argument("--host", default="0.0.0.0")
    sv.add_argument("--port", type=int, default=8000)
    r = sub.add_parser("render")
    r.add_argument("day", type=date.fromisoformat)
    r.add_argument("-o", "--out", type=Path, default=Path("out"))
    r.add_argument("--frames", type=int, help="override frame count (quick tests)")
    sub.add_parser("worker")
    args = p.parse_args()

    if args.cmd == "serve":
        import uvicorn

        uvicorn.run("epic_earth.api:_app_from_env", factory=True, host=args.host, port=args.port)
    elif args.cmd == "render":
        from .epic_client import EpicClient
        from .renderer import render_day

        s = get_settings()
        if args.frames:
            s.duration_seconds = args.frames / s.fps
        work = args.out / "work"
        started = time.monotonic()
        out = render_day(args.day, EpicClient(s.epic_base_url), s, work,
                         lambda stage, f: print(f"\r{stage:12s} {f * 100:5.1f}%", end="", flush=True))
        print()
        for src in (out.video_path, out.web_video_path, out.gif_path):
            dest = args.out / f"{args.day}-{src.name}"
            shutil.move(src, dest)
            print(f"{dest}  {dest.stat().st_size / 1e6:.1f} MB")
        shutil.rmtree(work, ignore_errors=True)
        print(f"{out.image_count} photos, {time.monotonic() - started:.0f}s")
    elif args.cmd == "worker":
        from . import db
        from .epic_client import EpicClient
        from .storage import make_storage
        from .worker import Worker

        s = get_settings()
        w = Worker(s, db.Database(s.database_url), make_storage(s), EpicClient(s.epic_base_url))
        w.start()
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            w.stop()


if __name__ == "__main__":
    main()
