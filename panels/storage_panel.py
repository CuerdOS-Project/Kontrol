"""Panel de almacenamiento de solo lectura para Kontrol."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtGui import QAction, QActionGroup, QFontDatabase, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QHeaderView,
    QLabel,
    QProgressBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QHBoxLayout,
    QWidget,
)

try:
    import psutil
except Exception:  # psutil es preferido, pero su ausencia no debe romper el panel.
    psutil = None

from core.translations import tr
from core.theme import Frame, FrameLabel


_COLUMNS = (
    "Device",
    "Mount point",
    "File system",
    "Size",
    "Used",
    "Available",
    "Capacity",
)

_PSEUDO_FS = {
    "autofs", "binfmt_misc", "cgroup", "cgroup2", "configfs", "debugfs",
    "devpts", "devtmpfs", "fusectl", "mqueue", "proc", "pstore",
    "securityfs", "sysfs", "tmpfs", "tracefs", "overlay", "rootfs",
}


def _fmt_bytes(value: int | float | None) -> str:
    if value is None or value < 0:
        return tr("Not available")
    amount = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if amount < 1024.0 or unit == "PB":
            return f"{amount:.1f} {tr(unit)}" if unit != "B" else f"{amount:.0f} {tr(unit)}"
        amount /= 1024.0
    return tr("Not available")


def _unescape_mount_field(value: str) -> str:
    """Decodifica escapes octales habituales de /proc/self/mounts."""
    for escaped, decoded in (("\\040", " "), ("\\011", "\t"),
                             ("\\012", "\n"), ("\\134", "\\")):
        value = value.replace(escaped, decoded)
    return value


def _proc_mounts() -> list[dict]:
    mounts: list[dict] = []
    with open("/proc/self/mounts", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            fields = line.split()
            if len(fields) < 3:
                continue
            mounts.append({
                "device": _unescape_mount_field(fields[0]),
                "mountpoint": _unescape_mount_field(fields[1]),
                "fstype": fields[2],
            })
    return mounts


def _is_disk_device(device: str) -> bool:
    """Solo discos/particiones reales (internos o externos): /dev/sdX, nvme, mmcblk, dispositivos de…"""
    if not device.startswith("/dev/"):
        return False
    name = os.path.basename(os.path.realpath(device))
    return not name.startswith(("loop", "zram", "ram", "sr", "fd"))


def _base_block_name(device: str) -> str | None:
    """Nombre del disco físico (sin partición) de un /dev/…; sigue mapper/LVM."""
    name = os.path.basename(os.path.realpath(device))
    sys_path = os.path.realpath(f"/sys/class/block/{name}")
    if not os.path.isdir(sys_path):
        return None
    if os.path.exists(os.path.join(sys_path, "partition")):
        return os.path.basename(os.path.dirname(sys_path))
    slaves = os.path.join(sys_path, "slaves")
    if os.path.isdir(slaves):
        try:
            for slave in sorted(os.listdir(slaves)):
                return _base_block_name("/dev/" + slave)
        except OSError:
            pass
    return name


def _read_sys(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _device_kind(device: str, mountpoint: str = "") -> str:
    """Clasifica: usb, sd (tarjeta), removable, nvme, ssd, hdd o disk."""
    try:
        base = _base_block_name(device)
    except Exception:
        base = None
    if base:
        sys_path = os.path.realpath(f"/sys/class/block/{base}")
        removable = _read_sys(f"/sys/block/{base}/removable") == "1"
        if "/usb" in sys_path:
            return "usb"
        if base.startswith("mmcblk"):
            return "sd"
        if removable:
            return "removable"
        if base.startswith("nvme"):
            return "nvme"
        rot = _read_sys(f"/sys/block/{base}/queue/rotational")
        if rot == "0":
            return "ssd"
        if rot == "1":
            return "hdd"
    if mountpoint.startswith(("/run/media/", "/media/", "/mnt/")):
        return "removable"
    return "disk"


def _device_name(device: str, mountpoint: str = "") -> str:
    """Nombre legible: etiqueta del volumen, si no el modelo del disco."""
    real = os.path.realpath(device)
    try:
        by_label = "/dev/disk/by-label"
        for entry in os.listdir(by_label):
            if os.path.realpath(os.path.join(by_label, entry)) == real:
                label = re.sub(r"\\x([0-9a-fA-F]{2})",
                               lambda m: chr(int(m.group(1), 16)), entry)
                if label.strip():
                    return label.strip()
    except OSError:
        pass
    try:
        base = _base_block_name(device)
    except Exception:
        base = None
    if base:
        for rel in ("device/model", "device/name"):
            model = " ".join(_read_sys(f"/sys/block/{base}/{rel}").split())
            if model:
                return model
    return os.path.basename(mountpoint.rstrip("/")) or device


_KIND_LABEL = {
    "usb": "USB drive",
    "sd": "Memory card",
    "removable": "Removable drive",
    "nvme": "NVMe disk",
    "ssd": "SSD disk",
    "hdd": "Hard disk",
    "disk": "Disk",
}
_KIND_ICON = {
    "usb": "drive-removable-media-usb",
    "sd": "media-flash",
    "removable": "drive-removable-media",
    "nvme": "drive-harddisk-solidstate",
    "ssd": "drive-harddisk-solidstate",
    "hdd": "drive-harddisk",
    "disk": "drive-harddisk",
}


def _only_disks(mounts: list[dict]) -> list[dict]:
    """Filtra a discos reales y agrupa por dispositivo: un volumen btrfs con varios subvolúmenes (/, /home…"""
    by_dev: dict[str, dict] = {}
    for mount in mounts:
        device = str(mount.get("device") or "")
        if not _is_disk_device(device):
            continue
        key = os.path.realpath(device)
        current = by_dev.get(key)
        if current is None:
            by_dev[key] = dict(mount, extra=[])
        elif len(mount["mountpoint"]) < len(current["mountpoint"]):
            current["extra"].append(current["mountpoint"])
            current["mountpoint"] = mount["mountpoint"]
        else:
            current["extra"].append(mount["mountpoint"])
    return list(by_dev.values())


def _collect_mounts() -> tuple[list[dict], list[str]]:
    """Obtiene los discos montados (sin sistemas de archivos virtuales)."""
    warnings: list[str] = []
    if psutil is not None:
        try:
            return _only_disks([
                {"device": part.device, "mountpoint": part.mountpoint,
                 "fstype": part.fstype}
                for part in psutil.disk_partitions(all=False)
            ]), warnings
        except Exception:
            warnings.append(tr("Could not read mounted volumes with psutil."))
    try:
        return _only_disks(_proc_mounts()), warnings
    except Exception:
        warnings.append(tr("Could not read the system mount list."))
        return [], warnings


def _disk_usage(mountpoint: str):
    if psutil is not None:
        try:
            return psutil.disk_usage(mountpoint)
        except Exception:
            pass
    try:
        return shutil.disk_usage(mountpoint)
    except Exception:
        return None


def _lsblk_tree() -> list[dict] | None:
    """Lee el inventario de bloques solo si lsblk está instalado."""
    if not shutil.which("lsblk"):
        return None
    base = ["lsblk", "--json", "--bytes", "--paths", "--output"]
    for fields in (
        "NAME,PATH,TYPE,FSTYPE,SIZE,MOUNTPOINTS",
        "NAME,PATH,TYPE,FSTYPE,SIZE,MOUNTPOINT",
    ):
        try:
            result = subprocess.run(
                [*base, fields], stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=5, check=False,
            )
            if result.returncode != 0:
                continue
            data = json.loads(result.stdout)
            devices = data.get("blockdevices")
            if isinstance(devices, list):
                return devices
        except Exception:
            continue
    return []


def _mountpoints(node: dict) -> list[str]:
    value = node.get("mountpoints")
    if value is None:
        value = node.get("mountpoint")
    if isinstance(value, list):
        return [str(item) for item in value if item]
    return [str(value)] if value else []


def _unmounted_devices(tree: list[dict], mounted_devices: set[str]) -> list[dict]:
    """Devuelve dispositivos hoja sin punto de montaje, sin duplicar montados."""
    found: list[dict] = []
    allowed_types = {"disk", "part", "lvm", "crypt", "raid0",
                     "raid1", "raid4", "raid5", "raid6", "raid10"}

    def visit(node: dict) -> None:
        children = node.get("children")
        if isinstance(children, list) and children:
            for child in children:
                if isinstance(child, dict):
                    visit(child)
            return

        dev_type = str(node.get("type") or "").lower()
        path = str(node.get("path") or node.get("name") or "")
        fstype = str(node.get("fstype") or "").lower()
        if (not path or dev_type not in allowed_types or _mountpoints(node)
                or not fstype or fstype in ("swap", "linux_raid_member", "lvm2_member",
                                            "crypto_luks")
                or not _is_disk_device(path)):
            return
        try:
            canonical = os.path.realpath(path)
        except Exception:
            canonical = path
        if path in mounted_devices or canonical in mounted_devices:
            return
        found.append({
            "device": path,
            "mountpoint": "",
            "fstype": str(node.get("fstype") or ""),
            "size": _as_int(node.get("size")),
        })

    for item in tree:
        if isinstance(item, dict):
            visit(item)
    return found


def _as_int(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


class StoragePanel(QWidget):
    """Vista informativa de montajes y dispositivos; no modifica el sistema."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        self.refresh_action = QAction(
            QIcon.fromTheme("view-refresh",
                            self.style().standardIcon(self.style().StandardPixmap.SP_BrowserReload)),
            tr("Refresh"), self)
        self.refresh_action.triggered.connect(self.reload)

        style = self.style()
        sp = style.StandardPixmap
        self._act_simple = QAction(
            QIcon.fromTheme("view-grid", style.standardIcon(sp.SP_FileDialogContentsView)),
            tr("Simple view"), self)
        self._act_advanced = QAction(
            QIcon.fromTheme("view-list-details", style.standardIcon(sp.SP_FileDialogDetailedView)),
            tr("Advanced view"), self)
        group = QActionGroup(self)
        for act in (self._act_simple, self._act_advanced):
            act.setCheckable(True)
            group.addAction(act)
        self._act_simple.setChecked(True)
        self._act_simple.triggered.connect(lambda: self._set_view(0))
        self._act_advanced.triggered.connect(lambda: self._set_view(1))
        self._rows: list[dict] = []
        self._cards: list[QFrame] = []
        self._cols = 0

        self.status = QLabel("")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        self.table = QTableWidget(0, len(_COLUMNS), self)
        self.table.setHorizontalHeaderLabels([tr(label) for label in _COLUMNS])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for col in (3, 4, 5):
            h = self.table.horizontalHeaderItem(col)
            if h is not None:
                h.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        for column in (3, 4, 5, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)

        self._cards_host = QWidget()
        self._cards_grid = QGridLayout(self._cards_host)
        self._cards_grid.setContentsMargins(0, 0, 0, 0)
        self._cards_grid.setSpacing(12)
        cards_wrap = QWidget()
        cards_lay = QVBoxLayout(cards_wrap)
        cards_lay.setContentsMargins(0, 0, 0, 0)
        self._cards_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        cards_lay.addWidget(self._cards_host)
        cards_lay.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(cards_wrap)
        self._scroll = scroll
        scroll.viewport().installEventFilter(self)

        self._stack = QStackedWidget()
        self._stack.addWidget(scroll)
        self._stack.addWidget(self.table)
        root.addWidget(self._stack, 1)

        self.reload()

    def header_actions(self) -> list[QAction]:
        return [self._act_simple, self._act_advanced, self.refresh_action]

    def _set_view(self, index: int) -> None:
        self._stack.setCurrentIndex(index)

    _CARD_MIN_WIDTH = 340

    def eventFilter(self, obj, event):
        if obj is self._scroll.viewport() and event.type() == QEvent.Type.Resize:
            self._relayout_cards()
        return super().eventFilter(obj, event)

    def _columns_for_width(self) -> int:
        spacing = self._cards_grid.spacing()
        width = self._scroll.viewport().width()
        # El ancho mínimo real lo marca el contenido de la tarjeta más ancha: si no, las columnas no caben y se…
        card_min = max([self._CARD_MIN_WIDTH]
                       + [c.minimumSizeHint().width() for c in self._cards])
        cols = max(1, (width + spacing) // (card_min + spacing))
        return max(1, min(cols, len(self._cards)))

    def _relayout_cards(self, force: bool = False) -> None:
        """Reparte las tarjetas en tantas columnas como quepan en el ancho."""
        cols = self._columns_for_width()
        if not self._cards:
            return
        if not force and cols == self._cols:
            return
        self._cols = cols
        while self._cards_grid.count():
            self._cards_grid.takeAt(0)
        for i, card in enumerate(self._cards):
            self._cards_grid.addWidget(card, i // cols, i % cols)
        for c in range(max(cols, 8)):
            self._cards_grid.setColumnStretch(c, 1 if c < cols else 0)

    def _rebuild_cards(self) -> None:
        for w in self._cards:
            w.setParent(None)
            w.deleteLater()
        self._cards = [self._make_card(r) for r in self._rows]
        QTimer.singleShot(0, self._relayout_cards)
        for c in self._cards:
            c.setMinimumWidth(0)
        self._relayout_cards(force=True)

    def _make_card(self, record: dict) -> QFrame:
        card = Frame()
        card.setFrameShape(QFrame.Shape.StyledPanel)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(10)
        is_dev = str(record["device"]).startswith("/dev/")
        kind = record.get("kind", "disk")
        icon = QIcon.fromTheme(_KIND_ICON.get(kind, "drive-harddisk") if is_dev else "folder",
                               QIcon.fromTheme("drive-harddisk",
                               self.style().standardIcon(self.style().StandardPixmap.SP_DriveHDIcon)))
        ic = QLabel()
        ic.setPixmap(icon.pixmap(32, 32))
        ic.setFixedSize(32, 32)
        head.addWidget(ic)

        names = QVBoxLayout()
        names.setSpacing(0)
        path = QLabel(str(record.get("name") or record["mountpoint"]))
        pf = path.font()
        pf.setBold(True)
        path.setFont(pf)
        path.setToolTip("\n".join([str(record["mountpoint"]), *record.get("extra", [])]))
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        dev = QLabel(f"{record['mountpoint']} · {record['device']}"
                     if record.get("mounted") else str(record["device"]))
        dev.setForegroundRole(self.palette().ColorRole.PlaceholderText)
        names.addWidget(path)
        names.addWidget(dev)
        head.addLayout(names, 1)

        fs = FrameLabel(str(record["fstype"]))
        fs.setFrameShape(QFrame.Shape.StyledPanel)
        fs.setContentsMargins(6, 1, 6, 1)
        badges = QVBoxLayout()
        badges.setSpacing(4)
        kind_lbl = FrameLabel(tr(_KIND_LABEL.get(kind, "Disk")))
        kind_lbl.setFrameShape(QFrame.Shape.StyledPanel)
        kind_lbl.setContentsMargins(6, 1, 6, 1)
        badges.addWidget(kind_lbl, 0, Qt.AlignmentFlag.AlignRight)
        badges.addWidget(fs, 0, Qt.AlignmentFlag.AlignRight)
        badges.addStretch(1)
        head.addLayout(badges)
        lay.addLayout(head)

        bar = QProgressBar()
        bar.setRange(0, 100)
        percent = record["percent"]
        if percent is None:
            bar.setValue(0)
            bar.setFormat(tr("Not mounted") if not record["mounted"] else tr("Not available"))
            bar.setEnabled(False)
        else:
            bar.setValue(min(100, max(0, int(round(float(percent))))))
            bar.setFormat(f"{float(percent):.1f}%")
        lay.addWidget(bar)

        nums = QHBoxLayout()
        if record.get("mounted"):
            nums.addWidget(QLabel(f"{tr('Used')}: {_fmt_bytes(record['used'])}"))
            nums.addStretch(1)
            nums.addWidget(QLabel(f"{tr('Available')}: {_fmt_bytes(record['available'])}"))
            nums.addStretch(1)
        else:
            nums.addStretch(1)
        nums.addWidget(QLabel(f"{tr('Size')}: {_fmt_bytes(record['total'])}"))
        lay.addLayout(nums)
        return card

    def reload(self) -> None:
        """Vuelve a consultar información sin ejecutar operaciones de montaje."""
        self.refresh_action.setEnabled(False)
        self.status.setText(tr("Loading storage information…"))
        try:
            self._populate()
        except Exception:
            self.table.setRowCount(0)
            self._rows = []
            self._rebuild_cards()
            self.status.setText(tr("Could not load storage information."))
        finally:
            self.refresh_action.setEnabled(True)

    def _populate(self) -> None:
        mounts, warnings = _collect_mounts()
        rows: list[dict] = []
        mounted_devices: set[str] = set()

        for mount in mounts:
            device = str(mount.get("device") or tr("Not available"))
            mountpoint = str(mount.get("mountpoint") or "")
            fstype = str(mount.get("fstype") or tr("Not available"))
            if device != tr("Not available"):
                mounted_devices.add(device)
                try:
                    mounted_devices.add(os.path.realpath(device))
                except Exception:
                    pass
            usage = _disk_usage(mountpoint) if mountpoint else None
            total = getattr(usage, "total", None) if usage else None
            used = getattr(usage, "used", None) if usage else None
            available = getattr(usage, "free", None) if usage else None
            percent = getattr(usage, "percent", None) if usage else None
            if percent is None and total and used is not None:
                percent = min(100.0, max(0.0, used * 100.0 / total))
            rows.append({
                "device": device,
                "mountpoint": mountpoint or tr("Not available"),
                "fstype": fstype,
                "total": total,
                "used": used,
                "available": available,
                "percent": percent,
                "mounted": True,
                "kind": _device_kind(device, mountpoint),
                "name": _device_name(device, mountpoint),
                "extra": mount.get("extra", []),
            })

        lsblk = _lsblk_tree()
        if lsblk is None:
            warnings.append(tr("lsblk is not available; unmounted devices are not shown."))
        elif not lsblk:
            warnings.append(tr("Could not read unmounted block devices with lsblk."))
        else:
            for device in _unmounted_devices(lsblk, mounted_devices):
                rows.append({
                    "device": device["device"],
                    "mountpoint": tr("Not mounted"),
                    "fstype": device["fstype"] or tr("Not available"),
                    "total": device["size"],
                    "used": None,
                    "available": None,
                    "percent": None,
                    "mounted": False,
                    "kind": _device_kind(device["device"]),
                    "name": _device_name(device["device"]),
                })

        self._rows = rows
        self._rebuild_cards()
        self.table.setRowCount(0)
        for record in rows:
            self._add_row(record)

        if not rows and not warnings:
            self.status.setText(tr("No volumes or block devices found."))
        elif warnings:
            self.status.setText("\n".join(warnings))
        else:
            self.status.setText(tr("Storage information updated."))

    def _add_row(self, record: dict) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        values = (
            record["device"], record["mountpoint"], record["fstype"],
            _fmt_bytes(record["total"]), _fmt_bytes(record["used"]),
            _fmt_bytes(record["available"]),
        )
        for column, value in enumerate(values):
            item = QTableWidgetItem(str(value))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            item.setToolTip(str(value) if column else
                            f"{value}\n{tr(_KIND_LABEL.get(record.get('kind', 'disk'), 'Disk'))}")
            if column in (3, 4, 5):
                item.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight |
                                      Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(row, column, item)

        bar = QProgressBar(self.table)
        bar.setRange(0, 100)
        bar.setTextVisible(True)
        percent = record["percent"]
        if percent is None:
            bar.setValue(0)
            bar.setFormat(tr("Not mounted") if not record["mounted"]
                          else tr("Not available"))
            bar.setEnabled(False)
        else:
            rounded = min(100, max(0, int(round(float(percent)))))
            bar.setValue(rounded)
            bar.setFormat(f"{float(percent):.1f}%")
        self.table.setCellWidget(row, 6, bar)
