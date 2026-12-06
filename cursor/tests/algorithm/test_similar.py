import numpy as np

from cursor.algorithm import similar


def _curve(n: int = 200) -> np.ndarray:
    t = np.linspace(0, 2 * np.pi, n)
    return np.column_stack([t, np.sin(t) * 0.5 + 0.1 * np.sin(5 * t) + 0.03 * t * t])


def _turn(pts: np.ndarray, angle: float) -> np.ndarray:
    c, s = np.cos(angle), np.sin(angle)
    return pts @ np.array([[c, s], [-s, c]])


def test_resample_keeps_ends_and_length():
    pts = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]])
    r = similar.resample(pts, 5)
    assert r.shape == (5, 2)
    assert np.allclose(r[0], pts[0]) and np.allclose(r[-1], pts[-1])
    assert np.allclose(r[2], [1.0, 0.0])


def test_normalise_centres_and_scales():
    p = similar.resample(_curve(), 64)[None]
    n = similar.normalise(p, similar.Invariance())
    assert np.allclose(n.mean(axis=1), 0.0)
    assert np.isclose(np.sqrt((n**2).sum()), 1.0)


def test_search_finds_the_same_shape_first():
    n = 64
    base = _curve()
    cands = np.stack(
        [
            similar.resample(_turn(base, 0.7) * 3 + 10, n),
            similar.resample(base[::-1] * 0.2 + 1, n),
            similar.resample(np.column_stack([np.linspace(0, 1, 50), np.zeros(50)]), n),
        ]
    )
    inv = similar.Invariance(position=True, size=True, rotation=True, direction=True)
    result = similar.search("shape", base, cands, inv)
    assert list(result.order[:2]) == [0, 1] or list(result.order[:2]) == [1, 0]
    assert result.order[-1] == 2
    assert result.dist[0] < 1e-6 and result.dist[1] < 1e-6
    assert result.reversed[1] and not result.reversed[0]


def test_alignment_reproduces_the_search_frame():
    n = 64
    base = _curve()
    raw = _turn(base, 0.7) * 3 + 10
    cands = np.stack([similar.resample(raw, n)])
    inv = similar.Invariance(position=True, size=True, rotation=True, direction=False)
    result = similar.search("shape", base, cands, inv)
    al = similar.alignment(raw, result.query, inv, reversed=bool(result.reversed[0]))
    placed = al.apply(similar.resample(raw, n))
    assert np.allclose(placed, result.cand[0], atol=1e-6)
    full = al.apply(raw)
    assert full.shape == raw.shape
    assert np.allclose(full.mean(axis=0), 0.0, atol=0.02)


def test_alignment_reversed_draws_in_query_direction():
    n = 32
    base = _curve()
    raw = base[::-1] * 2
    cands = np.stack([similar.resample(raw, n)])
    inv = similar.Invariance(direction=True)
    result = similar.search("shape", base, cands, inv)
    assert result.reversed[0]
    al = similar.alignment(raw, result.query, inv, reversed=True)
    full = al.apply(raw)
    assert np.allclose(full[0], result.cand[0][0], atol=0.05)


def test_keep_position_adds_the_centroid_back():
    inv = similar.Invariance(position=False, size=True)
    raw = _curve() * 0.1 + np.array([0.6, 0.3])
    q = similar.normalise(similar.resample(raw, 16), inv)
    al = similar.alignment(raw, q, inv)
    assert al.keep_position
    assert np.allclose(al.apply(similar.resample(raw, 16)), q, atol=1e-9)


def _on_the_drawing(inv, raw, drawing):
    n = 64
    result = similar.search("shape", drawing, np.stack([similar.resample(raw, n)]), inv)
    al = similar.alignment(raw, result.query, inv, reversed=bool(result.reversed[0]))
    return al.onto(raw, result.anchor), result


def test_onto_lays_a_moved_scaled_turned_copy_back_on_the_drawing():
    drawing = _curve() * 0.05 + np.array([0.3, 0.6])
    raw = _turn(drawing, 1.1) * 4 + np.array([7.0, -2.0])
    inv = similar.Invariance(position=True, size=True, rotation=True, direction=False)
    placed, result = _on_the_drawing(inv, raw, drawing)
    assert np.allclose(placed, drawing, atol=1e-3)
    assert np.allclose(result.anchor.centre, similar.resample(drawing, 64).mean(axis=0))


def test_onto_reversed_copy_runs_in_the_drawing_direction():
    drawing = _curve() * 0.05 + np.array([0.3, 0.6])
    inv = similar.Invariance(direction=True)
    placed, _ = _on_the_drawing(inv, drawing[::-1] * 2 + 1, drawing)
    assert np.allclose(placed, drawing, atol=1e-3)


def test_onto_keeps_own_place_and_size_when_they_are_not_ignored():
    drawing = _curve() * 0.05 + np.array([0.3, 0.6])
    raw = _curve() * 0.08 + np.array([0.5, 0.2])
    kept_place, _ = _on_the_drawing(similar.Invariance(position=False, size=True), raw, drawing)
    assert np.allclose(kept_place.mean(axis=0), raw.mean(axis=0), atol=5e-3)
    assert np.isclose(np.ptp(kept_place, axis=0)[0], np.ptp(drawing, axis=0)[0], rtol=0.02)
    kept_size, _ = _on_the_drawing(similar.Invariance(position=True, size=False), raw, drawing)
    assert np.allclose(kept_size.mean(axis=0), drawing.mean(axis=0), atol=5e-3)
    assert np.isclose(np.ptp(kept_size, axis=0)[0], np.ptp(raw, axis=0)[0], rtol=0.02)
    untouched, _ = _on_the_drawing(similar.Invariance(position=False, size=False), raw, drawing)
    assert np.allclose(untouched, raw, atol=1e-9)
