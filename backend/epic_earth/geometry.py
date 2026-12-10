"""Sphere geometry for re-projecting EPIC photos to any moment of the day.

DSCOVR sits about 1.5 million km from Earth, so the Earth's disk is
seen almost exactly in orthographic projection: the visible cap differs
from a full hemisphere by less than 0.3 degrees. Each EPIC "natural"
image is north-up and centred on the sub-satellite point, which NASA
publishes as ``centroid_coordinates``.

Screen coordinates used throughout:
    x: to the right (east at the disk centre), in Earth radii
    y: up (north at the disk centre), in Earth radii
    z: towards the viewer; z > 0 means the point is on the visible side
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


def view_basis(lat_deg: float, lon_deg: float) -> np.ndarray:
    """Rows are the east, north and forward unit vectors (Earth-fixed frame)
    of an orthographic view centred on (lat, lon).

    Multiplying an Earth-fixed unit vector by this matrix gives its screen
    coordinates (x, y, z) in that view.
    """
    lat = np.radians(lat_deg)
    lon = np.radians(lon_deg)
    sl, cl = np.sin(lat), np.cos(lat)
    so, co = np.sin(lon), np.cos(lon)
    east = [-so, co, 0.0]
    north = [-sl * co, -sl * so, cl]
    forward = [cl * co, cl * so, sl]
    return np.array([east, north, forward], dtype=np.float64)


def view_to_view(src_lat: float, src_lon: float, dst_lat: float, dst_lon: float) -> np.ndarray:
    """Matrix taking screen coordinates in the source view to the destination view."""
    return view_basis(dst_lat, dst_lon) @ view_basis(src_lat, src_lon).T


@dataclass(frozen=True)
class Disk:
    """Where the Earth sits in an image, in pixels."""

    cx: float
    cy: float
    radius: float


def detect_disk(rgb: np.ndarray, threshold: int = 24) -> Disk:
    """Find the Earth's disk in an EPIC image from its bright pixels.

    The centre is the centroid of the lit area and the radius comes from its
    area, both of which are robust to the dimmer limb and to stray pixels.
    """
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    mask = (gray > threshold).astype(np.uint8)
    # Remove isolated specks (hot pixels, compression noise) before measuring.
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    m = cv2.moments(mask, binaryImage=True)
    if m["m00"] < 1000:
        raise ValueError("no Earth disk found in image")
    cx = m["m10"] / m["m00"]
    cy = m["m01"] / m["m00"]
    radius = float(np.sqrt(m["m00"] / np.pi))
    return Disk(cx=cx, cy=cy, radius=radius)


@dataclass
class SourceImage:
    """One EPIC photo plus where it was taken from."""

    time: float  # seconds (any consistent epoch)
    lat: float  # sub-satellite latitude, degrees
    lon: float  # sub-satellite longitude, degrees, unwrapped to be continuous over the day
    disk: Disk
    pixels: np.ndarray | None = None  # HxWx3 uint8, loaded lazily


class OutputGrid:
    """Precomputed screen coordinates of every output pixel.

    The output disk has a fixed size and position for the whole video, so
    this is computed once and reused for every frame.
    """

    def __init__(self, size: int, disk_radius: float):
        self.size = size
        self.radius = disk_radius
        c = (size - 1) / 2.0
        coords = (np.arange(size, dtype=np.float32) - c) / np.float32(disk_radius)
        xs, ys = np.meshgrid(coords, -coords)  # y up
        rho2 = xs * xs + ys * ys
        # Anti-aliased disk edge, about one output pixel wide.
        rho = np.sqrt(rho2)
        self.alpha = np.clip((1.0 - rho) * disk_radius + 0.5, 0.0, 1.0).astype(np.float32)
        inside = self.alpha > 0
        # Pixels on the anti-aliased rim are mapped as if they were on the limb.
        scale = np.where(rho > 1.0, 1.0 / np.maximum(rho, 1e-6), 1.0).astype(np.float32)
        x = xs * scale
        y = ys * scale
        z = np.sqrt(np.clip(1.0 - x * x - y * y, 0.0, None))
        self.rows, self.cols = np.nonzero(inside)
        self.xyz = np.stack([x[inside], y[inside], z[inside]]).astype(np.float32)  # 3 x N
        self.alpha_in = self.alpha[inside][:, None]
        self.fold_width = 4096


def _fold(values: np.ndarray, width: int) -> np.ndarray:
    """Reshape a 1-D coordinate list into rows of ``width`` for cv2.remap,
    which only takes 2-D maps narrower than 32767. Padding samples land
    off-image and are discarded."""
    n = values.shape[0]
    rows = -(-n // width)
    out = np.full(rows * width, -10.0, dtype=np.float32)
    out[:n] = values
    return out.reshape(rows, width)


def _limb_weight(z: np.ndarray) -> np.ndarray:
    """How much to trust a source pixel given how obliquely it sees the surface.

    Near the limb a source image is foreshortened and dim, so a view that
    sees the same point face-on should dominate. Points behind the limb get
    zero weight.
    """
    t = np.clip(z / 0.25, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def render_frame(
    grid: OutputGrid,
    view_lat: float,
    view_lon: float,
    sources: list[tuple[SourceImage, float]],
) -> np.ndarray:
    """Render the Earth as seen from (view_lat, view_lon).

    ``sources`` lists the photos to blend with their time weights (which
    should sum to 1). Each output pixel is traced back to a point on the
    globe, that point is looked up in every source photo that can see it,
    and the samples are blended by time weight times limb weight.
    """
    n = grid.xyz.shape[1]
    acc = np.zeros((n, 3), dtype=np.float32)
    wsum = np.zeros((n, 1), dtype=np.float32)
    for src, tw in sources:
        if tw <= 0:
            continue
        m = view_to_view(view_lat, view_lon, src.lat, src.lon).astype(np.float32)
        sx, sy, sz = m @ grid.xyz
        d = src.disk
        map_x = _fold(d.cx + sx * d.radius, grid.fold_width)
        map_y = _fold(d.cy - sy * d.radius, grid.fold_width)
        sample = cv2.remap(
            src.pixels,
            map_x,
            map_y,
            interpolation=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=0,
        ).reshape(-1, 3)[:n].astype(np.float32)
        w = (np.float32(tw) * _limb_weight(sz))[:, None].astype(np.float32)
        acc += sample * w
        wsum += w
    # Where no source sees a point well (only possible right at the limb),
    # fall back to black; the edge alpha makes this invisible in practice.
    color = np.where(wsum > 1e-6, acc / np.maximum(wsum, 1e-6), 0.0)
    color *= grid.alpha_in
    out = np.zeros((grid.size, grid.size, 3), dtype=np.uint8)
    out[grid.rows, grid.cols] = np.clip(color + 0.5, 0, 255).astype(np.uint8)
    return out


def unwrap_longitudes(lons: list[float]) -> list[float]:
    """Make a sequence of longitudes continuous (no jump at +/-180)."""
    return list(np.degrees(np.unwrap(np.radians(np.asarray(lons, dtype=np.float64)))))


@dataclass(frozen=True)
class FramePlan:
    """What to render for one output frame."""

    index: int
    time: float
    view_lat: float
    view_lon: float
    before: int  # index of the source photo at or before this time
    after: int  # index of the source photo after this time
    weight_after: float  # 0 -> all "before", 1 -> all "after"


def plan_frames(sources: list[SourceImage], frame_count: int) -> list[FramePlan]:
    """Spread ``frame_count`` frames evenly in time from the first photo to the last.

    The viewpoint follows the satellite's sub-point, interpolated linearly
    between photos, so the result looks like EPIC itself filmed the day.
    """
    if len(sources) < 2:
        raise ValueError("need at least two photos to interpolate")
    times = np.array([s.time for s in sources], dtype=np.float64)
    lats = np.array([s.lat for s in sources], dtype=np.float64)
    lons = np.array([s.lon for s in sources], dtype=np.float64)
    frame_times = np.linspace(times[0], times[-1], frame_count)
    plans = []
    for i, t in enumerate(frame_times):
        k = int(np.searchsorted(times, t, side="right") - 1)
        k = min(max(k, 0), len(sources) - 2)
        span = times[k + 1] - times[k]
        w = float(np.clip((t - times[k]) / span, 0.0, 1.0)) if span > 0 else 0.0
        plans.append(
            FramePlan(
                index=i,
                time=float(t),
                view_lat=float(np.interp(t, times, lats)),
                view_lon=float(np.interp(t, times, lons)),
                before=k,
                after=k + 1,
                weight_after=w,
            )
        )
    return plans
