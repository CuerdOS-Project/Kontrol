"""panels/services_panel.py — Gestión de servicios runit (Void Linux y similares)…"""
import os
import re
import shlex
import subprocess
from contextlib import contextmanager

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QLineEdit,
    QToolButton, QSizePolicy, QStyle, QApplication, QButtonGroup, QDialog, QDialogButtonBox,
    QPlainTextEdit, QProgressBar, QWidget as _QW,
)
from PySide6.QtGui  import QColor, QFont, QIcon, QKeySequence, QPainter, QPixmap, QShortcut, QDesktopServices
from PySide6.QtCore import QTimer, Qt, QUrl

from core import runittools
from core.common import cached_icon
from core.engine import (
    detect_init_system, is_runit_system, is_void_linux, run_privileged,
    run_privileged_shell, which_tool,
)
from core.palette import STATUS_ERROR, STATUS_MUTED, STATUS_OK, STATUS_WARN
from core.translations import tr
from core.dialogs  import MsgBox
from core.widgets      import ToggleSwitch, AuthUnlockBar, report_privileged_error
from core.bg import run_async
from core.toast import show_toast
from core.theme import Surface

# Directorios típicos de servicios runit.
_SV_DIRS = ["/etc/sv"]
_SERVICE_DIRS = ["/etc/runit/runsvdir/default", "/var/service", "/run/runit/service"]


def _active_service_dir() -> str | None:
    for d in _SERVICE_DIRS:
        if os.path.isdir(d):
            return d
    return None


def _available_services() -> dict:
    """{nombre: ruta_en_etc_sv}"""
    out = {}
    for base in _SV_DIRS:
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            path = os.path.join(base, name)
            if os.path.isdir(path) and os.path.exists(os.path.join(path, "run")):
                out[name] = path
    return out


def _enabled_services() -> dict:
    """{nombre: ruta_destino_del_enlace}"""
    out = {}
    svdir = _active_service_dir()
    if not svdir:
        return out
    for name in sorted(os.listdir(svdir)):
        path = os.path.join(svdir, name)
        if os.path.isdir(path) or os.path.islink(path):
            out[name] = path
    return out


def _sv_status(name: str) -> tuple[str, str]:
    """Devuelve (estado, color) consultando `sv status <name>` SIN privilegios."""
    sv = which_tool("sv")
    svdir = _active_service_dir()
    if not sv or not svdir:
        return tr("Unknown"), STATUS_MUTED
    target = os.path.join(svdir, name)
    if not os.path.exists(target):
        return tr("Disabled"), STATUS_MUTED
    try:
        r = subprocess.run([sv, "status", target],
                            capture_output=True, text=True, timeout=5)
        out = (r.stdout or r.stderr or "").strip()
        if out.startswith("run:"):
            return tr("Running"), STATUS_OK
        if out.startswith("down:"):
            return tr("Stopped"), STATUS_WARN
        if "fail" in out.lower():
            return tr("Failed"), STATUS_ERROR
        return out or tr("Unknown"), STATUS_MUTED
    except Exception:
        return tr("Unknown"), STATUS_MUTED


# Estado unificado del servicio
_STATE_COLORS = {
    "active":   STATUS_OK,
    "stopped":  STATUS_WARN,
    "failed":   STATUS_ERROR,
    "unknown":  STATUS_MUTED,
    "disabled": STATUS_MUTED,
}
_STATE_ORDER = {"active": 0, "stopped": 1, "failed": 2, "unknown": 3, "disabled": 4}

# Servicios cuyo corte puede dejarte sin red, sin sesión o sin terminal.
_CRITICAL = {
    "dbus": "Critical bus",
    "elogind": "Critical session", "seatd": "Critical session",
    "polkitd": "Critical session", "udevd": "Critical session",
    "NetworkManager": "Critical network", "dhcpcd": "Critical network",
    "wpa_supplicant": "Critical network", "iwd": "Critical network",
    "connmand": "Critical network",
}


def _critical_reason(name: str) -> str | None:
    key = _CRITICAL.get(name) or ("Critical terminal" if name.startswith("agetty-") else None)
    return tr(key) if key else None


