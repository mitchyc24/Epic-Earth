"""Turn one day of EPIC photos into a smooth video and a GIF."""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image

from .config import Settings
from .epic_client import EpicClient, EpicImageMeta
from .geometry import OutputGrid, SourceImage, detect_disk, plan_frames, render_frame, unwrap_longitudes

log = logging.getLogger(__name__)

# progress(stage, fraction_of_whole_job)
ProgressFn = Callable[[str, float], None]

# Share of the progress bar given to each stage.
DOWNLOAD_SHARE = 0.10
RENDER_SHARE = 0.85  # frames are encoded while they render
GIF_SHARE = 0.05


class NotEnoughImages(Exception):
    pass


@dataclass
class RenderOutput:
    video_path: Path
    web_video_path: Path
    gif_path: Path
    image_count: int
    first_image_at: datetime
    last_image_at: datetime


class _ImageCache:
    """Decodes source photos on demand and forgets the ones playback has
    passed, so only a handful of 2048 px images are in memory at once."""

    def __init__(self, paths: list[Path]):
        self.paths = paths
        self._loaded: dict[int, np.ndarray] = {}
        self._lock = threading.Lock()

    def get(self, i: int) -> np.ndarray:
        with self._lock:
            px = self._loaded.get(i)
            if px is None:
                px = np.asarray(Image.open(self.paths[i]).convert("RGB"))
                self._loaded[i] = px
            return px

    def release_before(self, i: int) -> None:
        with self._lock:
            for k in [k for k in self._loaded if k < i]:
                del self._loaded[k]


def _download(client: EpicClient, metas: list[EpicImageMeta], workdir: Path, progress: ProgressFn,
              threads: int = 4) -> list[tuple[Path, object]]:
    """Fetch every photo, saving the PNG and measuring its Earth disk."""
    done = 0
    lock = threading.Lock()

    def fetch(meta: EpicImageMeta):
        nonlocal done
        pixels = client.download_image(meta)
        disk = detect_disk(pixels)
        path = workdir / f"{meta.image}.png"
        # Store uncompressed-ish PNG; decode cost is small next to rendering.
        Image.fromarray(pixels).save(path, compress_level=1)
        with lock:
            done += 1
            progress("downloading", DOWNLOAD_SHARE * done / len(metas))
        return path, disk

    with ThreadPoolExecutor(threads) as pool:
        return list(pool.map(fetch, metas))


def _ffmpeg_video_cmd(s: Settings, size: int, video_path: Path, web_path: Path) -> list[str]:
    web = s.web_video_size
    x264 = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", s.video_preset, "-movflags", "+faststart"]
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size}x{size}", "-r", str(s.fps), "-i", "pipe:0",
        "-filter_complex", f"[0:v]split=2[full][w];[w]scale={web}:{web}:flags=lanczos[web]",
        "-map", "[full]", *x264, "-crf", str(s.video_crf), "-r", str(s.fps), str(video_path),
        "-map", "[web]", *x264, "-crf", str(s.video_crf + 3), "-r", str(s.fps), str(web_path),
    ]


def _make_gif(s: Settings, web_video: Path, gif_path: Path) -> None:
    """A shorter, smaller, faster-playing GIF made from the web video."""
    speed = s.duration_seconds / s.gif_duration_seconds
    vf = (
        f"setpts=PTS/{speed:.6f},fps={s.gif_fps},scale={s.gif_size}:{s.gif_size}:flags=lanczos,"
        "split[a][b];[a]palettegen=max_colors=256:stats_mode=full[p];"
        "[b][p]paletteuse=dither=sierra2_4a"
    )
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(web_video),
         "-filter_complex", vf, "-loop", "0", str(gif_path)],
        check=True, capture_output=True,
    )


def render_day(day: date, client: EpicClient, settings: Settings, workdir: Path,
               progress: ProgressFn = lambda stage, f: None) -> RenderOutput:
    s = settings
    workdir.mkdir(parents=True, exist_ok=True)
    metas = client.images_for(day)
    if len(metas) < s.min_images:
        raise NotEnoughImages(f"NASA has only {len(metas)} photo(s) for {day}; at least {s.min_images} are needed")

    progress("downloading", 0.0)
    downloaded = _download(client, metas, workdir, progress)
    paths = [p for p, _ in downloaded]
    t0 = metas[0].taken_at
    lons = unwrap_longitudes([m.lon for m in metas])
    sources = [
        SourceImage(time=(m.taken_at - t0).total_seconds(), lat=m.lat, lon=lon, disk=disk)
        for m, lon, (_, disk) in zip(metas, lons, downloaded)
    ]

    # Keep NASA's framing: the Earth's size relative to the frame is the
    # day's average, scaled to the output size.
    # Sampling always reads the full-size photos; only the output canvas scales.
    with Image.open(paths[0]) as first:
        source_size = first.size[0]
    scale = s.video_size / source_size
    grid = OutputGrid(s.video_size, float(np.mean([src.disk.radius for src in sources])) * scale)
    plans = plan_frames(sources, s.frame_count)
    cache = _ImageCache(paths)

    def draw(i: int) -> bytes:
        p = plans[i]
        a, b = sources[p.before], sources[p.after]
        pair = [(SourceImage(a.time, a.lat, a.lon, a.disk, cache.get(p.before)), 1.0 - p.weight_after),
                (SourceImage(b.time, b.lat, b.lon, b.disk, cache.get(p.after)), p.weight_after)]
        return render_frame(grid, p.view_lat, p.view_lon, pair).tobytes()

    video_path = workdir / "full.mp4"
    web_path = workdir / "web.mp4"
    gif_path = workdir / "preview.gif"
    stderr_path = workdir / "ffmpeg.log"

    progress("rendering", DOWNLOAD_SHARE)
    started = time.monotonic()
    with open(stderr_path, "wb") as stderr:
        proc = subprocess.Popen(_ffmpeg_video_cmd(s, s.video_size, video_path, web_path),
                                stdin=subprocess.PIPE, stderr=stderr)
        try:
            with ThreadPoolExecutor(max(1, s.render_threads)) as pool:
                window: deque = deque()
                next_submit = 0
                for i in range(len(plans)):
                    # Keep a few frames in flight; write them strictly in order.
                    while next_submit < len(plans) and len(window) < 2 * max(1, s.render_threads):
                        window.append(pool.submit(draw, next_submit))
                        next_submit += 1
                    proc.stdin.write(window.popleft().result())
                    cache.release_before(plans[i].before)
                    if i % 15 == 0 or i == len(plans) - 1:
                        progress("rendering", DOWNLOAD_SHARE + RENDER_SHARE * (i + 1) / len(plans))
            proc.stdin.close()
            code = proc.wait()
        except BaseException:
            proc.kill()
            proc.wait()
            raise
    if code != 0:
        raise RuntimeError(f"ffmpeg failed ({code}): {stderr_path.read_text(errors='replace')[-2000:]}")
    log.info("rendered %s: %d frames in %.1fs", day, len(plans), time.monotonic() - started)

    progress("encoding", DOWNLOAD_SHARE + RENDER_SHARE)
    _make_gif(s, web_path, gif_path)
    progress("encoding", 1.0)
    return RenderOutput(video_path, web_path, gif_path, len(metas), metas[0].taken_at, metas[-1].taken_at)
