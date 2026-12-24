"""core/widgets.py — Widgets reutilizables de Kontrol…"""
from PySide6.QtCore    import Qt, QRectF, QSize, QPropertyAnimation, QEasingCurve, Property, Signal
from PySide6.QtGui     import QPainter, QColor, QIcon, QPalette, QPixmap
from PySide6.QtSvg     import QSvgRenderer
from core.theme import line_color
from PySide6.QtWidgets import (
    QAbstractButton, QSizePolicy, QWidget, QHBoxLayout, QVBoxLayout, QLabel,
    QPushButton, QFrame, QScrollArea, QToolButton,
)


# ══════════════════════════════════════════════════════════════════════════════

def animate_reveal(widget: QWidget, visible: bool, duration: int = 180,
                    _cache: dict = {}) -> None:
    """Muestra/oculta `widget` animando su altura (estilo "acordeón") en vez de un setVisible() instantáneo."""
    key = id(widget)
    prev = _cache.get(key)
    if prev is not None:
        prev.stop()

    full_h = widget.sizeHint().height()

    if visible:
        widget.setMaximumHeight(0)
        widget.setVisible(True)
        anim = QPropertyAnimation(widget, b"maximumHeight", widget)
        anim.setDuration(duration)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(0)
        anim.setEndValue(full_h)

        def _finished():
            # Deja de limitar la altura para que el widget pueda seguir creciendo con su contenido (p.ej.
            widget.setMaximumHeight(16777215)
            _cache.pop(key, None)
        anim.finished.connect(_finished)
    else:
        widget.setMaximumHeight(widget.height() or full_h)
        anim = QPropertyAnimation(widget, b"maximumHeight", widget)
        anim.setDuration(duration)
        anim.setEasingCurve(QEasingCurve.Type.InCubic)
        anim.setStartValue(widget.height() or full_h)
        anim.setEndValue(0)

        def _finished():
            widget.setVisible(False)
            widget.setMaximumHeight(16777215)
            _cache.pop(key, None)
        anim.finished.connect(_finished)

    _cache[key] = anim
    anim.start()


def animate_window_resize(win: QWidget, duration: int = 200,
                           _cache: dict = {}) -> None:
    """Anima el redimensionamiento de una ventana/diálogo top-level cuando su contenido cambia de tamaño (toolbars…"""
    key = id(win)
    prev = _cache.get(key)
    if prev is not None:
        prev.stop()
        _cache.pop(key, None)

    old = win.size()
    win.updateGeometry()
    target = win.sizeHint().expandedTo(win.minimumSizeHint())
    # No reducir por debajo del ancho actual: solo animamos el alto para evitar que el contenido se re-envuelva de…
    target = QSize(old.width(), target.height())
    if target == old:
        return

    win.resize(old)  # asegura el punto de partida antes de animar
    anim = QPropertyAnimation(win, b"size", win)
    anim.setDuration(duration)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    anim.setStartValue(old)
    anim.setEndValue(target)
    anim.finished.connect(lambda: _cache.pop(key, None))
    _cache[key] = anim
    anim.start()


