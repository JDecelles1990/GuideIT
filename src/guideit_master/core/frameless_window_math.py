"""Pure-Python frameless window edge hit-testing and screen bounds clamping."""

from __future__ import annotations

from typing import Literal

ResizeEdge = Literal[
    "none",
    "left",
    "right",
    "top",
    "bottom",
    "top_left",
    "top_right",
    "bottom_left",
    "bottom_right",
]

VALID_RESIZE_EDGES: tuple[ResizeEdge, ...] = (
    "none",
    "left",
    "right",
    "top",
    "bottom",
    "top_left",
    "top_right",
    "bottom_left",
    "bottom_right",
)


def hit_test_resize_edge(
    x: int,
    y: int,
    width: int,
    height: int,
    margin: int = 6,
    *,
    is_maximized: bool = False,
) -> ResizeEdge:
    """Return the 8-direction resize edge/corner for a local point inside a frameless window."""
    if is_maximized or width <= 0 or height <= 0 or margin <= 0:
        return "none"
    if x < 0 or y < 0 or x >= width or y >= height:
        return "none"

    left = x < margin
    right = (not left) and x >= width - margin
    top = y < margin
    bottom = (not top) and y >= height - margin

    if top and left:
        return "top_left"
    if top and right:
        return "top_right"
    if bottom and left:
        return "bottom_left"
    if bottom and right:
        return "bottom_right"
    if left:
        return "left"
    if right:
        return "right"
    if top:
        return "top"
    if bottom:
        return "bottom"
    return "none"


def clamp_window_rect_to_bounds(
    x: int,
    y: int,
    w: int,
    h: int,
    avail_x: int,
    avail_y: int,
    avail_w: int,
    avail_h: int,
    *,
    min_w: int = 760,
    min_h: int = 500,
) -> tuple[int, int, int, int]:
    """Clamp a window rectangle strictly inside available screen bounds respecting minimums."""
    if avail_w <= 0 or avail_h <= 0:
        return (int(x), int(y), max(int(w), min_w), max(int(h), min_h))

    eff_min_w = min(int(min_w), int(avail_w))
    eff_min_h = min(int(min_h), int(avail_h))
    clamped_w = max(eff_min_w, min(int(w), int(avail_w)))
    clamped_h = max(eff_min_h, min(int(h), int(avail_h)))
    clamped_x = max(int(avail_x), min(int(x), int(avail_x) + int(avail_w) - clamped_w))
    clamped_y = max(int(avail_y), min(int(y), int(avail_y) + int(avail_h) - clamped_h))
    return (clamped_x, clamped_y, clamped_w, clamped_h)
