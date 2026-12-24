"""panels/displays_panel.py — Monitores: disposición, resolución, escala y giro en Sway / labwc.

Usa swaymsg (Sway) o wlr-randr (labwc y otros wlroots). Al conservar los cambios se guardan para los
próximos inicios de sesión: en Sway con un include, en labwc con un perfil de kanshi (ver core/displays.py).
"""
from __future__ import annotations

import shiboken6
from PySide6.QtCore import QPointF, QRectF, QSize, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPixmap, QFontMetrics, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QGraphicsItem,
    QFrame, QGraphicsLineItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView, QGridLayout,
    QHBoxLayout, QLabel, QPushButton, QScrollArea, QSlider, QSpinBox, QRadioButton, QToolButton, QVBoxLayout, QWidget,
)

from core import displays, screentools, xscale
from core.bg import run_async
from core.displays import Mode, Output
from core.primary_button import PrimaryButton
from core.toast import show_toast
from core.translations import ftr, language_signals, tr
from core.widgets import dim_label

REVERT_SECONDS = 15
SNAP_DISTANCE = 60          # px lógicos
_PARK_GAP = 120
_COMPACT_WIDTH = 600        # por debajo, el formulario pasa a una columna

_TRANSFORM_LABELS = {
    "normal": "Normal",
    "90": "Rotated 90°",
    "180": "Rotated 180°",
    "270": "Rotated 270°",
    "flipped": "Mirrored",
    "flipped-90": "Mirrored, rotated 90°",
    "flipped-180": "Mirrored, rotated 180°",
    "flipped-270": "Mirrored, rotated 270°",
}


# Lienzo