class ToggleSwitch(QAbstractButton):
    """Interruptor on/off checkable, con animación al deslizar."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        # Tamaño fijo desde el inicio: antes, un widget aún sin mostrar medía 100x30 (o 640x480) y la animación…
        self.setFixedSize(self.sizeHint())
        self._offset = 3
        self._anim = QPropertyAnimation(self, b"offset", self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def sizeHint(self) -> QSize:
        return QSize(46, 24)

    def _get_offset(self):
        return self._offset

    def _set_offset(self, value):
        self._offset = value
        self.update()

    offset = Property(int, _get_offset, _set_offset)

    def _end_offset(self, checked: bool) -> int:
        knob = self.height() - 6
        return self.width() - knob - 3 if checked else 3

    def _animate(self, checked: bool):
        self._anim.stop()
        end = self._end_offset(checked)
        if not self.isVisible():          # sin animar si aún no se ve
            self._offset = end
            self.update()
            return
        self._anim.setStartValue(self._offset)
        self._anim.setEndValue(end)
        self._anim.start()

    def set_checked_silent(self, checked: bool) -> None:
        self.blockSignals(True)
        self.setChecked(checked)
        self.blockSignals(False)
        self._anim.stop()
        self._offset = self._end_offset(checked)
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._anim.stop()
        self._offset = self._end_offset(self.isChecked())

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        pal = self.palette()
        track_on  = pal.color(pal.ColorRole.Highlight)
        track_off = pal.color(pal.ColorRole.Mid)
        knob_col  = pal.color(pal.ColorRole.HighlightedText if self.isChecked()
                              else pal.ColorRole.WindowText)

        rect = self.rect().adjusted(0, 0, -1, -1)
        radius = rect.height() / 2

        track_color = track_on if self.isChecked() else track_off
        if not self.isEnabled():
            track_color = QColor(track_color)
            track_color.setAlpha(110)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track_color)
        p.drawRoundedRect(rect, radius, radius)

        knob_d = rect.height() - 6
        p.setBrush(knob_col)
        p.drawEllipse(int(self._offset), 3, knob_d, knob_d)
        p.end()


class RowCard(QFrame):
    """Fila redondeada para listas de módulos, pintada con la paleta nativa."""

    def __init__(self, parent=None, hover: bool = True):
        super().__init__(parent)
        self._hover = hover
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, hover)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(10)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        role = (pal.ColorRole.AlternateBase if self._hover and self.underMouse()
                else pal.ColorRole.Base)
        p.setPen(line_color(pal))
        p.setBrush(pal.color(role))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 8, 8)
        p.end()


class BigRowCard(RowCard):
    """Tarjeta de tamaño medio, más visible que RowCard: borde marcado y, si `accent`, borde en el color de acento…"""

    def __init__(self, accent: bool = False, min_height: int = 76, parent=None):
        super().__init__(parent)
        self._accent = accent
        self.setMinimumHeight(min_height)
        self.layout().setContentsMargins(16, 10, 16, 10)
        self.layout().setSpacing(14)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        role = (pal.ColorRole.AlternateBase if self.underMouse()
                else pal.ColorRole.Base)
        pen = p.pen()
        pen.setColor(pal.color(pal.ColorRole.Highlight if self._accent
                               else pal.ColorRole.Mid))
        pen.setWidthF(2.0 if self._accent else 1.3)
        p.setPen(pen)
        p.setBrush(pal.color(role))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -2, -2), 10, 10)
        p.end()


class ElidedLabel(QLabel):
    """Etiqueta de una línea que recorta con «…» y muestra el texto completo como tooltip."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full = text
        self.setToolTip(text)
        self._refresh()

    def text(self) -> str:
        return self._full

    def _refresh(self) -> None:
        super().setText(self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, max(0, self.width())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh()


def dim_label(text: str, small: bool = True) -> QLabel:
    lbl = QLabel(text)
    lbl.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    if small:
        f = lbl.font()
        f.setPointSizeF(max(7.0, f.pointSizeF() - 1))
        lbl.setFont(f)
    return lbl


def svg_pixmap(path: str, color: QColor, size: int, dpr: float = 2.0) -> QPixmap:
    """Renderiza un SVG monocromo (fill="currentColor") tintado con `color`."""
    try:
        with open(path, encoding="utf-8") as f:
            data = f.read().replace("currentColor", color.name())
    except OSError:
        return QPixmap()
    renderer = QSvgRenderer(data.encode("utf-8"))
    px = QPixmap(int(size * dpr), int(size * dpr))
    px.setDevicePixelRatio(dpr)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    renderer.render(p, QRectF(0, 0, size, size))
    p.end()
    return px


def row_text(title: str, subtitle: str = "") -> QVBoxLayout:
    col = QVBoxLayout()
    col.setSpacing(1)
    col.addWidget(QLabel(title))
    if subtitle:
        col.addWidget(dim_label(subtitle))
    return col


class Badge(QLabel):
    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setContentsMargins(10, 2, 10, 2)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal.color(pal.ColorRole.Button))
        p.drawRoundedRect(self.rect(), self.height() / 2, self.height() / 2)
        p.setPen(pal.color(pal.ColorRole.ButtonText))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())
        p.end()


def icon_button(theme_icon: str, tooltip: str, fallback_text: str) -> QToolButton:
    b = QToolButton()
    b.setAutoRaise(True)
    b.setToolTip(tooltip)
    icon = QIcon.fromTheme(theme_icon)
    if icon.isNull():
        b.setText(fallback_text)
    else:
        b.setIcon(icon)
    return b


class RowList(QScrollArea):
    """Lista vertical desplazable de filas."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        self._lay = QVBoxLayout(body)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(6)
        self._lay.addStretch()
        self.setWidget(body)

    def clear(self) -> None:
        while self._lay.count() > 1:
            w = self._lay.takeAt(0).widget()
            if w:
                w.deleteLater()

    def add(self, widget: QWidget) -> None:
        self._lay.insertWidget(self._lay.count() - 1, widget)


# ══════════════════════════════════════════════════════════════════════════════

class AuthUnlockBar(QWidget):
    """Banner que se inserta arriba de un panel cuando una acción privilegiada falla por AuthRejected."""

    unlocked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        from core.translations import tr
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)

        self._label = QLabel(tr("Authentication rejected. Some functions are locked."))
        self._label.setWordWrap(True)
        lay.addWidget(self._label, 1)

        self._btn = QPushButton(tr("Unlock functions"))
        self._btn.setObjectName("SecBtn")
        self._btn.clicked.connect(self._on_unlock)
        lay.addWidget(self._btn)

        self.setObjectName("AuthUnlockBar")
        self.setVisible(False)
        self.setMaximumHeight(0)

    def show_bar(self) -> None:
        """Muestra el banner (llamar desde el except AuthRejected)."""
        self._btn.setEnabled(True)
        if not self.isVisible():
            animate_reveal(self, True)

    def hide_bar(self) -> None:
        if self.isVisible():
            animate_reveal(self, False)

    def _on_unlock(self) -> None:
        from core.translations import tr
        from core.engine import AuthRejected, unlock
        self._btn.setEnabled(False)
        try:
            unlock()
        except AuthRejected:
            self._btn.setEnabled(True)
            return
        except RuntimeError as e:
            self._btn.setEnabled(True)
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.critical(self, tr("Error"), str(e))
            return
        self.hide_bar()
        self.unlocked.emit()


def report_privileged_error(panel: QWidget, err: Exception) -> None:
    """Manejador único para los `except ... as e:` de acciones privilegiadas."""
    from core.translations import tr
    from core.engine import AuthRejected
    bar = getattr(panel, "_auth_bar", None)
    if isinstance(err, AuthRejected) and isinstance(bar, AuthUnlockBar):
        bar.show_bar()
        return
    from PySide6.QtWidgets import QMessageBox
    QMessageBox.critical(panel, tr("Error"), str(err))
