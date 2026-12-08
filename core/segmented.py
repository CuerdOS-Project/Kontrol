"""core/segmented.py — Control segmentado e indicador de estado, pintados con la paleta."""
from PySide6.QtWidgets import QWidget, QSizePolicy
from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QPainter, QPen, QColor, QPalette

from core.theme import line_color


class StatusDot(QWidget):
    """Punto de estado (solo informativo, no interactivo)."""

    COLORS = {"ok": QColor("#2ecc71"), "warn": QColor("#e5a50a"), "off": None}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(14, 14)
        self._state = "off"

    def set_state(self, state: str):
        self._state = state
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = self.COLORS.get(self._state) or self.palette().color(QPalette.ColorRole.Mid)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(3, 3, 8, 8)
        p.end()


class Segmented(QWidget):
    """Control segmentado de dos o más opciones (p. ej. 12 h | 24 h)."""

    changed = Signal(int)

    def __init__(self, labels: list[str], parent=None):
        super().__init__(parent)
        self._labels = labels
        self._index = 0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def index(self) -> int:
        return self._index

    def set_index(self, i: int, emit: bool = False):
        if i == self._index or not 0 <= i < len(self._labels):
            return
        self._index = i
        self.update()
        if emit:
            self.changed.emit(i)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        w = max(fm.horizontalAdvance(t) for t in self._labels) + 28
        return QSize(w * len(self._labels), max(fm.height() + 12, 28))

    def mousePressEvent(self, e):
        n = len(self._labels)
        self.set_index(min(n - 1, max(0, int(e.position().x() / (self.width() / n)))), True)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Up):
            self.set_index(self._index - 1, True)
        elif e.key() in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            self.set_index(self._index + 1, True)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, _):
        pal = self.palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        n = len(self._labels)
        r = self.rect().adjusted(0, 0, -1, -1)
        seg_w = self.width() / n
        p.setPen(QPen(line_color(pal), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, 6, 6)
        for i, text in enumerate(self._labels):
            seg = self.rect().adjusted(int(i*seg_w), 0, 0, 0)
            seg.setWidth(int(seg_w))
            on = i == self._index
            if on:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(pal.color(QPalette.ColorRole.Highlight))
                p.drawRoundedRect(seg.adjusted(2, 2, -2, -2), 4, 4)
            role = QPalette.ColorRole.HighlightedText if on else QPalette.ColorRole.WindowText
            p.setPen(pal.color(role))
            p.drawText(seg, Qt.AlignmentFlag.AlignCenter, text)
        if self.hasFocus():
            p.setPen(QPen(pal.color(QPalette.ColorRole.Highlight), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, 6, 6)
        p.end()
