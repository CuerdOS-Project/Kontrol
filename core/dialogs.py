"""core/dialogs.py — Diálogos base de Kontrol ═══════════════════════════════════════════ Todo se construye con…"""

import os
from PySide6.QtCore    import Qt, QSize
from PySide6.QtGui     import QPixmap, QIcon, QColor, QPalette
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QFrame, QWidget, QScrollArea,
    QSizePolicy, QProgressBar, QApplication,
)

from core.translations import tr
from core.widgets import animate_window_resize
from core.theme import Frame

# ══════════════════════════════════════════════════════════════════════════════

def _hsep() -> QFrame:
    line = Frame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFrameShadow(QFrame.Shadow.Sunken)
    return line


def _btn(label: str, kind: str = "secondary",
         icon: QIcon | None = None) -> QPushButton:
    """kind: "primary"   → botón por defecto (Enter), resaltado nativo del estilo "secondary" → botón normal…"""
    btn = QPushButton(label)
    if icon:
        btn.setIcon(icon)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind == "primary":
        btn.setDefault(True)
        btn.setAutoDefault(True)
    elif kind == "danger":
        pal = btn.palette()
        pal.setColor(QPalette.ColorRole.ButtonText,
                     pal.color(QPalette.ColorRole.LinkVisited))
        btn.setPalette(pal)
    return btn


def _header_label(text: str, level: int = 1) -> QLabel:
    lbl = QLabel(text)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    f = lbl.font()
    f.setPointSize(f.pointSize() + (4 if level == 1 else 2))
    f.setBold(True)
    lbl.setFont(f)
    return lbl


def _sub_label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setWordWrap(True)
    lbl.setForegroundRole(QPalette.ColorRole.Link)
    return lbl


def _body_label(text: str, rich: bool = False, dim: bool = False) -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    if rich:
        lbl.setTextFormat(Qt.TextFormat.RichText)
    if dim:
        # Reutiliza el grupo Disabled ya definido en core/theme.py (text_faint) — sin QSS, 100% QPalette nativo.
        lbl.setEnabled(False)
    return lbl


