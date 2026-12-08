"""native_theme.py — Helpers de tema nativo de Qt 6 (sin QSS)."""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QWidget


def scaled_font(base: QFont | None = None, scale: float = 1.0,
                bold: bool = False, italic: bool = False) -> QFont:
    """Fuente del sistema escalada en puntos (nunca en píxeles)."""
    font = QFont(base if base is not None else QApplication.font())
    size = font.pointSizeF()
    if size <= 0:
        size = 9.0
    font.setPointSizeF(size * scale)
    font.setBold(bold)
    font.setItalic(italic)
    return font


def set_text_color(widget: QWidget, color: QColor) -> None:
    """Cambia el color del texto de un widget mediante su paleta."""
    palette = widget.palette()
    palette.setColor(QPalette.ColorRole.WindowText, color)
    palette.setColor(QPalette.ColorRole.ButtonText, color)
    widget.setPalette(palette)


def readable_accent(window_color: QColor, highlight: QColor) -> QColor:
    """Variante del acento legible como texto sobre el fondo de la ventana: oscura en temas claros, clara en temas oscuros."""
    h, s, _l, a = highlight.getHsl()
    if h == -1:
        s = 0
    fixed = QColor()
    fixed.setHsl(h if h != -1 else 0, s,
                 95 if window_color.lightness() >= 128 else 190, a)
    return fixed
