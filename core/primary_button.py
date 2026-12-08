"""primary_button.py — Botón primario con el color Highlight de la paleta."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPen
from PySide6.QtWidgets import QPushButton


class PrimaryButton(QPushButton):
    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._radius = 5.0

    # colores por rol de paleta
    def _fg(self) -> QColor:
        return self.palette().color(QPalette.ColorRole.HighlightedText)

    def _border(self) -> QColor:
        pal = self.palette()
        if not self.isEnabled():
            return pal.color(QPalette.ColorRole.Mid)
        return pal.color(QPalette.ColorRole.Highlight).darker(125)

    def _bg(self) -> QColor:
        pal = self.palette()
        hl = pal.color(QPalette.ColorRole.Highlight)
        if not self.isEnabled():
            return pal.color(QPalette.ColorRole.Midlight)
        if self.isDown():
            return hl.darker(115)
        if self.underMouse():
            return hl.lighter(110)
        return hl

    # dibujo
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setBrush(self._bg())
        painter.setPen(QPen(self._border(), 1))
        painter.drawRoundedRect(rect, self._radius, self._radius)

        text = self.text()
        if text:
            fg = self._fg()
            if not self.isEnabled():
                fg.setAlphaF(0.5)
            painter.setPen(fg)
            fm = painter.fontMetrics()
            icon = self.icon()
            isz = self.iconSize().width() if not icon.isNull() else 0
            gap = 6 if isz else 0
            total = isz + gap + fm.horizontalAdvance(text)
            x = (self.width() - total) / 2
            if isz:
                mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
                icon.paint(painter, int(x), (self.height() - isz) // 2, isz, isz,
                           Qt.AlignmentFlag.AlignCenter, mode)
            painter.drawText(QPointF(x + isz + gap,
                                     (self.height() + fm.ascent() - fm.descent()) / 2),
                             text)
        painter.end()

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        isz = self.iconSize().width() if not self.icon().isNull() else 0
        w = fm.horizontalAdvance(self.text()) + isz + (6 if isz else 0) + 32
        return QSize(w, max(fm.height() + 14, 30))

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()

    def changeEvent(self, event):
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            self.update()
        super().changeEvent(event)
