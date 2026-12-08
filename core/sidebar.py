"""core/sidebar.py — Barra lateral estilo ajustes: píldora de selección, mosaico de icono y cabecera de cuenta."""
from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFont, QPainter, QPalette
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QWidget

from core.icons import icon_pixmap
from core.theme import blend

ROLE_HDR = Qt.ItemDataRole.UserRole + 3
ROLE_ICON = Qt.ItemDataRole.UserRole + 5
ITEM_H = 40
SPACER_H = 16
TILE = 28


def _pill_colors(pal: QPalette, selected: bool, hover: bool):
    if selected:
        return pal.color(QPalette.ColorRole.Highlight), pal.color(QPalette.ColorRole.HighlightedText)
    fill = blend(pal.color(QPalette.ColorRole.Base), pal.color(QPalette.ColorRole.Text), 0.08) if hover else None
    return fill, pal.color(QPalette.ColorRole.Text)


def paint_tile(p: QPainter, rect: QRectF, icon_key: str, pal: QPalette, selected: bool, dpr: float) -> None:
    base = pal.color(QPalette.ColorRole.Base)
    if selected:
        fill = blend(pal.color(QPalette.ColorRole.Highlight), pal.color(QPalette.ColorRole.HighlightedText), 0.22)
    else:
        fill = blend(base, pal.color(QPalette.ColorRole.Text), 0.08)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(fill)
    p.drawRoundedRect(rect, 7, 7)
    side = int(rect.width() * 0.68)
    glyph = pal.color(QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text)
    p.drawPixmap(int(rect.x() + (rect.width() - side) / 2), int(rect.y() + (rect.height() - side) / 2),
                 icon_pixmap(icon_key, glyph, side, dpr))


class NavDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        if index.data(ROLE_HDR):
            return QSize(0, SPACER_H)
        return QSize(0, ITEM_H)

    def paint(self, p: QPainter, option, index) -> None:
        if index.data(ROLE_HDR):
            return
        pal = option.palette
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        row = QRectF(option.rect).adjusted(8, 1, -8, -1)
        fill, fg = _pill_colors(pal, selected, hover)
        if fill is not None:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(row, 8, 8)
        tile = QRectF(row.x() + 8, row.y() + (row.height() - TILE) / 2, TILE, TILE)
        icon_key = index.data(ROLE_ICON)
        if icon_key:
            paint_tile(p, tile, icon_key, pal, selected, p.device().devicePixelRatioF())
        p.setPen(fg)
        p.setFont(option.font)
        text_rect = row.adjusted(8 + TILE + 10, 0, -8, 0)
        text = option.fontMetrics.elidedText(index.data() or "", Qt.TextElideMode.ElideRight, int(text_rect.width()))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        p.restore()


class AccountHeader(QWidget):
    """Entrada de la cuenta actual, arriba de la barra: avatar, nombre y tipo de cuenta."""

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._selected = False
        self._avatar = None
        self._name = ""
        self._detail = ""
        self.setFixedHeight(56)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def set_account(self, name: str, detail: str) -> None:
        self._name, self._detail = name, detail
        self.update()

    def set_avatar(self, pixmap) -> None:
        self._avatar = pixmap
        self.update()

    def set_selected(self, on: bool) -> None:
        self._selected = on
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event) -> None:
        pal = self.palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        row = QRectF(self.rect()).adjusted(8, 2, -8, -2)
        fill, fg = _pill_colors(pal, self._selected, self.underMouse())
        if fill is not None:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(row, 10, 10)
        d = 40
        av = QRectF(row.x() + 8, row.y() + (row.height() - d) / 2, d, d)
        if self._avatar is not None and not self._avatar.isNull():
            p.drawPixmap(av.toRect(), self._avatar)
        text_x = av.right() + 10
        text_w = int(row.right() - text_x - 8)
        bold = QFont(self.font())
        bold.setBold(True)
        p.setFont(bold)
        p.setPen(fg)
        fm = p.fontMetrics()
        p.drawText(QRectF(text_x, row.y() + 8, text_w, fm.height()),
                   Qt.AlignmentFlag.AlignVCenter, fm.elidedText(self._name, Qt.TextElideMode.ElideRight, text_w))
        small = QFont(self.font())
        small.setPointSizeF(max(7.0, small.pointSizeF() - 1))
        p.setFont(small)
        sub = pal.color(QPalette.ColorRole.HighlightedText if self._selected else QPalette.ColorRole.PlaceholderText)
        p.setPen(sub)
        fm = p.fontMetrics()
        p.drawText(QRectF(text_x, row.y() + 8 + bold.pointSizeF() * 1.9, text_w, fm.height()),
                   Qt.AlignmentFlag.AlignVCenter, fm.elidedText(self._detail, Qt.TextElideMode.ElideRight, text_w))
        p.end()
