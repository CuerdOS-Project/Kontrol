"""panels/datetime_panel.py — Fecha y Hora…"""
import json
import os
import shlex
import subprocess
from datetime import datetime

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QFrame,
    QPushButton, QComboBox, QCheckBox, QMessageBox, QDateEdit, QTimeEdit,
    QScrollArea, QAbstractSpinBox, QSizePolicy,
)
from PySide6.QtCore import Qt, QDate, QLocale, QTime, QTimer
import shiboken6
from PySide6.QtGui  import QPainter, QColor, QPen, QBrush, QPalette, QKeySequence, QShortcut

from core.engine import is_void_linux, run_privileged, run_privileged_shell, which_tool
from core.translations import tr, get_language
from core.widgets      import AuthUnlockBar, report_privileged_error
from core.theme import Frame, GroupBox, Surface, line_color
from core.primary_button import PrimaryButton
from core.segmented import Segmented as _Segmented, StatusDot as _StatusDot
from core.bg import run_async
from core.toast import show_toast
from core.paths import CONFIG_DIR, CONFIG_FILE

_ZONEINFO_DIR = "/usr/share/zoneinfo"
_SERVICE_DIRS = ["/var/service", "/run/runit/service"]
_SV_DIRS      = ["/etc/sv"]
# Orden de preferencia de demonios NTP para sistemas sin systemd.
_NTP_CANDIDATES = ["chronyd", "chrony", "openntpd", "ntpd"]


def _has_timedatectl() -> bool:
    return bool(which_tool("timedatectl"))


def _active_service_dir() -> str | None:
    for d in _SERVICE_DIRS:
        if os.path.isdir(d):
            return d
    return None


def _find_ntp_service() -> str | None:
    """Nombre del primer demonio NTP de `_NTP_CANDIDATES` instalado en /etc/sv (existe como servicio runit…"""
    for base in _SV_DIRS:
        if not os.path.isdir(base):
            continue
        for name in _NTP_CANDIDATES:
            if os.path.isdir(os.path.join(base, name)):
                return name
    return None


def _ntp_service_enabled(name: str) -> bool:
    svdir = _active_service_dir()
    if not svdir:
        return False
    return os.path.exists(os.path.join(svdir, name))


def _read_timezone_fallback() -> str:
    try:
        target = os.readlink("/etc/localtime")
    except OSError:
        return ""
    if _ZONEINFO_DIR in target:
        return target.split(_ZONEINFO_DIR + "/", 1)[-1]
    return ""


def _timedatectl_status() -> dict:
    result = {}
    try:
        r = subprocess.run(['timedatectl', 'status'], capture_output=True, text=True, timeout=4)
        for line in r.stdout.splitlines():
            if ':' in line:
                k, _, v = line.partition(':')
                result[k.strip()] = v.strip()
    except Exception:
        pass
    return result

