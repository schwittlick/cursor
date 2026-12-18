"""Browse the data fountain as plain lines, the way the composition GUIs do.

A Line is one recorded path with its points in screen-normalised coordinates and the
metrics and labels the fountain knows about it. METRICS names the filter parameters a
GUI exposes as range sliders, SORTS the orderings. candidates() fetches a resampled
population for cursor.algorithm.similar, fetch_ids() the full-resolution points of
chosen lines, fetch_checked() the same for ids kept from an earlier search.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from dataclasses import dataclass

import msgpack
import numpy as np

from cursor.load.fountain import DEFAULT_URL, Frame, _config_url, decode_frame

FOUNTAIN = (os.environ.get("CURSOR_FOUNTAIN_URL") or _config_url() or DEFAULT_URL).rstrip("/")
SIMILAR_POINTS = 64
ID_CHUNK = 400
START_WINDOW_NS = 1_000_000

METRICS = {
    "n_points": ("min_points", "max_points", "points"),
    "distance": ("distance_min", "distance_max", "distance"),
    "duration_s": ("duration_min", "duration_max", "duration s"),
    "aspect": ("aspect_min", "aspect_max", "aspect"),
    "entropy_x": ("entropy_x_min", "entropy_x_max", "entropy x"),
    "entropy_y": ("entropy_y_min", "entropy_y_max", "entropy y"),
    "entropy_dc": ("entropy_dc_min", "entropy_dc_max", "entropy dir. change"),
    "variation_x": ("variation_x_min", "variation_x_max", "variation x"),
    "variation_y": ("variation_y_min", "variation_y_max", "variation y"),
}

SORTS = {
    "random": ("random", "asc"),
    "longest distance": ("distance", "desc"),
    "most points": ("n_points", "desc"),
    "longest duration": ("duration_s", "desc"),
    "newest": ("t0", "desc"),
    "oldest": ("t0", "asc"),
}


@dataclass
class Line:
    id: int
    points: list[tuple[float, float]]
    info: dict


def _get(endpoint: str, params: dict, url: str = FOUNTAIN, timeout: float = 30) -> dict:
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""}, doseq=True)
    with urllib.request.urlopen(f"{url}{endpoint}?{query}", timeout=timeout) as response:
        return json.load(response)


def _lines(doc: dict) -> list[Line]:
    offsets, xs, ys = doc["offsets"], doc["x"], doc["y"]
    names = doc.get("dict", {})
    metrics = doc.get("metrics", {})
    lines = []
    for k in range(doc["n"]):
        a, b = offsets[k], offsets[k + 1]
        info = {name: values[k] for name, values in metrics.items()}
        for column in ("app", "recording", "source", "machine"):
            if column in doc:
                info[column] = names[column][doc[column][k]]
        for column in ("t0_ns", "screen_w", "screen_h"):
            if column in doc:
                info[column] = doc[column][k]
        lines.append(Line(doc["id"][k], list(zip(xs[a:b], ys[a:b])), info))
    return lines


def count(filters: dict, url: str = FOUNTAIN) -> int:
    return _get("/paths/count", filters, url)["total"]


def fetch(
    filters: dict, sort: str = "random", seed: int = 0, limit: int = 50, offset: int = 0, url: str = FOUNTAIN
) -> list[Line]:
    key, order = SORTS[sort]
    params = {**filters, "sort": key, "order": order, "seed": seed, "limit": limit, "offset": offset}
    return _lines(_get("/paths", {**params, "format": "json", "fields": "xy"}, url))


def fetch_id(path_id: int, url: str = FOUNTAIN) -> Line:
    return _lines(_get(f"/paths/{path_id}", {"format": "json", "fields": "xy"}, url))[0]


def fetch_ids(ids: list[int], url: str = FOUNTAIN) -> dict[int, Line]:
    """Full-resolution lines by id, in chunks the URL can carry. Missing ids are simply absent."""
    out: dict[int, Line] = {}
    ids = [int(i) for i in ids]
    for start in range(0, len(ids), ID_CHUNK):
        chunk = ids[start : start + ID_CHUNK]
        params = {"ids": ",".join(map(str, chunk)), "limit": len(chunk), "format": "json", "fields": "xy"}
        for line in _lines(_get("/paths", params, url, timeout=120)):
            out[line.id] = line
    return out


def _seconds(ns: int) -> str:
    return f"{ns // 10**9}.{ns % 10**9:09d}"


def fetch_started(t0_ns: int, url: str = FOUNTAIN) -> Line | None:
    """The full-resolution line that started at t0_ns, under whatever id it has now."""
    window = {"since": _seconds(t0_ns - START_WINDOW_NS), "until": _seconds(t0_ns + START_WINDOW_NS)}
    found = _lines(_get("/paths", {**window, "format": "json", "fields": "xy"}, url))
    return next((line for line in found if line.info.get("t0_ns") == t0_ns), None)


def fetch_checked(started: dict[int, int], url: str = FOUNTAIN) -> dict[int, Line]:
    """Full-resolution lines by id, each confirmed by the start time (t0_ns) it was found with.

    The fountain numbers the strokes of the running day by position and files them under a
    new id once the day is complete, so an id kept from an earlier search can name another
    stroke by now. Such a line is looked up by its start time and returned under the id it
    was asked for; one that cannot be found is left out.
    """
    out = {i: line for i, line in fetch_ids(list(started), url).items() if line.info.get("t0_ns") == started[i]}
    for path_id in sorted(started.keys() - out.keys()):
        line = fetch_started(started[path_id], url)
        if line is not None:
            out[path_id] = line
    return out


def candidates(
    filters: dict, sort: str, seed: int, limit: int, n: int = SIMILAR_POINTS, url: str = FOUNTAIN
) -> tuple[Frame, np.ndarray]:
    """A population resampled to n points each, as a Frame plus an (M, n, 2) array for the similarity search."""
    key, order = SORTS[sort]
    params = {**filters, "sort": key, "order": order, "seed": seed, "limit": limit, "resample": n}
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""})
    with urllib.request.urlopen(f"{url}/paths?{query}&format=msgpack&fields=xy", timeout=120) as response:
        frame = decode_frame(msgpack.unpackb(response.read(), raw=False))
    return frame, np.column_stack([frame.x, frame.y]).astype(float).reshape(len(frame), n, 2)


def line_from_frame(frame: Frame, pts: np.ndarray, k: int) -> Line:
    info = {name: values[k].item() for name, values in frame.metrics.items()}
    info.update({name: values[k] for name, values in frame.labels.items()})
    info.update(t0_ns=int(frame.t0_ns[k]), screen_w=int(frame.screen_w[k]), screen_h=int(frame.screen_h[k]))
    return Line(int(frame.id[k]), [tuple(p) for p in pts[k].tolist()], info)


def population(n: int = 3000, url: str = FOUNTAIN) -> tuple[dict[str, np.ndarray], list[str]]:
    """Metric samples for the filter sliders' quantiles, and the app names."""
    doc = _get(
        "/paths", {"sort": "random", "seed": 0, "limit": n, "format": "json", "fields": "xy", "resample": 2}, url
    )
    metrics = {k: np.asarray(v, dtype=float) for k, v in doc["metrics"].items() if k in METRICS}
    apps = sorted(a for a in doc["dict"]["app"] if a)
    return metrics, apps