def _make_header(title: str, subtitle: str = "",
                 icon_path: str = "",
                 icon_name: str = "",
                 header_title: str = "") -> QWidget:
    """icon_path    — ruta a archivo SVG/PNG (prioridad 1) icon_name    — nombre de icono de tema Qt (prioridad 2…"""
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 18, 0, 14)
    lay.setSpacing(0)

    ic_pixmap: QPixmap | None = None
    if icon_path and os.path.isfile(icon_path):
        ic_pixmap = QPixmap(icon_path).scaled(
            56, 56,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
    elif icon_name:
        ic = QIcon.fromTheme(icon_name)
        if ic.isNull():
            ic = QIcon.fromTheme("preferences-system")
        if not ic.isNull():
            ic_pixmap = ic.pixmap(QSize(56, 56))

    if ic_pixmap and not ic_pixmap.isNull():
        ic_lbl = QLabel()
        ic_lbl.setPixmap(ic_pixmap)
        ic_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(ic_lbl)
        lay.addSpacing(8)

    lay.addWidget(_header_label(header_title if header_title else title))
    if subtitle:
        lay.addSpacing(2)
        lay.addWidget(_sub_label(subtitle))
    lay.addSpacing(10)
    lay.addWidget(_hsep())
    return w


def _make_footer() -> tuple[QWidget, QHBoxLayout]:
    """Devuelve (widget_footer, layout) para añadir botones."""
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(20, 12, 20, 4)
    lay.setSpacing(8)
    lay.addStretch()
    return w, lay


def _add_info_rows(body_lay: QVBoxLayout, rows: list[tuple[str, str]]):
    """Filas clave/valor con zebra striping nativo (AlternateBase de QPalette)."""
    for i, (label, value) in enumerate(rows):
        row_w = QWidget()
        row_w.setAutoFillBackground(True)
        row_w.setBackgroundRole(
            QPalette.ColorRole.AlternateBase if i % 2 == 0
            else QPalette.ColorRole.Window)
        rl = QHBoxLayout(row_w)
        rl.setContentsMargins(10, 6, 10, 6)
        rl.setSpacing(8)
        lbl_l = QLabel(label)
        f = lbl_l.font(); f.setBold(True); lbl_l.setFont(f)
        lbl_l.setMinimumWidth(90)
        lbl_v = QLabel(value)
        lbl_v.setWordWrap(True)
        rl.addWidget(lbl_l); rl.addWidget(lbl_v, 1)
        body_lay.addWidget(row_w)


# ══════════════════════════════════════════════════════════════════════════════

class StyledDialog(QDialog):
    """QDialog con header / body (opcionalmente desplazable) / footer, construido 100 % con el estilo y la QPalette…"""

    def __init__(self, title: str, parent=None,
                 subtitle: str = "",
                 icon_path: str = "",
                 icon_name: str = "",
                 header_title: str = "",
                 min_width: int = 460,
                 scrollable: bool = False):
        super().__init__(parent)
        self._dialog_title = title
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(min_width)
        self.setSizeGripEnabled(True)

        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(0, 0, 0, 0)
        self._outer.setSpacing(0)

        self._outer.addWidget(_make_header(
            title, subtitle, icon_path, icon_name, header_title=header_title))

        # Body
        self._body_w = QWidget()
        self._body_lay = QVBoxLayout(self._body_w)
        self._body_lay.setContentsMargins(28, 16, 28, 16)
        self._body_lay.setSpacing(10)

        if scrollable:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(self._body_w)
            self._outer.addWidget(scroll, 1)
        else:
            self._outer.addWidget(self._body_w, 1)

        self._outer.addWidget(_hsep())

        # Footer
        self._footer_w, self._footer_lay = _make_footer()
        self._outer.addWidget(self._footer_w)

    # API para subclases
    def showEvent(self, event):
        super().showEvent(event)
        # Qt puede agregar "— AppName" al título; lo forzamos a solo el título propio
        self.setWindowTitle(self._dialog_title)
        # Algunos mensajes se arman después de leer un resultado (rutas, nombres de archivo, etc.) y el diálogo puede…
        self.adjustSize()
        self._fit_to_screen()
        self._shown_once = True

    def _fit_to_screen(self):
        """Evita que el diálogo sea más grande que la pantalla disponible."""
        scr = self.screen() or QApplication.primaryScreen()
        if scr is None:
            return
        avail = scr.availableGeometry()
        w = min(self.width(), int(avail.width() * 0.92))
        h = min(self.height(), int(avail.height() * 0.92))
        if (w, h) != (self.width(), self.height()):
            self.resize(w, h)

    def animate_resize(self, duration: int = 200):
        """Anima el redimensionamiento del diálogo hacia el nuevo tamaño requerido por su contenido actual."""
        if getattr(self, "_shown_once", False) and self.isVisible():
            animate_window_resize(self, duration=duration)
        else:
            self.adjustSize()

    def add_body_widget(self, widget: QWidget):
        self._body_lay.addWidget(widget)

    def add_body_layout(self, layout):
        self._body_lay.addLayout(layout)

    def add_body_stretch(self):
        self._body_lay.addStretch()

    def add_footer_widget(self, widget: QWidget):
        self._footer_lay.addWidget(widget)

    def add_footer_buttons(self,
                           ok: bool = False,
                           cancel: bool = False,
                           close: bool = False,
                           ok_label: str | None = None,
                           cancel_label: str | None = None,
                           close_label: str | None = None,
                           ok_kind: str = "primary",
                           ok_slot=None):
        """Añade los botones estándar; las etiquetas por defecto se traducen."""
        mk_btn = _btn
        if cancel:
            b = mk_btn(cancel_label or tr("Cancel"), "secondary")
            b.clicked.connect(self.reject)
            self._footer_lay.addWidget(b)
        if ok:
            b = mk_btn(ok_label or tr("OK"), ok_kind)
            b.clicked.connect(ok_slot if ok_slot else self.accept)
            self._footer_lay.addWidget(b)
        if close:
            b = mk_btn(close_label or tr("Close"), "secondary")
            b.clicked.connect(self.accept)
            self._footer_lay.addWidget(b)

    # Filas de información alternas (estilo About)
    def add_info_rows(self, rows: list[tuple[str, str]]):
        _add_info_rows(self._body_lay, rows)


# ══════════════════════════════════════════════════════════════════════════════

class MsgBox(StyledDialog):
    """Uso: MsgBox.info(parent,    "Éxito",   "Operación completada.") MsgBox.warn(parent,    "Aviso",   "Esto es un…"""

    _ICONS = {
        "info":    ("ℹ",  "#5a9a5a"),
        "warning": ("⚠",  "#b0903a"),
        "error":   ("✖",  "#b03030"),
        "question":("?",  "#5a7ab0"),
    }

    def __init__(self, title: str, message: str,
                 kind: str = "info", parent=None,
                 confirm: bool = False):
        super().__init__(title, parent, min_width=380)
        self._result = False

        # Ícono + mensaje
        row = QHBoxLayout()
        row.setSpacing(14)

        icon_char, icon_color = self._ICONS.get(kind, ("ℹ", "#8aab4a"))
        ic_lbl = QLabel(icon_char)
        f = ic_lbl.font(); f.setPointSize(f.pointSize() + 12); ic_lbl.setFont(f)
        pal = ic_lbl.palette()
        pal.setColor(QPalette.ColorRole.WindowText, QColor(icon_color))
        ic_lbl.setPalette(pal)
        ic_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        ic_lbl.setFixedWidth(36)

        msg_lbl = QLabel(message)
        msg_lbl.setWordWrap(True)
        msg_lbl.setTextFormat(Qt.TextFormat.RichText)
        msg_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        row.addWidget(ic_lbl)
        row.addWidget(msg_lbl, 1)
        self.add_body_layout(row)

        if confirm:
            self.add_footer_buttons(ok=True, cancel=True,
                                    ok_label="Confirmar",
                                    ok_kind="primary" if kind != "error" else "danger",
                                    ok_slot=self._on_ok)
        else:
            self.add_footer_buttons(close=True)

    def _on_ok(self):
        self._result = True
        self.accept()

    # Métodos estáticos convenientes
    @staticmethod
    def info(parent, title: str, message: str):
        MsgBox(title, message, "info", parent).exec()

    @staticmethod
    def warn(parent, title: str, message: str):
        MsgBox(title, message, "warning", parent).exec()

    @staticmethod
    def error(parent, title: str, message: str):
        MsgBox(title, message, "error", parent).exec()

    @staticmethod
    def confirm(parent, title: str, message: str) -> bool:
        dlg = MsgBox(title, message, "question", parent, confirm=True)
        dlg.exec()
        return dlg._result


class BusyDialog(StyledDialog):
    """Aviso modal sin botones para operaciones que bloquean la interfaz unos segundos (instalar dependencias…"""

    def __init__(self, message: str, parent=None, title: str = ""):
        from core.translations import tr
        super().__init__(title or tr("Please wait…"), parent, min_width=380)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        lbl = QLabel(message)
        lbl.setWordWrap(True)
        self.add_body_widget(lbl)

        bar = QProgressBar()
        bar.setRange(0, 0)   # indeterminada: no hay % real que mostrar
        bar.setTextVisible(False)
        self.add_body_widget(bar)

    def show_and_pump(self) -> None:
        """Muestra el diálogo y fuerza a Qt a pintarlo YA, antes de que el hilo principal se bloquee con la operación…"""
        self.show()
        app = QApplication.instance()
        if app is not None:
            for _ in range(3):
                app.processEvents()
