"""Qt widgets shared by compositions that browse the data fountain and search it by drawing.

FilterPanel narrows the population with range sliders and combos and reports the query
dict the fountain understands. SimilarPanel holds the drawing canvas, for one stroke or
several, and the search settings. Searcher runs cursor.algorithm.similar against a cached
candidate set in a worker thread, Tiles shows the matches as thumbnails, SheetPreview
draws a Collection on a sheet with zoom and pan, ProgressStrip shows how far background
work has come.
"""

from __future__ import annotations

import datetime
import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np
from PyQt5.QtCore import QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPalette, QPen, QPolygonF
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from cursor.algorithm import similar
from cursor.load import lines
from cursor.properties import Property

STEPS = 1000
THUMBNAILS = 50
THUMB = 120
SCREEN_ASPECT = 9 / 16
SIMILAR_CANDIDATES = 20000
DEFAULT_MIN_POINTS = 50
ZOOM_STEP = 1.25
ZOOM_RANGE = (0.05, 40.0)
DEBOUNCE_MS = 300
MIN_STROKE_EXTENT = 0.005
GUIDE_COLOR = QColor(225, 70, 30, 200)
GUIDE_WIDTH = 1.4
STROKE_WIDTH = 2.0
HIGHLIGHT_WIDTH = 4.5
DIMMED_ALPHA = 70
PROGRESS_BAR_PX = 240
PROGRESS_CLOCK_MS = 500
ELAPSED_FROM_S = 2


class RangeSlider(QWidget):
    changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.lo, self.hi, self.drag = 0, STEPS, None
        self.setMinimumHeight(20)

    def _x(self, v: int) -> float:
        return 7 + v / STEPS * (self.width() - 14)

    def _v(self, x: float) -> int:
        return int(round(min(max((x - 7) / max(self.width() - 14, 1), 0.0), 1.0) * STEPS))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        mid = self.height() / 2
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(205, 205, 205))
        p.drawRoundedRect(QRectF(7, mid - 2, self.width() - 14, 4), 2, 2)
        p.setBrush(self.palette().highlight())
        p.drawRect(QRectF(self._x(self.lo), mid - 2, self._x(self.hi) - self._x(self.lo), 4))
        for v in (self.lo, self.hi):
            p.drawEllipse(QPointF(self._x(v), mid), 6, 6)

    def mousePressEvent(self, event):
        v = self._v(event.pos().x())
        self.drag = "lo" if abs(v - self.lo) <= abs(v - self.hi) else "hi"
        self.mouseMoveEvent(event)

    def mouseMoveEvent(self, event):
        if self.drag is None:
            return
        v = self._v(event.pos().x())
        if self.drag == "lo":
            self.lo = min(v, self.hi)
        else:
            self.hi = max(v, self.lo)
        self.update()
        self.changed.emit()

    def mouseReleaseEvent(self, event):
        self.drag = None

    def mouseDoubleClickEvent(self, event):
        self.lo, self.hi = 0, STEPS
        self.update()
        self.changed.emit()


class MetricFilter(QWidget):
    changed = pyqtSignal()

    def __init__(self, key: str, values: np.ndarray):
        super().__init__()
        self.key = key
        self.lo_param, self.hi_param, label = lines.METRICS[key]
        self.quantiles = np.quantile(values, np.linspace(0, 1, STEPS + 1))
        self.slider = RangeSlider()
        self.value = QLabel()
        top = QHBoxLayout()
        top.addWidget(QLabel(label))
        top.addStretch()
        top.addWidget(self.value)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(0)
        layout.addLayout(top)
        layout.addWidget(self.slider)
        self.slider.changed.connect(self.refresh)
        self.refresh(emit=False)

    def set_min(self, value: float) -> None:
        self.slider.lo = int(np.searchsorted(self.quantiles, value))
        self.slider.update()
        self.refresh(emit=False)

    def bounds(self) -> tuple[float | None, float | None]:
        lo = None if self.slider.lo == 0 else float(self.quantiles[self.slider.lo])
        hi = None if self.slider.hi == STEPS else float(self.quantiles[self.slider.hi])
        if self.key == "n_points":
            lo = None if lo is None else math.ceil(lo)
            hi = None if hi is None else math.floor(hi)
        return lo, hi

    def params(self) -> dict:
        lo, hi = self.bounds()
        return {self.lo_param: lo, self.hi_param: hi}

    def _fmt(self, v: float) -> str:
        return f"{v:.0f}" if self.key == "n_points" else f"{v:.3g}"

    def refresh(self, emit: bool = True) -> None:
        lo, hi = self.bounds()
        if lo is None and hi is None:
            text = "any"
        elif hi is None:
            text = f"≥ {self._fmt(lo)}"
        elif lo is None:
            text = f"≤ {self._fmt(hi)}"
        else:
            text = f"{self._fmt(lo)} – {self._fmt(hi)}"
        self.value.setText(text)
        if emit:
            self.changed.emit()


