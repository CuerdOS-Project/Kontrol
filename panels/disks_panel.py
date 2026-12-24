"""panels/disks_panel.py — Estado de discos (S.M.A.R.T.) Antes era KDInfo, un programa aparte."""
from __future__ import annotations

import html
import json
import os
import re
import shlex

from PySide6.QtCore import QPoint, QRect, Qt, QThread, Signal
from PySide6.QtGui import (QAction, QColor, QIcon, QKeySequence, QPainter, QPalette,
                           QPen, QPixmap)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox,
    QPushButton, QSizePolicy, QStyle, QTabBar, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from core import engine
from core.bg import run_async
from core.theme import Frame, blend, line_color, mono_font
from core.translations import tr
from core.widgets import AuthUnlockBar, Badge, dim_label, report_privileged_error

# Colores del semáforo
COLOR_GOOD    = QColor("#32cd32")
COLOR_CAUTION = QColor("#ffb300")
COLOR_BAD     = QColor("#e53935")
COLOR_UNKNOWN = QColor("#9e9e9e")


def _contrast_fg(bg: QColor) -> QColor:
    lum = 0.2126 * bg.redF() + 0.7152 * bg.greenF() + 0.0722 * bg.blueF()
    return QColor(Qt.GlobalColor.black) if lum > 0.179 else QColor(Qt.GlobalColor.white)


# ══════════════════════════════════════════════════════════════════════════════
def mb_to_pretty(size_mb: int, precision: int = 2) -> str:
    if not size_mb:
        return "----"
    if size_mb < 1_000:
        return f"{size_mb} MB"
    if size_mb < 1_000_000:
        return f"{size_mb / 1e3:.{precision}f} GB"
    if size_mb < 1_000_000_000:
        return f"{size_mb / 1e6:.{precision}f} TB"
    return f"{size_mb / 1e9:.{precision}f} PB"


def _num(v, default=0):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def get_ata_rw_mb(data: dict) -> tuple[int, int]:
    lbs = _num(data.get("logical_block_size"), 512) or 512
    poh = _num(data.get("power_on_time", {}).get("hours"), 1) or 1
    reads = writes = 0
    for attr in data.get("ata_smart_attributes", {}).get("table", []):
        aid = attr.get("id", 0)
        name = attr.get("name", "")
        raw = _num(attr.get("raw", {}).get("value"))
        if aid == 241:
            if name == "Total_Writes_GB":
                writes = int(raw) * 1000
            elif name == "Host_Writes_32MiB":
                writes = int(raw * 32 * 1024 * 1024 / 1e6)
            elif name in ("Host_Writes_GiB", "Lifetime_Writes_GiB"):
                writes = int(raw * (1 << 30) / 1e6)
            elif name == "Total_LBAs_Written":
                mb = int(lbs * raw / 1e6)
                if mb // poh == 0:
                    mb = int(raw * 32 * 1024 * 1024 / 1e6)
                writes = mb
        elif aid == 242:
            if name == "Total_Reads_GB":
                reads = int(raw) * 1000
            elif name == "Host_Reads_32MiB":
                reads = int(raw * 32 * 1024 * 1024 / 1e6)
            elif name in ("Host_Reads_GiB", "Lifetime_Reads_GiB"):
                reads = int(raw * (1 << 30) / 1e6)
            elif name == "Total_LBAs_Read":
                mb = int(lbs * raw / 1e6)
                if mb // poh == 0:
                    mb = int(raw * 32 * 1024 * 1024 / 1e6)
                reads = mb
        elif aid == 246 and name == "Total_LBAs_Written":
            writes = int(raw * lbs / 1e6)
    for page in data.get("ata_device_statistics", {}).get("pages", []):
        if page.get("name") == "General Statistics":
            for stat in page.get("table", []):
                k, v = stat.get("name", ""), _num(stat.get("value"))
                if k == "Logical Sectors Read":
                    reads = int(v * lbs / 1e6)
                elif k == "Logical Sectors Written":
                    writes = int(v * lbs / 1e6)
            break
    return reads, writes


def get_nvme_rw_mb(data: dict) -> tuple[int, int]:
    log = data.get("nvme_smart_health_information_log", {})
    lbs = _num(data.get("logical_block_size"), 512) or 512
    return (int(_num(log.get("data_units_read")) * lbs / 1000),
            int(_num(log.get("data_units_written")) * lbs / 1000))


def get_scsi_rw_mb(data: dict) -> tuple[int, int]:
    log = data.get("scsi_error_counter_log", {})

    def gb(kind: str) -> int:
        try:
            return int(float(str(log.get(kind, {}).get("gigabytes_processed", "0"))
                             .replace(",", ".")) * 1000)
        except ValueError:
            return 0
    return gb("read"), gb("write")


# Gravedad de un hallazgo: «bad» y «caution» fijan el estado del disco; «info» solo se muestra.
BAD, CAUTION, INFO = "bad", "caution", "info"
Finding = tuple[str, str]       # (gravedad, texto ya traducido)


def _unknown() -> tuple[str, QColor, list[Finding]]:
    return (tr("Unknown"), COLOR_UNKNOWN,
            [(INFO, tr("The drive did not report a readable S.M.A.R.T. status."))])


def _settle(data: dict, findings: list[Finding], unconfirmed: str) -> tuple[str, QColor, list[Finding]]:
    """Estado final a partir de los hallazgos.

    Si el firmware dice «FAILED» pero ningún valor lo confirma, se informa con la gravedad `unconfirmed`:
    para NVMe es «Precaución» (el veredicto sale solo del Critical Warning y puede ser un falso positivo
    del firmware), para ATA «Malo» (sale de los umbrales, así que debería haber un atributo culpable).
    """
    ss = data.get("smart_status", {})
    if "passed" not in ss:
        return _unknown()
    if ss.get("passed") is False and not any(level == BAD for level, _ in findings):
        findings.append((unconfirmed, tr(
            "The drive firmware reports a FAILED overall S.M.A.R.T. self-assessment, but no individual "
            "value confirms it. It may be a firmware false positive; back up your important data and "
            "check again later.")))
    levels = {level for level, _ in findings}
    if BAD in levels:
        return tr("Bad"), COLOR_BAD, findings
    if CAUTION in levels:
        return tr("Caution"), COLOR_CAUTION, findings
    if data.get("model_name"):
        return tr("Good"), COLOR_GOOD, findings
    return _unknown()


