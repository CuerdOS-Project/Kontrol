from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPalette, QPen, QRegion
from PySide6.QtWidgets import QFrame, QGroupBox, QLabel, QWidget


def scaled_font(base: QFont, scale: float = 1.0, bold: bool = False, italic: bool = False) -> QFont:
    font = QFont(base)
    font.setPointSizeF(base.pointSizeF() * scale)
    font.setBold(bold)
    font.setItalic(italic)
    return font


def muted_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    label.setFont(scaled_font(label.font(), 0.9))
    return label


def mono_font(base: QFont, scale: float = 1.0) -> QFont:
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    font.setPointSizeF(base.pointSizeF() * scale)
    return font


def blend(a: QColor, b: QColor, t: float) -> QColor:
    """Mezcla `a` hacia `b` en proporción `t` (0..1)."""
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
    )


def set_text_color(label: QWidget, color: QColor) -> None:
    """Cambia el color del texto de un widget vía paleta (sin hojas de estilo)."""
    palette = label.palette()
    palette.setColor(QPalette.ColorRole.WindowText, color)
    label.setPalette(palette)


def accent_dark(palette: QPalette, amount: float = 0.6) -> QColor:
    """Énfasis de color oscuro: el color de resaltado del tema, oscurecido."""
    return blend(palette.color(QPalette.ColorRole.Highlight), QColor(0, 0, 0), amount)


class Surface(QFrame):
    """Superficie redondeada pintada con colores mezclados de la paleta."""

    def __init__(self, parent=None, radius: float = 10.0, tint: float = 0.05):
        super().__init__(parent)
        self._radius = radius
        self._tint = tint
        self._accent = False

    def set_accent(self, on: bool) -> None:
        self._accent = on
        self.update()

    def surface_colors(self) -> tuple[QColor, QColor]:
        palette = self.palette()
        base = palette.color(QPalette.ColorRole.Base)
        text = palette.color(QPalette.ColorRole.WindowText)
        fill = blend(base, text, self._tint)
        border = line_color(palette)
        if self._accent:
            border = palette.color(QPalette.ColorRole.Highlight)
            fill = blend(base, palette.color(QPalette.ColorRole.AlternateBase), 1.0)
        return fill, border

    def paintEvent(self, event):
        fill, border = self.surface_colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(fill)
        painter.setPen(QPen(border, 1))
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.drawRoundedRect(rect, self._radius, self._radius)
        painter.end()


def line_color(palette: QPalette) -> QColor:
    """Color de las líneas de división: mezcla de fondo y texto, así siempre contrasta (Mid suele quedar casi igual…"""
    return blend(palette.color(QPalette.ColorRole.Window),
                 palette.color(QPalette.ColorRole.WindowText), 0.28)


def _paint_frame_shape(widget: QFrame) -> bool:
    """Dibuja con la paleta los marcos que algunos estilos dejan invisibles (HLine, VLine, StyledPanel, Box)."""
    shape = widget.frameShape()
    S = QFrame.Shape
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(line_color(widget.palette()), 1)
    painter.setPen(pen)
    r = widget.rect()
    if shape == S.HLine:
        y = r.height() // 2
        painter.drawLine(0, y, r.width(), y)
    elif shape == S.VLine:
        x = r.width() // 2
        painter.drawLine(x, 0, x, r.height())
    elif shape in (S.StyledPanel, S.Box, S.Panel):
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(r).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
    else:
        painter.end()
        return False
    painter.end()
    return True


class Frame(QFrame):
    """QFrame cuyas líneas y bordes se ven con cualquier estilo."""

    def paintEvent(self, event) -> None:
        if not _paint_frame_shape(self):
            super().paintEvent(event)


class FrameLabel(QLabel):
    """QLabel con marco visible (StyledPanel)."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        _paint_frame_shape(self)


class GroupBox(QGroupBox):
    """QGroupBox con borde redondeado visible, título interrumpiendo la línea."""

    def paintEvent(self, event) -> None:
        fm = self.fontMetrics()
        title = self.title()
        top = fm.height() // 2 + 1
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        group = (QPalette.ColorGroup.Active if self.isEnabled()
                 else QPalette.ColorGroup.Disabled)
        pal = self.palette()
        title_rect = QRect()
        if title:
            w = fm.horizontalAdvance(title) + 12
            align = self.alignment() & Qt.AlignmentFlag.AlignHorizontal_Mask
            if align == Qt.AlignmentFlag.AlignHCenter:
                x = (self.width() - w) // 2
            elif align == Qt.AlignmentFlag.AlignRight:
                x = self.width() - w - 12
            else:
                x = 12
            title_rect = QRect(x, 0, w, fm.height() + 2)
        # Borde, sin pasar por detrás del título
        painter.save()
        if title:
            clip = QRegion(self.rect()) - QRegion(title_rect)
            painter.setClipRegion(clip)
        painter.setPen(QPen(line_color(pal), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        rect = QRectF(0.5, top + 0.5, self.width() - 1, self.height() - top - 1)
        painter.drawRoundedRect(rect, 6, 6)
        painter.restore()
        if title:
            painter.setPen(pal.color(group, QPalette.ColorRole.WindowText))
            painter.drawText(title_rect, Qt.AlignmentFlag.AlignCenter, title)
        painter.end()