class FilterPanel(QGroupBox):
    """Range sliders per metric plus app, source and order. `changed` fires debounced."""

    changed = pyqtSignal()

    def __init__(self, population: dict, apps: list[str], min_points: int | None = DEFAULT_MIN_POINTS):
        super().__init__("Filter")
        self.timer = QTimer(self, singleShot=True, interval=DEBOUNCE_MS, timeout=self.changed.emit)
        self.filters = [MetricFilter(key, population[key]) for key in lines.METRICS if key in population]
        if min_points is not None and self.filters and self.filters[0].key == "n_points":
            self.filters[0].set_min(min_points)
        self.app = QComboBox()
        self.app.addItems(["any", *apps])
        self.source = QComboBox()
        self.source.addItems(["any", "legacy", "mouse_logger"])
        self.sort = QComboBox()
        self.sort.addItems(list(lines.SORTS))
        self.matches = QLabel()
        layout = QVBoxLayout(self)
        for f in self.filters:
            layout.addWidget(f)
            f.changed.connect(self.timer.start)
        form = QFormLayout()
        form.addRow("app", self.app)
        form.addRow("source", self.source)
        form.addRow("order", self.sort)
        layout.addLayout(form)
        layout.addWidget(self.matches)
        for combo in (self.app, self.source, self.sort):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(12)
            combo.currentIndexChanged.connect(self.timer.start)

    def query(self) -> dict:
        q = {}
        for f in self.filters:
            q.update(f.params())
        if self.app.currentIndex() > 0:
            q["app"] = self.app.currentText()
        if self.source.currentIndex() > 0:
            q["source"] = self.source.currentText()
        return q

    def sort_name(self) -> str:
        return self.sort.currentText()

    def set_matches(self, total: int | None) -> None:
        self.matches.setText("" if total is None else f"{total:,} matches")


def painter_path(points) -> QPainterPath:
    """One open line through the points, made without a Python loop. Safe to call off the GUI thread."""
    points = np.ascontiguousarray(points, dtype=np.float64).reshape(-1, 2)
    path = QPainterPath()
    if len(points):
        polygon = QPolygonF(len(points))
        memory = polygon.data()
        memory.setsize(points.nbytes)
        np.frombuffer(memory, dtype=np.float64)[:] = points.ravel()
        path.addPolygon(polygon)
    return path


