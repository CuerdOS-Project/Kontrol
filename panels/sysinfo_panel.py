"""sysinfo_panel.py — Panel de Información del Sistema para Kontrol Sin QSS: todo a través de QPalette y widgets…"""
from __future__ import annotations

import json
import os
import platform
import re
import shlex
import socket
import subprocess

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QApplication,
    QScrollArea, QPushButton, QToolButton, QDialog, QInputDialog, QLineEdit,
    QSizePolicy,
)
from PySide6.QtCore  import Qt, QThread, Signal, QSize, QTimer
from PySide6.QtGui   import QAction, QIcon, QPalette, QPixmap, QPainter

import psutil

from core.engine import (
    detect_init_system, run_privileged, run_privileged_shell, which_tool,
)
from core.paths import CONFIG_DIR, data_file
from core.translations import tr, language_signals
from core.hwinfo import (
    get_os_info, get_device_type, get_desktop_info, get_display_info,
    get_cpu_info, get_gpu_info, get_memory_details,
    safe_read_file,
)
from core.theme import Frame, Surface
from core.toast import show_toast


# Utilidades

_CACHE_DIR  = str(CONFIG_DIR)
_CACHE_PATH = os.path.join(_CACHE_DIR, "sysinfo_cache.json")


def _load_cache() -> dict:
    try:
        with open(_CACHE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_cache(data: dict) -> None:
    try:
        os.makedirs(_CACHE_DIR, exist_ok=True)
        with open(_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass


def _fmt_bytes(b: float) -> str:
    for u in ("B", "KB", "MB", "GB", "TB"):
        if b < 1024.0:
            return f"{b:.2f} {u}"
        b /= 1024.0
    return f"{b:.2f} PB"


def _fmt_gib(b: float) -> str:
    return f"{b / 2**30:.1f} GiB"


def _fmt_gb(b: float) -> str:
    return f"{b / 1e9:.1f} GB"


def _hostname() -> str:
    try:
        name = (safe_read_file("/etc/hostname") or socket.gethostname() or "").strip()
    except Exception:
        name = ""
    return name or "—"


_JUNK_DMI = {"", "system product name", "to be filled by o.e.m.", "default string",
             "system version", "not specified", "none"}


def _hardware_model() -> str:
    """Fabricante + modelo (DMI), p. ej. «innotek GmbH VirtualBox»."""
    vendor  = (safe_read_file("/sys/class/dmi/id/sys_vendor") or "").strip()
    product = (safe_read_file("/sys/class/dmi/id/product_name") or "").strip()
    if product.lower() in _JUNK_DMI:
        product = (safe_read_file("/sys/class/dmi/id/board_name") or "").strip()
    if vendor.lower() in _JUNK_DMI:
        vendor = ""
    if product.lower() in _JUNK_DMI:
        product = ""
    if vendor and product and vendor.lower() in product.lower():
        return product
    return f"{vendor} {product}".strip() or "—"


def _disk_capacity() -> int:
    """Capacidad total de los discos físicos fijos (suma de /sys/block)."""
    total = 0
    try:
        for name in os.listdir("/sys/block"):
            if name.startswith(("loop", "ram", "zram", "dm-", "md", "sr", "fd", "nbd")):
                continue
            base = f"/sys/block/{name}"
            try:
                if (safe_read_file(f"{base}/removable") or "0").strip() == "1":
                    continue
                total += int((safe_read_file(f"{base}/size") or "0").strip()) * 512
            except Exception:
                continue
    except Exception:
        pass
    if not total:
        try:
            total = psutil.disk_usage("/").total
        except Exception:
            total = 0
    return total


def _detect_virt() -> str:
    """Tecnología de virtualización ('none' si es hardware real)."""
    try:
        r = subprocess.run(["systemd-detect-virt"], capture_output=True,
                           text=True, timeout=1.5)
        out = (r.stdout or "").strip()
        if out:
            return out
    except Exception:
        pass
    vendor = ((safe_read_file("/sys/class/dmi/id/sys_vendor") or "") + " " +
              (safe_read_file("/sys/class/dmi/id/product_name") or "")).lower()
    for needle, name in (("virtualbox", "oracle"), ("innotek", "oracle"),
                         ("vmware", "vmware"), ("qemu", "qemu"), ("kvm", "kvm"),
                         ("xen", "xen"), ("parallels", "parallels"),
                         ("microsoft corporation virtual", "microsoft")):
        if needle in vendor:
            return name
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            if any("hypervisor" in l for l in f if l.startswith("flags")):
                return "vm"
    except Exception:
        pass
    return "none"


_VIRT_NAMES = {
    "oracle": "Oracle", "kvm": "KVM", "qemu": "QEMU", "vmware": "VMware",
    "microsoft": "Microsoft", "xen": "Xen", "parallels": "Parallels",
    "bochs": "Bochs", "docker": "Docker", "lxc": "LXC", "podman": "Podman",
    "wsl": "WSL", "vm": "VM",
}


def _themed_icon(name: str, size: int = 16) -> QLabel:
    lbl = QLabel()
    ic  = QIcon.fromTheme(name)
    if not ic.isNull():
        lbl.setPixmap(ic.pixmap(QSize(size, size)))
    lbl.setFixedSize(size, size)
    return lbl


def _hline() -> QFrame:
    f = Frame()
    f.setFrameShape(QFrame.Shape.HLine)
    f.setFrameShadow(QFrame.Shadow.Sunken)
    return f


# Widgets estilo GNOME «Acerca de»

def _glyph(text: str) -> QLabel:
    """Símbolo de texto (›, ↗) que sigue la paleta del tema."""
    lbl = QLabel(text)
    font = lbl.font()
    font.setPointSizeF(font.pointSizeF() * 1.3)
    lbl.setFont(font)
    lbl.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    return lbl


class _Group(Surface):
    """Grupo redondeado de filas separadas por una línea fina."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, radius=12, tint=0.06)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(1, 1, 1, 1)
        self._lay.setSpacing(0)
        self._n = 0

    def add(self, w: QWidget) -> QWidget:
        if self._n:
            self._lay.addWidget(_hline())
        self._lay.addWidget(w)
        self._n += 1
        return w


class _InfoRow(QWidget):
    """Clave a la izquierda, valor atenuado a la derecha."""

    def __init__(self, key: str, value: str, parent: QWidget | None = None):
        super().__init__(parent)
        hl = QHBoxLayout(self)
        hl.setContentsMargins(14, 11, 14, 11)
        hl.setSpacing(20)
        k = QLabel(key)
        k.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        v = QLabel(str(value) if value else "—")
        v.setWordWrap(True)
        v.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        v.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        hl.addWidget(k)
        hl.addWidget(v, 1)


class _ActionRow(QWidget):
    """Fila pulsable con símbolo al final (› detalles, ↗ enlace externo)."""
    clicked = Signal()

    def __init__(self, text: str, glyph: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        hl = QHBoxLayout(self)
        hl.setContentsMargins(14, 11, 14, 11)
        hl.addWidget(QLabel(text))
        hl.addStretch(1)
        hl.addWidget(_glyph(glyph))

    def enterEvent(self, e):
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, e):
        if self._hover or self.hasFocus():
            p = QPainter(self)
            c = self.palette().color(QPalette.ColorRole.WindowText)
            c.setAlpha(22)
            p.fillRect(self.rect(), c)
            p.end()

    def mouseReleaseEvent(self, e):
        # Primero el manejo base y la emisión al final: el slot puede abrir un diálogo modal (bucle anidado) durante el…
        hit = (e.button() == Qt.MouseButton.LeftButton
               and self.rect().contains(e.position().toPoint()))
        super().mouseReleaseEvent(e)
        if hit:
            self.clicked.emit()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(e)


class _DeviceRow(QWidget):
    """«Device Name»: etiqueta pequeña, nombre debajo y lápiz de edición."""
    edit_clicked = Signal()

    def __init__(self, label: str, name: str, parent: QWidget | None = None):
        super().__init__(parent)
        hl = QHBoxLayout(self)
        hl.setContentsMargins(14, 9, 10, 9)
        col = QVBoxLayout()
        col.setSpacing(0)
        cap = QLabel(label)
        cap.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        f = cap.font()
        f.setPointSizeF(f.pointSizeF() * 0.85)
        cap.setFont(f)
        val = QLabel(name)
        val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(cap)
        col.addWidget(val)
        hl.addLayout(col, 1)

        btn = QToolButton()
        btn.setAutoRaise(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tr("Edit device name"))
        ic = QIcon.fromTheme("document-edit")
        if ic.isNull():
            ic = QIcon.fromTheme("document-edit-symbolic")
        if ic.isNull():
            btn.setText("✎")
        else:
            btn.setIcon(ic)
        btn.clicked.connect(self.edit_clicked)
        hl.addWidget(btn)


class _CenterColumn(QWidget):
    """Columna centrada de ancho máximo fijo (como la página de GNOME)."""

    def __init__(self, max_w: int = 620):
        super().__init__()
        self._max_w = max_w
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(12, 24, 12, 24)
        self.lay.setSpacing(16)

    def resizeEvent(self, e):
        m = max(12, (self.width() - self._max_w) // 2)
        cm = self.lay.contentsMargins()
        if cm.left() != m:
            self.lay.setContentsMargins(m, 24, m, 24)
        super().resizeEvent(e)


class _DetailsDialog(QDialog):
    """Ventana «Detalles del sistema» (Información de hardware y software)."""

    def __init__(self, hw: list[tuple[str, str]], sw: list[tuple[str, str]],
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._hw, self._sw = hw, sw
        self.setWindowTitle(tr("System Details"))
        self.setModal(True)
        self.resize(620, 580)
        self.setMinimumSize(480, 380)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(20, 16, 20, 20)
        bl.setSpacing(8)

        self._btn_copy = QToolButton()
        self._btn_copy.setAutoRaise(True)
        self._btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_copy.setToolTip(tr("Copy"))
        ic = QIcon.fromTheme("edit-copy")
        if ic.isNull():
            self._btn_copy.setText("⧉")
        else:
            self._btn_copy.setIcon(ic)
        self._btn_copy.clicked.connect(self._copy)
        top = QHBoxLayout()
        top.addStretch(1)
        top.addWidget(self._btn_copy)
        bl.addLayout(top)

        for i, (heading, rows) in enumerate((
                (tr("Hardware Information"), hw),
                (tr("Software Information"), sw))):
            if i:
                bl.addSpacing(10)
            h = QLabel(f"<b>{heading}</b>")
            h.setTextFormat(Qt.TextFormat.RichText)
            bl.addWidget(h)
            g = _Group()
            for k, v in rows:
                g.add(_InfoRow(k, v))
            bl.addWidget(g)
        bl.addStretch(1)
        sa.setWidget(body)
        root.addWidget(sa, 1)

        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.timeout.connect(
            lambda: self._btn_copy.setToolTip(tr("Copy")))

    def _copy(self) -> None:
        parts = []
        for heading, rows in ((tr("Hardware Information"), self._hw),
                              (tr("Software Information"), self._sw)):
            parts.append(heading)
            parts.extend(f"{k}: {v}" for k, v in rows)
            parts.append("")
        QApplication.clipboard().setText("\n".join(parts).strip())
        self._btn_copy.setToolTip(tr("Copied"))
        show_toast(self.parentWidget() or self, tr("Copied"))
        self._copy_timer.start(1500)


_LOGO_CACHE: dict = {}


def _find_logo(width: int = 320) -> QPixmap | None:
    """Banner de la distribución escalado al ancho pedido (nítido en HiDPI)."""
    if width not in _LOGO_CACHE:
        _LOGO_CACHE[width] = _load_logo(width)
    return _LOGO_CACHE[width]


def _load_logo(width: int) -> QPixmap | None:
    candidates = [
        data_file("cuerdos-banner.webp"),
        "/usr/share/pixmaps/cuerdos-banner.webp",
        "/usr/share/pixmaps/cuerdos-logo.webp",
        data_file("logo.webp"),
        data_file("kontrol.svg"),
    ]
    dpr = QApplication.primaryScreen().devicePixelRatio() if QApplication.primaryScreen() else 1.0
    for path in candidates:
        if path and os.path.isfile(path):
            pix = QPixmap(path)
            if not pix.isNull():
                pix = pix.scaledToWidth(int(width * dpr),
                                        Qt.TransformationMode.SmoothTransformation)
                pix.setDevicePixelRatio(dpr)
                return pix
    return None


# Hilo de carga

def _safe_result(future, default=None, timeout: float = 1.2):
    """Espera un resultado como máximo `timeout` segundos."""
    try:
        return future.result(timeout=timeout)
    except Exception:
        return default


class _Loader(QThread):
    quick_ready = Signal(dict)   # datos esenciales (vista reducida)
    ready       = Signal(dict)   # datos completos (vista completa)

    def run(self):
        try:
            self._run_impl()
        except Exception:
            # Cualquier fallo inesperado no debe dejar el panel colgado ni tumbar el hilo en silencio: se emite vacío y la…
            self.quick_ready.emit({})
            self.ready.emit({})

    def _run_impl(self):
        from concurrent.futures import ThreadPoolExecutor, as_completed
        data: dict = {}

        # Fase 0: datos instantáneos (sin procesos externos)
        data["kernel"] = platform.release()
        data["arch"] = platform.machine()
        data["hostname"] = _hostname()
        data["model"] = _hardware_model()
        data["disk_capacity"] = _disk_capacity()
        data["cores"] = str(os.cpu_count() or "—")
        try:
            data["os_info"] = get_os_info()
        except Exception:
            data["os_info"] = {}
        try:
            data["cpu"] = get_cpu_info()
        except Exception:
            data["cpu"] = "—"
        try:
            vm, sw = psutil.virtual_memory(), psutil.swap_memory()
            data["mem"] = {"total": vm.total, "used": vm.used, "percent": vm.percent,
                           "swap_total": sw.total, "swap_used": sw.used,
                           "swap_type": None, "slots": "N/A", "frequency": "N/A"}
            du = psutil.disk_usage("/")
            data["disk_root"] = {"total": du.total, "used": du.used, "percent": du.percent}
        except Exception:
            pass
        self.quick_ready.emit(dict(data))

        # Fase 1: datos lentos, en paralelo y publicados según llegan
        ex = ThreadPoolExecutor(max_workers=8)
        jobs = {
            ex.submit(get_display_info): "display",
            ex.submit(get_desktop_info): "de_wm",
            ex.submit(get_gpu_info): "gpus",
            ex.submit(get_memory_details): "mem",
            ex.submit(get_device_type): "device_type",
            ex.submit(_detect_virt): "virt",
        }
        try:
            for fut in as_completed(jobs, timeout=8):
                try:
                    data[jobs[fut]] = fut.result()
                except Exception:
                    continue
                self.quick_ready.emit(dict(data))
        except Exception:
            pass  # lo que no llegó a tiempo se queda con el último valor bueno
        ex.shutdown(wait=False)

        data["machine"] = safe_read_file(
            "/sys/class/dmi/id/product_name") or "—"
        data["session"] = os.environ.get(
            tr("XDG_SESSION_TYPE"), "unknown").capitalize()

        try:
            with open("/proc/uptime", encoding="utf-8") as f:
                secs = int(float(f.readline().split()[0]))
            d, h, m = (secs // 86400,
                        (secs % 86400) // 3600,
                        (secs % 3600) // 60)
            data["uptime"] = (
                f"{d} días, {h} horas" if d else
                f"{h} horas, {m} minutos" if h else
                f"{m} minutos"
            )
        except Exception:
            data["uptime"] = "—"

        data["cpu_freq"] = None
        try:
            with open("/proc/cpuinfo", encoding="utf-8") as f:
                for line in f:
                    if "cpu MHz" in line:
                        data["cpu_freq"] = (
                            f"{float(line.split(':')[1].strip()):.0f} MHz")
                        break
        except Exception:
            pass

        self.ready.emit(data)


# ═════════════════════════════════════════════════════════════════════════════

class SysInfoPanel(QWidget):
    """Panel de información del sistema — Qt 6 nativo, sin QSS."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Banner de error (oculto salvo que falle la carga)
        self._error_banner = QWidget()
        self._error_banner.setAutoFillBackground(True)
        _eb_pal = self._error_banner.palette()
        _eb_pal.setColor(QPalette.ColorRole.Window,
                         _eb_pal.color(QPalette.ColorRole.Dark))
        self._error_banner.setPalette(_eb_pal)
        _eb_lay = QHBoxLayout(self._error_banner)
        _eb_lay.setContentsMargins(12, 6, 12, 6)
        _eb_lay.addWidget(_themed_icon("dialog-warning", 16))
        self._error_label = QLabel(tr("Error reading system data"))
        _eb_lay.addWidget(self._error_label, 1)
        self._btn_rescan = QPushButton(tr("Rescan"))
        self._btn_rescan.clicked.connect(self._start_load)
        _eb_lay.addWidget(self._btn_rescan)
        self._error_banner.hide()
        root.addWidget(self._error_banner)

        self._last_data: dict = {}
        self._loading_label: QLabel | None = None
        self._status_key = "Loading system data…"

        # Contenido (una sola vista, sin pestañas)
        self._content_holder = QVBoxLayout()
        self._content_holder.setContentsMargins(0, 0, 0, 0)
        self._content_holder.setSpacing(0)

        cached = _load_cache()
        if cached:
            self._last_data = cached
            self._render()
            self._set_status("Cached data (updating…)")
        else:
            self._loading_page = QWidget()
            _lp_lay = QVBoxLayout(self._loading_page)
            _lp_lay.addStretch()
            _lp_msg = QLabel(tr("Loading…"))
            self._loading_label = _lp_msg
            _lp_msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
            _lp_lay.addWidget(_lp_msg)
            _lp_lay.addStretch()
            self._content_holder.addWidget(self._loading_page, 1)

        root.addLayout(self._content_holder, 1)

        language_signals.language_changed.connect(self._retranslate_ui)

        # Arrancar carga en segundo plano (refresca/valida lo cacheado)
        self._start_load()

    def closeEvent(self, event):
        loader = getattr(self, "_loader", None)
        if loader is not None and loader.isRunning():
            loader.wait(2000)
        super().closeEvent(event)

    def header_actions(self) -> list[QAction]:
        return []

    def _start_load(self) -> None:
        """Arranca (o reintenta) la carga en segundo plano."""
        # Nunca dos cargas a la vez: sustituir un QThread en marcha lo destruye mientras corre y tumba el programa.
        if getattr(self, "_loader", None) is not None and self._loader.isRunning():
            return
        self._error_banner.hide()
        self._loader = _Loader(self)
        self._loader.quick_ready.connect(self._on_quick_ready)
        self._loader.ready.connect(self._on_ready)
        self._loader.start()

        # Red de seguridad: cada dato individual ya tiene su propio timeout dentro del hilo, pero por si acaso, si tras…
        from PySide6.QtCore import QTimer
        if not hasattr(self, "_watchdog"):
            self._watchdog = QTimer(self)
            self._watchdog.setSingleShot(True)
            self._watchdog.timeout.connect(self._on_watchdog_timeout)
        self._watchdog.start(6000)

    def _show_error_banner(self, text: str) -> None:
        self._error_label.setText(text)
        self._error_banner.show()

    def _on_watchdog_timeout(self) -> None:
        if not self._last_data:
            self._set_status("Error reading system data")
        self._show_error_banner(tr("Error reading system data"))

    # Slots de datos listos

    @staticmethod
    def _is_meaningful(data: dict) -> bool:
        """True si `data` trae al menos algo de información real y no está vacío o relleno solo con valores por defecto…"""
        if not data:
            return False
        for key in ("os_info", "cpu", "mem", "gpus", "display"):
            val = data.get(key)
            if val:
                return True
        return False

    def _merge_data(self, new: dict) -> None:
        """Combina `new` sobre lo último conocido (caché o carga previa), pero solo sobrescribiendo campos que traigan…"""
        for key, val in new.items():
            if val in (None, "", "—", {}, []):
                continue
            self._last_data[key] = val

    def _on_quick_ready(self, data: dict) -> None:
        if hasattr(self, "_watchdog"):
            self._watchdog.stop()
        if not self._is_meaningful(data):
            # No hay datos frescos útiles: si ya había caché en pantalla, se deja tal cual (nunca se pinta contenido vacío).
            if self._last_data:
                self._set_status("Cached data (updating…)")
            else:
                self._show_error_banner(tr("Error reading system data"))
            return
        self._error_banner.hide()
        self._merge_data(data)
        self._schedule_render()
        self._set_status("Loading…")

    def _on_ready(self, data: dict) -> None:
        if not self._is_meaningful(data) and not self._last_data:
            self._show_error_banner(tr("Error reading system data"))
            return
        self._error_banner.hide()
        self._merge_data(data)
        if self._last_data:
            self._render()
            self._set_status("Data loaded")
            _save_cache(self._last_data)

    def _schedule_render(self) -> None:
        """Agrupa varias llegadas de datos seguidas en un único repintado."""
        if not hasattr(self, "_render_timer"):
            from PySide6.QtCore import QTimer
            self._render_timer = QTimer(self)
            self._render_timer.setSingleShot(True)
            self._render_timer.setInterval(60)
            self._render_timer.timeout.connect(self._render)
        if not self._render_timer.isActive():
            self._render_timer.start()

    def _set_status(self, key: str) -> None:
        self._status_key = key

    def _retranslate_ui(self, *_args) -> None:
        self._error_label.setText(tr("Error reading system data"))
        self._btn_rescan.setText(tr("Rescan"))
        self._set_status(self._status_key)
        if self._loading_label is not None:
            self._loading_label.setText(tr("Loading…"))
        if self._last_data:
            self._render()

    def _render(self) -> None:
        old = self._content_holder.itemAt(0).widget() if self._content_holder.count() else None
        page = self._build_reduced_page(self._last_data)
        if old is not None:
            self._content_holder.removeWidget(old)
            if old is getattr(self, "_loading_page", None):
                self._loading_label = None
            old.deleteLater()
        self._content_holder.addWidget(page, 1)
        page.show()

    # Acciones

    def _open_updates(self) -> None:
        """Abre el centro de software directamente en las actualizaciones."""
        try:
            subprocess.Popen(["yl-soft", "--updates"],
                             stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except OSError:
            show_toast(self.window(),
                       tr("Could not open the software center (yl-soft)"),
                       kind="error")

    def _rename_device(self) -> None:
        current = self._last_data.get("hostname") or _hostname()
        name, ok = QInputDialog.getText(
            self.window(), tr("Device Name"), tr("Device Name") + ":",
            QLineEdit.EchoMode.Normal, "" if current == "—" else current)
        name = name.strip()
        if not ok or not name or name == current:
            return
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})", name):
            show_toast(self.window(), tr("Invalid device name"), kind="error")
            return
        try:
            if which_tool("hostnamectl"):
                run_privileged(["hostnamectl", "set-hostname", name])
            else:
                q = shlex.quote(name)
                run_privileged_shell(f"echo {q} > /etc/hostname && hostname {q}")
        except Exception as err:
            show_toast(self.window(), tr("Could not change the device name"),
                       detail=str(err), kind="error")
            return
        self._last_data["hostname"] = name
        _save_cache(self._last_data)
        self._render()
        show_toast(self.window(), tr("Device name changed"))

    def _texts(self, d: dict) -> dict:
        """Valores ya formateados, compartidos por la página y el diálogo."""
        oi = d.get("os_info", {})
        de, _wm = d.get("de_wm", ("—", "—"))
        server, _displays = d.get("display", ("—", []))
        mem  = d.get("mem", {})
        gpus = d.get("gpus", [])
        cpu = d.get("cpu", "—")
        if d.get("cores"):
            cpu = f"{cpu} × {d['cores']}"
        arch = d.get("arch", "—")
        try:
            init_txt = detect_init_system() or "—"
        except Exception:
            init_txt = "—"
        swap_types = mem.get("swap_type")
        if swap_types is None and not mem.get("swap_total"):
            swap_txt = tr("No active swap")
        elif not mem.get("swap_total"):
            swap_txt = tr("No active swap")
        else:
            labels = {"file": tr("Swap file"), "partition": tr("Swap partition"),
                      "zram": "zram", "unknown": tr("Unknown")}
            kinds = ", ".join(labels.get(k, tr("Unknown")) for k in (swap_types or [])) \
                or tr("Unknown")
            swap_txt = f"{kinds} — {_fmt_gib(mem['swap_total'])}"
        virt = d.get("virt")
        virt_txt = (tr("None") if not virt or virt == "none"
                    else _VIRT_NAMES.get(virt, virt))
        cap = d.get("disk_capacity") or (d.get("disk_root") or {}).get("total")
        return {
            "hostname": d.get("hostname") or _hostname(),
            "os_name":  oi.get("PRETTY_NAME") or oi.get("NAME") or tr("Unknown"),
            "model":    d.get("model") or "—",
            "cpu":      cpu,
            "gpu":      gpus[0][0] if gpus else "—",
            "mem":      _fmt_gib(mem["total"]) if mem.get("total") else "—",
            "swap":     swap_txt,
            "disk":     _fmt_gb(cap) if cap else "—",
            "os_type":  "64-bit" if arch.endswith("64") else arch,
            "desktop":  de if de and de != tr("Unknown") else tr("None (WM only)"),
            "server":   server,
            "virt":     virt_txt,
            "kernel":   d.get("kernel", "—"),
            "init":     init_txt,
        }

    def _open_details(self) -> None:
        t = self._texts(self._last_data)
        hw = [(tr("Model"), t["model"]), (tr("Memory"), t["mem"]),
              (tr("Swap"), t["swap"]),
              (tr("Processor"), t["cpu"]), (tr("Graphics"), t["gpu"]),
              (tr("Disk Capacity"), t["disk"])]
        sw = [(tr("OS Name"), t["os_name"]), (tr("OS Type"), t["os_type"]),
              (tr("Desktop"), t["desktop"]),
              (tr("Windowing System"), t["server"]),
              (tr("Virtualization"), t["virt"]),
              (tr("Kernel Version"), t["kernel"]),
              (tr("Init system"), t["init"])]
        _DetailsDialog(hw, sw, self.window()).exec()

    # Vista única: banner + grupos estilo GNOME «Acerca de»

    def _build_reduced_page(self, d: dict) -> QScrollArea:
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sa.setFrameShape(QFrame.Shape.NoFrame)

        col = _CenterColumn(620)
        lay = col.lay
        t = self._texts(d)

        logo_lbl = QLabel()
        logo_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pix = _find_logo(320)
        if pix is not None:
            logo_lbl.setPixmap(pix)
        lay.addWidget(logo_lbl)

        g_name = _Group()
        row = _DeviceRow(tr("Device Name"), t["hostname"])
        row.edit_clicked.connect(self._rename_device)
        g_name.add(row)
        lay.addWidget(g_name)

        g_info = _Group()
        g_info.add(_InfoRow(tr("Operating System"), t["os_name"]))
        g_info.add(_InfoRow(tr("Hardware Model"),   t["model"]))
        g_info.add(_InfoRow(tr("Processor"),        t["cpu"]))
        g_info.add(_InfoRow(tr("Memory"),           t["mem"]))
        g_info.add(_InfoRow(tr("Disk Capacity"),    t["disk"]))
        details = _ActionRow(tr("System Details"), "›")
        details.clicked.connect(self._open_details)
        g_info.add(details)
        lay.addWidget(g_info)

        g_upd = _Group()
        upd = _ActionRow(tr("Software Updates"), "↗")
        upd.clicked.connect(self._open_updates)
        g_upd.add(upd)
        lay.addWidget(g_upd)

        lay.addStretch(1)
        sa.setWidget(col)
        return sa