def _bulk_raw(svdir: str, names: list[str]) -> dict[str, str]:
    """`sv status` de TODOS los servicios habilitados en UNA sola invocación privilegiada (leer pid/uptime real…"""
    sv = which_tool("sv")
    if not sv or not names:
        return {}
    parts = []
    for n in names:
        p = os.path.join(svdir, n)
        parts.append(
            f'printf "%s\\t" {shlex.quote(n)}; '
            f'{shlex.quote(sv)} status {shlex.quote(p)} 2>&1 || true'
        )
    out = run_privileged_shell("\n".join(parts))
    result = {}
    for line in out.splitlines():
        if "\t" in line:
            name, status = line.split("\t", 1)
            result[name] = status.strip()
    return result


def _make_row(name: str, enabled: bool, raw: str) -> dict:
    pid, secs, has_log = "", 0, False
    if not enabled:
        state = "disabled"
    elif raw.startswith("run:"):
        state = "active"
    elif raw.startswith("down:"):
        state = "stopped"
    elif "fail" in raw.lower():
        state = "failed"
    else:
        state = "unknown"
    m = re.search(r"\(pid (\d+)\)\s+(\d+)s", raw)
    if m and state == "active":
        pid, secs = m.group(1), int(m.group(2))
    has_log = "; run: log:" in raw or "; down: log:" in raw
    return dict(name=name, enabled=enabled, state=state, pid=pid, secs=secs,
                has_log=has_log)


def _fmt_uptime(secs: int) -> str:
    d, rem = divmod(secs, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d} d {h} h"
    if h:
        return f"{h} h {m} min"
    if m:
        return f"{m} min {s} s"
    return f"{s} s"