class SheetPreview(QWidget):
    """A Collection in sheet millimetres on a sheet, with the plot area dashed. Wheel zooms, drag pans.

    set_turns shows the sheet turned by quarter turns: only the view, what is drawn stays as it is.
    """

    def __init__(self, sheet_w: float, sheet_h: float, plot_x: float, plot_y: float, plot_w: float, plot_h: float):
        super().__init__()
        self.set_sheet(sheet_w, sheet_h, plot_x, plot_y, plot_w, plot_h)
        self.setMinimumSize(500, 360)
        self.items: list[tuple[QColor, QPainterPath]] = []
        self.guides: list[QPainterPath] = []
        self.alpha = 255
        self.monochrome = False
        self.turns = 0
        self.message = ""
        self.zoom = 1.0
        self.pan = QPointF(0, 0)
        self.drag_from: QPointF | None = None
        self.setToolTip("wheel to zoom, drag to pan, double-click to reset")

    def set_sheet(
        self, sheet_w: float, sheet_h: float, plot_x: float, plot_y: float, plot_w: float, plot_h: float
    ) -> None:
        self.sheet_w, self.sheet_h = sheet_w, sheet_h
        self.plot_x, self.plot_y, self.plot_w, self.plot_h = plot_x, plot_y, plot_w, plot_h
        self.update()

    def set_guides(self, guides) -> None:
        """Thin reference lines in plot-area millimetres drawn over the collection, an empty list for none."""
        self.guides = []
        for points in guides:
            if points is None or len(points) < 2:
                continue
            guide = QPainterPath(QPointF(float(points[0][0]), float(points[0][1])))
            for x, y in points[1:]:
                guide.lineTo(float(x), float(y))
            self.guides.append(guide)
        self.update()

    def set_guide(self, points) -> None:
        """One such reference line, or None for none."""
        self.set_guides([] if points is None else [points])

    def show_collection(self, collection, alpha: int = 255) -> None:
        self.items = []
        self.alpha = alpha
        for path in collection:
            points = path.as_tuple_list()
            if not points:
                continue
            painter_path = QPainterPath(QPointF(*points[0]))
            for x, y in points[1:]:
                painter_path.lineTo(x, y)
            color = QColor(*path.properties.get(Property.COLOR, (0, 0, 0)))
            self.items.append((color, painter_path))
        self.message = ""
        self.update()

    def show_paths(self, items: list[tuple[QColor, QPainterPath]], alpha: int = 255) -> None:
        """Paths in plot-area millimetres made beforehand, see painter_path, each with its colour."""
        self.items, self.alpha, self.message = list(items), alpha, ""
        self.update()

    def set_monochrome(self, monochrome: bool) -> None:
        """Draw every path in black, whatever colour it carries."""
        self.monochrome = monochrome
        self.update()

    def set_turns(self, turns: int) -> None:
        """Look at the sheet turned by this many quarter turns, counter-clockwise, about the middle of the view."""
        for _ in range((turns - self.turns) % 4):
            self.pan = QPointF(self.pan.y(), -self.pan.x())
        self.turns = turns % 4
        self.update()

    def show_message(self, message: str, clear: bool = False) -> None:
        if clear:
            self.items = []
        self.message = message
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(232, 232, 232))
        margin = 16
        across, down = (self.sheet_h, self.sheet_w) if self.turns % 2 else (self.sheet_w, self.sheet_h)
        s = min((self.width() - 2 * margin) / across, (self.height() - 2 * margin) / down)

        p.save()
        p.translate(self.width() / 2 + self.pan.x(), self.height() / 2 + self.pan.y())
        p.rotate(-90 * self.turns)
        p.scale(s * self.zoom, -s * self.zoom)
        p.translate(-self.sheet_w / 2, -self.sheet_h / 2)
        p.setPen(Qt.NoPen)
        p.setBrush(Qt.white)
        p.drawRect(QRectF(0, 0, self.sheet_w, self.sheet_h))
        dashed = QPen(QColor(160, 160, 160))
        dashed.setCosmetic(True)
        dashed.setStyle(Qt.DashLine)
        p.setPen(dashed)
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(self.plot_x, self.plot_y, self.plot_w, self.plot_h))
        p.translate(self.plot_x, self.plot_y)
        for color, painter_path in self.items:
            color = QColor(0, 0, 0) if self.monochrome else QColor(color)
            color.setAlpha(self.alpha)
            pen = QPen(color)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawPath(painter_path)
        if self.guides:
            pen = QPen(GUIDE_COLOR, GUIDE_WIDTH)
            pen.setCosmetic(True)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            for guide in self.guides:
                p.drawPath(guide)
        p.restore()

        p.setPen(QColor(80, 80, 80))
        if self.message:
            p.drawText(self.rect().adjusted(12, 8, -12, -8), Qt.AlignTop | Qt.AlignLeft, self.message)
        if self.zoom != 1.0 or self.pan != QPointF(0, 0):
            p.drawText(
                self.rect().adjusted(12, 8, -12, -8), Qt.AlignBottom | Qt.AlignLeft, f"zoom {self.zoom * 100:.0f} %"
            )

    def wheelEvent(self, event):
        factor = ZOOM_STEP ** (event.angleDelta().y() / 120)
        zoom = min(max(self.zoom * factor, ZOOM_RANGE[0]), ZOOM_RANGE[1])
        centre = QPointF(self.width() / 2, self.height() / 2)
        anchor = QPointF(event.pos()) - centre
        self.pan = anchor - (anchor - self.pan) * (zoom / self.zoom)
        self.zoom = zoom
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag_from = QPointF(event.pos())
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self.drag_from is not None:
            self.pan += QPointF(event.pos()) - self.drag_from
            self.drag_from = QPointF(event.pos())
            self.update()

    def mouseReleaseEvent(self, event):
        self.drag_from = None
        self.unsetCursor()

    def mouseDoubleClickEvent(self, event):
        self.zoom, self.pan = 1.0, QPointF(0, 0)
        self.update()


def round_pen(color: QColor, width: float) -> QPen:
    pen = QPen(color, width)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    return pen