def _ata_findings(data: dict) -> list[Finding]:
    out: list[Finding] = []
    for a in data.get("ata_smart_attributes", {}).get("table", []):
        aid = a.get("id", 0)
        name = a.get("name", f"ID {aid}")
        raw = _num(a.get("raw", {}).get("value"))
        val, thr = _num(a.get("value")), _num(a.get("thresh"))
        if aid in (5, 196, 197, 198) and raw > 0:
            out.append((CAUTION, tr("Attribute “{name}” has a non-zero raw value ({raw})")
                        .format(name=name, raw=raw)))
        if thr and val < thr:
            out.append((BAD, tr("Attribute “{name}”: value {val} is below threshold {thr}")
                        .format(name=name, val=val, thr=thr)))
    return out


# Bits del campo NVMe «critical_warning» (NVMe Base Spec, log page 0x02): (gravedad, texto)
_NVME_CRIT_WARNING_BITS: dict[int, tuple[str, str]] = {
    0x01: (BAD, "Spare capacity is below the critical threshold."),
    0x02: (CAUTION, "The controller reports a temperature outside the safe range."),
    0x04: (BAD, "The controller flags the drive reliability as degraded."),
    0x08: (BAD, "The media has been put in read-only mode for safety."),
    0x10: (BAD, "The volatile memory backup failed (data could be lost on power loss)."),
    0x20: (CAUTION, "The persistent memory region is read-only."),
}


def _nvme_findings(data: dict) -> list[Finding]:
    log = data.get("nvme_smart_health_information_log", {})
    out: list[Finding] = []

    cw = log.get("critical_warning")
    if isinstance(cw, int) and cw:
        known = 0
        for bit, (level, text) in _NVME_CRIT_WARNING_BITS.items():
            if cw & bit:
                known |= bit
                out.append((level, f"Critical Warning 0x{bit:02X}: {tr(text)}"))
        if cw & ~known:
            out.append((CAUTION, tr("Critical Warning has non-standard bits set: {cw}")
                        .format(cw=f"0x{cw & ~known:02X}")))

    spare, spare_t = log.get("available_spare"), log.get("available_spare_threshold")
    if spare is not None and spare_t is not None and spare_t <= 100:
        if spare < spare_t:
            out.append((BAD, tr("Available spare ({spare}%) is below the minimum threshold ({thr}%)")
                        .format(spare=spare, thr=spare_t)))
        elif spare_t != 100 and spare - spare_t <= 5:
            out.append((CAUTION, tr("Available spare ({spare}%) is close to the minimum threshold ({thr}%)")
                        .format(spare=spare, thr=spare_t)))

    used = log.get("percentage_used")
    if isinstance(used, (int, float)) and used >= 90:
        out.append((CAUTION, tr("Percentage used is very high: {used}%").format(used=used)))

    media_err = log.get("media_errors")
    if isinstance(media_err, int) and media_err > 0:
        out.append((CAUTION, tr("{n} media errors logged by the controller").format(n=media_err)))

    crit_time = log.get("critical_comp_time")
    if isinstance(crit_time, int) and crit_time > 0:
        out.append((CAUTION, tr("The drive spent {n} minutes above its critical temperature")
                    .format(n=crit_time)))
    warn_time = log.get("warning_temp_time")
    if isinstance(warn_time, int) and warn_time > 0:
        out.append((INFO, tr("The drive spent {n} minutes above its warning temperature")
                    .format(n=warn_time)))

    err_log = log.get("num_err_log_entries")
    if isinstance(err_log, int) and err_log > 0 and not media_err:
        out.append((INFO, tr("{n} entries in the controller error log; they are usually harmless "
                             "(for example rejected commands) when there are no media errors.")
                    .format(n=err_log)))

    unsafe, cycles = log.get("unsafe_shutdowns"), log.get("power_cycles")
    if isinstance(unsafe, int) and isinstance(cycles, int) and unsafe >= 100 and cycles and unsafe / cycles > 0.05:
        out.append((INFO, tr("{unsafe} of {cycles} power-ons ended without a clean shutdown; "
                             "this does not damage the drive on its own.")
                    .format(unsafe=f"{unsafe:,}", cycles=f"{cycles:,}")))
    return out


def analyze(data: dict) -> tuple[str, QColor, list[Finding]]:
    """(texto, color, hallazgos) según el tipo de datos que trajo smartctl."""
    if data.get("device", {}).get("protocol") == "NVMe":
        res = _settle(data, _nvme_findings(data), CAUTION)
    elif "table" in data.get("ata_smart_attributes", {}):
        res = _settle(data, _ata_findings(data), BAD)   # también discos SATA tras un puente USB
    else:
        res = _unknown()
    if res[1] is COLOR_UNKNOWN:
        messages = [m.get("string", "") for m in data.get("smartctl", {}).get("messages", [])
                    if m.get("severity") == "error" and m.get("string")]
        if messages:
            return res[0], res[1], [(INFO, m) for m in messages]
    return res


def get_health(data: dict) -> tuple[str, QColor, list[str]]:
    """(texto, color, motivos): los motivos son los hallazgos que fijan el estado (o todos, si es desconocido)."""
    text, color, findings = analyze(data)
    unknown = color is COLOR_UNKNOWN
    return text, color, [t for level, t in findings if unknown or level != INFO]


def nvme_key_values(data: dict) -> str:
    """Resumen de los valores NVMe que deciden el estado, para enseñarlos junto al diagnóstico."""
    log = data.get("nvme_smart_health_information_log", {})
    if not log:
        return ""
    parts = []
    cw = log.get("critical_warning")
    if isinstance(cw, int):
        parts.append(f"Critical Warning: 0x{cw:02X}")
    spare, thr = log.get("available_spare"), log.get("available_spare_threshold")
    if spare is not None:
        parts.append(f"Available Spare: {spare}%" + (f" (min {thr}%)" if thr is not None else ""))
    if log.get("percentage_used") is not None:
        parts.append(f"Percentage Used: {log['percentage_used']}%")
    if log.get("media_errors") is not None:
        parts.append(f"Media Errors: {log['media_errors']:,}")
    if log.get("num_err_log_entries") is not None:
        parts.append(f"Error Log Entries: {log['num_err_log_entries']:,}")
    ss = data.get("smart_status", {})
    if "passed" in ss:
        parts.append("SMART: " + ("PASSED" if ss["passed"] else "FAILED"))
    return "  ·  ".join(parts)


def get_life_pct(data: dict) -> int | None:
    """Vida restante (0-100) o None si el disco no la informa."""
    if data.get("device", {}).get("protocol") == "NVMe":
        v = data.get("nvme_smart_health_information_log", {}).get("percentage_used")
        return max(0, min(100, 100 - v)) if isinstance(v, (int, float)) else None
    is_ssd = data.get("rotation_rate", -1) == 0
    pct = wear = None
    for a in data.get("ata_smart_attributes", {}).get("table", []):
        aid, name = a.get("id", 0), a.get("name", "")
        raw = _num(a.get("raw", {}).get("value"))
        val, worst = _num(a.get("value")), _num(a.get("worst"))
        if aid == 202 and name == "Percent_Lifetime_Remain":
            pct = 100 - raw
        elif name == "Remaining_Lifetime_Perc":
            pct = raw
        elif name == "Percent_Lifetime_Remain":
            pct = val
        elif name in ("Media_Wearout_Indicator", "SSD_Life_Left") and worst <= 100:
            pct = val
        elif name == "Wear_Leveling_Count" and is_ssd:
            wear = val
    if pct is None and is_ssd and wear is not None:
        pct = wear
    return None if pct is None else int(max(0, min(100, pct)))


