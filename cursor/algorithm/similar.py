"""Stroke similarity search: rank recorded strokes by their distance to a drawn one.

Candidates come resampled to n points each, shape (M, n, 2). The query is resampled to
the same n, both are normalised according to the chosen Invariance and compared with one
of the METRICS. search() returns the distances, the normalised candidates as they were
compared (turned onto the query when rotation is ignored, reversed when direction is
ignored) and the ranking.

alignment() reproduces that normalisation for the full-resolution points of a candidate.
Alignment.apply() gives them in the normalised frame the search compared in,
Alignment.onto() lays them onto the drawing where it was drawn (Result.anchor), so a plot
can stack the matches on the stroke itself.

Taken from mouse-logger-hyprland/src/mouse_logger/strokes.py.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np


def resample(pts: np.ndarray, n: int) -> np.ndarray:
    pts = np.asarray(pts, dtype=float).reshape(-1, 2)
    if len(pts) > 1:
        pts = pts[np.concatenate([[True], np.any(np.diff(pts, axis=0) != 0, axis=1)])]
    if len(pts) < 2:
        return np.repeat(pts[:1] if len(pts) else np.zeros((1, 2)), n, axis=0)
    seg = np.diff(pts, axis=0)
    s = np.concatenate([[0.0], np.cumsum(np.hypot(seg[:, 0], seg[:, 1]))])
    u = np.linspace(0.0, s[-1], n)
    return np.column_stack([np.interp(u, s, pts[:, 0]), np.interp(u, s, pts[:, 1])])


@dataclass(frozen=True)
class Invariance:
    position: bool = True
    size: bool = True
    rotation: bool = False
    direction: bool = False


def normalise(p: np.ndarray, inv: Invariance) -> np.ndarray:
    c = p.mean(axis=-2, keepdims=True)
    d = p - c
    if inv.size:
        r = np.sqrt((d * d).sum(axis=(-1, -2), keepdims=True))
        d = d / np.where(r > 0, r, 1.0)
    return d if inv.position else d + c


def rotation_angles(q: np.ndarray, c: np.ndarray) -> np.ndarray:
    """The angle that turns each candidate in c (M, n, 2) onto the query q (n, 2) in a least-squares sense."""
    qc = q - q.mean(axis=0)
    cc = c - c.mean(axis=-2, keepdims=True)
    a = (qc[:, 0] * cc[..., 0] + qc[:, 1] * cc[..., 1]).sum(axis=-1)
    b = (qc[:, 1] * cc[..., 0] - qc[:, 0] * cc[..., 1]).sum(axis=-1)
    return np.arctan2(b, a)


def rotate_onto(q: np.ndarray, c: np.ndarray) -> np.ndarray:
    th = rotation_angles(q, c)
    cm = c.mean(axis=-2, keepdims=True)
    cc = c - cm
    cos, sin = np.cos(th)[:, None], np.sin(th)[:, None]
    x, y = cc[..., 0], cc[..., 1]
    return np.stack([x * cos - y * sin, x * sin + y * cos], axis=-1) + cm


def _wrap(a: np.ndarray) -> np.ndarray:
    return (a + np.pi) % (2 * np.pi) - np.pi


def headings(p: np.ndarray) -> np.ndarray:
    d = np.diff(p, axis=-2)
    return np.arctan2(d[..., 1], d[..., 0])


def turning(p: np.ndarray) -> np.ndarray:
    return _wrap(np.diff(headings(p), axis=-1))


def _warp(cost_row: Callable[[int], np.ndarray], n: int, frechet: bool) -> np.ndarray:
    first = cost_row(0)
    k, m = first.shape
    comb = np.maximum if frechet else np.add
    prev = np.full((k + 1, m), np.inf)
    prev[0] = 0.0
    for i in range(n):
        c = first if i == 0 else cost_row(i)
        cur = np.full((k + 1, m), np.inf)
        for j in range(k):
            best = np.minimum(np.minimum(prev[j + 1], prev[j]), cur[j])
            cur[j + 1] = comb(best, c[j])
        prev = cur
    return prev[k]


def _point_cost(q: np.ndarray, c: np.ndarray) -> Callable[[int], np.ndarray]:
    return lambda i: np.sqrt(((c - q[i]) ** 2).sum(axis=-1)).T


def _angle_cost(qa: np.ndarray, ca: np.ndarray) -> Callable[[int], np.ndarray]:
    return lambda i: np.abs(_wrap(ca - qa[i])).T


def d_shape(q, c):
    return np.sqrt(((c - q) ** 2).sum(axis=(-1, -2)))


def d_dtw(q, c):
    return _warp(_point_cost(q, c), len(q), frechet=False) / len(q)


def d_frechet(q, c):
    return _warp(_point_cost(q, c), len(q), frechet=True)


def d_hausdorff(q, c, chunk: int = 256):
    out = np.empty(len(c))
    for s in range(0, len(c), chunk):
        cc = c[s : s + chunk]
        d = np.sqrt(((cc[:, None, :, :] - q[None, :, None, :]) ** 2).sum(axis=-1))
        out[s : s + chunk] = np.maximum(d.min(axis=2).max(axis=1), d.min(axis=1).max(axis=1))
    return out


def d_turning(q, c):
    return np.sqrt((_wrap(turning(c) - turning(q)) ** 2).mean(axis=-1))


def d_turning_dtw(q, c):
    qa = turning(q)
    return _warp(_angle_cost(qa, turning(c)), len(qa), frechet=False) / len(qa)


def d_heading(q, c):
    return np.sqrt((_wrap(headings(c) - headings(q)) ** 2).mean(axis=-1))


def d_heading_dtw(q, c):
    qa = headings(q)
    return _warp(_angle_cost(qa, headings(c)), len(qa), frechet=False) / len(qa)


@dataclass(frozen=True)
class Metric:
    label: str
    about: str
    fn: Callable[[np.ndarray, np.ndarray], np.ndarray]


METRICS: dict[str, Metric] = {
    "shape": Metric(
        "Shape (Procrustes)",
        "Point-wise distance between the two resampled strokes after normalisation. "
        "Fast and strict: point i must sit near point i.",
        d_shape,
    ),
    "dtw": Metric(
        "Points, DTW",
        "Dynamic time warping over the points: the two strokes may run at different "
        "speeds along the way. Mean cost along the warping path.",
        d_dtw,
    ),
    "frechet": Metric(
        "Points, Fréchet",
        "Discrete Fréchet distance: the shortest leash that lets two walkers "
        "traverse both strokes in order. Penalises the single worst deviation.",
        d_frechet,
    ),
    "hausdorff": Metric(
        "Points, Hausdorff",
        "Largest distance from any point of one stroke to the nearest point of the "
        "other. Ignores drawing order entirely.",
        d_hausdorff,
    ),
    "turning": Metric(
        "Turning angles",
        "RMS difference of the direction change at each point. Captures wiggliness; "
        "invariant to rotation by construction.",
        d_turning,
    ),
    "turning_dtw": Metric(
        "Turning angles, DTW",
        "Turning angle sequences aligned elastically, so the same bends in a different rhythm still match.",
        d_turning_dtw,
    ),
    "heading": Metric(
        "Headings",
        "RMS difference of the absolute direction of each segment. Like turning "
        "angles, but a rotated copy counts as different.",
        d_heading,
    ),
    "heading_dtw": Metric("Headings, DTW", "Heading sequences aligned elastically.", d_heading_dtw),
}


@dataclass(frozen=True)
class Anchor:
    """Where the drawing sits in its own coordinates: the centre and size the normalisation took away."""

    centre: tuple[float, float]
    scale: float


def anchor(query_pts: np.ndarray, n: int, inv: Invariance) -> Anchor:
    q = resample(query_pts, n)
    c = q.mean(axis=0)
    d = q - c
    r = float(np.sqrt((d * d).sum())) if inv.size else 1.0
    return Anchor((float(c[0]), float(c[1])), r if r > 0 else 1.0)


@dataclass
class Result:
    dist: np.ndarray
    cand: np.ndarray
    query: np.ndarray
    order: np.ndarray
    reversed: np.ndarray
    anchor: Anchor


def search(metric: str, query_pts: np.ndarray, cands: np.ndarray, inv: Invariance) -> Result:
    n = cands.shape[1]
    q = normalise(resample(query_pts, n), inv)
    c = normalise(cands, inv)
    fn = METRICS[metric].fn

    def run(cc: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        if inv.rotation:
            cc = rotate_onto(q, cc)
        return fn(q, cc), cc

    d, c1 = run(c)
    swap = np.zeros(len(c), dtype=bool)
    if inv.direction:
        d2, c2 = run(c[:, ::-1])
        swap = d2 < d
        d = np.where(swap, d2, d)
        c1 = np.where(swap[:, None, None], c2, c1)
    d = np.where(np.isfinite(d), d, np.inf)
    return Result(d, c1, q, np.argsort(d, kind="stable"), swap, anchor(query_pts, n, inv))


@dataclass(frozen=True)
class Alignment:
    """How search() placed one candidate next to the query: the transform behind Result.cand."""

    centre: tuple[float, float]
    scale: float
    angle: float
    reversed: bool
    keep_position: bool

    def _turned(self, points: np.ndarray) -> np.ndarray:
        pts = np.asarray(points, dtype=float).reshape(-1, 2)
        if self.reversed:
            pts = pts[::-1]
        d = (pts - self.centre) / self.scale
        cos, sin = np.cos(self.angle), np.sin(self.angle)
        return np.column_stack([d[:, 0] * cos - d[:, 1] * sin, d[:, 0] * sin + d[:, 1] * cos])

    def apply(self, points: np.ndarray) -> np.ndarray:
        """Map raw points of the candidate (any resolution) into the frame of Result.cand."""
        return self._turned(points) + (self.centre if self.keep_position else 0.0)

    def onto(self, points: np.ndarray, target: Anchor) -> np.ndarray:
        """Lay raw points of the candidate onto the drawing, in the drawing's own coordinates.

        The candidate takes the drawing's size and centre where the search ignored size and
        position, and keeps its own where it did not.
        """
        return self._turned(points) * target.scale + (self.centre if self.keep_position else target.centre)


def alignment(points: np.ndarray, query: np.ndarray, inv: Invariance, reversed: bool = False) -> Alignment:
    """The Alignment search() would give the candidate with these raw points.

    query is Result.query, the normalised and resampled drawing. The candidate is
    resampled to the query's length first, as the server did for the search.
    """
    n = len(query)
    p = resample(points, n)
    if reversed:
        p = p[::-1]
    c = p.mean(axis=0)
    d = p - c
    r = float(np.sqrt((d * d).sum())) if inv.size else 1.0
    r = r if r > 0 else 1.0
    normalised = d / r if inv.position else d / r + c
    angle = float(rotation_angles(query, normalised[None])[0]) if inv.rotation else 0.0
    return Alignment((float(c[0]), float(c[1])), r, angle, bool(reversed), not inv.position)