def fit_box(pts: np.ndarray, box: QRectF) -> np.ndarray:
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    s = min(box.width() / max(hi[0] - lo[0], 1e-9), box.height() / max(hi[1] - lo[1], 1e-9))
    return (pts - (lo + hi) / 2) * s + np.array([box.center().x(), box.center().y()])


class Tile(QWidget):
    picked = pyqtSignal(int)

    def __init__(
        self, index: int, line: lines.Line, shape=None, overlay=None, caption: str | None = None, stretch: float = 1.0
    ):
        super().__init__()
        self.index, self.line = index, line
        self.stretch = stretch
        self.points = np.asarray(line.points, dtype=float)
        self.shape = self.points if shape is None else np.asarray(shape, dtype=float)
        self.overlay = overlay
        self.hover = self.current = self.excluded = False
        i = line.info
        w, h = i.get("screen_w") or 0, i.get("screen_h") or 0
        self.aspect = h / w if w and h else 9 / 16
        self.caption = caption or f"{index + 1}  ·  {i['n_points']} pts"
        when = datetime.datetime.fromtimestamp(i["t0_ns"] / 1e9).strftime("%Y-%m-%d")
        self.detail = f"{when} · {i.get('app') or i.get('source')}"
        font = self.font()
        bold = QFont(font)
        bold.setBold(True)
        self.small = QFont(font)
        self.small.setPointSizeF(max(font.pointSizeF() * 0.85, 6.0))
        self.bold = bold
        self.line_h = QFontMetrics(bold).height()
        self.setFixedSize(THUMB, THUMB + self.line_h + QFontMetrics(self.small).height() + 6)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(f"id {line.id}\n{i.get('recording')}\n{i['n_points']} points · {i['duration_s']:.1f} s")

    def set_current(self, current: bool) -> None:
        if current != self.current:
            self.current = current
            self.update()

    def set_excluded(self, excluded: bool) -> None:
        if excluded != self.excluded:
            self.excluded = excluded
            self.update()

    def set_stretch(self, stretch: float) -> None:
        if stretch != self.stretch:
            self.stretch = stretch
            self.update()

    def enterEvent(self, event):
        self.hover = True
        self.update()

    def leaveEvent(self, event):
        self.hover = False
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            self.picked.emit(self.index)

    def paintEvent(self, event):
        pal = self.palette()
        ink, mid, hi = pal.color(QPalette.Text), pal.color(QPalette.Mid), pal.color(QPalette.Highlight)
        if self.excluded:
            ink = pal.color(QPalette.PlaceholderText)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(round_pen(hi, 2) if self.current else Qt.NoPen)
        p.setBrush(pal.color(QPalette.AlternateBase if self.hover else QPalette.Base))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)

        if len(self.shape) >= 2:
            box = QRectF(10, 10, THUMB - 20, THUMB - 20)
            p.setBrush(Qt.NoBrush)
            wide = (self.stretch, 1.0)
            if self.overlay is None:
                pts = fit_box(self.shape * wide, box)
            else:
                both = fit_box(np.concatenate([self.shape, self.overlay]) * wide, box)
                pts, ghost = both[: len(self.shape)], both[len(self.shape) :]
                faint = QColor(hi)
                faint.setAlpha(110)
                p.setPen(round_pen(faint, 1.5))
                p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in ghost]))
            p.setPen(round_pen(ink, 1.5))
            p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in pts]))
            p.setPen(Qt.NoPen)
            p.setBrush(ink)
            p.drawEllipse(QPointF(*pts[0]), 2.8, 2.8)

        if self.excluded:
            p.setPen(round_pen(QColor(200, 60, 50), 2))
            p.drawLine(QPointF(10, 10), QPointF(THUMB - 10, THUMB - 10))
            p.drawLine(QPointF(THUMB - 10, 10), QPointF(10, THUMB - 10))

        mw = 22.0
        mh = mw * self.aspect
        screen = QRectF(THUMB - 6 - mw, 6, mw, mh)
        p.setBrush(Qt.NoBrush)
        p.setPen(round_pen(mid, 1))
        p.drawRect(screen)
        p.setPen(Qt.NoPen)
        p.setBrush(hi)
        x0, y0 = self.points[0]
        p.drawEllipse(QPointF(screen.left() + x0 * mw, screen.top() + y0 * mh), 2.0, 2.0)

        p.setFont(self.bold)
        p.setPen(ink)
        p.drawText(QRectF(8, THUMB, THUMB - 16, self.line_h), Qt.AlignLeft, self.caption)
        p.setFont(self.small)
        p.setPen(pal.color(QPalette.PlaceholderText))
        metrics = QFontMetrics(self.small)
        p.drawText(
            QRectF(8, THUMB + self.line_h, THUMB - 16, metrics.height()),
            Qt.AlignLeft,
            metrics.elidedText(self.detail, Qt.ElideRight, THUMB - 16),
        )


