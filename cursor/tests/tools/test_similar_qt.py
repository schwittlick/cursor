"""The widgets compositions search the fountain with: the drawing canvas and the searcher."""

import os
import time

import numpy as np
import pytest

pytest.importorskip("PyQt5")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5 import QtCore, QtGui, QtTest, QtWidgets  # noqa: E402

from cursor.algorithm import similar  # noqa: E402
from cursor.load import lines  # noqa: E402
from cursor.tools import similar_qt  # noqa: E402

INV = similar.Invariance(position=True, size=True)


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _drag(canvas: similar_qt.Canvas, fractions) -> None:
    r = canvas.frame()
    at = [QtCore.QPointF(r.left() + x * r.width(), r.top() + y * r.height()) for x, y in fractions]
    QtTest.QTest.mousePress(canvas, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier, at[0].toPoint())
    for pos in at[1:]:
        move = QtGui.QMouseEvent(
            QtCore.QEvent.MouseMove, pos, QtCore.Qt.NoButton, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier
        )
        QtWidgets.QApplication.sendEvent(canvas, move)
    QtTest.QTest.mouseRelease(canvas, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier, at[-1].toPoint())


def _stroke(shift: float) -> list[tuple[float, float]]:
    return [(0.2 + shift + 0.05 * k, 0.3 + shift + 0.02 * k * k) for k in range(6)]


def test_canvas_keeps_one_stroke_unless_it_may_hold_more(app):
    canvas = similar_qt.Canvas()
    canvas.resize(400, 300)
    fired = []
    canvas.drawn.connect(lambda: fired.append(len(canvas.queries)))
    _drag(canvas, _stroke(0.0))
    _drag(canvas, _stroke(0.1))
    assert fired == [1, 1] and len(canvas.queries) == 1
    assert np.allclose(canvas.query[0], _stroke(0.1)[0], atol=0.01)
    _drag(canvas, [(0.5, 0.5), (0.501, 0.5)])
    assert fired == [1, 1] and np.allclose(canvas.query[0], _stroke(0.1)[0], atol=0.01)


def test_canvas_collects_strokes_up_to_its_limit_and_undoes_the_latest(app):
    canvas = similar_qt.Canvas(strokes=3)
    canvas.resize(400, 300)
    canvas.set_colours([QtGui.QColor(200, 0, 0), QtGui.QColor(0, 0, 200)], ["1", "2"])
    fired = []
    canvas.drawn.connect(lambda: fired.append(len(canvas.queries)))
    for shift in (0.0, 0.1, 0.2):
        _drag(canvas, _stroke(shift))
    assert fired == [1, 2, 3] and canvas.full
    assert [round(float(q[0][0]), 1) for q in canvas.queries] == [0.2, 0.3, 0.4]
    assert canvas.query is canvas.queries[-1]
    _drag(canvas, _stroke(0.3))
    assert fired == [1, 2, 3] and not canvas.add_query(np.array(_stroke(0.3)))
    canvas.grab()

    assert canvas.undo() and len(canvas.queries) == 2 and not canvas.full
    assert canvas.add_query(np.array(_stroke(0.3))) and fired[-1] == 3
    canvas.set_query(np.array(_stroke(0.0)))
    assert len(canvas.queries) == 1
    canvas.clear()
    assert canvas.query is None and not canvas.undo()
    assert not canvas.add_query(np.array([[0.5, 0.5], [0.501, 0.5]])) and not canvas.add_query(np.array([[0.5, 0.5]]))
    assert canvas.query is None and fired[-1] == 1


def test_panel_undo_searches_again_until_nothing_is_left(app):
    panel = similar_qt.SimilarPanel(strokes=4)
    seen = []
    panel.changed.connect(lambda: seen.append("changed"))
    panel.cleared.connect(lambda: seen.append("cleared"))
    panel.canvas.add_query(np.array(_stroke(0.0)))
    panel.canvas.add_query(np.array(_stroke(0.1)))
    assert len(panel.drawings()) == 2 and panel.drawing() is panel.drawings()[-1]
    panel.undo()
    panel.undo()
    panel.undo()
    assert seen == ["changed", "changed", "changed", "cleared"]
    single = similar_qt.SimilarPanel()
    assert not [b for b in single.findChildren(QtWidgets.QPushButton) if "undo" in b.text()]


