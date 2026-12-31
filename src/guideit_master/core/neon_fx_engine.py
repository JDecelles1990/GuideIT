"""Pure-Python state math for Chromodynamic Backdrop Click Ripples and IridescentGlassMenu FX.

Zero PySide6 and zero sqlite3 dependencies so animation math, deduplication,
and dirty-rect bounding boxes are deterministically unit-testable.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
from typing import Literal

RippleKind = Literal["left", "right", "double"]
MenuFxTheme = Literal["dark", "light"]

MAX_ACTIVE_RIPPLES = 12

_RIPPLE_PRESETS: dict[RippleKind, tuple[int, float, int]] = {
    # (duration_ms, max_radius, ring_count)
    "left": (520, 92.0, 3),
    "right": (420, 68.0, 2),
    "double": (640, 124.0, 4),
}


@dataclass(frozen=True, slots=True)
class RippleWave:
    """Single expanding chromatic ripple wave anchored at (cx, cy)."""

    cx: float
    cy: float
    kind: RippleKind
    created_ms: int
    duration_ms: int
    max_radius: float
    ring_count: int

    def progress(self, now_ms: int) -> float:
        """Return normalized animation progress in [0.0, 1.0]."""
        if self.duration_ms <= 0:
            return 1.0
        elapsed = now_ms - self.created_ms
        return max(0.0, min(1.0, elapsed / self.duration_ms))

    def is_expired(self, now_ms: int) -> bool:
        return (now_ms - self.created_ms) >= self.duration_ms


def make_ripple_wave(cx: float, cy: float, kind: RippleKind, now_ms: int) -> RippleWave:
    duration_ms, max_radius, ring_count = _RIPPLE_PRESETS[kind]
    return RippleWave(
        cx=float(cx),
        cy=float(cy),
        kind=kind,
        created_ms=int(now_ms),
        duration_ms=duration_ms,
        max_radius=max_radius,
        ring_count=ring_count,
    )


def prune_expired_ripples(
    ripples: Sequence[RippleWave],
    now_ms: int,
) -> list[RippleWave]:
    """Drop all ripple waves whose elapsed time reached duration_ms."""
    return [r for r in ripples if not r.is_expired(now_ms)]


def append_or_upgrade_ripple(
    ripples: list[RippleWave],
    cx: float,
    cy: float,
    kind: RippleKind,
    now_ms: int,
    *,
    dedup_ms: int = 280,
    dedup_px: float = 16.0,
) -> list[RippleWave]:
    """Append a ripple, upgrading rapid double-clicks into a single 'double' ice-prism burst."""
    active = prune_expired_ripples(ripples, now_ms)

    if kind == "double":
        # Upgrade matching recent left click instead of stacking overlapping rings.
        for idx in range(len(active) - 1, -1, -1):
            wave = active[idx]
            if wave.kind == "left":
                dt = now_ms - wave.created_ms
                dist = math.hypot(cx - wave.cx, cy - wave.cy)
                if 0 <= dt <= dedup_ms and dist <= dedup_px:
                    active[idx] = make_ripple_wave(cx, cy, "double", now_ms)
                    return active[-MAX_ACTIVE_RIPPLES:]
    elif kind == "left":
        # Ignore duplicate left-clicks fired within the same frame/spot.
        for idx in range(len(active) - 1, -1, -1):
            wave = active[idx]
            if wave.kind == "left":
                dt = now_ms - wave.created_ms
                dist = math.hypot(cx - wave.cx, cy - wave.cy)
                if 0 <= dt <= 24 and dist <= 4.0:
                    return active

    active.append(make_ripple_wave(cx, cy, kind, now_ms))
    if len(active) > MAX_ACTIVE_RIPPLES:
        active = active[-MAX_ACTIVE_RIPPLES:]
    return active


def compute_ripple_dirty_rect(
    ripple: RippleWave,
    margin: int = 12,
) -> tuple[int, int, int, int]:
    """Return positive integer bounding box (x, y, width, height) for dirty-rect repaint."""
    pad = max(0, int(margin))
    extent = max(1.0, float(ripple.max_radius)) + pad
    x = int(math.floor(ripple.cx - extent))
    y = int(math.floor(ripple.cy - extent))
    side = max(1, int(math.ceil(extent * 2.0)))
    return x, y, side, side


@dataclass
class GlassMenuFxState:
    """Deterministic phase & aurora orb math for IridescentGlassMenu (with theme hook)."""

    phase: float = 0.0
    theme: MenuFxTheme = "dark"

    def advance(self, dt_ms: float) -> float:
        """Advance angular phase in degrees (wraps cleanly at 360.0)."""
        dt = max(0.0, float(dt_ms))
        self.phase = (self.phase + dt * 0.072) % 360.0
        return self.phase

    def orb_positions(self) -> tuple[tuple[float, float], tuple[float, float]]:
        """Return normalized (x, y) centers for two subtle drifting aurora orbs."""
        rad = math.radians(self.phase)
        orb_a = (0.28 + 0.20 * math.sin(rad), 0.24 + 0.14 * math.cos(rad * 0.8))
        orb_b = (0.72 + 0.18 * math.cos(rad * 0.9), 0.76 + 0.14 * math.sin(rad * 0.7))
        return orb_a, orb_b