class _MonitorItem(QGraphicsRectItem):
    def __init__(self, out: Output, canvas: "_Canvas"):
        super().__init__()
        self.out = out
        self.canvas = canvas
        self._syncing = False
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def sync(self, park: QPointF | None = None) -> None:
        self._syncing = True
        w, h = self.out.logical_size()
        self.setRect(0, 0, w, h)
        movable = self.out.enabled
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, movable)
        self.setScale(1.0 if movable else 0.4)          # los desactivados se dibujan en pequeño
        self.setPos(QPointF(self.out.x, self.out.y) if movable else (park or QPointF(0, 0)))
        self._syncing = False
        self.update()

    def itemChange(self, change, value):
        if not self._syncing and self.out.enabled:
            if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange:
                return self.canvas.snap(self, value)
            if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
                self.out.x, self.out.y = round(value.x()), round(value.y())
                self.canvas.moved.emit(self.out)
        return super().itemChange(change, value)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self.canvas.drag_finished.emit()

    def paint(self, painter: QPainter, _option, _widget=None):
        pal = QApplication.palette()
        r = self.rect()
        on = self.out.enabled
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fill = pal.color(QPalette.ColorRole.Base if on else QPalette.ColorRole.Window)
        painter.setBrush(fill)
        sel = self.isSelected()
        pen_color = pal.color(QPalette.ColorRole.Highlight if sel else QPalette.ColorRole.Mid)
        pen = QPen(pen_color, 3 if sel else 1.5)
        pen.setCosmetic(True)
        if not on:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawRoundedRect(r, 14, 14)

        text = pal.color(QPalette.ColorRole.Text if on else QPalette.ColorRole.PlaceholderText)
        painter.setPen(text)
        k = painter.worldTransform().m11() or 1.0          # el texto mide lo mismo en pantalla
        size = max(8, round(12 / k))
        font = QFont(painter.font())
        font.setPixelSize(size)
        font.setBold(True)
        painter.setFont(font)
        fm = QFontMetrics(font)
        pad = 8 / k
        lines = [("★ " if self.out.primary and on else "") + self.out.name]
        if self.out.mode and r.width() * k >= 130:           # monitor pequeño en pantalla: solo el nombre
            lines.append(f"{self.out.mode.size_label}  {self.out.mode.hz:.0f} Hz")
        if not on and r.width() * k >= 90:
            lines.append(tr("Disabled"))
        fits = max(1, int((r.height() - 2 * pad) // fm.lineSpacing()))
        width = max(1, int(r.width() - 2 * pad))
        lines = [fm.elidedText(t, Qt.TextElideMode.ElideRight, width) for t in lines[:fits]]
        painter.drawText(r, Qt.AlignmentFlag.AlignCenter, "\n".join(lines))
        if on and self.out.transform != "normal" and r.width() * k >= 130 and r.height() * k >= 70:
            font.setBold(False)
            font.setPixelSize(round(size * 0.85))
            painter.setFont(font)
            painter.drawText(r.adjusted(0, 0, -12, -8),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
                             tr(_TRANSFORM_LABELS[self.out.transform]))


class _Canvas(QGraphicsView):
    selected = Signal(object)          # Output | None
    moved = Signal(object)             # Output
    drag_finished = Signal()

    def __init__(self):
        super().__init__()
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._items: list[_MonitorItem] = []
        self._cap = 680
        self.setMinimumHeight(140)
        self.setMaximumHeight(self._cap)
        self.setFrameShape(QGraphicsView.Shape.StyledPanel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setBackgroundBrush(QApplication.palette().color(QPalette.ColorRole.Window))
        self._scene.selectionChanged.connect(self._on_selection)
        self._guides: list[QGraphicsLineItem] = []
        self._margin = 0.0
        self._edge_warn = False
        self._overlaps: list[QRectF] = []
        self.drag_finished.connect(self._hide_guides)
        self.drag_finished.connect(self._clear_edge_warning)

    def _make_guides(self) -> None:
        pen = QPen(QApplication.palette().color(QPalette.ColorRole.Highlight), 1, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        self._guides = []
        for _ in range(2):
            line = QGraphicsLineItem()
            line.setPen(pen)
            line.setZValue(1000)
            line.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            line.setVisible(False)
            self._scene.addItem(line)
            self._guides.append(line)

    def _set_edge_warning(self, on: bool) -> None:
        if on != self._edge_warn:
            self._edge_warn = on
            self.viewport().update()

    def _clear_edge_warning(self) -> None:
        self._set_edge_warning(False)
        self.refit()                                    # al soltar, el lienzo vuelve a abarcar todos los monitores
        self._refresh_overlaps()

    def _refresh_overlaps(self, moving: tuple[_MonitorItem, int, int] | None = None) -> None:
        """Zonas donde dos monitores activos se pisan (con `moving` = posición provisional de uno)."""
        rects: list[tuple[_MonitorItem, QRectF]] = []
        for it in self._items:
            if not it.out.enabled:
                continue
            w, h = it.out.logical_size()
            x, y = (moving[1], moving[2]) if moving and moving[0] is it else (it.out.x, it.out.y)
            rects.append((it, QRectF(x, y, w, h)))
        found = []
        for i, (_, a) in enumerate(rects):
            for _, b in rects[i + 1:]:
                inter = a.intersected(b)
                if inter.width() > 0.5 and inter.height() > 0.5:
                    found.append(inter)
        if found != self._overlaps:
            self._overlaps = found
            self.viewport().update()

    def _pill(self, painter: QPainter, text: str, cx: float, cy: float, max_w: float) -> None:
        fm = painter.fontMetrics()
        text = fm.elidedText(text, Qt.TextElideMode.ElideRight, max(40, int(max_w) - 20))
        pill = QRectF(0, 0, fm.horizontalAdvance(text) + 20, fm.height() + 8)
        pill.moveCenter(QPointF(cx, cy))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(220, 53, 69))
        painter.drawRoundedRect(pill, 6, 6)
        painter.setPen(QColor("white"))
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._edge_warn and not self._overlaps:
            return
        red = QColor(220, 53, 69)
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = painter.font()
        font.setBold(True)
        painter.setFont(font)
        outer = self.mapFromScene(self._scene.sceneRect()).boundingRect().adjusted(1, 1, -1, -1)
        for zone in self._overlaps:
            r = self.mapFromScene(zone).boundingRect()
            fill = QColor(red)
            fill.setAlpha(110)
            painter.fillRect(r, fill)
            painter.setPen(QPen(red, 2, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(r)
        if self._edge_warn:
            band = max(6, round(self._margin * self.transform().m11() * 0.5))
            inner = outer.adjusted(band, band, -band, -band)
            path = QPainterPath()
            path.addRect(outer)
            path.addRect(inner)
            path.setFillRule(Qt.FillRule.OddEvenFill)
            fill = QColor(red)
            fill.setAlpha(70)
            painter.fillPath(path, fill)
            painter.setPen(QPen(red, 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(outer)
            self._pill(painter, tr("A monitor is leaving the edge margin of the canvas."),
                       outer.center().x(), outer.top() + band + painter.fontMetrics().height() / 2 + 8,
                       inner.width() - 24)
        if self._overlaps:
            self._pill(painter, tr("The monitors overlap: the image will overlap in that area."),
                       outer.center().x(), outer.bottom() - painter.fontMetrics().height() / 2 - 12,
                       outer.width() - 24)
        painter.end()

    def _hide_guides(self) -> None:
        for g in self._guides:
            g.setVisible(False)

    def _show_guides(self, gx: float | None, gy: float | None) -> None:
        if len(self._guides) != 2:
            return
        box = self._scene.sceneRect()
        vert, horiz = self._guides
        if gx is None:
            vert.setVisible(False)
        else:
            vert.setLine(gx, box.top(), gx, box.bottom())
            vert.setVisible(True)
        if gy is None:
            horiz.setVisible(False)
        else:
            horiz.setLine(box.left(), gy, box.right(), gy)
            horiz.setVisible(True)

    def set_outputs(self, outputs: list[Output], select: str | None = None) -> None:
        self._scene.blockSignals(True)
        self._scene.clear()
        self._items = []
        self._make_guides()
        for o in outputs:
            item = _MonitorItem(o, self)
            self._scene.addItem(item)
            self._items.append(item)
        self.sync_all()
        for item in self._items:
            item.setSelected(item.out.name == select)
        self._scene.blockSignals(False)
        self._on_selection()

    def sync_all(self) -> None:
        enabled = [i for i in self._items if i.out.enabled]
        for i in enabled:
            i.sync()
        bottom = max((i.out.y + i.out.logical_size()[1] for i in enabled), default=0)
        gap = _PARK_GAP // 2
        x = 0
        for i in self._items:
            if i.out.enabled:
                continue
            i.sync(QPointF(x, bottom + _PARK_GAP))
            x += i.out.logical_size()[0] * 0.4 + gap
        self.refit()
        self._refresh_overlaps()

    def refit(self) -> None:
        if not self._items:
            return
        box = QRectF()
        for it in self._items:
            box = box.united(it.sceneBoundingRect())
        m = max(60.0, box.width() * 0.03)
        self._margin = m
        box = box.adjusted(-m, -m, m, m)
        w = max(1, self.viewport().width())
        want = round(min(self._cap, max(140, w * box.height() / box.width())))
        if abs(want - self.height()) > 3:                 # el área sigue la proporción en resolución
            self.setMinimumHeight(want)
            self.setMaximumHeight(want)
        self._scene.setSceneRect(box)
        self.fitInView(box, Qt.AspectRatioMode.KeepAspectRatio)

    def set_cap(self, cap: int) -> None:
        cap = max(150, min(680, cap))
        if cap != self._cap:
            self._cap = cap
            self.refit()

    def current(self) -> Output | None:
        sel = self._scene.selectedItems()
        return sel[0].out if sel and isinstance(sel[0], _MonitorItem) else None

    def _on_selection(self) -> None:
        self.selected.emit(self.current())

    def snap(self, item: _MonitorItem, pos: QPointF) -> QPointF:
        """Imán a bordes y centros de los demás monitores; muestra las guías de la alineación elegida."""
        w, h = item.out.logical_size()
        x, y = round(pos.x()), round(pos.y())
        best_x = best_y = None                       # (posición del monitor, coordenada de la guía)
        for other in self._items:
            if other is item or not other.out.enabled:
                continue
            ow, oh = other.out.logical_size()
            ox, oy = other.out.x, other.out.y
            for cand, line in ((ox + ow, ox + ow), (ox - w, ox), (ox, ox), (ox + ow - w, ox + ow),
                               (round(ox + (ow - w) / 2), ox + ow / 2)):
                if abs(cand - x) <= SNAP_DISTANCE and (best_x is None or abs(cand - x) < abs(best_x[0] - x)):
                    best_x = (cand, line)
            for cand, line in ((oy + oh, oy + oh), (oy - h, oy), (oy, oy), (oy + oh - h, oy + oh),
                               (round(oy + (oh - h) / 2), oy + oh / 2)):
                if abs(cand - y) <= SNAP_DISTANCE and (best_y is None or abs(cand - y) < abs(best_y[0] - y)):
                    best_y = (cand, line)
        self._show_guides(best_x[1] if best_x else None, best_y[1] if best_y else None)
        fx = x if best_x is None else best_x[0]
        fy = y if best_y is None else best_y[0]
        self._set_edge_warning(not self._scene.sceneRect().contains(QRectF(fx, fy, w, h)))
        self._refresh_overlaps((item, fx, fy))
        return QPointF(fx, fy)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refit()


# Iconos de orientación e identificador de pantallas

def _rotation_icon(transform: str, color: QColor) -> QIcon:
    """Pantalla con la barra gruesa en el borde que ocupa la parte superior de la imagen."""
    pm = QPixmap(48, 48)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    turn = int(transform) if transform.isdigit() else 0
    landscape = turn in (0, 180)
    w, h = (36, 24) if landscape else (24, 36)
    r = QRectF((48 - w) / 2, (48 - h) / 2, w, h)
    pen = QPen(color, 2.4)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(r, 3, 3)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    t = 6
    bar = {0: QRectF(r.left(), r.top(), r.width(), t), 90: QRectF(r.left(), r.top(), t, r.height()),
           180: QRectF(r.left(), r.bottom() - t, r.width(), t), 270: QRectF(r.right() - t, r.top(), t, r.height())}[turn]
    p.drawRect(bar)
    p.end()
    return QIcon(pm)


class _IdentifyOverlay(QWidget):
    """Cartel translúcido a pantalla completa con el nombre del monitor; no recibe clics ni foco."""

    def __init__(self, screen, title: str, subtitle: str):
        flags = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
                 | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._title, self._sub = title, subtitle
        self.setScreen(screen)
        self.setGeometry(screen.geometry())

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(0, 0, 0, 110))
        box = QRectF(0, 0, min(self.width() * 0.8, 900), self.height() * 0.3)
        box.moveCenter(QPointF(self.width() / 2, self.height() / 2))
        path = QPainterPath()
        path.addRoundedRect(box, 24, 24)
        p.fillPath(path, QColor(20, 20, 20, 230))
        p.setPen(QColor(255, 255, 255))
        f = QFont(self.font())
        f.setBold(True)
        f.setPixelSize(max(24, round(box.height() * 0.34)))
        p.setFont(f)
        p.drawText(box.adjusted(16, 0, -16, -box.height() * 0.22), Qt.AlignmentFlag.AlignCenter, self._title)
        f.setBold(False)
        f.setPixelSize(max(12, round(box.height() * 0.13)))
        p.setFont(f)
        p.setPen(QColor(200, 200, 200))
        p.drawText(box.adjusted(16, box.height() * 0.6, -16, 0), Qt.AlignmentFlag.AlignCenter, self._sub)


# Diálogo de confirmación con cuenta atrás

class _ConfirmDialog(QDialog):
    """Acepta = conservar. Cerrar, cancelar o agotar el tiempo = revertir."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle(tr("Keep these display settings?"))
        self.setModal(True)
        self._left = REVERT_SECONDS
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 16)
        lay.setSpacing(12)
        title = QLabel(tr("Keep these display settings?"))
        f = title.font()
        f.setBold(True)
        title.setFont(f)
        lay.addWidget(title)
        self._lbl = QLabel()
        self._lbl.setWordWrap(True)
        lay.addWidget(self._lbl)
        row = QHBoxLayout()
        row.addStretch()
        revert = QPushButton(tr("Revert"))
        revert.clicked.connect(self.reject)
        keep = PrimaryButton(tr("Keep changes"))
        keep.setDefault(True)
        keep.clicked.connect(self.accept)
        row.addWidget(revert)
        row.addWidget(keep)
        lay.addLayout(row)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)
        self._update()

    def _update(self) -> None:
        self._lbl.setText(ftr("The previous settings will come back in {seconds} seconds if you don't answer.",
                              seconds=self._left))

    def _tick(self) -> None:
        self._left -= 1
        if self._left <= 0:
            self.reject()
        else:
            self._update()


# Panel

class DisplaysPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._outputs: list[Output] = []
        self._loaded: list[Output] = []
        self._dirty = False
        self._busy = False
        self._error = ""
        self._status = ("", {})
        self._building = False

        self._compact: bool | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(scroll, 1)
        page = QWidget()
        scroll.setWidget(page)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        self.lbl_hint = dim_label("", small=False)
        self.lbl_hint.setWordWrap(True)
        self.lbl_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.lbl_hint)

        self.canvas = _Canvas()
        self.canvas.selected.connect(self._on_selected)
        self.canvas.moved.connect(self._on_moved)
        self.canvas.drag_finished.connect(self._on_drag_finished)
        lay.addWidget(self.canvas)

        self.btn_identify = QPushButton()
        self.btn_identify.clicked.connect(self._identify)
        lay.addWidget(self.btn_identify, 0, Qt.AlignmentFlag.AlignHCenter)
        self._overlays: list[_IdentifyOverlay] = []

        form_row = QHBoxLayout()                # cuerpo centrado
        form_row.addStretch(1)
        form_row.addWidget(self._build_form(), 100)
        form_row.addStretch(1)
        lay.addLayout(form_row)

        opts_row = QHBoxLayout()                # opciones: una sola columna, centrada como el formulario
        opts_row.addStretch(1)
        opts = QWidget()
        opts.setMaximumWidth(900)
        ov = QVBoxLayout(opts)
        ov.setContentsMargins(0, 0, 0, 0)
        ov.setSpacing(6)
        for c in (self.chk_enabled, self.chk_primary, self.chk_vrr):
            ov.addWidget(c)
        opts_row.addWidget(opts, 100)
        opts_row.addStretch(1)
        lay.addLayout(opts_row)

        lay.addWidget(self._build_tools())

        self.lbl_info = dim_label("")
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_info.setVisible(False)             # ruta y herramienta: información de diagnóstico, no se muestra
        lay.addWidget(self.lbl_info)

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.status)
        lay.addStretch(1)

        self.btn_reload = QPushButton()
        self.btn_reload.clicked.connect(lambda: self.reload())
        self.btn_forget = QPushButton()
        self.btn_forget.clicked.connect(self._forget)
        self.btn_apply = PrimaryButton()
        self.btn_apply.clicked.connect(self._apply)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        root.addWidget(sep)
        footer = QWidget()                      # botones siempre visibles, fuera del scroll
        self._footer = QGridLayout(footer)
        self._footer.setContentsMargins(12, 8, 12, 10)
        self._footer.setHorizontalSpacing(8)
        self._footer.setVerticalSpacing(6)
        root.addWidget(footer)

        self._relayout()
        self._retranslate()
        language_signals.language_changed.connect(self._retranslate)
        self._load_tools()
        self.reload()

    # Construcción

    @staticmethod
    def _card(title_lbl: QLabel) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setFrameShape(QFrame.Shape.StyledPanel)
        v = QVBoxLayout(card)
        v.setContentsMargins(12, 10, 12, 12)
        v.setSpacing(8)
        f = title_lbl.font()
        f.setBold(True)
        title_lbl.setFont(f)
        v.addWidget(title_lbl)
        return card, v

    def _build_tools(self) -> QWidget:
        """Escalado de apps X11 y herramientas de pantalla (brillo, luz nocturna)."""
        outer = QWidget()
        row = QHBoxLayout(outer)
        row.setContentsMargins(0, 4, 0, 0)
        inner = QWidget()
        inner.setMaximumWidth(900)
        col = QVBoxLayout(inner)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(10)
        row.addStretch(1)
        row.addWidget(inner, 100)
        row.addStretch(1)

        # Apps X11 / XWayland
        self.lbl_x_title = QLabel()
        card, v = self._card(self.lbl_x_title)
        self.lbl_x_hint = dim_label("")
        self.lbl_x_hint.setWordWrap(True)
        v.addWidget(self.lbl_x_hint)
        self.rad_x_system = QRadioButton()
        self.rad_x_self = QRadioButton()
        self.rad_x_system.setChecked(True)
        v.addWidget(self.rad_x_system)
        v.addWidget(self.rad_x_self)
        self.rad_x_system.toggled.connect(self._on_x_mode)
        self.lbl_x_note = dim_label("")
        self.lbl_x_note.setWordWrap(True)
        v.addWidget(self.lbl_x_note)
        self._x_loading = False
        col.addWidget(card)

        # Brillo y luz nocturna
        self.lbl_t_title = QLabel()
        card2, v2 = self._card(self.lbl_t_title)
        g2 = QGridLayout()
        g2.setHorizontalSpacing(12)
        g2.setVerticalSpacing(8)
        self.lbl_bright = QLabel()
        self.sld_bright = QSlider(Qt.Orientation.Horizontal)
        self.sld_bright.setRange(1, 100)
        self.lbl_bright_val = QLabel("100 %")
        self.lbl_bright_val.setMinimumWidth(48)
        self._backlight: screentools.Backlight | None = None
        self._bright_timer = QTimer(self)
        self._bright_timer.setSingleShot(True)
        self._bright_timer.setInterval(150)
        self._bright_timer.timeout.connect(self._push_brightness)
        self.sld_bright.valueChanged.connect(self._on_bright)
        self.chk_night = QCheckBox()
        self.chk_night.toggled.connect(self._on_night)
        self.sld_night = QSlider(Qt.Orientation.Horizontal)
        self.sld_night.setRange(screentools.NIGHT_MIN_K, screentools.NIGHT_MAX_K)
        self.sld_night.setSingleStep(100)
        self.sld_night.setPageStep(500)
        self.sld_night.setValue(screentools.NIGHT_DEFAULT_K)
        self.lbl_night_val = QLabel()
        self.lbl_night_val.setMinimumWidth(48)
        self._night_timer = QTimer(self)
        self._night_timer.setSingleShot(True)
        self._night_timer.setInterval(300)
        self._night_timer.timeout.connect(self._push_night)
        self.sld_night.valueChanged.connect(self._on_night_temp)
        g2.addWidget(self.lbl_bright, 0, 0); g2.addWidget(self.sld_bright, 0, 1); g2.addWidget(self.lbl_bright_val, 0, 2)
        g2.addWidget(self.chk_night, 1, 0); g2.addWidget(self.sld_night, 1, 1); g2.addWidget(self.lbl_night_val, 1, 2)
        g2.setColumnStretch(1, 1)
        v2.addLayout(g2)
        self.lbl_t_note = dim_label("")
        self.lbl_t_note.setWordWrap(True)
        v2.addWidget(self.lbl_t_note)
        col.addWidget(card2)
        self._night_busy = False
        return outer

    def _build_form(self) -> QWidget:
        w = QWidget()
        g = self._grid = QGridLayout(w)
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(6)

        self.lbl_name = QLabel()
        self.lbl_name.setWordWrap(True)
        f = self.lbl_name.font()
        f.setBold(True)
        self.lbl_name.setFont(f)
        self.chk_enabled = QCheckBox()
        self.chk_enabled.toggled.connect(self._on_enabled)

        self.lbl_res, self.lbl_hz = QLabel(), QLabel()
        self.lbl_scale, self.lbl_rot, self.lbl_pos = QLabel(), QLabel(), QLabel()
        self.cmb_res, self.cmb_hz = QComboBox(), QComboBox()
        self.rot_box = QWidget()                      # orientación: cuatro iconos, como en KDE
        rl = QHBoxLayout(self.rot_box)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)
        self.rot_group = QButtonGroup(self)
        self.rot_group.setExclusive(True)
        self._rot_btns: dict[str, QToolButton] = {}
        col = self.palette().color(QPalette.ColorRole.WindowText)
        for t in ("normal", "90", "180", "270"):
            b = QToolButton()
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setIcon(_rotation_icon(t, col))
            b.setIconSize(QSize(40, 40))
            b.setMinimumSize(48, 48)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.rot_group.addButton(b)
            self._rot_btns[t] = b
            rl.addWidget(b)
            b.clicked.connect(lambda _=False, t=t: self._on_rot(t))
        rl.addStretch(1)
        self.spn_scale = QDoubleSpinBox()
        self.spn_scale.setRange(0.5, 4.0)
        self.spn_scale.setSingleStep(0.25)
        self.spn_scale.setDecimals(2)
        self.sld_scale = QSlider(Qt.Orientation.Horizontal)
        self.sld_scale.setRange(50, 400)
        self.sld_scale.setSingleStep(5)
        self.sld_scale.setPageStep(25)
        self.sld_scale.setMinimumWidth(80)
        self.scale_box = QWidget()
        sbox = QVBoxLayout(self.scale_box)
        sbox.setContentsMargins(0, 0, 0, 0)
        sbox.setSpacing(4)
        srow = QHBoxLayout()
        srow.setContentsMargins(0, 0, 0, 0)
        srow.addWidget(self.sld_scale, 1)
        srow.addWidget(self.spn_scale)
        sbox.addLayout(srow)
        self._rec_scale: float | None = None
        self.btn_rec = QPushButton()
        self.btn_rec.clicked.connect(self._use_recommended)
        self.btn_rec.setVisible(False)
        sbox.addWidget(self.btn_rec, 0, Qt.AlignmentFlag.AlignLeft)
        self.sld_scale.valueChanged.connect(lambda v: self.spn_scale.setValue(round(v / 5) * 5 / 100))
        self.spn_scale.valueChanged.connect(self._sync_scale_slider)
        self.spn_x, self.spn_y = QSpinBox(), QSpinBox()
        for sp in (self.spn_x, self.spn_y):
            sp.setRange(-32000, 32000)
            sp.setSingleStep(10)
            sp.setMinimumWidth(92)
        self.spn_x.setPrefix("X: ")
        self.spn_y.setPrefix("Y: ")
        self.btn_adv = QToolButton()                  # la posición es avanzada: oculta hasta que se pida
        self.btn_adv.setCheckable(True)
        self.btn_adv.setAutoRaise(True)
        self.btn_adv.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_adv.setArrowType(Qt.ArrowType.RightArrow)
        self.btn_adv.toggled.connect(self._on_advanced)
        self.pos_box = QWidget()
        self.pos_box.setVisible(False)
        pos_row = QHBoxLayout(self.pos_box)
        pos_row.setContentsMargins(0, 0, 0, 0)
        pos_row.addWidget(self.spn_x)
        pos_row.addWidget(self.spn_y)

        self.cmb_res.currentIndexChanged.connect(self._on_res)
        self.cmb_hz.currentIndexChanged.connect(self._on_hz)
        self.spn_scale.valueChanged.connect(self._on_scale)
        self.spn_x.valueChanged.connect(self._on_pos)
        self.spn_y.valueChanged.connect(self._on_pos)

        self.chk_primary = QCheckBox()
        self.chk_primary.toggled.connect(self._on_primary)

        self.chk_vrr = QCheckBox()
        self.chk_vrr.toggled.connect(self._on_vrr)
        self.chk_vrr.setVisible(False)

        w.setMaximumWidth(900)
        self._form = w
        w.setEnabled(False)
        return w

    def _layout_form(self, compact: bool) -> None:
        g = self._grid
        while g.count():
            g.takeAt(0)
        g.addWidget(self.lbl_name, 0, 0, 1, 2)
        rows = ((self.lbl_res, self.cmb_res), (self.lbl_hz, self.cmb_hz), (self.lbl_scale, self.scale_box),
                (self.lbl_rot, self.rot_box))
        for i, (lbl, fld) in enumerate(rows, 1):
            g.addWidget(lbl, i, 0, Qt.AlignmentFlag.AlignTop if fld is self.scale_box else
                        Qt.AlignmentFlag.AlignVCenter)
            g.addWidget(fld, i, 1)
        g.addWidget(self.btn_adv, 5, 0, 1, 2, Qt.AlignmentFlag.AlignLeft)
        g.addWidget(self.lbl_pos, 6, 0)
        g.addWidget(self.pos_box, 6, 1)
        g.setColumnStretch(1, 1)
        self.lbl_pos.setVisible(self.btn_adv.isChecked())

    def _set_form_enabled(self, on: bool) -> None:
        self._form.setEnabled(on)
        cur = self.canvas.current()
        self.chk_enabled.setEnabled(on)
        self.chk_vrr.setEnabled(on)
        self.chk_primary.setEnabled(on and (cur is None or cur.enabled))

    def _on_advanced(self, on: bool) -> None:
        self.btn_adv.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
        self.pos_box.setVisible(on)
        self.lbl_pos.setVisible(on)

    def _layout_footer(self, compact: bool) -> None:
        f = self._footer
        while f.count():
            f.takeAt(0)
        for c in range(5):
            f.setColumnStretch(c, 0)
        if compact:
            f.addWidget(self.btn_reload, 0, 0)
            f.addWidget(self.btn_forget, 0, 1)
            f.addWidget(self.btn_apply, 1, 0, 1, 2)
            f.setColumnStretch(0, 1)
            f.setColumnStretch(1, 1)
        else:
            f.addWidget(self.btn_reload, 0, 1)
            f.addWidget(self.btn_forget, 0, 2)
            f.addWidget(self.btn_apply, 0, 3)
            f.setColumnStretch(0, 1)
            f.setColumnStretch(4, 1)

    def _relayout(self) -> None:
        compact = self.width() < _COMPACT_WIDTH
        self.canvas.set_cap(round(self.height() * 0.5))
        if compact == self._compact:
            return
        self._compact = compact
        self._layout_form(compact)
        self._layout_footer(compact)
        self.canvas.refit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def _retranslate(self, *_):
        self.lbl_hint.setText(tr("Drag the monitors to arrange them. Nothing changes until you press Apply layout."))
        self.chk_enabled.setText(tr("Enabled"))
        self.lbl_res.setText(tr("Resolution"))
        self.lbl_hz.setText(tr("Refresh rate"))
        self.lbl_scale.setText(tr("Scale"))
        self.lbl_rot.setText(tr("Orientation"))
        self.lbl_pos.setText(tr("Position"))
        self.btn_adv.setText(tr("Advanced"))
        self.btn_identify.setText(tr("Identify"))
        for t, b in self._rot_btns.items():
            b.setToolTip(tr(_TRANSFORM_LABELS[t]))
        self.chk_primary.setText(tr("Primary monitor"))
        self.chk_primary.setToolTip(tr("Wayland has no primary monitor. Kontrol marks it for XWayland apps. On Sway it is also used for workspace 1."))
        self.chk_vrr.setText(tr("Adaptive sync (VRR)"))
        self.chk_vrr.setToolTip(tr("FreeSync / G-Sync compatible. Matches the refresh rate to the content to avoid tearing."))
        self._retranslate_tools()
        self.btn_reload.setText(tr("Reload"))
        self.btn_forget.setText(tr("Remove saved layout"))
        self.btn_apply.setText(tr("Apply layout"))
        if not self.canvas.current():
            self.lbl_name.setText(tr("Select a monitor to edit it."))
        self._update_info()
        self._show_status(*self._status, refresh=True)
        self.canvas.viewport().update()

    def _retranslate_tools(self) -> None:
        self.lbl_x_title.setText(tr("Legacy applications (X11)"))
        self.lbl_x_hint.setText(tr("How X11 apps are scaled on high-resolution monitors."))
        self.rad_x_self.setText(tr("Apply scaling themselves"))
        self.rad_x_self.setToolTip(tr("Text and cursor of X11 apps follow the primary monitor's scale."))
        self.rad_x_system.setText(tr("Scaled by the system"))
        self.rad_x_system.setToolTip(tr("Kontrol changes nothing: the compositor scales X11 windows."))
        note = tr("Applies to X11 apps you open afterwards.")
        if not xscale.available():
            note += "  " + tr("Install xrdb (xorg-xrdb) to apply changes right away.")
        self.lbl_x_note.setText(note)
        self.lbl_t_title.setText(tr("Screen tools"))
        self.lbl_bright.setText(tr("Brightness"))
        self.chk_night.setText(tr("Night light"))
        self._night_label()
        notes = []
        if not screentools.brightness_available():
            notes.append(tr("Install brightnessctl to control the brightness."))
        elif self._backlight is None:
            notes.append(tr("No adjustable backlight found (external monitors are not supported)."))
        if not screentools.night_available():
            notes.append(tr("Install gammastep to use the night light."))
        else:
            notes.append(tr("The night light lasts until you turn it off or end the session."))
        self.lbl_t_note.setText("  ".join(notes))

    # Herramientas: X11, brillo y luz nocturna

    def _load_tools(self) -> None:
        cfg = xscale.load()
        self._x_loading = True
        (self.rad_x_self if cfg.enabled else self.rad_x_system).setChecked(True)
        self._x_loading = False

        self._backlight = screentools.read_backlight()
        ok = self._backlight is not None
        self.sld_bright.blockSignals(True)
        if ok:
            self.sld_bright.setValue(max(1, self._backlight.percent))
            self.lbl_bright_val.setText(f"{self._backlight.percent} %")
        self.sld_bright.blockSignals(False)
        for w in (self.lbl_bright, self.sld_bright, self.lbl_bright_val):
            w.setEnabled(ok)

        night_ok = screentools.night_available()
        self.chk_night.setEnabled(night_ok)
        self.sld_night.setEnabled(night_ok)
        self.chk_night.blockSignals(True)
        self.chk_night.setChecked(night_ok and screentools.night_active())
        self.chk_night.blockSignals(False)
        self._night_label()
        self._retranslate_tools()

    def _on_x_mode(self, *_):
        if self._x_loading:
            return
        self._x_save()

    def _x_save(self) -> None:
        """Guarda el modo elegido; «aplican el escalado ellas mismas» sigue la escala del monitor principal."""
        own = self.rad_x_self.isChecked()
        prim = displays.primary_of(self._loaded or self._outputs)
        cfg = xscale.XScale.from_scale(prim.scale if prim else 1.0) if own else xscale.XScale()

        def job():
            try:
                xscale.save(cfg)
                return ("ok", None)
            except RuntimeError as e:
                return ("err", str(e))

        def done(result):
            if not shiboken6.isValid(self):
                return
            kind, payload = result if result else ("err", "")
            if kind == "ok":
                key = "X11 scaling saved" if own else "X11 scaling removed"
                self._show_status(key, {})
            else:
                show_toast(self, tr("Could not save the layout ({error})").format(error=payload), kind="err")

        run_async(job, done)

    def _on_bright(self, value: int) -> None:
        self.lbl_bright_val.setText(f"{value} %")
        self._bright_timer.start()

    def _push_brightness(self) -> None:
        bl, value = self._backlight, self.sld_bright.value()
        if bl is None:
            return

        def job():
            try:
                screentools.set_brightness(bl.device, value)
                return ("ok", None)
            except RuntimeError as e:
                return ("err", str(e))

        def done(result):
            if not shiboken6.isValid(self):
                return
            kind, payload = result if result else ("err", "")
            if kind != "ok":
                show_toast(self, str(payload), kind="err")

        run_async(job, done)

    def _night_label(self) -> None:
        self.lbl_night_val.setText(f"{self.sld_night.value()} K")

    def _on_night(self, on: bool) -> None:
        self._set_night(on)

    def _on_night_temp(self, *_):
        self._night_label()
        if self.chk_night.isChecked():
            self._night_timer.start()

    def _push_night(self) -> None:
        if self.chk_night.isChecked():
            self._set_night(True)

    def _set_night(self, on: bool) -> None:
        kelvin = self.sld_night.value()

        def job():
            try:
                if on:
                    screentools.start_night(kelvin)
                else:
                    screentools.stop_night()
                return ("ok", None)
            except RuntimeError as e:
                return ("err", str(e))

        def done(result):
            if not shiboken6.isValid(self):
                return
            kind, payload = result if result else ("err", "")
            if kind != "ok":
                self.chk_night.blockSignals(True)
                self.chk_night.setChecked(False)
                self.chk_night.blockSignals(False)
                show_toast(self, str(payload), kind="err")

        run_async(job, done)

    _QUIET_STATUS = {"Layout applied and saved", "Previous settings restored", "Saved layout removed",
                     "Window placement updated", "X11 scaling saved", "X11 scaling removed"}

    def _show_status(self, key: str, args: dict, error: bool = False, refresh: bool = False) -> None:
        """Los avisos de éxito salen como aviso emergente; la línea de estado queda solo para errores."""
        self._status = (key, args)
        if key in self._QUIET_STATUS:
            self.status.setText("")
            if not refresh and key != "Layout applied and saved":     # este ya avisa por su cuenta
                show_toast(self, ftr(key, **args))
            return
        self.status.setText(ftr(key, **args) if key else "")
        self.status.setForegroundRole(QPalette.ColorRole.PlaceholderText)

    def _update_info(self) -> None:
        tool = "swaymsg" if displays.backend() == "sway" else "wlr-randr"
        saved = displays.saved_paths()
        line2 = (ftr("Saved layout: {path}", path=", ".join(saved)) if saved
                 else tr("No saved layout yet"))
        self.lbl_info.setText(f"{ftr('Controlled with {tool}', tool=tool)}  ·  {line2}")
        self.btn_forget.setEnabled(bool(saved) and not self._busy)

    def _update_buttons(self) -> None:
        self.btn_apply.setEnabled(self._dirty and not self._busy and bool(self._outputs))
        self.btn_reload.setEnabled(not self._busy)
        self.btn_forget.setEnabled(bool(displays.saved_paths()) and not self._busy)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._set_form_enabled(not busy and self.canvas.current() is not None)
        self.canvas.setEnabled(not busy)
        self._update_buttons()

    # Carga

    def reload(self, keep_status: bool = False) -> None:
        if self._busy:
            return
        self._set_busy(True)
        if not keep_status:
            self._show_status("", {})

        def job():
            try:
                return ("ok", displays.read_outputs())
            except RuntimeError as e:
                return ("err", str(e))

        run_async(job, self._on_loaded)

    def _on_loaded(self, result) -> None:
        if not shiboken6.isValid(self):
            return
        self._set_busy(False)
        kind, payload = result if result else ("err", "")
        if kind != "ok":
            self._outputs, self._loaded = [], []
            self.canvas.set_outputs([])
            self._show_status("Could not read the monitors ({error})", {"error": payload})
        else:
            self._loaded = displays.clone(payload)
            self._outputs = payload
            self._dirty = False
            if not payload:
                self._show_status("No monitors detected.", {})
            prev = self.canvas.current()
            self.canvas.set_outputs(self._outputs, select=prev.name if prev else (
                self._outputs[0].name if self._outputs else None))
        self._update_info()
        self._update_buttons()
        self._on_selected(self.canvas.current())

    # Edición

    def _mark_dirty(self) -> None:
        self._dirty = True
        self._update_buttons()

    def _on_selected(self, out: Output | None) -> None:
        self._building = True
        self._set_form_enabled(out is not None and not self._busy)
        if out is None:
            self.lbl_name.setText(tr("Select a monitor to edit it."))
            self._building = False
            return
        self.lbl_name.setText(out.title)
        self.chk_enabled.setChecked(out.enabled)
        if out.mode and out.mode not in out.modes:       # monitor sin lista de modos
            out.modes.append(out.mode)
        out.add_common_modes()                           # resoluciones habituales aunque no las anuncie
        self.cmb_res.clear()
        for w, h in out.resolutions():
            ms = out.refreshes(w, h)
            tag = (f"  ({tr('recommended')})" if any(m.preferred for m in ms)
                   else f"  ({tr('custom')})" if all(m.custom for m in ms) else "")
            self.cmb_res.addItem(f"{w}×{h}{tag}", f"{w}x{h}")
        if out.mode:
            self.cmb_res.setCurrentIndex(max(0, self.cmb_res.findData(f"{out.mode.width}x{out.mode.height}")))
        self._fill_hz(out)
        self.chk_primary.setChecked(out.primary and out.enabled)
        self.chk_primary.setEnabled(out.enabled)
        self.chk_vrr.setVisible(out.vrr_supported and out.enabled)
        self.chk_vrr.setChecked(out.vrr)
        self._update_recommended(out)
        self.spn_scale.setValue(out.scale)
        self.rot_group.setExclusive(False)            # un giro «espejo» deja todos sin marcar
        for t, b in self._rot_btns.items():
            b.setChecked(t == out.transform)
        self.rot_group.setExclusive(True)
        self.spn_x.setValue(out.x)
        self.spn_y.setValue(out.y)
        for wdg in (self.spn_x, self.spn_y):          # la posición solo cuenta si está activo
            wdg.setEnabled(out.enabled)
        self._building = False

    def _fill_hz(self, out: Output) -> None:
        self.cmb_hz.clear()
        data = self.cmb_res.currentData()
        if not data:
            return
        if not isinstance(data, str) or "x" not in data:
            return
        for m in out.refreshes(*(int(v) for v in data.split("x"))):
            self.cmb_hz.addItem(f"{m.hz:.2f} Hz" + (f" ({tr('custom')})" if m.custom else ""), m)
        if out.mode:
            idx = self.cmb_hz.findData(out.mode)
            self.cmb_hz.setCurrentIndex(max(0, idx))

    def _on_moved(self, out: Output) -> None:
        if out is self.canvas.current():
            self._building = True
            self.spn_x.setValue(out.x)
            self.spn_y.setValue(out.y)
            self._building = False
        self._mark_dirty()

    def _on_drag_finished(self) -> None:
        self.canvas.refit()

    def _sel(self) -> Output | None:
        return None if self._building else self.canvas.current()

    def _on_enabled(self, on: bool) -> None:
        out = self._sel()
        if out is None or out.enabled == on:
            return
        if not on and sum(o.enabled for o in self._outputs) <= 1:
            self._building = True
            self.chk_enabled.setChecked(True)
            self._building = False
            show_toast(self, tr("At least one monitor must stay enabled."), kind="err")
            return
        out.enabled = on
        if not on and out.primary:
            out.primary = False
            nxt = next((o for o in self._outputs if o.enabled), None)
            if nxt:
                nxt.primary = True
        if on:
            others = [o for o in self._outputs if o.enabled and o is not out]
            if others and any(self._overlaps(out, o) for o in others):
                out.x = max(o.x + o.logical_size()[0] for o in others)
                out.y = 0
        self.canvas.sync_all()
        self._on_selected(out)
        self._mark_dirty()

    @staticmethod
    def _overlaps(a: Output, b: Output) -> bool:
        aw, ah = a.logical_size()
        bw, bh = b.logical_size()
        return a.x < b.x + bw and b.x < a.x + aw and a.y < b.y + bh and b.y < a.y + ah

    def _on_res(self, *_):
        out = self._sel()
        if out is None:
            return
        data = self.cmb_res.currentData()
        if not data:
            return
        prev = out.mode.refresh_mhz if out.mode else 0
        modes = out.refreshes(*(int(v) for v in data.split("x")))
        if not modes:
            return
        out.mode = min(modes, key=lambda m: abs(m.refresh_mhz - prev))
        self._building = True
        self._fill_hz(out)
        self._building = False
        self._geometry_changed()

    def _identify(self) -> None:
        """Muestra el nombre de cada monitor activo sobre su propia pantalla durante unos segundos."""
        for o in self._overlays:
            o.close()
        self._overlays = []
        screens = {sc.name(): sc for sc in QApplication.screens()}
        for out in self._outputs:
            sc = screens.get(out.name)
            if out.enabled and sc is not None:
                make = " ".join(x for x in (out.make, out.model) if x and x.lower() != "unknown")
                ov = _IdentifyOverlay(sc, out.name, make)
                ov.showFullScreen()
                self._overlays.append(ov)
        if not self._overlays:
            show_toast(self, tr("Could not identify the monitors."), kind="err")
            return
        QTimer.singleShot(3000, self._close_overlays)

    def _close_overlays(self) -> None:
        if not shiboken6.isValid(self):
            return
        for o in self._overlays:
            o.close()
        self._overlays = []

    def _on_vrr(self, on: bool) -> None:
        out = self._sel()
        if out is None or out.vrr == on:
            return
        out.vrr = on
        self._mark_dirty()

    def _update_recommended(self, out: Output) -> None:
        rec = out.recommended_scale() if out.enabled else None
        self._rec_scale = rec
        show = rec is not None and abs(rec - out.scale) > 1e-6
        self.btn_rec.setVisible(show)
        if show:
            self.btn_rec.setText(ftr("Use recommended scale ({scale}×)", scale=f"{rec:g}"))
            size = displays.physical_size_mm(out.name)
            self.btn_rec.setToolTip(ftr("Based on the physical size of the screen ({w}×{h} mm) and its native resolution.",
                                        w=size[0], h=size[1]) if size else "")

    def _use_recommended(self) -> None:
        if self._rec_scale is not None and self._sel() is not None:
            self.spn_scale.setValue(self._rec_scale)

    def _on_primary(self, on: bool) -> None:
        out = self._sel()
        if out is None or not out.enabled:
            return
        if not on:                                   # siempre hay uno: no se puede quitar
            if out.primary:
                self._building = True
                self.chk_primary.setChecked(True)
                self._building = False
            return
        for o in self._outputs:
            o.primary = o is out
        self.canvas.viewport().update()
        self._mark_dirty()

    def _on_hz(self, *_):
        out = self._sel()
        mode = self.cmb_hz.currentData()
        if out is None or not isinstance(mode, Mode):
            return
        out.mode = mode
        self.canvas.viewport().update()
        self._mark_dirty()

    def _sync_scale_slider(self, value: float) -> None:
        self.sld_scale.blockSignals(True)
        self.sld_scale.setValue(round(value * 100))
        self.sld_scale.blockSignals(False)

    def _on_scale(self, value: float) -> None:
        out = self._sel()
        if out is None:
            return
        out.scale = float(value)
        self._update_recommended(out)
        self._geometry_changed()

    def _on_rot(self, transform: str) -> None:
        out = self._sel()
        if out is None:
            return
        out.transform = transform
        self._geometry_changed()

    def _on_pos(self, *_):
        out = self._sel()
        if out is None or not out.enabled:
            return
        out.x, out.y = self.spn_x.value(), self.spn_y.value()
        self.canvas.sync_all()
        self._mark_dirty()

    def _geometry_changed(self) -> None:
        self.canvas.sync_all()
        self._mark_dirty()

    # Aplicar y guardar

    def _apply(self) -> None:
        if self._busy:
            return
        if not any(o.enabled for o in self._outputs):
            show_toast(self, tr("At least one monitor must stay enabled."), kind="err")
            return
        target = displays.clone(self._outputs)
        self._set_busy(True)

        def job():
            try:
                before = displays.read_outputs()          # estado real, para poder revertir
                displays.apply(target)
                return ("ok", before)
            except RuntimeError as e:
                return ("err", str(e))

        run_async(job, self._on_applied)

    def _on_applied(self, result) -> None:
        if not shiboken6.isValid(self):
            return
        kind, payload = result if result else ("err", "")
        if kind != "ok":
            self._set_busy(False)
            self._show_status("Could not apply the display settings ({error})", {"error": payload})
            show_toast(self, tr("Could not apply the display settings ({error})").format(error=payload),
                        kind="err")
            self.reload(keep_status=True)
            return
        before: list[Output] = payload
        keep = _ConfirmDialog(self.window()).exec() == QDialog.DialogCode.Accepted
        if keep:
            self._save(displays.clone(self._outputs))
        else:
            self._revert(before)

    def _save(self, outputs: list[Output]) -> None:
        def job():
            try:
                return ("ok", displays.save(outputs))
            except RuntimeError as e:
                return ("err", str(e))

        run_async(job, self._on_saved)

    def _on_saved(self, result) -> None:
        if not shiboken6.isValid(self):
            return
        kind, payload = result if result else ("err", "")
        self._set_busy(False)
        if kind == "ok":
            self._dirty = False
            self._show_status("Layout applied and saved", {})
            show_toast(self, tr("Layout applied and saved"))
            if xscale.load().enabled:
                self._loaded = displays.clone(self._outputs)
                self._x_save()
        else:
            self._show_status("Could not save the layout ({error})", {"error": payload})
            show_toast(self, tr("Could not save the layout ({error})").format(error=payload), kind="err")
        self._update_info()
        self._update_buttons()
        self.reload(keep_status=True)

    def _revert(self, before: list[Output]) -> None:
        def job():
            try:
                displays.apply(before)
                return ("ok", None)
            except RuntimeError as e:
                return ("err", str(e))

        def done(result):
            if not shiboken6.isValid(self):
                return
            self._set_busy(False)
            kind, payload = result if result else ("err", "")
            if kind == "ok":
                self._dirty = False
                self._show_status("Previous settings restored", {})
            else:
                self._show_status("Could not apply the display settings ({error})", {"error": payload})
            self.reload(keep_status=True)

        run_async(job, done)

    def _forget(self) -> None:
        if self._busy:
            return
        try:
            displays.forget()
        except RuntimeError as e:
            self._show_status("Could not save the layout ({error})", {"error": str(e)})
            return
        self._show_status("Saved layout removed", {})
        self._update_info()
        self._update_buttons()
