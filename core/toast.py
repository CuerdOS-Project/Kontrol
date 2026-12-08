"""core/toast.py — Notificaciones flotantes temporales (toasts)."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget

from core.theme import blend

_MARGIN = 20
_PAD_X, _PAD_Y = 16, 11
_OK = QColor("#2e9e5b")
_ERR = QColor("#cf3b3b")


class Toast(QWidget):
    def __init__(self, window: QWidget, text: str, detail: str = "",
                 kind: str = "ok", ms: int = 3200):
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._text, self._detail, self._kind = text, detail, kind
        self._effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._effect)
        self._effect.setOpacity(0.0)

        fm = self.fontMetrics()
        self._icon_w = 22
        text_w = max(fm.horizontalAdvance(text),
                     fm.horizontalAdvance(detail) if detail else 0)
        max_w = max(240, min(460, window.width() - 2 * _MARGIN))
        w = min(max_w, self._icon_w + text_w + 2 * _PAD_X + 6)
        h = 2 * _PAD_Y + fm.height() + (fm.height() + 2 if detail else 0)
        self.resize(w, h)
        self._place()

        self._fade = QPropertyAnimation(self._effect, b"opacity", self)
        self._fade.setDuration(180)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self.show()
        self.raise_()
        self._fade.start()
        QTimer.singleShot(ms, self._dismiss)

    def _place(self) -> None:
        win = self.parentWidget()
        self.move(win.width() - self.width() - _MARGIN,
                  win.height() - self.height() - _MARGIN - 56)

    def _dismiss(self) -> None:
        self._fade.setDirection(QPropertyAnimation.Direction.Backward)
        self._fade.finished.connect(self.deleteLater)
        self._fade.start()

    def paintEvent(self, _event) -> None:
        pal = self.palette()
        bg = blend(pal.color(QPalette.ColorRole.Window),
                   pal.color(QPalette.ColorRole.WindowText), 0.88)
        fg = pal.color(QPalette.ColorRole.Window)
        accent = _OK if self._kind == "ok" else _ERR
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(self.rect()), 9, 9)
        # Icono de estado
        d = 16
        cy = _PAD_Y + self.fontMetrics().height() / 2
        p.setBrush(accent)
        p.drawEllipse(QRectF(_PAD_X, cy - d / 2, d, d))
        p.setPen(QColor("white"))
        mark = "✓" if self._kind == "ok" else "!"
        p.drawText(QRectF(_PAD_X, cy - d / 2, d, d), Qt.AlignmentFlag.AlignCenter, mark)
        # Texto
        fm = self.fontMetrics()
        x = _PAD_X + self._icon_w
        p.setPen(fg)
        p.drawText(QRectF(x, _PAD_Y, self.width() - x - _PAD_X, fm.height()),
                   Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(self._text, Qt.TextElideMode.ElideRight,
                                 self.width() - x - _PAD_X))
        if self._detail:
            faded = QColor(fg)
            faded.setAlphaF(0.7)
            p.setPen(faded)
            p.drawText(QRectF(x, _PAD_Y + fm.height() + 2,
                              self.width() - x - _PAD_X, fm.height()),
                       Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(self._detail, Qt.TextElideMode.ElideRight,
                                     self.width() - x - _PAD_X))
        p.end()


def show_toast(widget: QWidget, text: str, detail: str = "",
               kind: str = "ok", ms: int = 3200) -> None:
    """Muestra un toast sobre la ventana que contiene `widget`."""
    win = widget.window()
    old = getattr(win, "_kontrol_toast", None)
    if old is not None:
        try:
            old.deleteLater()
        except RuntimeError:
            pass
    toast = Toast(win, text, detail, kind, ms)
    win._kontrol_toast = toast