def test_panel_takes_a_button_of_the_callers_own(app):
    panel = similar_qt.SimilarPanel(strokes=2)
    button = panel.add_button("add a random line", lambda: panel.canvas.add_query(np.array(_stroke(0.0))))
    assert button in panel.findChildren(QtWidgets.QPushButton) and button.text() == "add a random line"
    button.click()
    button.click()
    button.click()
    assert len(panel.drawings()) == 2


class _Fountain:
    def __init__(self, monkeypatch):
        rng = np.random.default_rng(3)
        walks = rng.normal(0, 0.02, (30, 40, 2)).cumsum(axis=1) + 0.5
        self.pts = np.stack([similar.resample(w, lines.SIMILAR_POINTS) for w in walks])
        self.fetched = self.searched = 0
        real = similar.search

        def candidates(filters, sort, seed, limit):
            self.fetched += 1
            return object(), self.pts.copy()

        def search(metric, drawn, pts, inv):
            self.searched += 1
            return real(metric, drawn, pts, inv)

        monkeypatch.setattr(lines, "candidates", candidates)
        monkeypatch.setattr(similar, "search", search)


def _wait(app, answers: list, n: int) -> None:
    end = time.time() + 10
    while len(answers) < n and time.time() < end:
        app.processEvents()
        time.sleep(0.005)
    assert len(answers) == n


def test_searcher_answers_per_drawing_and_only_searches_for_new_ones(app, monkeypatch):
    fountain = _Fountain(monkeypatch)
    searcher = similar_qt.Searcher()
    answers = []
    searcher.found_each.connect(lambda generation, outcomes: answers.append(outcomes))
    a, b = np.array(_stroke(0.0)), np.array(_stroke(0.1))[::-1] * (1.0, 0.5)

    searcher.search_each({}, "random", 1, 30, "shape", INV, [a])
    _wait(app, answers, 1)
    searcher.search_each({}, "random", 1, 30, "shape", INV, [a, b])
    _wait(app, answers, 2)
    assert (fountain.fetched, fountain.searched) == (1, 2)
    first, both = answers
    assert len(first) == 1 and len(both) == 2
    assert both[0].result is first[0].result and both[0].frame is both[1].frame
    assert np.array_equal(both[1].drawn, b) and len(both[1].result.cand) == 0
    assert np.array_equal(both[1].result.order, similar.search("shape", b, fountain.pts, INV).order)
    best = int(both[1].result.order[0])
    kept = similar.search("shape", b, fountain.pts, INV).cand[best]
    assert np.allclose(both[1].shape(best), kept, atol=0.02)

    searcher.search_each({}, "random", 1, 30, "dtw", INV, [b])
    _wait(app, answers, 3)
    searcher.search_each({"min_points": 5}, "random", 1, 30, "dtw", INV, [b])
    _wait(app, answers, 4)
    assert fountain.fetched == 2 and answers[3][0].frame is not answers[2][0].frame
    searcher.shutdown()


def test_searcher_single_search_keeps_the_placed_candidates_and_newest_wins(app, monkeypatch):
    fountain = _Fountain(monkeypatch)
    searcher = similar_qt.Searcher()
    answers = []
    searcher.found.connect(lambda generation, outcome: answers.append((generation, outcome)))
    a, b = np.array(_stroke(0.0)), np.array(_stroke(0.1))[::-1] * (1.0, 0.5)
    searcher.search({}, "random", 1, 30, "shape", INV, a)
    last = searcher.search({}, "random", 1, 30, "shape", INV, b)
    _wait(app, answers, 1)
    app.processEvents()
    assert [generation for generation, _ in answers] == [last]
    outcome = answers[0][1]
    assert outcome.result.cand.shape == fountain.pts.shape and np.array_equal(outcome.drawn, b)
    assert outcome.ranked()[0] == int(outcome.result.order[0])
    searcher.shutdown()