def _is_usb_node(node: str) -> bool:
    """Mira en sysfs si el disco cuelga de un bus USB (no necesita root)."""
    name = os.path.basename(node)
    try:
        return "/usb" in os.path.realpath(f"/sys/block/{name}")
    except OSError:
        return False


def detect_disk_type(data: dict, node: str = "") -> str:
    """"NVMe" | "USB" | "SSD" | "HDD" | "SCSI" | "?" """
    dev = data.get("device", {})
    if dev.get("protocol") == "NVMe":
        return "NVMe"
    if (str(dev.get("transport_protocol", "")).upper() == "USB"
            or "usb" in str(dev.get("type", "")).lower()
            or _is_usb_node(node or dev.get("name", ""))):
        return "USB"
    if dev.get("protocol") == "SCSI":
        return "SCSI"
    rot = data.get("rotation_rate", -1)
    if rot == 0:
        return "SSD"
    if isinstance(rot, (int, float)) and rot > 0:
        return "HDD"
    return "?"


def parse_smartctl(raw: str) -> dict:
    """JSON de smartctl, tolerando texto suelto delante. {} si no se puede."""
    start = raw.find("{")
    if start < 0:
        return {}
    try:
        data = json.loads(raw[start:])
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


_SAFE_NODE = re.compile(r"^/dev/[A-Za-z0-9_./-]+$")
_SAFE_TYPE = re.compile(r"^[A-Za-z0-9,+]+$")


# ══════════════════════════════════════════════════════════════════════════════
class _ScanThread(QThread):
    scanned = Signal(list)         # nombres de dispositivo
    drive   = Signal(str, dict)    # nodo, datos de smartctl
    failed  = Signal(object)       # excepción (AuthRejected, RuntimeError…)

    def run(self):
        smartctl = shlex.quote(engine.which_tool("smartctl") or "smartctl")
        try:
            # smartctl devuelve un código de salida con bits de aviso incluso cuando todo salió bien; el «; true» evita que…
            scan = parse_smartctl(engine.run_privileged_shell(
                f"{smartctl} --json --scan-open </dev/null 2>/dev/null; true"))
            found: list[tuple[str, str]] = []
            for d in scan.get("devices", []):
                name = d.get("name", "")
                if isinstance(name, str) and _SAFE_NODE.match(name):
                    typ = d.get("type", "")
                    found.append((name, typ if isinstance(typ, str)
                                  and _SAFE_TYPE.match(typ) else ""))
            self.scanned.emit([n for n, _ in found])
            for name, typ in found:
                if self.isInterruptionRequested():
                    return
                opt = f"-d {shlex.quote(typ)} " if typ else ""
                raw = engine.run_privileged_shell(
                    f"{smartctl} --json -x {opt}{shlex.quote(name)} </dev/null 2>/dev/null; true")
                self.drive.emit(name, parse_smartctl(raw))
        except Exception as e:      # AuthRejected / RuntimeError
            self.failed.emit(e)


# ══════════════════════════════════════════════════════════════════════════════
class _Dot(QWidget):
    """Punto de color (estado de un disco)."""

    def __init__(self, color: QColor, size: int = 12, parent=None):
        super().__init__(parent)
        self._color = color
        self.setFixedSize(size, size)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        p.drawEllipse(self.rect().adjusted(1, 1, -1, -1))
        p.end()


class _Pill(QLabel):
    """Etiqueta redondeada de color con texto legible sobre ese color."""

    def __init__(self, parent=None):
        super().__init__("—", parent)
        self._color: QColor | None = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(30)
        self.setMinimumWidth(110)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        f = self.font()
        f.setBold(True)
        self.setFont(f)

    def set_status(self, text: str, color: QColor | None):
        self._color = color
        self.setText(text)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        r = self.rect().adjusted(0, 0, -1, -1)
        if self._color is not None:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self._color)
            p.drawRoundedRect(r, 8, 8)
            p.setPen(_contrast_fg(self._color))
        else:
            p.setPen(line_color(pal))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, 8, 8)
            p.setPen(pal.color(QPalette.ColorRole.PlaceholderText))
        p.setFont(self.font())
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())
        p.end()