def _dot_icon(color: str, size: int = 12) -> QIcon:
    px = QPixmap(size * 2, size * 2)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(size // 2, size // 2, size, size)
    p.end()
    px.setDevicePixelRatio(2.0)
    return QIcon(px)


@contextmanager
def _busy_popup(parent: QWidget, text: str):
    """Popup modal sin botones que avisa de que la acción se está realizando."""
    dlg = QDialog(parent.window())
    dlg.setWindowTitle(tr("Please wait"))
    dlg.setWindowModality(Qt.WindowModality.WindowModal)
    dlg.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
    dlg.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(24, 18, 24, 18)
    lbl = QLabel(text)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lay.addWidget(lbl)
    bar = QProgressBar()
    bar.setRange(0, 0)          # indeterminado
    bar.setTextVisible(False)
    lay.addWidget(bar)
    dlg.setMinimumWidth(320)
    dlg.show()
    QApplication.processEvents()
    try:
        yield
    finally:
        dlg.close()
        dlg.deleteLater()


class _LogDialog(QDialog):
    def __init__(self, title: str, text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(820, 520)
        lay = QVBoxLayout(self)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        view.setPlainText(text)
        view.verticalScrollBar().setValue(view.verticalScrollBar().maximum())
        lay.addWidget(view, 1)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        box.rejected.connect(self.reject)
        lay.addWidget(box)


class ServicesPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[dict] = []
        self._loading = False
        self._reload_pending = False
        self._sort_col, self._sort_asc = 0, True
        self._filter_mode = "all"

        lay = QVBoxLayout(self)
        lay.setSpacing(12)
        lay.setContentsMargins(20, 16, 20, 16)

        self._auth_bar = AuthUnlockBar(self)
        lay.addWidget(self._auth_bar)
        self._auth_bar.unlocked.connect(self.load)

        self._runit = is_runit_system()
        init_name = detect_init_system()

        if self._runit:
            sub = tr("Runit services info").format(
                voidlbl=" (Void Linux)" if is_void_linux() else "")
        else:
            sub = tr("Runit not detected").format(init=init_name)
        info = QLabel(sub)
        info.setObjectName(tr("InfoLabel"))
        info.setWordWrap(True)
        lay.addWidget(info)

        # Filtros rápidos + búsqueda (ocultable)
        top = QHBoxLayout()
        top.setSpacing(6)
        self._chips = QButtonGroup(self)
        self._chips.setExclusive(True)
        for key, label in (("all", tr("Filter all")), ("active", tr("Filter running")),
                           ("enabled", tr("Filter enabled"))):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(key == "all")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=key: self._set_filter(k))
            self._chips.addButton(b)
            top.addWidget(b)
        self._top = top
        self._filler = QWidget()
        self._filler.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top.addWidget(self._filler, 1)

        # Barra de búsqueda: junto a los filtros si cabe; si no, en su propia fila.
        self.search_bar = QWidget()
        srow = QHBoxLayout(self.search_bar)
        srow.setContentsMargins(0, 0, 0, 0)
        srow.setSpacing(0)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search service placeholder"))
        self.search.setClearButtonEnabled(True)           # × para limpiar
        self.search.setMinimumWidth(160)
        self.search.textChanged.connect(self._filter)
        srow.addWidget(self.search, 1)
        self.search_bar.setVisible(False)
        self._search_in_top = False

        # El botón alterna: abre la búsqueda y, abierta, la oculta.
        self.search_btn = self._icon_btn(
            "edit-find", QStyle.StandardPixmap.SP_FileDialogContentsView,
            tr("Search service tip"),
            lambda: self._toggle_search(not self.search_bar.isVisible()))
        self._icon_find = self.search_btn.icon()
        self._icon_close = cached_icon("window-close")
        if self._icon_close.isNull():
            self._icon_close = QApplication.style().standardIcon(
                QStyle.StandardPixmap.SP_TitleBarCloseButton)
        self._tip_find = tr("Search service tip")
        self._tip_close = tr("Close search")
        top.addWidget(self.search_btn)
        lay.addLayout(top)
        self._search_row = QVBoxLayout()
        self._search_row.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(self._search_row)
        self._lay = lay

        # Tabla
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(
            [tr("Service"), tr("Status"), tr("Enabled at boot")])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionsClickable(True)
        hh.setSortIndicatorShown(True)
        hh.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        hh.sectionClicked.connect(self._header_clicked)
        svdir = _active_service_dir() or "/var/service"
        self.table.horizontalHeaderItem(2).setToolTip(tr("Boot column tip").format(dir=svdir))
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._update_toolbar)
        lay.addWidget(self.table, 1)

        # Detalle del servicio seleccionado
        self.inspector = Surface(radius=10, tint=0.045)
        ilay = QHBoxLayout(self.inspector)
        ilay.setContentsMargins(16, 12, 16, 12)
        ilay.setSpacing(16)
        self.inspect_label = QLabel()
        self.inspect_label.setTextFormat(Qt.TextFormat.RichText)
        self.inspect_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ilay.addWidget(self.inspect_label, 1)
        ibtns = QVBoxLayout()
        ibtns.setSpacing(6)
        self.log_btn = QPushButton(tr("View log"))
        self.log_btn.clicked.connect(self._view_log)
        self.script_btn = QPushButton(tr("Open run script"))
        self.script_btn.clicked.connect(self._open_script)
        ibtns.addWidget(self.log_btn)
        ibtns.addWidget(self.script_btn)
        ilay.addLayout(ibtns)
        self.inspector.setVisible(False)
        lay.addWidget(self.inspector)

        # Barra inferior: refrescar | seleccionado | iniciar/detener/reiniciar
        btns = QHBoxLayout()
        btns.setSpacing(6)
        self.refresh_btn = self._icon_btn(
            "view-refresh", QStyle.StandardPixmap.SP_BrowserReload,
            tr("Refresh services"), self.load)
        btns.addWidget(self.refresh_btn)
        btns.addSpacing(12)
        self.selected_lbl = QLabel()
        btns.addWidget(self.selected_lbl, 1)
        self.start_btn = self._icon_btn(
            "media-playback-start", QStyle.StandardPixmap.SP_MediaPlay,
            tr("Start service"), lambda: self._run_sv("up"))
        self.stop_btn = self._icon_btn(
            "media-playback-stop", QStyle.StandardPixmap.SP_MediaStop,
            tr("Stop service"), lambda: self._run_sv("down"))
        self.restart_btn = self._icon_btn(
            "system-reboot", QStyle.StandardPixmap.SP_BrowserReload,
            tr("Restart service"), lambda: self._run_sv("restart"))
        for b in (self.start_btn, self.stop_btn, self.restart_btn):
            btns.addWidget(b)
        lay.addLayout(btns)

        if not self._runit:
            self.search_btn.setEnabled(False)
            for b in self._chips.buttons():
                b.setEnabled(False)
            for b in (self.start_btn, self.stop_btn, self.restart_btn):
                b.setEnabled(False)

        # Atajos: Ctrl+F y «/» buscan, Esc cierra la búsqueda, Espacio alterna el arranque del seleccionado e Intro…
        QShortcut(QKeySequence.StandardKey.Find, self, activated=lambda: self._toggle_search(True))
        QShortcut(QKeySequence(Qt.Key.Key_Slash), self.table,
                  activated=lambda: self._toggle_search(True)).setContext(Qt.ShortcutContext.WidgetShortcut)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self.search,
                  activated=lambda: self._toggle_search(False)).setContext(Qt.ShortcutContext.WidgetShortcut)
        QShortcut(QKeySequence(Qt.Key.Key_Space), self.table,
                  activated=self._toggle_selected_boot).setContext(Qt.ShortcutContext.WidgetShortcut)
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            QShortcut(QKeySequence(key), self.table,
                      activated=self._view_log).setContext(Qt.ShortcutContext.WidgetShortcut)

        self._refresh_timer = QTimer(singleShot=True)
        self._refresh_timer.timeout.connect(self._apply_filter_text)

        self._update_toolbar()
        self.load()

    @staticmethod
    def _icon_btn(theme_name: str, fallback, tooltip: str, slot) -> QToolButton:
        b = QToolButton()
        ic = cached_icon(theme_name)
        if ic.isNull():
            ic = QApplication.style().standardIcon(fallback)
        b.setIcon(ic)
        b.setToolTip(tooltip)
        b.setAccessibleName(tooltip)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(slot)
        return b

    # carga (en segundo plano)
    def load(self):
        if not self._runit:
            return
        if self._loading:
            self._reload_pending = True
            return
        self._loading = True
        run_async(self._gather, self._loaded)

    @staticmethod
    def _gather():
        try:
            svdir = _active_service_dir()
            listing = runittools.list_services()
            if listing is not None:
                enabled = {n for n, on in listing.items() if on}
                names = sorted(listing)
            else:
                available = _available_services()
                enabled_map = _enabled_services()
                enabled = set(enabled_map)
                names = sorted(set(available) | set(enabled_map))
            raw = _bulk_raw(svdir, sorted(enabled)) if svdir else {}
            return ("ok", names, enabled, raw)
        except Exception as e:
            return ("err", e)

    def _loaded(self, result):
        self._loading = False
        if result and result[0] == "ok":
            _, names, enabled, raw = result
            self._rows = [_make_row(n, n in enabled, raw.get(n, "")) for n in names]
        elif result and result[0] == "err":
            report_privileged_error(self, result[1])
            if not self._rows:
                return
        self._rebuild()
        if self._reload_pending:
            self._reload_pending = False
            QTimer.singleShot(0, self.load)

    # tabla
    def _sorted_rows(self) -> list[dict]:
        col = self._sort_col
        if col == 1:
            key = lambda d: (_STATE_ORDER[d["state"]], d["name"].lower())
        elif col == 2:
            key = lambda d: (0 if d["enabled"] else 1, d["name"].lower())
        else:
            key = lambda d: d["name"].lower()
        return sorted(self._rows, key=key, reverse=not self._sort_asc)

    def _header_clicked(self, col: int):
        if col == self._sort_col:
            self._sort_asc = not self._sort_asc
        else:
            self._sort_col, self._sort_asc = col, True
        self.table.horizontalHeader().setSortIndicator(
            col, Qt.SortOrder.AscendingOrder if self._sort_asc else Qt.SortOrder.DescendingOrder)
        self._rebuild()

    def _rebuild(self):
        keep_name = self._selected_service()
        keep_scroll = self.table.verticalScrollBar().value()
        svdir = _active_service_dir() or "/var/service"
        state_names = {"active": tr("Active"), "stopped": tr("Stopped"),
                       "failed": tr("Failed"), "unknown": tr("Unknown"),
                       "disabled": tr("Not enabled (service)")}
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(0)
            for d in self._sorted_rows():
                name, enabled = d["name"], d["enabled"]
                r = self.table.rowCount()
                self.table.insertRow(r)
                self.table.setItem(r, 0, QTableWidgetItem(name))

                color = _STATE_COLORS[d["state"]]
                st = QTableWidgetItem(state_names[d["state"]])
                st.setIcon(_dot_icon(color))
                st.setForeground(QColor(color))
                f = QFont(st.font())
                f.setItalic(d["state"] == "disabled")
                f.setBold(d["state"] != "disabled")
                st.setFont(f)
                self.table.setItem(r, 1, st)

                # Interruptor = ENLACE de arranque en el runsvdir, no iniciar/detener.
                cell = _QW()
                cl = QHBoxLayout(cell)
                cl.setContentsMargins(0, 0, 0, 0)
                cl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                sw = ToggleSwitch()
                sw.setEnabled(self._runit)
                sw.blockSignals(True)
                sw.setChecked(enabled)
                sw.blockSignals(False)
                sw.setToolTip(tr("Boot switch on tip" if enabled else "Boot switch off tip")
                              .format(dir=svdir))
                sw.toggled.connect(lambda checked, n=name: self._on_boot_switch(n, checked))
                cl.addWidget(sw)
                self.table.setCellWidget(r, 2, cell)
            self._apply_filter_text()
        finally:
            self.table.setUpdatesEnabled(True)
        if keep_name:
            for r in range(self.table.rowCount()):
                it = self.table.item(r, 0)
                if it and it.text() == keep_name and not self.table.isRowHidden(r):
                    self.table.selectRow(r)
                    break
        self.table.verticalScrollBar().setValue(keep_scroll)
        self._update_toolbar()

    def _on_boot_switch(self, name: str, checked: bool):
        if checked:
            self._enable(name)
        else:
            self._disable(name)

    # filtros y búsqueda
    def _set_filter(self, mode: str):
        self._filter_mode = mode
        self._apply_filter_text()

    def _search_fits_in_top(self) -> bool:
        """¿Caben filtros + búsqueda (mín. 160 px) + botón en una sola fila?"""
        m = self._lay.contentsMargins()
        avail = self.width() - m.left() - m.right()
        chips = sum(b.sizeHint().width() for b in self._chips.buttons())
        n = len(self._chips.buttons()) + 2
        need = (chips + self.search_btn.sizeHint().width() + 160 + 220
                + self._top.spacing() * n)
        return avail >= need

    def _update_search_layout(self):
        show = self.search_bar.isVisible()
        in_top = self._search_fits_in_top()
        placed_top = self._top.indexOf(self.search_bar) >= 0
        placed_row = self._search_row.indexOf(self.search_bar) >= 0
        if not (placed_top or placed_row) or placed_top != in_top:
            self._top.removeWidget(self.search_bar)
            self._search_row.removeWidget(self.search_bar)
            if in_top:
                self._top.insertWidget(self._top.indexOf(self._filler) + 1, self.search_bar, 3)
            else:
                self._search_row.addWidget(self.search_bar)
            self._search_in_top = in_top
        self._filler.setVisible(not (show and in_top))
        self._top.setStretchFactor(self._filler, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_search_row"):
            self._update_search_layout()

    def _toggle_search(self, show: bool):
        self.search_bar.setVisible(show)
        self.search_btn.setIcon(self._icon_close if show else self._icon_find)
        tip = self._tip_close if show else self._tip_find
        self.search_btn.setToolTip(tip)
        self.search_btn.setAccessibleName(tip)
        self._update_search_layout()
        if show:
            self.search.setFocus()
            self.search.selectAll()
        else:
            self.search.clear()          # cerrar = volver a la lista completa
            self.table.setFocus()
        self._apply_filter_text()

    def _filter(self, _text=""):
        self._refresh_timer.stop()
        self._refresh_timer.start(200)

    def _apply_filter_text(self):
        text = self.search.text().strip().lower() if self.search_bar.isVisible() else ""
        by_name = {d["name"]: d for d in self._rows}
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            d = by_name.get(item.text()) if item else None
            if d is None:
                continue
            visible = (not text) or (text in d["name"].lower())
            if self._filter_mode == "active" and d["state"] != "active":
                visible = False
            elif self._filter_mode == "enabled" and not d["enabled"]:
                visible = False
            self.table.setRowHidden(r, not visible)

    # barra inferior + detalle
    def _row_data(self, name: str | None) -> dict | None:
        return next((d for d in self._rows if d["name"] == name), None) if name else None

    def _update_toolbar(self):
        name = self._selected_service()
        has_sel = name is not None
        for b in (self.start_btn, self.stop_btn, self.restart_btn):
            b.setEnabled(self._runit and has_sel)
        n = name or "<service>"
        self.start_btn.setToolTip(tr("sv up tip").format(name=n))
        self.stop_btn.setToolTip(tr("sv down tip").format(name=n))
        self.restart_btn.setToolTip(tr("sv restart tip").format(name=n))
        self.selected_lbl.setText(tr("Selected service").format(name=name) if has_sel
                                  else tr("No service selected"))
        self._update_inspector(name)

    def _update_inspector(self, name: str | None):
        d = self._row_data(name)
        self.inspector.setVisible(d is not None)
        if d is None:
            return
        svdir = _active_service_dir() or "/var/service"
        definition = f"/etc/sv/{name}"
        link = os.path.join(svdir, name)
        if os.path.islink(link):
            link_txt = f"{link} → {os.readlink(link)}"
        elif os.path.exists(link):
            link_txt = link
        else:
            link_txt = tr("Not linked")
        if d["state"] == "active" and d["pid"]:
            proc = tr("Running for").format(pid=d["pid"], time=_fmt_uptime(d["secs"]))
        else:
            proc = "—"
        def row(label, value):
            return (f"<tr><td style='padding-right:14px'><b>{label}</b></td>"
                    f"<td>{value}</td></tr>")
        self.inspect_label.setText(
            "<table>" + row(tr("Service definition"), definition)
            + row(tr("Boot link"), link_txt) + row(tr("Process"), proc) + "</table>")
        self.log_btn.setVisible(runittools.available())
        self.script_btn.setEnabled(os.path.exists(os.path.join(definition, "run")))

    def _view_log(self):
        name = self._selected_service()
        if not name or not runittools.available():
            return
        exe, args = runittools.logs_command(name, 300)

        def work():
            # runitctl logs exige root: se ejecuta por la sesión privilegiada.
            try:
                out = run_privileged([exe, *args])
            except Exception as e:
                out = str(e)
            # Quita los códigos de color ANSI (también los que llegan sin ESC).
            return re.sub(r"(?:\x1b)?\[[0-9;]*m", "", out or "").strip()

        def show(text):
            _LogDialog(tr("Log of service").format(name=name),
                       text or tr("No log available"), self).exec()

        run_async(work, show)

    def _open_script(self):
        name = self._selected_service()
        if name:
            QDesktopServices.openUrl(QUrl.fromLocalFile(f"/etc/sv/{name}/run"))

    def _toggle_selected_boot(self):
        name = self._selected_service()
        if not name:
            return
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it and it.text() == name:
                sw = self.table.cellWidget(r, 2).findChild(ToggleSwitch)
                if sw is not None and sw.isEnabled():
                    sw.setChecked(not sw.isChecked())
                return

    # helpers
    def _selected_service(self) -> str | None:
        rows = {i.row() for i in self.table.selectedItems()}
        if not rows:
            return None
        item = self.table.item(next(iter(rows)), 0)
        return item.text() if item else None

    def _confirm_critical(self, name: str) -> bool:
        reason = _critical_reason(name)
        if not reason:
            return True
        return MsgBox.confirm(self, tr("Confirm"),
                              tr("Critical service confirm").format(name=name, reason=reason))

    def _toast_error(self, e: Exception):
        from core.engine import AuthRejected
        if isinstance(e, AuthRejected):
            show_toast(self, tr("Error"), str(e), kind="error")
        report_privileged_error(self, e)

    # acciones
    def _run_sv(self, action: str):
        if not self._runit:
            return
        name = self._selected_service()
        if not name:
            MsgBox.warn(self, tr("Selection required"), tr("Select a service"))
            return
        svdir = _active_service_dir()
        if not svdir:
            MsgBox.error(self, tr("Error"), tr("Service dir not found"))
            return
        target = os.path.join(svdir, name)
        if not os.path.exists(target):
            MsgBox.warn(self, tr("Error"),
                tr("Service not enabled").format(name=name))
            return
        if action in ("down", "restart") and not self._confirm_critical(name):
            return
        use_rt = runittools.available()
        sv = which_tool("sv")
        if not use_rt and not sv:
            MsgBox.error(self, tr("Error"), tr("sv not found"))
            return
        try:
            with _busy_popup(self, tr("Service action running").format(
                    action=action, name=name)):
                if use_rt:
                    runittools.service_action(action, name)
                else:
                    run_privileged([sv, action, target])
            show_toast(self, tr("Success"),
                       tr("Service action done").format(action=action, name=name))
        except Exception as e:
            self._toast_error(e)
        finally:
            QTimer.singleShot(400, self.load)

    def _enable(self, name: str | None = None):
        if not self._runit:
            return
        name = name or self._selected_service()
        if not name:
            MsgBox.warn(self, tr("Selection required"), tr("Select a service"))
            self.load()
            return
        use_rt = runittools.available()
        available = _available_services()
        if not use_rt and name not in available:
            MsgBox.error(self, tr("Error"),
                tr("Service definition missing").format(name=name))
            self.load()
            return
        svdir = _active_service_dir() or _SERVICE_DIRS[0]
        link  = os.path.join(svdir, name)
        if os.path.exists(link):
            return
        try:
            with _busy_popup(self, tr("Service action running").format(
                    action="enable", name=name)):
                if use_rt:
                    runittools.enable(name)
                else:
                    run_privileged(["ln", "-s", available[name], link])
            show_toast(self, tr("Success"),
                       tr("Service action done").format(action="enable", name=name))
        except Exception as e:
            self._toast_error(e)
        QTimer.singleShot(500, self.load)

    def _disable(self, name: str | None = None):
        if not self._runit:
            return
        name = name or self._selected_service()
        if not name:
            MsgBox.warn(self, tr("Selection required"), tr("Select a service"))
            self.load()
            return
        svdir = _active_service_dir()
        link = os.path.join(svdir, name) if svdir else None
        if not link or not os.path.exists(link):
            self.load()
            return
        if not self._confirm_critical(name) or not MsgBox.confirm(
                self, tr("Confirm"), tr("Confirm disable service").format(name=name)):
            self.load()
            return
        sv = which_tool("sv")
        try:
            if runittools.available():
                with _busy_popup(self, tr("Service action running").format(
                        action="disable", name=name)):
                    runittools.disable(name)
            else:
                parts = []
                if sv:
                    # bajar el servicio antes de quitar el enlace para que no quede huérfano corriendo; el "; true" evita que un…
                    parts.append(f"{shlex.quote(sv)} down {shlex.quote(link)}; true")
                parts.append(f"rm -f {shlex.quote(link)}")
                with _busy_popup(self, tr("Service action running").format(
                        action="disable", name=name)):
                    run_privileged_shell(" && ".join(parts))
            show_toast(self, tr("Success"),
                       tr("Service action done").format(action="disable", name=name))
        except Exception as e:
            self._toast_error(e)
        QTimer.singleShot(500, self.load)