TZ_BY_REGION = {
    tr("Central America"): [
        tr("America/Tegucigalpa"),tr("America/Guatemala"),tr("America/El_Salvador"),
        tr("America/Managua"),tr("America/Costa_Rica"),tr("America/Panama"),
    ],
    tr("North America"): [
        tr("America/New_York"),tr("America/Chicago"),tr("America/Denver"),
        tr("America/Los_Angeles"),tr("America/Mexico_City"),tr("America/Cancun"),
        tr("America/Toronto"),tr("America/Vancouver"),tr("Pacific/Honolulu"),
    ],
    tr("South America"): [
        tr("America/Bogota"),tr("America/Lima"),tr("America/Caracas"),tr("America/La_Paz"),
        tr("America/Santiago"),tr("America/Argentina/Buenos_Aires"),
        tr("America/Montevideo"),tr("America/Sao_Paulo"),tr("America/Manaus"),
    ],
    tr("Europe"): [
        tr("Europe/London"),tr("Europe/Lisbon"),tr("Europe/Madrid"),tr("Europe/Paris"),
        tr("Europe/Berlin"),tr("Europe/Rome"),tr("Europe/Amsterdam"),tr("Europe/Brussels"),
        tr("Europe/Warsaw"),tr("Europe/Moscow"),tr("Europe/Istanbul"),tr("Europe/Stockholm"),
        tr("Europe/Helsinki"),tr("Europe/Athens"),tr("Europe/Bucharest"),tr("Europe/Kyiv"),
    ],
    tr("Asia"): [
        tr("Asia/Dubai"),tr("Asia/Riyadh"),tr("Asia/Tehran"),tr("Asia/Karachi"),tr("Asia/Kolkata"),
        tr("Asia/Dhaka"),tr("Asia/Bangkok"),tr("Asia/Singapore"),tr("Asia/Kuala_Lumpur"),
        tr("Asia/Jakarta"),tr("Asia/Shanghai"),tr("Asia/Hong_Kong"),tr("Asia/Taipei"),
        tr("Asia/Seoul"),tr("Asia/Tokyo"),
    ],
    "África y Medio Oriente": [
        tr("Africa/Cairo"),tr("Africa/Nairobi"),tr("Africa/Lagos"),tr("Africa/Johannesburg"),
        tr("Africa/Casablanca"),tr("Asia/Jerusalem"),tr("Asia/Beirut"),tr("Asia/Baghdad"),
    ],
    tr("Oceania"): [
        tr("Australia/Sydney"),tr("Australia/Melbourne"),tr("Australia/Perth"),
        tr("Pacific/Auckland"),tr("Pacific/Fiji"),
    ],
    tr("UTC / Global"): ["UTC",tr("Etc/UTC"),tr("Etc/GMT"),tr("Etc/GMT+3"),tr("Etc/GMT+5"),tr("Etc/GMT+6")],
}


def _tz_label(tz: str) -> str:
    return tz.rsplit('/', 1)[-1].replace('_', ' ')


# Preferencia 12 h / 24 h (se guarda en config.json de Kontrol)

def _locale() -> QLocale:
    """Configuración regional en el idioma elegido en Kontrol (no el del sistema)."""
    try:
        loc = QLocale(get_language())
        if loc.language() != QLocale.Language.C:
            return loc
    except Exception:
        pass
    return QLocale()


