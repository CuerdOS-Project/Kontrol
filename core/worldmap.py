"""core/worldmap.py — Mapamundi clicable por regiones."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QPainter, QPainterPath,
                           QPalette, QPen, QPolygonF)
from PySide6.QtWidgets import QSizePolicy, QWidget

from core.worldmap_data import COUNTRIES, HEIGHT, WIDTH

# Tono (0-359) de cada región; la luminosidad se adapta al tema claro/oscuro.
_HUES = (28, 205, 130, 275, 345, 48)
# Posición de la etiqueta de cada región (lon, lat)
_LABEL_AT = ((-118, 6), (-100, 52), (-58, -34), (14, 58), (110, 30), (22, 5))


def _xy(lon: float, lat: float) -> tuple[float, float]:
    return (lon + 180) * 10, (84 - lat) * 10


class WorldMap(QWidget):
    regionPicked = Signal(int)       # 0-5, o -1 = todas

    def __init__(self, names: list[str], counts: list[int], parent=None):
        super().__init__(parent)
        self._names, self._counts = names, counts
        self._sel = -1
        self._hover = -1
        self._markers: dict[str, bool] = {}          # ISO2 → ¿es el idioma en uso?
        self._paths: list[tuple[int, str, QPainterPath]] = []
        self._centers: dict[str, QPointF] = {}
        self._scale = 1.0
        self._off = QPointF(0, 0)
        self.setMouseTracking(True)
        self.setMinimumSize(420, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def sizeHint(self) -> QSize:
        return QSize(640, 290)

    # estado
    def set_region(self, idx: int):
        if idx != self._sel:
            self._sel = idx
            self.update()

    def set_markers(self, selected: str = "", applied: str = ""):
        m: dict[str, bool] = {}
        for code, is_applied in ((selected, False), (applied, True)):
            if code and len(code) >= 5 and code[2] == "_":
                m[code[3:5].upper()] = is_applied or m.get(code[3:5].upper(), False)
        self._markers = m
        self.update()

    # geometría
    def _layout(self):
        w, h = max(1, self.width()), max(1, self.height())
        s = min(w / WIDTH, h / HEIGHT)
        self._scale = s
        self._off = QPointF((w - WIDTH * s) / 2, (h - HEIGHT * s) / 2)
        self._paths = []
        self._centers = {}
        for reg, iso, cx, cy, rings in COUNTRIES:
            path = QPainterPath()
            for flat in rings:
                poly = QPolygonF([QPointF(self._off.x() + flat[i] * s,
                                          self._off.y() + flat[i + 1] * s)
                                  for i in range(0, len(flat), 2)])
                path.addPolygon(poly)
                path.closeSubpath()
            self._paths.append((reg, iso, path))
            self._centers[iso] = QPointF(self._off.x() + cx * s, self._off.y() + cy * s)

    def resizeEvent(self, e):
        self._layout()
        super().resizeEvent(e)

    def _pt(self, lon: float, lat: float) -> QPointF:
        x, y = _xy(lon, lat)
        return QPointF(self._off.x() + x * self._scale, self._off.y() + y * self._scale)

    def _region_at(self, pos: QPointF) -> int:
        for reg, _iso, path in self._paths:
            if path.contains(pos):
                return reg
        return -1

    # ratón
    def mouseMoveEvent(self, e):
        r = self._region_at(e.position())
        if r != self._hover:
            self._hover = r
            self.setCursor(Qt.CursorShape.PointingHandCursor if r >= 0
                           else Qt.CursorShape.ArrowCursor)
            self.setToolTip(f"{self._names[r]} · {self._counts[r]}" if r >= 0 else "")
            self.update()

    def leaveEvent(self, _e):
        if self._hover != -1:
            self._hover = -1
            self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.regionPicked.emit(self._region_at(e.position()))

    # dibujo
    def _fill(self, reg: int) -> QColor:
        dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        active = self._sel in (-1, reg)
        hot = reg == self._hover
        if dark:
            light = 66 if hot else 54 if active else 40
            sat = 130 if active else 60
        else:
            light = 150 if hot else 170 if active else 220
            sat = 150 if active else 40
        return QColor.fromHsl(_HUES[reg], sat, light)

    def paintEvent(self, _e):
        if not self._paths:
            self._layout()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        edge = pal.color(QPalette.ColorRole.Window)
        text = pal.color(QPalette.ColorRole.WindowText)
        for reg, _iso, path in self._paths:
            p.setPen(QPen(edge, 0.8))
            p.setBrush(self._fill(reg))
            p.drawPath(path)
        # contorno de la región elegida
        if self._sel >= 0:
            acc = pal.color(QPalette.ColorRole.Highlight)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(acc, 1.6))
            for reg, _iso, path in self._paths:
                if reg == self._sel:
                    p.drawPath(path)
        # etiquetas
        f = QFont(self.font())
        f.setPointSizeF(max(7.5, f.pointSizeF() * 0.9))
        f.setBold(True)
        p.setFont(f)
        fm = QFontMetrics(f)
        for reg, (lon, lat) in enumerate(_LABEL_AT):
            label = f"{self._names[reg]}  {self._counts[reg]}"
            c = self._pt(lon, lat)
            r = QRectF(0, 0, fm.horizontalAdvance(label) + 14, fm.height() + 6)
            r.moveCenter(c)
            r.moveLeft(max(2, min(r.left(), self.width() - r.width() - 2)))
            bg = QColor(pal.color(QPalette.ColorRole.Window))
            bg.setAlpha(215 if reg in (self._sel, self._hover) else 160)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(r, 8, 8)
            p.setPen(pal.color(QPalette.ColorRole.Highlight) if reg == self._sel else text)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, label)
        # marcadores de idioma (seleccionado / en uso)
        for iso, applied in self._markers.items():
            c = self._centers.get(iso)
            if c is None:
                continue
            acc = pal.color(QPalette.ColorRole.Highlight)
            p.setPen(QPen(pal.color(QPalette.ColorRole.Window), 1.5))
            p.setBrush(acc)
            p.drawEllipse(c, 5.5, 5.5)
            if applied:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(acc, 1.5))
                p.drawEllipse(c, 9.5, 9.5)
        p.end()
