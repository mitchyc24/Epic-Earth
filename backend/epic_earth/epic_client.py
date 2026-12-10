"""Client for NASA's EPIC API (natural-colour collection).

Docs: https://epic.gsfc.nasa.gov/about/api
"""

from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone

import httpx
import numpy as np
from PIL import Image


@dataclass(frozen=True)
class EpicImageMeta:
    image: str  # file name without extension, e.g. "epic_1b_20240601004554"
    taken_at: datetime  # UTC
    lat: float  # centroid (sub-satellite point)
    lon: float

    @classmethod
    def from_api(cls, item: dict) -> "EpicImageMeta":
        c = item.get("centroid_coordinates") or item["coords"]["centroid_coordinates"]
        taken = datetime.strptime(item["date"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return cls(image=item["image"], taken_at=taken, lat=float(c["lat"]), lon=float(c["lon"]))


class EpicClient:
    def __init__(self, base_url: str = "https://epic.gsfc.nasa.gov", timeout: float = 60.0, retries: int = 4):
        self.base_url = base_url.rstrip("/")
        self.retries = retries
        self._http = httpx.Client(timeout=timeout, follow_redirects=True,
                                  headers={"User-Agent": "epic-earth-renderer/1.0"})
        self._dates_cache: tuple[float, list[date]] | None = None
        self._lock = threading.Lock()

    def _get(self, path: str) -> httpx.Response:
        url = f"{self.base_url}{path}"
        delay = 1.0
        for attempt in range(self.retries + 1):
            last = attempt == self.retries
            try:
                r = self._http.get(url)
            except httpx.TransportError:
                if last:
                    raise
            else:
                if r.status_code < 500 and r.status_code != 429:
                    r.raise_for_status()  # 4xx other than 429 is not worth retrying
                    return r
                if last:
                    r.raise_for_status()
            time.sleep(delay)
            delay *= 2
        raise RuntimeError("unreachable")

    def available_dates(self, max_age_seconds: float = 3600) -> list[date]:
        """All dates with natural-colour imagery, newest first. Cached."""
        with self._lock:
            if self._dates_cache and time.time() - self._dates_cache[0] < max_age_seconds:
                return self._dates_cache[1]
        items = self._get("/api/natural/all").json()
        dates = sorted((date.fromisoformat(i["date"]) for i in items), reverse=True)
        with self._lock:
            self._dates_cache = (time.time(), dates)
        return dates

    def images_for(self, day: date) -> list[EpicImageMeta]:
        items = self._get(f"/api/natural/date/{day.isoformat()}").json()
        metas = [EpicImageMeta.from_api(i) for i in items]
        return sorted(metas, key=lambda m: m.taken_at)

    def image_url(self, meta: EpicImageMeta) -> str:
        d = meta.taken_at
        return f"{self.base_url}/archive/natural/{d:%Y/%m/%d}/png/{meta.image}.png"

    def download_image(self, meta: EpicImageMeta) -> np.ndarray:
        data = self._get(self.image_url(meta).removeprefix(self.base_url)).content
        return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"))

    def close(self) -> None:
        self._http.close()
