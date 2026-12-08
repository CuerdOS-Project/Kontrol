"""core/settings_list.py — Grupos de filas redondeadas con separadores finos, al estilo de los ajustes del sistema."""
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QPainter, QPalette, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from core.sidebar import TILE, paint_tile
from core.theme import blend, line_color, scaled_font, Surface
from core.widgets import dim_label


class SettingsRow(QWidget):
    """Fila con mosaico de icono, título, subtítulo, valor o control a la derecha y, si es pulsable, flecha."""

    clicked = Signal()

    def __init__(self, title: str, subtitle: str = "", icon=None, value: str = "",
                 trailing: QWidget | None = None, clickable: bool = False, parent=None):
        super().__init__(parent)
        self._icon = icon  # clave de core/icons
        self._clickable = clickable
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, clickable)
        if clickable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14 + (TILE + 12 if icon is not None else 0), 10,
                               14 + (18 if clickable else 0), 10)
        lay.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title_label = QLabel(title)
        col.addWidget(self.title_label)
        self.subtitle_label = dim_label(subtitle)
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setVisible(bool(subtitle))
        col.addWidget(self.subtitle_label)
        lay.addLayout(col, 1)
        self.value_label = dim_label(value, small=False)
        self.value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.value_label.setVisible(bool(value))
        lay.addWidget(self.value_label)
        if trailing is not None:
            lay.addWidget(trailing)
        self.setMinimumHeight(max(48, TILE + 20) if icon is not None else 44)

    def set_value(self, value: str) -> None:
        self.value_label.setText(value)
        self.value_label.setVisible(bool(value))

    def set_subtitle(self, text: str) -> None:
        self.subtitle_label.setText(text)
        self.subtitle_label.setVisible(bool(text))

    def mouseReleaseEvent(self, event) -> None:
        if self._clickable and event.button() == Qt.MouseButton.LeftButton \
                and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

    def keyPressEvent(self, event) -> None:
        if self._clickable and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event) -> None:
        pal = self.palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._clickable and self.underMouse():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(blend(pal.color(QPalette.ColorRole.Base), pal.color(QPalette.ColorRole.Text), 0.06))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(4, 2, -4, -2), 6, 6)
        if self._icon is not None:
            tile = QRectF(14, (self.height() - TILE) / 2, TILE, TILE)
            paint_tile(p, tile, self._icon, pal, False, self.devicePixelRatioF())
        if self._clickable:
            cx, cy = self.width() - 18.0, self.height() / 2
            pen = QPen(pal.color(QPalette.ColorRole.PlaceholderText), 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.drawPolyline([QPointF(cx - 2.5, cy - 4.5), QPointF(cx + 2, cy), QPointF(cx - 2.5, cy + 4.5)])
        p.end()


class SettingsGroup(Surface):
    """Contenedor redondeado que apila filas separadas por una línea fina."""

    def __init__(self, parent=None):
        super().__init__(parent, radius=10, tint=0.0)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(1, 1, 1, 1)
        self._lay.setSpacing(0)
        self._rows: list[SettingsRow] = []

    def add_row(self, row: SettingsRow) -> SettingsRow:
        self._rows.append(row)
        self._lay.addWidget(row)
        return row

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        p.setPen(QPen(line_color(self.palette()), 1))
        for row in self._rows[:-1]:
            y = row.geometry().bottom()
            x0 = 14 + (TILE + 12 if row._icon is not None else 0)
            p.drawLine(x0, y, self.width() - 14, y)
        p.end()


class PageHero(QWidget):
    """Cabecera centrada de una página: imagen grande, título y descripción."""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 8)
        lay.setSpacing(4)
        lay.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title = QLabel()
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title.setFont(scaled_font(self.title.font(), 1.5, bold=True))
        self.caption = dim_label("", small=False)
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.caption.setWordWrap(True)
        for w in (self.image, self.title, self.caption):
            lay.addWidget(w)