class _LifeRing(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(92, 92)
        self._pct: int | None = None
        self._color = COLOR_UNKNOWN

    def set_value(self, pct: int | None):
        self._pct = pct
        if pct is None:
            self._color = COLOR_UNKNOWN
        else:
            self._color = COLOR_BAD if pct <= 10 else COLOR_CAUTION if pct <= 30 else COLOR_GOOD
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        w, h = self.width(), self.height()
        r, thick = min(w, h) // 2 - 7, 8
        p.setPen(QPen(blend(pal.color(QPalette.ColorRole.Window),
                            pal.color(QPalette.ColorRole.WindowText), 0.15), thick))
        p.drawArc(w // 2 - r, h // 2 - r, r * 2, r * 2, 0, 360 * 16)
        if self._pct is not None:
            pen = QPen(self._color, thick)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawArc(w // 2 - r, h // 2 - r, r * 2, r * 2, 90 * 16,
                      -int(self._pct / 100 * 360 * 16))
        p.setPen(pal.color(QPalette.ColorRole.WindowText if self._pct is not None
                           else QPalette.ColorRole.PlaceholderText))
        f = self.font()
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRect(0, 0, w, h), Qt.AlignmentFlag.AlignCenter,
                   "N/A" if self._pct is None else f"{self._pct}%")
        p.end()


def _themed(names: tuple[str, ...], fallback: QStyle.StandardPixmap) -> QIcon:
    """Icono del tema (primer nombre que exista) o, si no, uno estándar del estilo."""
    for n in names:
        ic = QIcon.fromTheme(n)
        if not ic.isNull():
            return ic
    return QApplication.style().standardIcon(fallback)


def _icon_label(icon: QIcon, size: int = 14) -> QLabel:
    lbl = QLabel()
    lbl.setPixmap(icon.pixmap(size, size))
    lbl.setFixedSize(size + 2, size + 2)
    return lbl


def _tab_icon(disk_type: str, color: QColor, size: int = 18) -> QIcon:
    """Icono del disco con un punto de color (salud) en la esquina."""
    usb = disk_type == "USB"
    base = _themed(("drive-removable-media-usb",) if usb else ("drive-harddisk",),
                   QStyle.StandardPixmap.SP_DriveNetIcon if usb
                   else QStyle.StandardPixmap.SP_DriveHDIcon)
    dpr = 2.0
    px = QPixmap(int(size * dpr), int(size * dpr))
    px.setDevicePixelRatio(dpr)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.drawPixmap(0, 0, base.pixmap(size, size))
    p.setPen(QPen(QColor(0, 0, 0, 120), 1))
    p.setBrush(color)
    p.drawEllipse(size - 9, size - 9, 8, 8)
    p.end()
    return QIcon(px)


# Iconos de los campos: nombres de tema y, si no existen, uno estándar del estilo
_SP = QStyle.StandardPixmap
_FIELD_ICONS = {
    "firmware":    (("application-x-firmware", "cpu"), _SP.SP_FileDialogDetailedView),
    "serial":      (("tag", "dialog-password"), _SP.SP_FileDialogListView),
    "type":        (("drive-harddisk",), _SP.SP_DriveHDIcon),
    "protocol":    (("network-wired", "preferences-system-network"), _SP.SP_DriveNetIcon),
    "node":        (("folder", "inode-directory"), _SP.SP_DirIcon),
    "rotation":    (("view-refresh",), _SP.SP_BrowserReload),
    "capacity":    (("drive-harddisk",), _SP.SP_DriveHDIcon),
    "reads":       (("go-down", "arrow-down"), _SP.SP_ArrowDown),
    "writes":      (("go-up", "arrow-up"), _SP.SP_ArrowUp),
    "iface":       (("media-playback-start",), _SP.SP_MediaPlay),
    "power_count": (("system-shutdown", "view-refresh"), _SP.SP_BrowserReload),
    "power_hours": (("chronometer", "appointment-soon", "preferences-system-time"),
                    _SP.SP_MessageBoxInformation),
    "spare":       (("drive-harddisk",), _SP.SP_DriveHDIcon),
    "unsafe":      (("dialog-warning",), _SP.SP_MessageBoxWarning),
}

# Campos de la ficha, en pares izquierda/derecha
_FIELDS = (
    ("firmware", "Firmware"),          ("reads", "Total host reads"),
    ("serial", "Serial number"),       ("writes", "Total host writes"),
    ("type", "Type"),                  ("iface", "Interface speed"),
    ("protocol", "Protocol"),          ("power_count", "Power-on count"),
    ("node", "Device node"),           ("power_hours", "Power-on hours"),
    ("rotation", "Rotation rate"),     ("spare", "Available spare"),
    ("capacity", "User capacity"),     ("unsafe", "Unsafe shutdowns"),
)

# Nombres técnicos estándar de NVMe: no se traducen
_NVME_LABELS = {
    "critical_warning": "Critical Warning", "temperature": "Temperature",
    "available_spare": "Available Spare",
    "available_spare_threshold": "Available Spare Threshold",
    "percentage_used": "Percentage Used", "data_units_read": "Data Units Read",
    "data_units_written": "Data Units Written", "host_reads": "Host Reads",
    "host_writes": "Host Writes", "controller_busy_time": "Controller Busy Time",
    "power_cycles": "Power Cycles", "power_on_hours": "Power On Hours",
    "unsafe_shutdowns": "Unsafe Shutdowns", "media_errors": "Media Errors",
    "num_err_log_entries": "Error Log Entries",
    "warning_temp_time": "Warning Temp Time",
    "critical_comp_time": "Critical Comp Time",
}


def _raw_hex(v) -> str:
    """Valor RAW de 6 bytes en hexadecimal (formato CrystalDiskInfo)."""
    return f"{int(_num(v)) & 0xFFFFFFFFFFFF:012X}"


def _ata_attr_name(a: dict) -> str:
    name = str(a.get("name", "") or "")
    if not name or name.lower().startswith("unknown"):
        return "Vendor Specific"
    return name.replace("_", " ")


# Atributos NVMe en el orden y con los ID de CrystalDiskInfo (log page 0x02)
_NVME_ATTRS = (
    ("01", "critical_warning", "Critical Warning"),
    ("02", "temperature", "Composite Temperature"),
    ("03", "available_spare", "Available Spare"),
    ("04", "available_spare_threshold", "Available Spare Threshold"),
    ("05", "percentage_used", "Percentage Used"),
    ("06", "data_units_read", "Data Units Read"),
    ("07", "data_units_written", "Data Units Written"),
    ("08", "host_reads", "Host Read Commands"),
    ("09", "host_writes", "Host Write Commands"),
    ("0A", "controller_busy_time", "Controller Busy Time"),
    ("0B", "power_cycles", "Power Cycles"),
    ("0C", "power_on_hours", "Power On Hours"),
    ("0D", "unsafe_shutdowns", "Unsafe Shutdowns"),
    ("0E", "media_errors", "Media and Data Integrity Errors"),
    ("0F", "num_err_log_entries", "Number of Error Information Log Entries"),
    ("10", "warning_temp_time", "Warning Composite Temperature Time"),
    ("11", "critical_comp_time", "Critical Composite Temperature Time"),
)


def _nvme_dec_text(key: str, v, lbs: int) -> str:
    """Texto RAW «normal» (no hex) de un campo del log NVMe."""
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    if key in ("data_units_read", "data_units_written"):
        return mb_to_pretty(int(_num(v) * lbs / 1000))
    if key == "power_on_hours" and isinstance(v, int):
        return f"{v:,} h"
    if key in ("available_spare", "available_spare_threshold", "percentage_used"):
        return f"{v} %"
    if key == "critical_warning":
        return f"0x{v:02X}" if isinstance(v, int) else str(v)
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def _nvme_attr_rows(data: dict, log: dict) -> list[tuple]:
    """(id, nombre, raw_int, color, raw_texto, valor, peor, umbral) de los atributos NVMe, en el orden de CrystalDiskInfo."""
    lbs = _num(data.get("logical_block_size"), 512) or 512
    rows: list[tuple] = []

    def color(key: str, v) -> QColor:
        if key == "critical_warning" and v:
            return COLOR_BAD
        if key == "media_errors" and isinstance(v, int) and v > 0:
            return COLOR_BAD
        if key == "available_spare" and isinstance(v, int) and v < 20:
            return COLOR_CAUTION
        return COLOR_GOOD

    def vwt(key: str, v) -> tuple[int, int, int]:
        if key == "available_spare" and isinstance(v, (int, float)):
            thr = log.get("available_spare_threshold")
            return int(v), int(v), int(thr) if isinstance(thr, (int, float)) else 0
        if key == "percentage_used" and isinstance(v, (int, float)):
            left = max(0, min(100, 100 - int(v)))
            return left, left, 0
        if key in ("critical_warning", "media_errors") and v:
            return 0, 0, 0
        return 100, 100, 0

    used = set()
    for aid, key, name in _NVME_ATTRS:
        v = log.get(key)
        if key == "temperature" and v is None:
            v = data.get("temperature", {}).get("current")
        if v is None:
            continue
        used.add(key)
        txt = _nvme_dec_text(key, v, lbs)
        raw = int(_num(v))
        if key == "temperature" and isinstance(v, (int, float)):
            raw = int(v) + 273          # en hex, CrystalDiskInfo guarda Kelvin
        rows.append((aid, name, raw, color(key, v), txt, *vwt(key, v)))

    sensors = log.get("temperature_sensors")
    if isinstance(sensors, list):
        used.add("temperature_sensors")
        for n, v in enumerate(sensors, start=1):
            if isinstance(v, (int, float)):
                rows.append((f"{0x11 + n:02X}", f"Temperature Sensor {n}",
                             int(v) + 273, COLOR_GOOD, f"{int(v)}", 100, 100, 0))

    for key, v in log.items():
        if key in used or key == "temperature_sensors":
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            rows.append(("—", _NVME_LABELS.get(key, key.replace("_", " ").title()),
                         int(v), COLOR_GOOD, _nvme_dec_text(key, v, lbs), 100, 100, 0))
    return rows


class _DiagnosisBox(QFrame):
    """Motivos del estado del disco a la vista (antes solo estaban en un tooltip)."""

    _DOT = {BAD: "#e53935", CAUTION: "#ffb300", INFO: "#8a8f98"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(4)
        self.title = QLabel()
        f = self.title.font()
        f.setBold(True)
        self.title.setFont(f)
        self.body = QLabel()
        self.body.setWordWrap(True)
        self.body.setTextFormat(Qt.TextFormat.RichText)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.values = dim_label("")
        self.values.setWordWrap(True)
        self.values.setFont(mono_font(self.values.font()))
        self.values.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        for w in (self.title, self.body, self.values):
            lay.addWidget(w)
        self.hide()

    def clear(self):
        self.hide()

    def show_result(self, health: str, color: QColor, findings: list[Finding],
                    life: int | None, key_values: str):
        if color is COLOR_UNKNOWN and not findings:
            self.hide()
            return
        shown = [f for f in findings if f[0] != INFO] + [f for f in findings if f[0] == INFO]
        rows = [f'<span style="color:{self._DOT[level]}">●</span>&nbsp;{html.escape(text)}'
                for level, text in shown]
        if color is COLOR_BAD:
            self.title.setText(tr("Why is this drive marked Bad?"))
        elif color is COLOR_CAUTION:
            self.title.setText(tr("Why is this drive marked Caution?"))
        elif color is COLOR_GOOD:
            self.title.setText(tr("All S.M.A.R.T. values are within range."))
        else:
            self.title.setText(tr("Diagnosis"))
        if color in (COLOR_BAD, COLOR_CAUTION) and life is not None and life >= 50:
            rows.append(html.escape(tr(
                "“Life remaining” only measures wear. The status also counts critical warnings and "
                "errors, so a barely worn drive can still be flagged.")))
        self.body.setText("<br>".join(rows))
        self.body.setVisible(bool(rows))
        self.values.setText(key_values)
        self.values.setVisible(bool(key_values))
        self.show()


# ══════════════════════════════════════════════════════════════════════════════
class _ReadOnlyField(QLineEdit):
    """Campo de solo lectura que siempre muestra el inicio del texto (Qt deja el cursor al final tras setText y…"""

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setCursorPosition(0)


def smart_rows(data: dict, nvme_log: dict) -> list[tuple]:
    """(color, id, atributo, valor, peor, umbral, raw normal, raw hex) como CrystalDiskInfo / QDiskInfo."""
    rows: list[tuple] = []
    if "ata_smart_attributes" in data:
        for a in data["ata_smart_attributes"].get("table", []):
            val, worst, thr = a.get("value", 0), a.get("worst", 0), a.get("thresh", 0)
            raw_v = _num(a.get("raw", {}).get("value"))
            aid = a.get("id", 0)
            if thr and val < thr:
                dc = COLOR_BAD
            elif aid in (5, 196, 197, 198) and raw_v:
                dc = COLOR_CAUTION
            else:
                dc = COLOR_GOOD
            dec = a.get("raw", {}).get("string", str(raw_v))
            rows.append((dc, f"{aid:02X}", _ata_attr_name(a), str(val), str(worst), str(thr),
                         dec, _raw_hex(raw_v)))
    elif nvme_log:
        for aid, name, raw_v, dc, dec, val, worst, thr in _nvme_attr_rows(data, nvme_log):
            rows.append((dc, aid, name, str(val), str(worst), str(thr), dec, _raw_hex(raw_v)))
    return rows


class SmartTableWindow(QWidget):
    """Ventana aparte con la tabla de atributos S.M.A.R.T. del disco seleccionado."""

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle(tr("S.M.A.R.T. attributes"))
        self.resize(780, 560)
        self._raw_texts: list[tuple[str, str]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        self.lbl_title = QLabel()
        f = self.lbl_title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() + 2)
        self.lbl_title.setFont(f)
        root.addWidget(self.lbl_title)

        thead = QHBoxLayout()
        self.filter = QLineEdit()
        self.filter.setPlaceholderText(tr("Filter attributes…"))
        self.filter.setClearButtonEnabled(True)
        self.filter.setMaximumWidth(260)
        self.filter.textChanged.connect(self._apply_filter)
        self.chk_hex = QCheckBox("HEX")
        self.chk_hex.toggled.connect(self._toggle_hex)
        self.btn_copy = QPushButton(tr("Copy"))
        self.btn_copy.setIcon(_themed(("edit-copy",), _SP.SP_DialogSaveButton))
        self.btn_copy.setObjectName("SecBtn")
        self.btn_copy.clicked.connect(self._copy_rows)
        thead.addWidget(self.filter)
        thead.addStretch()
        thead.addWidget(self.chk_hex)
        thead.addWidget(self.btn_copy)
        root.addLayout(thead)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["", tr("ID"), tr("Attribute"), tr("Value"), tr("Worst"), tr("Thresh"), tr("Raw")])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        self._copy_act = QAction(tr("Copy row"), self.table)
        self._copy_act.setShortcut(QKeySequence.StandardKey.Copy)
        self._copy_act.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        self._copy_act.triggered.connect(self._copy_rows)
        self.table.addAction(self._copy_act)
        root.addWidget(self.table, 1)

        self.status = QLabel("")
        root.addWidget(self.status)

    def clear(self):
        self.lbl_title.setText("")
        self.table.setRowCount(0)
        self._raw_texts = []
        self.status.setText("")

    def set_disk(self, title: str, rows: list[tuple]):
        self.lbl_title.setText(title)
        self.table.setRowCount(len(rows))
        self._raw_texts = [(r[6], r[7]) for r in rows]
        for i, (color, *cells) in enumerate(rows):
            self._set_row(i, color, *cells[:5], self._raw_text(i))
        self.status.setText("" if rows else tr("No S.M.A.R.T. attributes available for this drive."))
        self._apply_filter(self.filter.text())

    def _raw_text(self, row: int) -> str:
        return self._raw_texts[row][1 if self.chk_hex.isChecked() else 0]

    def _toggle_hex(self):
        for i in range(self.table.rowCount()):
            it = self.table.item(i, 6)
            if it and i < len(self._raw_texts):
                it.setText(self._raw_text(i))

    def _set_row(self, row: int, color: QColor, *cells: str):
        dot = QTableWidgetItem("●")
        dot.setForeground(color)
        dot.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table.setItem(row, 0, dot)
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        for col, text in enumerate(cells, start=1):
            item = QTableWidgetItem(text)
            if col != 2:
                item.setTextAlignment(right)
            self.table.setItem(row, col, item)

    def _apply_filter(self, text: str):
        q = text.strip().lower()
        for row in range(self.table.rowCount()):
            hit = not q
            for c in range(1, self.table.columnCount()):
                it = self.table.item(row, c)
                if not hit and it and q in it.text().lower():
                    hit = True
            self.table.setRowHidden(row, not hit)

    def _copy_rows(self):
        rows = sorted({i.row() for i in self.table.selectedItems()})
        if not rows:
            return
        lines = []
        for r in rows:
            cells = [self.table.item(r, c) for c in range(1, self.table.columnCount())]
            lines.append("\t".join(it.text() for it in cells if it))
        QApplication.clipboard().setText("\n".join(lines))
        self.status.setText(tr("{n} rows copied to clipboard.").format(n=len(lines)))

    def _table_menu(self, pos: QPoint):
        menu = QMenu(self)
        menu.addAction(self._copy_act)
        menu.exec(self.table.viewport().mapToGlobal(pos))


class DisksPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._devices: list[str] = []
        self._data: dict[str, dict] = {}
        self._current = ""
        self._serial = ""
        self._serial_visible = False
        self._scanner: _ScanThread | None = None

        # Acciones de la barra superior de Kontrol (solo icono)
        self.refresh_action = self._action("view-refresh", "Refresh")
        self.refresh_action.triggered.connect(self.reload)
        self.export_action = self._action("document-save", "Export JSON…")
        self.export_action.triggered.connect(self._export_json)
        self.serial_action = self._action("view-visible", "Show serial number")
        self.serial_action.setCheckable(True)
        self.serial_action.toggled.connect(self._set_serial_visible)
        self.table_action = self._action("view-list-details", "S.M.A.R.T. table")
        self.table_action.setToolTip(tr("Open the S.M.A.R.T. attributes table in a separate window."))
        self.table_action.setEnabled(False)
        self.table_action.triggered.connect(self._open_smart_table)
        self._smart_win: SmartTableWindow | None = None
        self._smart_title = ""
        self._smart_rows: list[tuple] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        self._auth_bar = AuthUnlockBar(self)
        self._auth_bar.unlocked.connect(self.reload)
        root.addWidget(self._auth_bar)

        # Aviso si falta smartmontools (smartctl), con oferta de instalarlo
        self._smart_bar = Frame()
        self._smart_bar.setFrameShape(QFrame.Shape.StyledPanel)
        sb = QHBoxLayout(self._smart_bar)
        sb.setContentsMargins(12, 10, 12, 10)
        sb.setSpacing(12)
        sb_text = QVBoxLayout()
        sb_text.setSpacing(2)
        sb_title = QLabel(tr("smartmontools is not installed"))
        stf = sb_title.font()
        stf.setBold(True)
        sb_title.setFont(stf)
        self._smart_msg = QLabel("")
        self._smart_msg.setWordWrap(True)
        self._smart_msg.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        sb_text.addWidget(sb_title)
        sb_text.addWidget(self._smart_msg)
        sb.addLayout(sb_text, 1)
        self._smart_btn = QPushButton(tr("Install smartmontools"))
        self._smart_btn.clicked.connect(self._install_smartmontools)
        sb.addWidget(self._smart_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self._smart_bar.hide()
        root.addWidget(self._smart_bar)

        # Pestañas de discos
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setDrawBase(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.tabs)

        # Detalle
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 4, 0, 0)
        rl.setSpacing(10)
        root.addWidget(right, 1)

        head = QHBoxLayout()
        self.lbl_title = QLabel(tr("Select a drive"))
        f = self.lbl_title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() + 2)
        self.lbl_title.setFont(f)
        head.addWidget(self.lbl_title, 1)
        self.badge = Badge("")
        self.badge.setVisible(False)
        head.addWidget(self.badge)
        self.btn_table = QPushButton(tr("S.M.A.R.T. table"))
        self.btn_table.setIcon(QIcon.fromTheme("view-list-details"))
        self.btn_table.setToolTip(tr("Open the S.M.A.R.T. attributes table in a separate window."))
        self.btn_table.setObjectName("SecBtn")
        self.btn_table.setEnabled(False)
        self.btn_table.clicked.connect(self._open_smart_table)
        head.addWidget(self.btn_table)
        rl.addLayout(head)

        summary = QHBoxLayout()
        summary.setSpacing(18)
        col = QVBoxLayout()
        col.setSpacing(6)
        col.setAlignment(Qt.AlignmentFlag.AlignTop)
        cap = QLabel(tr("Life remaining"))
        cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(cap)
        self.ring = _LifeRing()
        col.addWidget(self.ring, alignment=Qt.AlignmentFlag.AlignHCenter)
        col.addLayout(self._caption("Status", _SP.SP_DialogApplyButton,
                                    ("security-high", "dialog-ok-apply")))
        self.health_pill = _Pill()
        self.health_pill.setMinimumHeight(42)
        col.addWidget(self.health_pill)
        col.addLayout(self._caption("Temperature", _SP.SP_MessageBoxInformation,
                                    ("temperature", "sensors-temperature")))
        self.temp_pill = _Pill()
        col.addWidget(self.temp_pill)
        col.addStretch()
        summary.addLayout(col)

        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(12)
        self._fields: dict[str, QLineEdit] = {}
        for i, (key, label) in enumerate(_FIELDS):
            row, side = divmod(i, 2)
            cell = QWidget()
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(0, 0, 4, 0)
            cl.setSpacing(4)
            cl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            names, fallback = _FIELD_ICONS[key]
            cl.addWidget(_icon_label(_themed(names, fallback), 14))
            cl.addWidget(dim_label(tr(label), small=False))
            val = _ReadOnlyField()
            val.setReadOnly(True)
            val.setFont(mono_font(val.font()))
            val.setMinimumWidth(90)
            grid.addWidget(cell, row, side * 2)
            grid.addWidget(val, row, side * 2 + 1)
            self._fields[key] = val
        # El número de serie va oculto; el ojo dentro del campo lo muestra
        self._serial_eye = self._fields["serial"].addAction(
            _themed(("view-visible",), _SP.SP_DialogYesButton),
            QLineEdit.ActionPosition.TrailingPosition)
        self._serial_eye.setToolTip(tr("Show serial number"))
        self._serial_eye.triggered.connect(
            lambda: self.serial_action.setChecked(not self._serial_visible))
        grid.setColumnStretch(1, 3)
        grid.setColumnStretch(3, 3)
        grid.setRowStretch(len(_FIELDS) // 2, 1)
        summary.addWidget(grid_host, 1)
        rl.addLayout(summary)

        self.diagnosis = _DiagnosisBox()
        rl.addWidget(self.diagnosis)

        rl.addStretch(1)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        self.reload()

    def _caption(self, text: str, fallback, names: tuple[str, ...]) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(4)
        row.addWidget(_icon_label(_themed(names, fallback), 14))
        lbl = QLabel(tr(text))
        f = lbl.font()
        f.setBold(True)
        lbl.setFont(f)
        row.addWidget(lbl)
        row.addStretch()
        return row

    def _action(self, theme_icon: str, text: str) -> QAction:
        act = QAction(QIcon.fromTheme(theme_icon), tr(text), self)
        act.setToolTip(tr(text))
        return act

    def header_actions(self) -> list[QAction]:
        return [self.refresh_action, self.table_action, self.export_action]

    # Carga
    @staticmethod
    def _smartctl_present() -> bool:
        return bool(engine.which_tool("smartctl"))

    def _show_smart_missing(self):
        """Sin smartctl no hay nada que leer: se explica y, en XBPS, se ofrece instalar el paquete."""
        can_xbps = bool(engine.which_tool("xbps-install"))
        self._smart_msg.setText(
            tr("Install smartmontools to read the S.M.A.R.T. data of your drives.")
            if can_xbps else
            tr("Install the smartmontools package with your package manager.")
            + "  (smartctl)")
        self._smart_btn.setVisible(can_xbps)
        self._smart_btn.setEnabled(True)
        self._smart_bar.show()
        self._clear_detail()
        self.status.setText("")
        self.refresh_action.setEnabled(True)

    def _install_smartmontools(self):
        self._smart_btn.setEnabled(False)
        self.status.setText(tr("Installing smartmontools…"))

        def job():
            try:
                return (None, engine.run_privileged(["xbps-install", "-Sy", "smartmontools"]))
            except Exception as e:        # AuthRejected / RuntimeError
                return (e, "")
        run_async(job, self._smartmontools_installed)

    def _smartmontools_installed(self, result):
        err = result[0] if result else RuntimeError(tr("Error"))
        if err is None and self._smartctl_present():
            self._smart_bar.hide()
            self.status.setText(tr("smartmontools installed."))
            self.reload()
            return
        self._smart_btn.setEnabled(True)
        self.status.setText("")
        if err is not None:
            report_privileged_error(self, err)
        else:
            QMessageBox.critical(self, tr("Error"), tr("smartmontools is not installed"))

    def reload(self):
        if self._scanner is not None and self._scanner.isRunning():
            return
        if not self._smartctl_present():
            self._devices, self._data = [], {}
            self.tabs.blockSignals(True)
            while self.tabs.count():
                self.tabs.removeTab(0)
            self.tabs.blockSignals(False)
            self._show_smart_missing()
            return
        self._smart_bar.hide()
        self._devices, self._data = [], {}
        self.tabs.blockSignals(True)
        while self.tabs.count():
            self.tabs.removeTab(0)
        self.tabs.blockSignals(False)
        self._clear_detail()
        self.status.setText(tr("Scanning drives…"))
        self.refresh_action.setEnabled(False)
        self._scanner = _ScanThread(self)
        self._scanner.scanned.connect(self._on_scanned)
        self._scanner.drive.connect(self._on_drive)
        self._scanner.failed.connect(self._on_failed)
        self._scanner.finished.connect(lambda: self.refresh_action.setEnabled(True))
        self._scanner.start()

    def _on_scanned(self, devs: list):
        self._devices = devs
        self._auth_bar.hide_bar()
        self.tabs.blockSignals(True)
        for node in devs:
            self.tabs.setTabData(self.tabs.addTab(_tab_icon("?", COLOR_UNKNOWN), node), node)
        self.tabs.blockSignals(False)
        if not devs:
            self.lbl_title.setText(tr("No S.M.A.R.T. drives detected."))
            self.status.setText(tr("No S.M.A.R.T. drives detected."))
        else:
            self.status.setText(tr("{loaded}/{total} drives loaded")
                                .format(loaded=0, total=len(devs)))

    def _on_failed(self, err: Exception):
        self.status.setText((str(err).splitlines() or [tr("Error")])[0])
        report_privileged_error(self, err)

    def _on_drive(self, node: str, data: dict):
        self._data[node] = data
        if node in self._devices:
            self._update_tab(self._devices.index(node), node)
        if not self._current:
            self._current = self._devices[0] if self._devices else node
            self.tabs.blockSignals(True)
            self.tabs.setCurrentIndex(0)
            self.tabs.blockSignals(False)
        if node == self._current:
            self._render(data)
        loaded, total = len(self._data), len(self._devices)
        self.status.setText(tr("{total} drives").format(total=total) if loaded >= total
                            else tr("{loaded}/{total} drives loaded")
                            .format(loaded=loaded, total=total))

    # Pestañas
    def _update_tab(self, idx: int, node: str):
        data = self._data.get(node)
        if data is None:
            return
        health, color, reasons = get_health(data)
        dtype = detect_disk_type(data, node)
        model = data.get("model_name") or data.get("scsi_model_name") or node
        self.tabs.setTabText(idx, f"{model}  ({node})")
        self.tabs.setTabIcon(idx, _tab_icon(dtype, color))
        tip = f"{node} · {health}"
        if reasons:
            tip += "\n" + "\n".join(f"• {r}" for r in reasons)
        self.tabs.setTabToolTip(idx, tip)

    def _on_tab_changed(self, idx: int):
        node = self.tabs.tabData(idx) if idx >= 0 else None
        if node:
            self._select(node)

    def _select(self, node: str):
        self._current = node
        if node in self._data:
            self._render(self._data[node])

    # Detalle
    def _clear_detail(self):
        self._current = ""
        self._serial = ""
        self.lbl_title.setText(tr("Select a drive"))
        self.badge.setVisible(False)
        self.ring.set_value(None)
        self.health_pill.set_status("—", None)
        self.temp_pill.set_status("—", None)
        self.diagnosis.clear()
        for v in self._fields.values():
            v.setText("—")
        self._smart_title, self._smart_rows = "", []
        self.btn_table.setEnabled(False)
        self.table_action.setEnabled(False)
        if self._smart_win is not None:
            self._smart_win.clear()

    def _set_serial_visible(self, visible: bool):
        self._serial_visible = visible
        text = tr("Hide serial number") if visible else tr("Show serial number")
        self.serial_action.setToolTip(text)
        self._serial_eye.setToolTip(text)
        icon = _themed(("view-hidden",) if visible else ("view-visible",),
                       _SP.SP_DialogNoButton if visible else _SP.SP_DialogYesButton)
        self.serial_action.setIcon(icon)
        self._serial_eye.setIcon(icon)
        self._show_serial()

    def _show_serial(self):
        le = self._fields["serial"]
        le.setEchoMode(QLineEdit.EchoMode.Normal if self._serial_visible
                       else QLineEdit.EchoMode.Password)
        le.setText(self._serial or "—")

    def _render(self, data: dict):
        node = self._current
        dev = data.get("device", {})
        proto = dev.get("protocol", "")
        is_nvme, is_scsi = proto == "NVMe", proto == "SCSI"
        dtype = detect_disk_type(data, node)
        model = data.get("model_name") or data.get("scsi_model_name") or tr("Unknown")
        size_b = _num(data.get("user_capacity", {}).get("bytes"))
        size_mb = int(size_b / 1e6) if size_b else 0
        self.lbl_title.setText(f"{model}  —  {mb_to_pretty(size_mb, 0) if size_mb else '?'}")
        self.badge.setText(dtype)
        self.badge.setVisible(dtype != "?")

        F = self._fields
        F["firmware"].setText((data.get("scsi_revision") if is_scsi
                               else data.get("firmware_version")) or "----")
        self._serial = data.get("serial_number", "")
        self._show_serial()
        F["type"].setText(dev.get("type", "N/A"))
        F["protocol"].setText(proto or "N/A")
        F["node"].setText(dev.get("name", node) or "N/A")
        F["capacity"].setText(mb_to_pretty(size_mb, 1) if size_mb else "N/A")

        rot = data.get("rotation_rate", -1)
        if is_nvme or rot == 0:
            F["rotation"].setText(tr("Solid state (no moving parts)"))
        elif isinstance(rot, (int, float)) and rot > 0:
            F["rotation"].setText(f"{rot:,} RPM")
        else:
            F["rotation"].setText("----")

        hours = data.get("power_on_time", {}).get("hours")
        F["power_hours"].setText(f"{hours:,} h" if isinstance(hours, int) and hours >= 0 else "—")
        if is_scsi:
            cyc = data.get("scsi_start_stop_cycle_counter", {}).get(
                "accumulated_load_unload_cycles")
        else:
            cyc = data.get("power_cycle_count")
        F["power_count"].setText(f"{cyc:,}" if isinstance(cyc, int) and cyc >= 0 else "—")

        iface = data.get("interface_speed", {})
        cur = iface.get("current", {}).get("string")
        mx = iface.get("max", {}).get("string")
        F["iface"].setText("N/A" if not cur else
                           cur + (f"  ({tr('max')} {mx})" if mx and mx != cur else ""))

        if is_nvme:
            r_mb, w_mb = get_nvme_rw_mb(data)
        elif is_scsi and "ata_smart_attributes" not in data:
            r_mb, w_mb = get_scsi_rw_mb(data)
        else:
            r_mb, w_mb = get_ata_rw_mb(data)
        F["reads"].setText(mb_to_pretty(r_mb))
        F["writes"].setText(mb_to_pretty(w_mb))

        nvme_log = data.get("nvme_smart_health_information_log", {})
        spare, spare_t = nvme_log.get("available_spare"), nvme_log.get("available_spare_threshold")
        if spare is None:
            F["spare"].setText("—")
        else:
            F["spare"].setText(f"{spare} %" + (f"  ({tr('threshold')} {spare_t} %)"
                                               if spare_t is not None else ""))
        unsafe = nvme_log.get("unsafe_shutdowns")
        F["unsafe"].setText(f"{unsafe:,}" if isinstance(unsafe, int) else "—")

        health, color, findings = analyze(data)
        reasons = [t for level, t in findings if level != INFO]
        self.health_pill.set_status(health, color)
        self.health_pill.setToolTip("\n".join(f"• {r}" for r in reasons) if reasons
                                    else tr("All S.M.A.R.T. values are within range."))
        life = get_life_pct(data)
        self.diagnosis.show_result(health, color, findings, life,
                                   nvme_key_values(data) if is_nvme else "")
        temp = data.get("temperature", {}).get("current")
        if temp:
            warn, crit = (65, 70) if is_nvme else (55, 60)
            self.temp_pill.set_status(
                f"{temp} °C", COLOR_BAD if temp >= crit else COLOR_CAUTION if temp >= warn
                else COLOR_GOOD)
        else:
            self.temp_pill.set_status("-- °C", None)
        self.ring.set_value(life)

        self._smart_title = self.lbl_title.text()
        self._smart_rows = smart_rows(data, nvme_log)
        self.btn_table.setEnabled(True)
        self.table_action.setEnabled(True)
        self._sync_smart_window()

    def _open_smart_table(self):
        if self._smart_win is None:
            self._smart_win = SmartTableWindow(self)
        self._sync_smart_window()
        self._smart_win.show()
        self._smart_win.raise_()
        self._smart_win.activateWindow()

    def _sync_smart_window(self):
        """Si la ventana existe, muestra siempre la tabla del disco seleccionado."""
        if self._smart_win is not None:
            self._smart_win.set_disk(f"{tr('S.M.A.R.T. attributes')} — {self._smart_title}",
                                     self._smart_rows)

    # Acciones
    def _export_json(self):
        data = self._data.get(self._current)
        if not data:
            QMessageBox.information(self, tr("Disk health"), tr("No data to export."))
            return
        name = self._current.replace("/", "_").strip("_") or "disk"
        path, _ = QFileDialog.getSaveFileName(
            self, tr("Export JSON…"), f"smart_{name}.json", "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
            self.status.setText(tr("Exported: {path}").format(path=path))
        except OSError as e:
            QMessageBox.critical(self, tr("Error"), str(e))

    def closeEvent(self, event):
        if self._smart_win is not None:
            self._smart_win.close()
        if self._scanner is not None and self._scanner.isRunning():
            self._scanner.requestInterruption()
            self._scanner.wait(1500)
        super().closeEvent(event)
