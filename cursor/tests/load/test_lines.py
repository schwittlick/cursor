import pytest

from cursor.load import lines

DAY = 1_797_375_600_000_000_000
LIVE = 0x7FFFFFFF << 32
FILED = 0x152 << 32


def fountain(strokes: dict[int, int]):
    """A stand-in for lines._get over strokes given as id -> t0_ns; stroke k has k + 2 points."""

    def get(endpoint, params, url=None, timeout=30):
        assert endpoint == "/paths"
        if "ids" in params:
            wanted = [int(i) for i in params["ids"].split(",")]
            ids = [i for i in wanted if i in strokes][: params["limit"]]
        else:
            since, until = (int(float(params[k]) * 1e9) for k in ("since", "until"))
            ids = [i for i, t0 in strokes.items() if since <= t0 < until]
        counts = [(i & 0xFFFFFFFF) + 2 for i in ids]
        offsets = [sum(counts[:k]) for k in range(len(ids) + 1)]
        xs = [float(i & 0xFFFFFFFF) for i, n in zip(ids, counts) for _ in range(n)]
        return {"n": len(ids), "offsets": offsets, "x": xs, "y": xs, "id": ids, "t0_ns": [strokes[i] for i in ids]}

    return get


def test_fetch_checked_returns_lines_whose_start_time_still_matches(monkeypatch):
    monkeypatch.setattr(lines, "_get", fountain({FILED + 3: DAY + 30, FILED + 4: DAY + 40}))
    got = lines.fetch_checked({FILED + 3: DAY + 30, FILED + 4: DAY + 40})
    assert {i: line.id for i, line in got.items()} == {FILED + 3: FILED + 3, FILED + 4: FILED + 4}
    assert len(got[FILED + 3].points) == 5


def test_fetch_checked_finds_a_renumbered_stroke_by_its_start_time(monkeypatch):
    searched_at = DAY + 5_000_000_000
    now = {LIVE + 7: DAY + 90_000_000_000_000, FILED + 7: searched_at, FILED + 8: searched_at + 2_000_000}
    monkeypatch.setattr(lines, "_get", fountain(now))
    got = lines.fetch_checked({LIVE + 7: searched_at})
    assert got[LIVE + 7].id == FILED + 7
    assert got[LIVE + 7].info["t0_ns"] == searched_at


def test_fetch_checked_leaves_out_a_stroke_that_is_gone(monkeypatch):
    monkeypatch.setattr(lines, "_get", fountain({LIVE + 7: DAY + 90_000_000_000_000, FILED + 1: DAY + 10}))
    got = lines.fetch_checked({LIVE + 7: DAY + 5_000_000_000, LIVE + 9: DAY + 6_000_000_000, FILED + 1: DAY + 10})
    assert list(got) == [FILED + 1]


@pytest.mark.parametrize("t0_ns", [DAY, DAY + 1, DAY + 999_999_999, 1_794_231_492_959_701_483])
def test_start_time_window_is_written_as_exact_epoch_seconds(t0_ns):
    text = lines._seconds(t0_ns)
    whole, fraction = text.split(".")
    assert int(whole) * 10**9 + int(fraction) == t0_ns and len(fraction) == 9
