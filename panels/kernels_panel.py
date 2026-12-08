"""panels/kernels_panel.py — Gestor de kernels (usa FPM como motor) La lista se lee por PLUTO v2 (`fpm pluto v2…"""
import re

from PySide6.QtCore import QSize, QThread, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QProgressBar, QPushButton,
                               QVBoxLayout, QWidget)

from core import engine, pluto
from core.paths import data_file
from core.dialogs import BusyDialog, MsgBox
from core.translations import tr
from core.widgets import (AuthUnlockBar, Badge, BigRowCard, RowCard, RowList,
                          dim_label, icon_button, report_privileged_error,
                          svg_pixmap)

_ICON_SIZE = 40          # icono del kernel (antes 28)

_PLUTO_VERSION = 2
_NEEDS_UPDATE = {"vkpurge_unavailable", "capability_missing", "empty_stream"}


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b|\r")


def clean_output(text: str, max_lines: int = 8) -> str:
    """Quita secuencias de color ANSI y se queda con las últimas líneas."""
    lines = [ln.rstrip() for ln in _ANSI_RE.sub("", text or "").splitlines() if ln.strip()]
    return "\n".join(lines[-max_lines:])


def load_kernels() -> list[dict]:
    """Kernels instalados, el más reciente primero."""
    if "kernels" not in pluto.capabilities(_PLUTO_VERSION):
        raise pluto.PlutoError("kernels capability missing", "capability_missing")
    rows, _ = pluto.query(_PLUTO_VERSION, "kernels")
    kernels = []
    for p in rows:
        version = p.get("version")
        if not isinstance(version, str) or not version:
            raise pluto.PlutoError("invalid kernel record", "invalid_stream")
        package = p.get("package")
        kernels.append({
            "version": version,
            "running": p.get("running") is True,
            "package": package if isinstance(package, str) else None,
        })
    kernels.reverse()
    return kernels


def describe_error(err: Exception) -> str:
    code = getattr(err, "code", "")
    if code == "fpm_missing":
        return tr("fpm not found")
    if code == "timeout":
        return tr("fpm timed out")
    if code == "kernel_query_failed":
        return tr("Could not read the installed kernels.")
    if code in _NEEDS_UPDATE:
        return tr("This version of FPM cannot list kernels. Please update FPM.")
    return tr("fpm failed")


class _LoadThread(QThread):
    loaded = Signal(list, str)

    def run(self):
        try:
            self.loaded.emit(load_kernels(), "")
        except Exception as e:
            self.loaded.emit([], describe_error(e))


class _RemoveThread(QThread):
    completed = Signal(object, str, list, str)   # error, salida, kernels, error de lectura

    def __init__(self, target: str, expected: list[str], parent=None):
        super().__init__(parent)
        self._target = target
        self._expected = expected

    def _rm(self) -> str:
        return engine.run_privileged(
            [pluto.fpm_path() or "fpm", "kernel", "rm", "-y", self._target])

    def run(self):
        error, output = None, ""
        try:
            output = self._rm()
        except Exception as e:
            error = e
        try:
            kernels = load_kernels()
            # Al desinstalar el paquete puede quedar el kernel como «huérfano» (módulos / archivos de /boot sin paquete).
            if (error is None and self._target != "all"
                    and any(k["version"] in self._expected for k in kernels)):
                try:
                    output += "\n" + self._rm()
                except Exception as e:
                    error = e
                kernels = load_kernels()
            self.completed.emit(error, output, kernels, "")
        except Exception as e:
            self.completed.emit(error, output, [], describe_error(e))


class KernelsPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.setContentsMargins(12, 12, 12, 12)

        self._auth_bar = AuthUnlockBar(self)
        self._auth_bar.unlocked.connect(self.load)
        lay.addWidget(self._auth_bar)

        info = QLabel(tr("Kernels installed on this system, read through FPM. "
                         "The running kernel cannot be removed."))
        info.setObjectName("InfoLabel")
        info.setWordWrap(True)
        lay.addWidget(info)

        # Barra rayada (indeterminada) mientras se leen los kernels.
        self.loading_bar = QProgressBar()
        self.loading_bar.setRange(0, 0)
        self.loading_bar.setTextVisible(False)
        self.loading_bar.setFixedHeight(10)
        self.loading_bar.hide()
        lay.addWidget(self.loading_bar)

        self.list = RowList()
        lay.addWidget(self.list, 1)

        bottom = QHBoxLayout()
        self.status = QLabel("")
        self.status.setWordWrap(True)
        bottom.addWidget(self.status, 1)
        self.b_leftovers = QPushButton(tr("Remove leftovers"))
        self.b_leftovers.clicked.connect(self._remove_leftovers)
        bottom.addWidget(self.b_leftovers)
        self.b_refresh = QPushButton(tr("Refresh"))
        self.b_refresh.setObjectName("SecBtn")
        self.b_refresh.clicked.connect(self.load)
        bottom.addWidget(self.b_refresh)
        lay.addLayout(bottom)

        self._kernels: list[dict] = []
        self._expected_gone: list[str] = []
        self._loader = None
        self._remover = None
        self._busy_dlg = None
        self.b_leftovers.setEnabled(False)
        self.load()

    # Datos
    def load(self):
        if self._busy():
            return
        self._set_busy(True, tr("Loading…"), loading=True)
        self._loader = _LoadThread(self)
        self._loader.loaded.connect(self._on_loaded)
        self._loader.start()

    def _busy(self) -> bool:
        return any(t is not None and t.isRunning() for t in (self._loader, self._remover))

    def _set_busy(self, busy: bool, text: str = "", loading: bool = False):
        self.list.setEnabled(not busy)
        self.b_refresh.setEnabled(not busy)
        self.b_leftovers.setEnabled(not busy and bool(self._leftovers()))
        if busy:
            self.status.setText(text)
        # La barra rayada solo acompaña a la lectura de la lista; al eliminar se muestra el aviso «Un momento…».
        self.loading_bar.setVisible(busy and loading)

    def _on_loaded(self, kernels: list, error: str):
        self._apply(kernels, error)

    def _apply(self, kernels: list, error: str):
        self._kernels = kernels
        self._set_busy(False)
        self.list.clear()
        for kernel in kernels:
            self.list.add(self._row(kernel))
        if error:
            self.status.setText(error)
        elif not kernels:
            self.status.setText(tr("No kernels found"))
        else:
            self.status.setText(tr("{count} kernels").format(count=len(kernels)))

    def closeEvent(self, event):
        for t in (self._loader, self._remover):
            if t is not None and t.isRunning():
                t.wait(1500)
        super().closeEvent(event)

    def _leftovers(self) -> list[str]:
        return [k["version"] for k in self._kernels if not k["running"] and k["package"] == ""]

    def _kernel_icon(self, kernel: dict, card: RowCard) -> QLabel:
        """Tux a color para el kernel en uso; Tux con archivo antiguo, en gris, para los demás."""
        pal = card.palette()
        if kernel["running"]:
            name = "tux-color.svg"
            color = pal.color(QPalette.ColorRole.Text)  # el SVG a color lo ignora
        else:
            name = "tux-old.svg"
            color = pal.color(QPalette.ColorRole.PlaceholderText)
        lbl = QLabel()
        lbl.setFixedSize(_ICON_SIZE, _ICON_SIZE)
        px = svg_pixmap(data_file(name), color, _ICON_SIZE)
        if not px.isNull():
            lbl.setPixmap(px)
        return lbl

    def _row(self, kernel: dict) -> RowCard:
        card = BigRowCard(accent=kernel["running"])
        lay = card.layout()
        cuerdos = "cuerdos" in kernel["version"].lower()
        parts = [tr("Main kernel in use") if kernel["running"] else tr("Previous version")]
        if cuerdos:
            parts.append(tr("CuerdOS kernel"))
        if kernel["package"]:
            parts.append(tr("Installed with package {name}").format(name=kernel["package"]))
        elif kernel["package"] == "" and not cuerdos:
            parts.append(tr("Leftover kernel (no package owns it)"))
        subtitle = " · ".join(parts)
        lay.addWidget(self._kernel_icon(kernel, card))
        col = QVBoxLayout()
        col.setSpacing(2)
        title = QLabel(kernel["version"])
        tf = title.font()
        tf.setPointSizeF(tf.pointSizeF() + 3)
        tf.setBold(True)
        title.setFont(tf)
        col.addWidget(title)
        sub = dim_label(subtitle)
        sub.setWordWrap(True)
        col.addWidget(sub)
        lay.addLayout(col, 1)
        if kernel["running"]:
            badge = Badge(tr("Running"))
            bf = badge.font()
            bf.setBold(True)
            badge.setFont(bf)
            badge.setContentsMargins(12, 3, 12, 3)
            lay.addWidget(badge)
        rm = icon_button("edit-delete", tr("Remove kernel"), tr("Delete"))
        rm.setIconSize(QSize(24, 24))
        rm.setMinimumSize(38, 38)
        rm.setEnabled(not kernel["running"])
        rm.clicked.connect(lambda _=False, k=kernel: self._remove(k))
        lay.addWidget(rm)
        return card

    # Acciones
    def _remove(self, kernel: dict):
        if kernel["package"]:
            message = tr("Remove kernel {version} by uninstalling the package {name}?").format(
                version=kernel["version"], name=kernel["package"])
        else:
            message = tr("Remove kernel {version}? Its modules and boot files will be deleted.").format(
                version=kernel["version"])
        if MsgBox.confirm(self, tr("Confirm"), message):
            self._start_removal(kernel["version"], [kernel["version"]])

    def _remove_leftovers(self):
        leftovers = self._leftovers()
        if leftovers and MsgBox.confirm(
                self, tr("Confirm"),
                tr("Remove all leftover kernels? Kernels installed from a package are kept.")):
            self._start_removal("all", leftovers)

    def _start_removal(self, target: str, expected: list[str]):
        if self._busy():
            return
        self._expected_gone = expected
        self._set_busy(True, tr("Removing kernel…"))
        self._busy_dlg = BusyDialog(tr("Removing kernel…"), self.window())
        self._busy_dlg.show_and_pump()
        self._remover = _RemoveThread(target, expected, self)
        self._remover.completed.connect(self._on_removed)
        self._remover.start()

    def _on_removed(self, error, output: str, kernels: list, load_error: str):
        if self._busy_dlg is not None:
            self._busy_dlg.close()
            self._busy_dlg = None
        self._apply(kernels, load_error)
        if error is not None:
            report_privileged_error(self, error)
            return
        if not load_error and any(k["version"] in self._expected_gone for k in kernels):
            detail = clean_output(output)
            MsgBox.error(self, tr("Error"),
                         tr("Could not remove the kernel.") + (f"\n\n{detail}" if detail else ""))
