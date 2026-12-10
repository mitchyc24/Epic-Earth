"""Checks the sphere maths against a synthetic globe whose truth is known."""

import numpy as np
import pytest

from epic_earth.geometry import (
    Disk,
    OutputGrid,
    SourceImage,
    detect_disk,
    plan_frames,
    render_frame,
    unwrap_longitudes,
    view_basis,
)

SIZE = 256
RADIUS = 100.0


def texture_color(lat, lon):
    """A smooth, colourful, non-symmetric pattern painted on the globe."""
    la, lo = np.radians(lat), np.radians(lon)
    r = 128 + 100 * np.sin(3 * lo) * np.cos(la)
    g = 128 + 100 * np.sin(2 * la + lo)
    b = 128 + 100 * np.cos(5 * lo + 2 * la)
    return np.stack([r, g, b], axis=-1)


def render_truth(lat0, lon0, size=SIZE, radius=RADIUS, cx=None, cy=None):
    """Draw the textured globe as seen from (lat0, lon0), directly."""
    cx = (size - 1) / 2 if cx is None else cx
    cy = (size - 1) / 2 if cy is None else cy
    xs, ys = np.meshgrid((np.arange(size) - cx) / radius, -(np.arange(size) - cy) / radius)
    inside = xs ** 2 + ys ** 2 < 1
    z = np.sqrt(np.clip(1 - xs ** 2 - ys ** 2, 0, None))
    p = np.stack([xs, ys, z], -1) @ view_basis(lat0, lon0)  # screen -> Earth-fixed
    lat = np.degrees(np.arcsin(np.clip(p[..., 2], -1, 1)))
    lon = np.degrees(np.arctan2(p[..., 1], p[..., 0]))
    img = np.where(inside[..., None], texture_color(lat, lon), 0)
    return np.clip(img, 0, 255).astype(np.uint8), inside


def interior(size=SIZE, radius=RADIUS, frac=0.9):
    c = (size - 1) / 2
    yy, xx = np.mgrid[:size, :size]
    return np.hypot(xx - c, yy - c) < frac * radius


def make_source(lat, lon, t, **kw):
    img, _ = render_truth(lat, lon, **kw)
    return SourceImage(time=t, lat=lat, lon=lon, disk=detect_disk(img), pixels=img)


def test_view_basis_is_rotation():
    m = view_basis(23.0, -71.0)
    assert np.allclose(m @ m.T, np.eye(3), atol=1e-12)
    assert np.isclose(np.linalg.det(m), 1.0)


def test_detect_disk_finds_offset_disk():
    img, _ = render_truth(10, 20, cx=140.0, cy=120.0, radius=90.0)
    d = detect_disk(img)
    assert abs(d.cx - 140) < 1 and abs(d.cy - 120) < 1 and abs(d.radius - 90) < 1.5


def test_reprojects_a_photo_onto_itself():
    src = make_source(15, 40, 0)
    grid = OutputGrid(SIZE, RADIUS)
    out = render_frame(grid, 15, 40, [(src, 1.0)])
    err = np.abs(out.astype(int) - src.pixels.astype(int))[interior()].mean()
    assert err < 1.0


@pytest.mark.parametrize("weight", [0.25, 0.5, 0.75])
def test_in_between_frame_matches_truth(weight):
    """With a static globe, a frame between two photos 16 degrees apart
    should match a direct render of the in-between view."""
    a = make_source(20, 150, 0)
    b = make_source(21, 134, 3600)
    lat = 20 + weight
    lon = 150 - 16 * weight
    grid = OutputGrid(SIZE, RADIUS)
    out = render_frame(grid, lat, lon, [(a, 1 - weight), (b, weight)])
    truth, _ = render_truth(lat, lon)
    err = np.abs(out.astype(int) - truth.astype(int))[interior()].mean()
    assert err < 2.0, err


def test_output_can_be_resized():
    """A 2x larger canvas samples the same globe."""
    src = make_source(0, 0, 0)
    grid = OutputGrid(SIZE * 2, RADIUS * 2)
    out = render_frame(grid, 0, 0, [(src, 1.0)])
    truth, _ = render_truth(0, 0, size=SIZE * 2, radius=RADIUS * 2)
    err = np.abs(out.astype(int) - truth.astype(int))[interior(SIZE * 2, RADIUS * 2)].mean()
    assert err < 3.0, err


def test_unwrap_longitudes_crosses_dateline():
    assert np.allclose(unwrap_longitudes([-170, 175, 160]), [-170, -185, -200])


def test_plan_frames_spans_the_day():
    srcs = [SourceImage(time=t, lat=0, lon=-15 * i, disk=Disk(0, 0, 1)) for i, t in enumerate([0, 3600, 9000])]
    plans = plan_frames(srcs, 91)
    assert len(plans) == 91
    assert plans[0].time == 0 and plans[-1].time == 9000
    assert plans[0].before == 0 and plans[0].weight_after == 0
    assert plans[-1].after == 2 and plans[-1].weight_after == 1
    times = [p.time for p in plans]
    assert all(t2 > t1 for t1, t2 in zip(times, times[1:]))
    # Viewpoint moves steadily west between photos.
    lons = [p.view_lon for p in plans]
    assert all(l2 < l1 for l1, l2 in zip(lons, lons[1:]))


def test_plan_frames_needs_two_photos():
    with pytest.raises(ValueError):
        plan_frames([SourceImage(time=0, lat=0, lon=0, disk=Disk(0, 0, 1))], 10)