def _load_clock_24h() -> bool:
    try:
        with open(CONFIG_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and "clock_24h" in data:
            return bool(data["clock_24h"])
    except (OSError, ValueError):
        pass
    # Sin preferencia guardada: la que use la configuración regional.
    fmt = QLocale().timeFormat(QLocale.FormatType.ShortFormat)
    return not ("AP" in fmt.upper() or "a" in fmt.replace("'", ""))


def _save_clock_24h(value: bool) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        try:
            with open(CONFIG_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        data["clock_24h"] = bool(value)
        with open(CONFIG_FILE, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass


# Estado de la sincronización

def _chrony_server() -> str:
    """Nombre del servidor al que está enlazado chrony ('' si no se sabe)."""
    chronyc = which_tool("chronyc")
    if not chronyc:
        return ""
    try:
        r = subprocess.run([chronyc, "tracking"], capture_output=True,
                           text=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    for line in r.stdout.splitlines():
        if line.lower().startswith("reference id") and "(" in line:
            return line.split("(", 1)[1].split(")", 1)[0].strip()
    return ""


def _sync_now_script() -> str | None:
    """Receta (como root) para forzar una sincronización inmediata."""
    if _has_timedatectl():
        systemctl = which_tool("systemctl")
        return f"{shlex.quote(systemctl)} restart systemd-timesyncd" if systemctl else None
    name = _find_ntp_service()
    if not name:
        return None
    chronyc = which_tool("chronyc")
    if name in ("chronyd", "chrony") and chronyc:
        return f"{shlex.quote(chronyc)} makestep"
    sv = which_tool("sv")
    svdir = _active_service_dir()
    if sv and svdir:
        return f"{shlex.quote(sv)} restart {shlex.quote(os.path.join(svdir, name))}"
    return None


class _ClockWidget(QWidget):
    def __init__(self, size: int = 88, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._time = QTime.currentTime()

    def set_time(self, t: QTime):
        self._time = t
        self.update()

    def paintEvent(self, _):
        import math
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy, r = self.width()//2, self.height()//2, min(self.width(), self.height())//2 - 3
        pal = self.palette()
        ring = line_color(pal)
        p.setBrush(QBrush(pal.color(pal.ColorRole.Base)))
        p.setPen(QPen(ring, 2))
        p.drawEllipse(cx-r, cy-r, r*2, r*2)
        p.setPen(QPen(ring, 1))
        for i in range(12):
            ang = math.radians(i*30)
            x1 = cx+(r-7)*math.sin(ang); y1 = cy-(r-7)*math.cos(ang)
            x2 = cx+(r-3)*math.sin(ang); y2 = cy-(r-3)*math.cos(ang)
            p.drawLine(int(x1), int(y1), int(x2), int(y2))
        h, m, s = self._time.hour()%12, self._time.minute(), self._time.second()
        def hand(angle_deg, length, width, color):
            ang = math.radians(angle_deg)
            x = cx + length*math.sin(ang); y = cy - length*math.cos(ang)
            pen = QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(cx, cy, int(x), int(y))
        text, accent = pal.color(pal.ColorRole.Text), pal.color(pal.ColorRole.Highlight)
        hand((h*30)+(m*0.5), r*0.5, 3, text)
        hand((m*6)+(s*0.1),  r*0.72, 2, text)
        hand(s*6,             r*0.8, 1, accent)
        p.setBrush(QBrush(accent))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(cx-3, cy-3, 6, 6)
        p.end()


def _spin(w: QAbstractSpinBox) -> QAbstractSpinBox:
    """Mismo aspecto y comportamiento (flechas + rueda) en fecha y hora."""
    w.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
    w.setKeyboardTracking(False)
    w.setMinimumWidth(170)
    w.setMinimumHeight(30)
    w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    return w


class DateTimePanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._clock24 = _load_clock_24h()
        self._current_tz = ""
        self._manual_dirty = False
        self._ntp_on = False
        self._busy = False
        self._status_seq = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll, 1)
        page = QWidget()
        scroll.setWidget(page)
        root = QVBoxLayout(page)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(18)

        self._auth_bar = AuthUnlockBar(self)
        root.addWidget(self._auth_bar)

        # Cabecera compacta: reloj + hora + fecha + formato
        head = Surface(radius=10, tint=0.045)
        hl = QHBoxLayout(head)
        hl.setContentsMargins(20, 14, 20, 14)
        hl.setSpacing(18)

        self._clock_widget = _ClockWidget(88)
        hl.addWidget(self._clock_widget, 0, Qt.AlignmentFlag.AlignVCenter)

        txt = QVBoxLayout()
        txt.setSpacing(2)
        self._digital = QLabel("--:--:--")
        df = self._digital.font(); df.setPointSize(26); df.setBold(True)
        self._digital.setFont(df)
        txt.addWidget(self._digital)
        self._date_lbl = QLabel("")
        self._date_lbl.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        txt.addWidget(self._date_lbl)
        hl.addLayout(txt)
        hl.addStretch(1)

        fmt_col = QVBoxLayout()
        fmt_col.setSpacing(6)
        fmt_lbl = QLabel(tr("Time format"))
        fmt_lbl.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        self._fmt_seg = _Segmented(["12 h", "24 h"])
        self._fmt_seg.set_index(1 if self._clock24 else 0)
        self._fmt_seg.changed.connect(self._format_changed)
        fmt_col.addWidget(fmt_lbl, 0, Qt.AlignmentFlag.AlignRight)
        fmt_col.addWidget(self._fmt_seg, 0, Qt.AlignmentFlag.AlignRight)
        hl.addLayout(fmt_col)
        root.addWidget(head)

        # Dos columnas
        cols = QHBoxLayout()
        cols.setSpacing(18)

        left = QVBoxLayout()
        left.setSpacing(16)

        ntp_grp = GroupBox(tr("Auto sync group"))
        ntp_lay = QVBoxLayout(ntp_grp)
        ntp_lay.setSpacing(10)
        self._ntp_check = QCheckBox(tr("Sync time internet"))
        self._ntp_check.stateChanged.connect(self._toggle_ntp)
        ntp_lay.addWidget(self._ntp_check)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self._ntp_dot = _StatusDot()
        self._ntp_lbl = QLabel("")
        status_row.addWidget(self._ntp_dot)
        status_row.addWidget(self._ntp_lbl, 1)
        self._sync_btn = QPushButton(tr("Sync now"))
        self._sync_btn.setFlat(True)
        self._sync_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sync_btn.clicked.connect(self._sync_now)
        status_row.addWidget(self._sync_btn)
        ntp_lay.addLayout(status_row)
        left.addWidget(ntp_grp)

        tz_grp = GroupBox(tr("Timezone group"))
        tz_lay = QFormLayout(tz_grp)
        tz_lay.setHorizontalSpacing(16)
        tz_lay.setVerticalSpacing(10)

        self._region_combo = QComboBox()
        for region in TZ_BY_REGION:
            self._region_combo.addItem(region, region)
        self._region_combo.currentIndexChanged.connect(self._rebuild_tz)

        self._tz_combo = QComboBox()
        self._tz_combo.setMaxVisibleItems(12)
        self._tz_combo.currentIndexChanged.connect(self._update_apply_state)
        for c in (self._region_combo, self._tz_combo):
            c.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        tz_lay.addRow(tr("Region: label"), self._region_combo)
        tz_lay.addRow(tr("City:"),         self._tz_combo)
        left.addWidget(tz_grp)
        left.addStretch(1)
        cols.addLayout(left, 1)

        manual_grp = GroupBox(tr("Manual datetime group"))
        self._manual_grp = manual_grp
        manual_v = QVBoxLayout(manual_grp)
        manual_v.setSpacing(12)

        # Aviso visible cuando la sincronización automática bloquea el ajuste manual
        self._lock_note = Surface(radius=8, tint=0.08)
        ln = QHBoxLayout(self._lock_note)
        ln.setContentsMargins(12, 8, 12, 8)
        ln.setSpacing(10)
        lock_txt = QLabel(tr("Manual adjustment locked by sync"))
        lock_txt.setWordWrap(True)
        ln.addWidget(lock_txt, 1)
        off_btn = QPushButton(tr("Turn off sync"))
        off_btn.setFlat(True)
        off_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        off_btn.clicked.connect(lambda: self._ntp_check.setChecked(False))
        ln.addWidget(off_btn)
        manual_v.addWidget(self._lock_note)

        self._manual_form_host = QWidget()
        manual_lay = QFormLayout(self._manual_form_host)
        manual_lay.setContentsMargins(0, 0, 0, 0)
        manual_lay.setHorizontalSpacing(16)
        manual_lay.setVerticalSpacing(12)

        self._date_edit = _spin(QDateEdit(QDate.currentDate()))
        self._date_edit.setCalendarPopup(False)
        self._date_edit.setDisplayFormat("dd / MM / yyyy")
        self._time_edit = _spin(QTimeEdit(QTime.currentTime()))
        self._apply_time_format()
        self._date_edit.dateChanged.connect(self._manual_edited)
        self._time_edit.timeChanged.connect(self._manual_edited)

        manual_lay.addRow(tr("Date:"), self._date_edit)
        manual_lay.addRow(tr("Time:"), self._time_edit)
        manual_v.addWidget(self._manual_form_host)

        reset_btn = QPushButton(tr("Use current time"))
        reset_btn.setFlat(True)
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.clicked.connect(self._reset_manual)
        self._reset_btn = reset_btn
        manual_v.addWidget(reset_btn, 0, Qt.AlignmentFlag.AlignLeft)
        manual_v.addStretch(1)
        cols.addWidget(manual_grp, 1)

        root.addLayout(cols)
        root.addStretch(1)

        # Barra de acción única, abajo a la derecha
        footer = QWidget()
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(24, 12, 24, 14)
        fl.setSpacing(10)
        self._pending_lbl = QLabel("")
        self._pending_lbl.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        fl.addWidget(self._pending_lbl, 1)
        self._discard_btn = QPushButton(tr("Discard"))
        self._discard_btn.setFlat(True)
        self._discard_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._discard_btn.clicked.connect(self._discard)
        self._apply_btn = PrimaryButton(tr("Apply changes"))
        self._apply_btn.setMinimumWidth(150)
        self._apply_btn.clicked.connect(self.apply_changes)
        fl.addWidget(self._discard_btn)
        fl.addWidget(self._apply_btn)
        sep = Frame(); sep.setFrameShape(QFrame.Shape.HLine)
        outer.addWidget(sep)
        outer.addWidget(footer)
        QShortcut(QKeySequence.StandardKey.Save, self, activated=self.apply_changes)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)

        self._rebuild_tz()
        self._tick()
        self._load_status()

    def showEvent(self, event):
        super().showEvent(event)
        self._tick()
        self._timer.start(1000)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    # formato 12 h / 24 h

    def _apply_time_format(self):
        self._time_edit.setDisplayFormat(
            "HH : mm : ss" if self._clock24 else "hh : mm : ss AP")

    def _format_changed(self, index: int):
        self._clock24 = index == 1
        _save_clock_24h(self._clock24)
        self._apply_time_format()
        self._tick()

    def _fmt_time(self, t: QTime) -> str:
        if self._clock24:
            return t.toString("HH:mm:ss")
        return _locale().toString(t, "h:mm:ss AP")

    # reloj

    def _tick(self):
        now = datetime.now()
        t = QTime(now.hour, now.minute, now.second)
        d = QDate(now.year, now.month, now.day)
        self._clock_widget.set_time(t)
        self._digital.setText(self._fmt_time(t))
        self._date_lbl.setText(_locale().toString(d, QLocale.FormatType.LongFormat))

        # Los editores siguen al reloj hasta que el usuario los toca; después conservan lo escrito hasta aplicar…
        if not self._manual_dirty:
            self._set_manual(d, t)

    def _set_manual(self, d: QDate, t: QTime):
        for w in (self._date_edit, self._time_edit):
            w.blockSignals(True)
        self._date_edit.setDate(d)
        self._time_edit.setTime(t)
        for w in (self._date_edit, self._time_edit):
            w.blockSignals(False)

    def _manual_edited(self, *_):
        self._manual_dirty = True
        self._update_apply_state()

    def _reset_manual(self):
        self._manual_dirty = False
        self._tick()
        self._update_apply_state()

    # estado

    def _load_status(self):
        """Lee el estado en un hilo aparte: `timedatectl`/`chronyc` pueden tardar y antes congelaban la ventana al abrir…"""
        self._status_seq += 1
        seq = self._status_seq
        run_async(self._gather_status, lambda st: self._status_ready(seq, st))

    def _status_ready(self, seq: int, st: dict | None) -> None:
        if not shiboken6.isValid(self) or seq != self._status_seq:
            return
        self._apply_status(st)

    @staticmethod
    def _gather_status() -> dict:
        if _has_timedatectl():
            status  = _timedatectl_status()
            ntp_raw = status.get(tr('NTP service'), status.get(tr('Network time on'), '')).lower()
            return dict(ntp_on='active' in ntp_raw or 'yes' in ntp_raw,
                        tz=status.get(tr('Time zone'), '').split('(')[0].strip(),
                        has_service=True, can_toggle=True,
                        server=_chrony_server() if ('active' in ntp_raw or 'yes' in ntp_raw) else "",
                        can_sync=_sync_now_script() is not None)
        service = _find_ntp_service()
        ntp_on = _ntp_service_enabled(service) if service else False
        return dict(ntp_on=ntp_on, tz=_read_timezone_fallback(),
                    has_service=bool(service),
                    can_toggle=bool(service) or is_void_linux(),
                    server=_chrony_server() if ntp_on else "",
                    can_sync=ntp_on and _sync_now_script() is not None)

    def _apply_status(self, st: dict | None):
        if not st:
            self._ntp_check.setEnabled(True)
            return
        ntp_on, tz_code = st["ntp_on"], st["tz"]
        self._ntp_check.setEnabled(st["can_toggle"])
        if ntp_on:
            server = st["server"]
            self._ntp_dot.set_state("ok")
            self._ntp_lbl.setText(tr("Connected to {server}").format(server=server)
                                  if server else tr("NTP server synchronized"))
        elif st["has_service"]:
            self._ntp_dot.set_state("warn")
            self._ntp_lbl.setText(tr("NTP not synchronized"))
        else:
            self._ntp_dot.set_state("off")
            self._ntp_lbl.setText(tr("No NTP service installed"))
        self._sync_btn.setEnabled(bool(st["can_sync"]))

        self._ntp_check.blockSignals(True)
        self._ntp_check.setChecked(ntp_on)
        self._ntp_check.blockSignals(False)
        self._set_ntp_state(ntp_on)

        self._current_tz = tz_code
        if tz_code:
            for region, tzlist in TZ_BY_REGION.items():
                if tz_code in tzlist:
                    ri = self._region_combo.findData(region)
                    if ri >= 0: self._region_combo.setCurrentIndex(ri)
                    self._rebuild_tz()
                    break
            idx = self._tz_combo.findData(tz_code)
            if idx >= 0: self._tz_combo.setCurrentIndex(idx)
        self._update_apply_state()

    def _set_ntp_state(self, on: bool):
        """Con la sincronización activa, el ajuste manual se ve bloqueado."""
        self._ntp_on = on
        self._manual_form_host.setEnabled(not on)
        self._reset_btn.setEnabled(not on)
        self._lock_note.setVisible(on)
        if on:
            self._manual_dirty = False
            self._tick()
        self._update_apply_state()

    def _rebuild_tz(self):
        region = self._region_combo.currentData() or ''
        tzlist = TZ_BY_REGION.get(region, [])
        prev   = self._tz_combo.currentData()
        self._tz_combo.blockSignals(True)
        self._tz_combo.clear()
        for tz in tzlist:
            self._tz_combo.addItem(f"{_tz_label(tz)}  ({tz})", tz)
        idx = self._tz_combo.findData(prev)
        if idx >= 0: self._tz_combo.setCurrentIndex(idx)
        self._tz_combo.blockSignals(False)
        self._update_apply_state()

    # cambios pendientes

    def _tz_dirty(self) -> bool:
        tz = self._tz_combo.currentData()
        return bool(tz) and tz != self._current_tz

    def _update_apply_state(self, *_):
        if not hasattr(self, "_apply_btn"):
            return
        parts = []
        if self._tz_dirty():
            parts.append(tr("Timezone group"))
        if self._manual_dirty and not self._ntp_on:
            parts.append(tr("Manual datetime group"))
        self._apply_btn.setEnabled(bool(parts))
        self._discard_btn.setEnabled(bool(parts))
        self._pending_lbl.setText(tr("Unapplied changes") + ": " + ", ".join(parts)
                                  if parts else "")

    def _discard(self):
        self._manual_dirty = False
        self._tick()
        self._load_status()

    # acciones

    def _toggle_ntp(self, state):
        if self._busy:
            return
        checked = state == Qt.CheckState.Checked.value

        def work():
            if _has_timedatectl():
                run_privileged(['timedatectl', 'set-ntp', 'true' if checked else 'false'])
            else:
                self._toggle_ntp_fallback(checked)

        self._run_busy(work)

    def _run_busy(self, work, ok_message: str = "") -> None:
        """Ejecuta una acción privilegiada fuera del hilo de la GUI, bloqueando solo los controles de sincronización…"""
        if self._busy:
            return
        self._busy = True
        self._ntp_check.setEnabled(False)
        self._sync_btn.setEnabled(False)
        self._ntp_dot.set_state("warn")
        self._ntp_lbl.setText(tr("Applying changes…"))

        def background():
            try:
                work()
            except Exception as e:
                return e
            return None

        def finished(error):
            self._busy = False
            if not shiboken6.isValid(self):
                return
            if error is not None:
                report_privileged_error(self, error)
            elif ok_message:
                show_toast(self, ok_message)
            QTimer.singleShot(1500, self._load_status)

        run_async(background, finished)

    def _toggle_ntp_fallback(self, checked: bool):
        """Activa/desactiva un demonio NTP vía runit (o lo instala primero si no hay ninguno), todo en UNA sola…"""
        name = _find_ntp_service()
        pre_parts = []
        if not name:
            if not is_void_linux():
                raise RuntimeError(tr("No NTP service installed"))
            name = "chrony"
            pre_parts.append(f"command -v chronyd >/dev/null 2>&1 || xbps-install -Sy {name}")

        svdir = _active_service_dir() or _SERVICE_DIRS[0]
        link = os.path.join(svdir, name)
        sv = which_tool("sv")

        if checked:
            script = list(pre_parts)
            script.append(
                f"[ -e {shlex.quote(link)} ] || "
                f"ln -s {shlex.quote('/etc/sv/' + name)} {shlex.quote(link)}"
            )
            if sv:
                # runsvdir tarda hasta ~5 s en detectar el enlace nuevo y supervisarlo; hasta entonces `sv up` falla con «runsv…
                script.append(f"({shlex.quote(sv)} up {shlex.quote(link)} || true)")
        else:
            script = []
            if sv:
                script.append(f"{shlex.quote(sv)} down {shlex.quote(link)}; true")
            script.append(f"rm -f {shlex.quote(link)}")

        run_privileged_shell(" && ".join(script))

    def _sync_now(self):
        script = _sync_now_script()
        if script:
            self._run_busy(lambda: run_privileged_shell(script), tr("Time synchronized"))

    def apply_changes(self):
        """Acción principal única: aplica zona horaria y/o fecha y hora."""
        if self._tz_dirty() and not self._save_tz():
            return
        if self._manual_dirty and not self._ntp_on:
            self._save_manual()
        self._update_apply_state()

    def _save_tz(self) -> bool:
        tz = self._tz_combo.currentData()
        if not tz:
            return False
        try:
            if _has_timedatectl():
                run_privileged(['timedatectl', 'set-timezone', tz])
            else:
                script = (
                    f"ln -sf {shlex.quote(_ZONEINFO_DIR + '/' + tz)} /etc/localtime && "
                    f"(echo {shlex.quote(tz)} > /etc/timezone || true)"
                )
                run_privileged_shell(script)
        except RuntimeError as e:
            report_privileged_error(self, e)
            return False
        self._current_tz = tz
        show_toast(self, tr("Timezone applied msg").format(tz=tz))
        return True

    def _save_manual(self) -> bool:
        d = self._date_edit.date()
        t = self._time_edit.time()
        dt_str = (f"{d.year():04d}-{d.month():02d}-{d.day():02d} "
                  f"{t.hour():02d}:{t.minute():02d}:{t.second():02d}")
        if QMessageBox.question(
            self, tr("Confirm"),
            tr("Confirm set datetime").format(dt=dt_str),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        ) != QMessageBox.StandardButton.Yes:
            return False
        try:
            if _has_timedatectl():
                run_privileged(['timedatectl', 'set-time', dt_str])
            else:
                # `date -s` + sincronizar el reloj de hardware (best-effort, no hace fallar la cadena si no hay RTC), en un solo pkexec.
                script = (
                    f"date -s {shlex.quote(dt_str)} && "
                    f"(hwclock --systohc || true)"
                )
                run_privileged_shell(script)
        except RuntimeError as e:
            report_privileged_error(self, e)
            return False
        self._manual_dirty = False
        self._tick()
        show_toast(self, tr("Datetime updated"))
        return True