class FlowLayout(QLayout):
    def __init__(self):
        super().__init__()
        self.items = []
        self.setSpacing(8)
        self.setContentsMargins(8, 8, 8, 8)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, index):
        return self.items[index] if 0 <= index < len(self.items) else None

    def takeAt(self, index):
        return self.items.pop(index) if 0 <= index < len(self.items) else None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._place(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._place(rect, move=True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self.items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _place(self, rect: QRect, move: bool) -> int:
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, row = area.x(), area.y(), 0
        for item in self.items:
            hint = item.sizeHint()
            if x + hint.width() > area.right() + 1 and row > 0:
                x, y, row = area.x(), y + row + self.spacing(), 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self.spacing()
            row = max(row, hint.height())
        return y + row - rect.y() + m.bottom()


class Tiles(QWidget):
    picked = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.label = QLabel()
        self.flow = FlowLayout()
        host = QWidget()
        host.setLayout(self.flow)
        scroll = QScrollArea(widgetResizable=True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(host)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.label)
        layout.addWidget(scroll, 1)
        self.tiles: list[Tile] = []
        self.stretch = 1.0

    def show_lines(self, shown: list, label: str, shapes=None, overlay=None, captions=None) -> None:
        while self.flow.count():
            self.flow.takeAt(0).widget().deleteLater()
        self.tiles = [
            Tile(
                i,
                line,
                None if shapes is None else shapes[i],
                overlay,
                None if captions is None else captions[i],
                self.stretch,
            )
            for i, line in enumerate(shown)
        ]
        for tile in self.tiles:
            tile.picked.connect(self.picked.emit)
            self.flow.addWidget(tile)
        self.label.setText(label)

    def set_current(self, line_id: int | None) -> None:
        for tile in self.tiles:
            tile.set_current(tile.line.id == line_id)

    def set_excluded(self, ids: set[int]) -> None:
        for tile in self.tiles:
            tile.set_excluded(tile.line.id in ids)

    def set_stretch(self, stretch: float) -> None:
        """Draw the shapes this much wider than tall, for coordinates that are fractions of a non-square frame."""
        self.stretch = stretch
        for tile in self.tiles:
            tile.set_stretch(stretch)


class Canvas(QWidget):
    """A frame to draw in, 16:9 unless set_aspect says otherwise.

    With `strokes` 1 a new stroke replaces the one before; with more, each new stroke is
    added until that many are there. `drawn` fires on release. `queries` holds the strokes
    in the order drawn and `query` the latest, as fractions of the frame's width and height.
    set_highlight makes one stroke stand out from the others.
    """

    drawn = pyqtSignal()

    def __init__(self, strokes: int = 1):
        super().__init__()
        self.limit = max(1, strokes)
        self.queries: list[np.ndarray] = []
        self.stroke: list[tuple[float, float]] = []
        self.colours: list[QColor] = []
        self.labels: list[str] = []
        self.highlight: int | None = None
        self.aspect = SCREEN_ASPECT
        self.setMinimumSize(240, 135)
        self.setCursor(Qt.CrossCursor)

    @property
    def query(self) -> np.ndarray | None:
        return self.queries[-1] if self.queries else None

    @property
    def full(self) -> bool:
        return self.limit > 1 and len(self.queries) >= self.limit

    def set_aspect(self, height_over_width: float) -> None:
        self.aspect = height_over_width
        self.update()

    def set_colours(self, colours: list[QColor], labels: list[str] | None = None) -> None:
        """A colour and a label per stroke in the order drawn. Strokes past the list are plain."""
        self.colours, self.labels = list(colours), list(labels or [])
        self.update()

    def set_highlight(self, index: int | None) -> None:
        """Draw this stroke heavier and the others faint, None for all alike."""
        if index != self.highlight:
            self.highlight = index
            self.update()

    def frame(self) -> QRectF:
        width = min(self.width() - 8, (self.height() - 8) / self.aspect)
        height = width * self.aspect
        return QRectF((self.width() - width) / 2, (self.height() - height) / 2, width, height)

    def _normalised(self, pos) -> tuple[float, float]:
        r = self.frame()
        return ((pos.x() - r.left()) / r.width(), (pos.y() - r.top()) / r.height())

    def _take(self, pts: np.ndarray) -> None:
        self.queries = [*self.queries, pts] if self.limit > 1 else [pts]
        self.update()
        self.drawn.emit()

    def clear(self) -> None:
        self.queries, self.stroke = [], []
        self.update()

    def undo(self) -> bool:
        """Take the latest stroke away. False when there was none."""
        if not self.queries:
            return False
        self.queries = self.queries[:-1]
        self.update()
        return True

    def set_query(self, pts: np.ndarray) -> None:
        """Replace whatever is drawn with this one stroke."""
        self.queries = []
        self._take(np.asarray(pts, dtype=float))

    @staticmethod
    def usable(pts: np.ndarray) -> bool:
        """Whether there is enough of a stroke to search for: more than a dot."""
        return len(pts) >= 2 and float(np.ptp(pts, axis=0).max()) > MIN_STROKE_EXTENT

    def add_query(self, pts: np.ndarray) -> bool:
        """Add a stroke as if it had been drawn. False when no more fit or it is only a dot."""
        pts = np.asarray(pts, dtype=float).reshape(-1, 2)
        if self.full or not self.usable(pts):
            return False
        self._take(pts)
        return True

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and not self.full:
            self.stroke = [self._normalised(event.pos())]
            self.update()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton and self.stroke:
            self.stroke.append(self._normalised(event.pos()))
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        pts, self.stroke = np.asarray(self.stroke, dtype=float).reshape(-1, 2), []
        if self.usable(pts):
            self._take(pts)
        self.update()

    def paintEvent(self, event):
        pal = self.palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.frame()
        p.setPen(round_pen(pal.color(QPalette.Mid), 1))
        p.setBrush(pal.color(QPalette.Base))
        p.drawRect(r)
        shown = [] if self.limit == 1 and self.stroke else [q.tolist() for q in self.queries]
        if len(self.stroke) >= 2:
            shown.append(self.stroke)
        marked = self.highlight if self.highlight is not None and self.highlight < len(shown) else None
        for n, stroke in sorted(enumerate(shown), key=lambda numbered: numbered[0] == marked):
            colour = QColor(self.colours[n] if n < len(self.colours) else pal.color(QPalette.Text))
            if marked is not None and n != marked:
                colour.setAlpha(DIMMED_ALPHA)
            pts = [QPointF(r.left() + x * r.width(), r.top() + y * r.height()) for x, y in stroke]
            p.setBrush(Qt.NoBrush)
            p.setPen(round_pen(colour, HIGHLIGHT_WIDTH if n == marked else STROKE_WIDTH))
            p.drawPolyline(QPolygonF(pts))
            p.setPen(Qt.NoPen)
            p.setBrush(colour)
            p.drawEllipse(pts[0], 3, 3)
            if n < len(self.labels):
                p.setPen(colour)
                p.drawText(pts[0] + QPointF(6, -5), self.labels[n])
        p.setPen(pal.color(QPalette.PlaceholderText))
        if not shown:
            p.drawText(r, Qt.AlignCenter, "draw a stroke" if self.limit == 1 else f"draw up to {self.limit} strokes")
        elif self.full:
            p.drawText(r.adjusted(6, 4, -6, -4), Qt.AlignBottom | Qt.AlignLeft, f"{self.limit} strokes is the most")


class SimilarPanel(QGroupBox):
    """Drawing canvas, measure, invariances and candidate count. `changed` means: search again.

    `strokes` is how many strokes the canvas holds at once: `drawing()` is the latest, `drawings()` all.
    """

    changed = pyqtSignal()
    cleared = pyqtSignal()

    def __init__(
        self, candidates: int = SIMILAR_CANDIDATES, ignore: similar.Invariance | None = None, strokes: int = 1
    ):
        super().__init__("Find similar")
        self.timer = QTimer(self, singleShot=True, interval=DEBOUNCE_MS, timeout=self.changed.emit)
        self.canvas = Canvas(strokes)
        self.canvas.drawn.connect(self.changed.emit)
        self.metric = QComboBox()
        for key, metric in similar.METRICS.items():
            self.metric.addItem(metric.label, key)
            self.metric.setItemData(self.metric.count() - 1, metric.about, Qt.ToolTipRole)
        self.metric.currentIndexChanged.connect(self.changed.emit)
        defaults = ignore or similar.Invariance()
        self.ignore = {
            name: QCheckBox(name, checked=getattr(defaults, name))
            for name in ("position", "size", "rotation", "direction")
        }
        grid = QGridLayout()
        for n, box in enumerate(self.ignore.values()):
            grid.addWidget(box, n // 2, n % 2)
            box.toggled.connect(self.changed.emit)
        self.candidate_count = QSpinBox(minimum=1000, maximum=100000, singleStep=1000, value=candidates)
        self.candidate_count.valueChanged.connect(self.timer.start)
        self.buttons = QHBoxLayout()
        self.own_buttons = 0
        self.own_rows = 0
        if strokes > 1:
            undo_button = QPushButton("undo")
            undo_button.setToolTip("take the latest stroke away")
            undo_button.clicked.connect(self.undo)
            self.buttons.addWidget(undo_button)
        clear_button = QPushButton("clear drawing")
        clear_button.clicked.connect(self.clear)
        self.buttons.addWidget(clear_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.canvas, 1)
        form = QFormLayout()
        form.addRow("measure", self.metric)
        form.addRow("ignore", grid)
        form.addRow("candidates", self.candidate_count)
        layout.addLayout(form)
        layout.addLayout(self.buttons)
        self.setFixedWidth(330)

    def add_button(self, text: str, clicked) -> QPushButton:
        """A button of the caller's own in front of undo and clear, for instance to put a stroke on the canvas."""
        button = QPushButton(text)
        button.clicked.connect(lambda: clicked())
        self.buttons.insertWidget(self.own_buttons, button)
        self.own_buttons += 1
        return button

    def add_row(self, widget: QWidget) -> None:
        """A widget of the caller's own right under the canvas, below those added before."""
        self.own_rows += 1
        self.layout().insertWidget(self.own_rows, widget)

    def drawing(self) -> np.ndarray | None:
        return self.canvas.query

    def drawings(self) -> list[np.ndarray]:
        return list(self.canvas.queries)

    def metric_key(self) -> str:
        return self.metric.currentData()

    def invariance(self) -> similar.Invariance:
        return similar.Invariance(**{name: box.isChecked() for name, box in self.ignore.items()})

    def candidate_limit(self) -> int:
        return self.candidate_count.value()

    def clear(self) -> None:
        self.canvas.clear()
        self.cleared.emit()

    def undo(self) -> None:
        if self.canvas.undo():
            (self.changed if self.canvas.queries else self.cleared).emit()


@dataclass
class SearchOutcome:
    frame: object
    pts: np.ndarray
    metric: str
    invariance: similar.Invariance
    result: similar.Result
    drawn: np.ndarray | None = None

    def ranked(self) -> list[int]:
        """Candidate indices by distance, finite distances only."""
        return [int(k) for k in self.result.order if np.isfinite(self.result.dist[k])]

    def line(self, k: int) -> lines.Line:
        return lines.line_from_frame(self.frame, self.pts, k)

    def shape(self, k: int) -> np.ndarray:
        """Candidate k as the search laid it next to the query, for when Result.cand was not kept."""
        placed = similar.alignment(
            self.pts[k], self.result.query, self.invariance, reversed=bool(self.result.reversed[k])
        )
        return placed.apply(self.pts[k])


class _Done(QObject):
    done = pyqtSignal(int, object)


class Searcher(QObject):
    """Runs candidate fetch plus similarity search off the GUI thread, newest request wins.

    `search` looks for one drawing and answers on `found` with a SearchOutcome. `search_each`
    looks for several against the same candidates and answers on `found_each` with one
    outcome per drawing; those come without Result.cand, which is as large as the candidate
    set, see SearchOutcome.shape. Candidates and results are kept between requests, so a
    request that only adds a drawing only searches for that one.

    While it works it says where it stands on `progress` (a text, how many searches are done
    and how many there are, 0 when it cannot tell), and `idle` when nothing is left to do.
    """

    found = pyqtSignal(int, object)
    found_each = pyqtSignal(int, object)
    failed = pyqtSignal(object)
    progress = pyqtSignal(str, int, int)
    idle = pyqtSignal()

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.jobs = ThreadPoolExecutor(max_workers=1)
        self.generation = 0
        self.running = 0
        self.deliver = None
        self._candidates_key = None
        self._candidates = None
        self._results: dict = {}
        self._done = _Done()
        self._done.done.connect(self._on_done, Qt.QueuedConnection)

    def invalidate(self) -> int:
        self.generation += 1
        return self.generation

    def search(
        self, filters: dict, sort: str, seed: int, limit: int, metric: str, inv: similar.Invariance, drawn
    ) -> int:
        def deliver(generation: int, outcomes: list[SearchOutcome]) -> None:
            self.found.emit(generation, outcomes[0])

        return self._start(filters, sort, seed, limit, metric, inv, [drawn], True, deliver)

    def search_each(
        self, filters: dict, sort: str, seed: int, limit: int, metric: str, inv: similar.Invariance, drawings: list
    ) -> int:
        return self._start(filters, sort, seed, limit, metric, inv, drawings, False, self.found_each.emit)

    def _start(self, filters, sort, seed, limit, metric, inv, drawings, keep_cand, deliver) -> int:
        generation = self.invalidate()
        self.deliver = deliver
        key = (tuple(sorted(filters.items())), sort, seed, limit)
        drawings = [np.asarray(d, dtype=float).copy() for d in drawings]

        def one(drawn: np.ndarray, pts: np.ndarray) -> similar.Result:
            result = similar.search(metric, drawn, pts, inv)
            if not keep_cand:
                result.cand = np.empty((0, *result.cand.shape[1:]))
            return result

        def work():
            if generation != self.generation:
                return None
            if key != self._candidates_key:
                self.progress.emit(f"loading {limit:,} candidates", 0, 0)
                self._candidates, self._results = lines.candidates(filters, sort, seed, limit), {}
                self._candidates_key = key
            frame, pts = self._candidates
            wanted = [(metric, inv, keep_cand, drawn.tobytes()) for drawn in drawings]
            todo = len({w for w in wanted if w not in self._results})
            found: dict = {}
            for n, (w, drawn) in enumerate(zip(wanted, drawings)):
                if w in found:
                    continue
                known = self._results.get(w)
                if known is None:
                    if generation != self.generation:
                        self._results.update(found)
                        return None
                    done = todo - len({w for w in wanted if w not in self._results and w not in found})
                    self.progress.emit(f"finding the relatives of stroke {n + 1}", done, todo if todo > 1 else 0)
                    known = one(drawn, pts)
                found[w] = known
            self._results = found
            return [SearchOutcome(frame, pts, metric, inv, found[w], d) for w, d in zip(wanted, drawings)]

        self.running += 1
        self.jobs.submit(work).add_done_callback(lambda f: self._done.done.emit(generation, f))
        return generation

    def _on_done(self, generation: int, future) -> None:
        self.running -= 1
        if generation == self.generation:
            try:
                outcomes = future.result()
            except Exception as error:
                self.failed.emit(error)
            else:
                self.deliver(generation, outcomes)
        if not self.running:
            self.idle.emit()

    def shutdown(self) -> None:
        self.jobs.shutdown(wait=False, cancel_futures=True)


class ProgressStrip(QWidget):
    """What is being worked on in the background: a text, a bar and how long it has taken so far.

    `tell(task, text, done, total)` shows a task; with `total` 0 the bar only shows that
    something is going on. `end(task)` takes the task away. Several tasks can be under way,
    the one told last is the one shown, and with none the strip is hidden.
    """

    def __init__(self, bar_width: int = PROGRESS_BAR_PX):
        super().__init__()
        self.tasks: dict[str, tuple[str, int, int]] = {}
        self.started: dict[str, float] = {}
        self.label = QLabel(alignment=Qt.AlignRight | Qt.AlignVCenter)
        self.bar = QProgressBar()
        self.bar.setFixedWidth(bar_width)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        self.clock = QTimer(self, interval=PROGRESS_CLOCK_MS, timeout=self._show)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.label)
        layout.addWidget(self.bar)
        self.hide()

    def tell(self, task: str, text: str, done: int = 0, total: int = 0) -> None:
        self.tasks.pop(task, None)
        self.tasks[task] = (text, done, total)
        self.started.setdefault(task, time.monotonic())
        self._show()

    def end(self, task: str) -> None:
        self.tasks.pop(task, None)
        self.started.pop(task, None)
        self._show()

    def _show(self) -> None:
        if not self.tasks:
            self.clock.stop()
            self.hide()
            return
        task, (text, done, total) = next(reversed(self.tasks.items()))
        seconds = int(time.monotonic() - self.started[task])
        self.label.setText(f"{text} · {seconds // 60}:{seconds % 60:02d}" if seconds >= ELAPSED_FROM_S else text)
        self.bar.setRange(0, max(total, 0))
        if total > 0:
            self.bar.setValue(min(max(done, 0), total))
        self.show()
        if not self.clock.isActive():
            self.clock.start()
