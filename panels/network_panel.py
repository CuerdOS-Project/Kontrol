"""Panel de diagnóstico de red de solo lectura para Kontrol."""
from __future__ import annotations

import ipaddress
import os
import shutil
import socket
import struct
import subprocess
import threading
import time

from PySide6.QtCore import QThread, Signal
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QActionGroup, QColor, QFontDatabase, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

try:
    import psutil
except ImportError:  # El panel aún puede mostrar estado de /sys y /proc.
    psutil = None

from core.palette import STATUS_MUTED, STATUS_OK, STATUS_WARN
from core.theme import set_text_color, Frame, GroupBox
from core.translations import tr


_NOT_AVAILABLE = "—"
_MAC_MASK = "••:••:••:••:••:••"


def _read_text(path: str) -> str:
    """Lee un archivo de estado de red sin realizar operaciones de escritura."""
    try:
        with open(path, "r", encoding="ascii", errors="replace") as stream:
            return stream.read()
    except (OSError, UnicodeError):
        return ""


# Detección del tipo de interfaz

# clave de tipo → (texto traducible, icono del tema)
_KINDS = {
    "ethernet":  ("Ethernet",          "network-wired"),
    "wifi":      ("Wi-Fi",             "network-wireless"),
    "loopback":  ("Loopback",          "network-wired"),
    "bridge":    ("Bridge",            "network-workgroup"),
    "bond":      ("Bonding",           "network-workgroup"),
    "vlan":      ("VLAN",              "network-workgroup"),
    "vpn":       ("VPN / Tunnel",      "network-vpn"),
    "mobile":    ("Mobile broadband",  "network-cellular"),
    "bluetooth": ("Bluetooth",         "network-bluetooth"),
    "virtual":   ("Virtual",           "network-workgroup"),
    "other":     ("Other",             "network-wired"),
}
_VPN_PREFIXES = ("tun", "tap", "wg", "tailscale", "ppp", "zt", "ipsec", "vpn", "proton", "mullvad")


def _link_basename(path: str) -> str:
    try:
        return os.path.basename(os.readlink(path))
    except OSError:
        return ""


def _classify(name: str) -> tuple[str, str]:
    """Devuelve (tipo, bus). El tipo se deduce de sysfs, no solo del nombre."""
    sysfs = f"/sys/class/net/{name}"
    try:
        type_code = int(_read_text(f"{sysfs}/type").strip() or "0")
    except ValueError:
        type_code = 0
    has_device = os.path.exists(f"{sysfs}/device")
    bus = _link_basename(f"{sysfs}/device/subsystem") if has_device else ""

    if name == "lo" or type_code == 772:
        kind = "loopback"
    elif os.path.isdir(f"{sysfs}/wireless") or os.path.isdir(f"{sysfs}/phy80211"):
        kind = "wifi"
    elif os.path.isdir(f"{sysfs}/bridge"):
        kind = "bridge"
    elif os.path.isdir(f"{sysfs}/bonding"):
        kind = "bond"
    elif os.path.exists(f"/proc/net/vlan/{name}"):
        kind = "vlan"
    elif name.startswith(_VPN_PREFIXES) or os.path.exists(f"{sysfs}/tun_flags"):
        kind = "vpn"
    elif name.startswith(("bnep", "bt")):
        kind = "bluetooth"
    elif name.startswith("ww"):
        kind = "mobile"
    elif not has_device:
        kind = "virtual"          # veth, docker0, virbr0, dummy…
    elif type_code == 1:
        kind = "ethernet"         # puerto/tarjeta Ethernet física (PCI, USB…)
    else:
        kind = "other"
    return kind, bus


_pci_cache: dict[tuple[str, str], str] = {}


def _pci_name(vendor: str, device: str) -> str:
    """Busca fabricante/modelo en pci.ids; si no existe, devuelve vendor:device."""
    key = (vendor, device)
    if key in _pci_cache:
        return _pci_cache[key]
    vid = vendor.lower().replace("0x", "")
    did = device.lower().replace("0x", "")
    result = f"{vid}:{did}"
    for path in ("/usr/share/hwdata/pci.ids", "/usr/share/misc/pci.ids",
                 "/usr/share/pci.ids"):
        text = _read_text(path)
        if not text:
            continue
        vendor_name, in_vendor = "", False
        for line in text.splitlines():
            if not line or line.startswith("#"):
                continue
            if not line.startswith("\t"):
                if in_vendor:
                    break
                if line.startswith(vid + "  "):
                    vendor_name, in_vendor = line.split(None, 1)[1].strip(), True
            elif in_vendor and not line.startswith("\t\t") and line[1:].startswith(did + "  "):
                model = line.split(None, 1)[1].strip()
                result = f"{vendor_name} {model}"
                break
        if vendor_name and result == f"{vid}:{did}":
            result = vendor_name
        break
    _pci_cache[key] = result
    return result


def _hardware_name(name: str, bus: str) -> str:
    dev = f"/sys/class/net/{name}/device"
    if bus == "pci":
        v = _read_text(f"{dev}/vendor").strip()
        d = _read_text(f"{dev}/device").strip()
        if v and d:
            return _pci_name(v, d)
    elif bus == "usb":
        for base in (f"{dev}/..", f"{dev}/../.."):
            product = _read_text(f"{base}/product").strip()
            if product:
                maker = _read_text(f"{base}/manufacturer").strip()
                return f"{maker} {product}".strip()
    return ""


def _format_speed(name: str) -> str:
    raw = _read_text(f"/sys/class/net/{name}/speed").strip()
    try:
        mbps = int(raw)
    except ValueError:
        return _NOT_AVAILABLE
    if mbps <= 0:
        return _NOT_AVAILABLE
    return f"{mbps / 1000:g} Gb/s" if mbps >= 1000 else f"{mbps} Mb/s"


def _wifi_ssid(name: str) -> str:
    exe = shutil.which("iwgetid")
    if not exe:
        return ""
    try:
        out = subprocess.run([exe, "-r", name], capture_output=True, text=True, timeout=1.5)
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _interface_names() -> list[str]:
    if psutil is not None:
        try:
            names = list(psutil.net_if_addrs())
            if names:
                return sorted(set(names))
        except Exception:
            pass

    names = []
    try:
        names = sorted(os.listdir("/sys/class/net"))
    except OSError:
        pass
    if names:
        return names

    # Último recurso de enumeración: nombres de interfaz en /proc/net/dev.
    lines = _read_text("/proc/net/dev").splitlines()[2:]
    return sorted({line.split(":", 1)[0].strip() for line in lines if ":" in line})


def _interface_data() -> list[dict[str, str]]:
    addresses = {}
    stats = {}
    counters = {}
    if psutil is not None:
        try:
            addresses = psutil.net_if_addrs()
        except Exception:
            addresses = {}
        try:
            stats = psutil.net_if_stats()
        except Exception:
            stats = {}
        try:
            counters = psutil.net_io_counters(pernic=True)
        except Exception:
            counters = {}

    rows = []
    for name in _interface_names():
        ipv4, ipv6, mac = [], [], _NOT_AVAILABLE
        for address in addresses.get(name, ()):
            family = getattr(address, "family", None)
            value = (getattr(address, "address", "") or "").split("%", 1)[0]
            if not value:
                continue
            try:
                parsed = ipaddress.ip_address(value)
                if parsed.version == 4 and value not in ipv4:
                    ipv4.append(value)
                elif parsed.version == 6 and value not in ipv6:
                    ipv6.append(value)
            except ValueError:
                if family == getattr(psutil, "AF_LINK", object()):
                    mac = value

        sysfs = f"/sys/class/net/{name}"
        if mac == _NOT_AVAILABLE:
            mac = _read_text(f"{sysfs}/address").strip() or _NOT_AVAILABLE

        interface_stats = stats.get(name)
        is_up = getattr(interface_stats, "isup", None)
        if is_up is None:
            operstate = _read_text(f"{sysfs}/operstate").strip().lower()
            if operstate:
                is_up = operstate == "up"
            else:
                flags = _read_text(f"{sysfs}/flags").strip()
                try:
                    is_up = bool(int(flags, 16) & 0x1)
                except ValueError:
                    is_up = None

        io = counters.get(name)
        rx = getattr(io, "bytes_recv", None)
        tx = getattr(io, "bytes_sent", None)
        if io is None:
            rx, tx = _proc_interface_counters(name)

        kind, bus = _classify(name)
        carrier = _read_text(f"{sysfs}/carrier").strip()
        state = tr("Up") if is_up is True else tr("Down") if is_up is False else tr("Unknown")
        if kind == "ethernet" and is_up is True and carrier == "0":
            state = tr("Cable unplugged")
        elif kind == "ethernet" and is_up is False:
            state = tr("Down")
        kind_label = tr(_KINDS[kind][0])
        if bus in ("pci", "usb", "sdio") and kind in ("ethernet", "wifi", "mobile"):
            kind_label += f" · {bus.upper()}"
        rows.append({
            "kind": kind,
            "kind_label": kind_label,
            "icon": _KINDS[kind][1],
            "hardware": _hardware_name(name, bus) if kind not in ("loopback", "virtual") else "",
            "driver": _link_basename(f"{sysfs}/device/driver") or _NOT_AVAILABLE,
            "speed": _format_speed(name) if kind in ("ethernet", "wifi") else _NOT_AVAILABLE,
            "mtu": _read_text(f"{sysfs}/mtu").strip() or _NOT_AVAILABLE,
            "ssid": _wifi_ssid(name) if kind == "wifi" and is_up else "",
            "up": is_up is True and not (kind == "ethernet" and carrier == "0"),
            "name": name,
            "state": state,
            "ipv4": ", ".join(ipv4) or _NOT_AVAILABLE,
            "ipv6": ", ".join(ipv6) or _NOT_AVAILABLE,
            "mac": mac,
            "rx": _format_bytes(rx),
            "tx": _format_bytes(tx),
        })
    return rows


def _proc_interface_counters(name: str) -> tuple[int | None, int | None]:
    for line in _read_text("/proc/net/dev").splitlines()[2:]:
        if ":" not in line:
            continue
        interface, values = line.split(":", 1)
        if interface.strip() != name:
            continue
        fields = values.split()
        try:
            return int(fields[0]), int(fields[8])
        except (IndexError, ValueError):
            return None, None
    return None, None


def _format_bytes(value: int | float | None) -> str:
    if value is None:
        return _NOT_AVAILABLE
    amount = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1024 or unit == "TB":
            return f"{amount:.1f} {tr(unit)}"
        amount /= 1024
    return _NOT_AVAILABLE


def _default_route() -> str:
    """Obtiene rutas por defecto IPv4/IPv6 a partir de las tablas proc."""
    routes = []

    # /proc/net/route representa la puerta de enlace IPv4 en orden little-endian.
    lines = _read_text("/proc/net/route").splitlines()[1:]
    for line in lines:
        fields = line.split()
        if len(fields) < 8 or fields[1] != "00000000":
            continue
        try:
            flags = int(fields[3], 16)
            if not flags & 0x1:
                continue
            gateway = socket.inet_ntoa(struct.pack("<I", int(fields[2], 16)))
            routes.append((int(fields[6]), f"IPv4: {gateway} ({fields[0]})"))
        except (OSError, ValueError, struct.error):
            continue

    # Formato Linux: destino, prefijo, origen, prefijo, siguiente salto, métrica...
    for line in _read_text("/proc/net/ipv6_route").splitlines():
        fields = line.split()
        if len(fields) < 10 or fields[0] != "0" * 32 or fields[1] != "00":
            continue
        try:
            gateway = str(ipaddress.IPv6Address(fields[4]))
            metric = int(fields[5], 16)
            routes.append((metric, f"IPv6: {gateway} ({fields[9]})"))
        except (ipaddress.AddressValueError, ValueError):
            continue

    if not routes:
        return tr("No default route detected")
    routes.sort(key=lambda route: route[0])
    unique = list(dict.fromkeys(route for _, route in routes))
    return "\n".join(unique)


def _dns_servers() -> list[str]:
    paths = (
        "/etc/resolv.conf",
        "/run/systemd/resolve/resolv.conf",
        "/run/NetworkManager/resolv.conf",
    )
    servers = []
    for path in paths:
        content = _read_text(path)
        for line in content.splitlines():
            fields = line.split("#", 1)[0].split(";", 1)[0].split()
            if len(fields) < 2 or fields[0].lower() != "nameserver":
                continue
            address = fields[1].strip("[]")
            try:
                address = str(ipaddress.ip_address(address.split("%", 1)[0]))
            except ValueError:
                continue
            if address not in servers:
                servers.append(address)
        if servers:
            break
    return servers


class _ConnectivityTestThread(QThread):
    completed = Signal(str)

    def run(self) -> None:
        """Prueba resolución y una conexión HTTPS con un límite de unos 3 s."""
        result = tr("DNS test failed or timed out")
        addresses: list[tuple] = []
        done = threading.Event()
        error = []

        def resolve() -> None:
            try:
                error.append(None)
                addresses.extend(socket.getaddrinfo(
                    "example.com", 443, type=socket.SOCK_STREAM
                ))
            except OSError as exc:
                error.append(exc)
            finally:
                done.set()

        resolver = threading.Thread(target=resolve, daemon=True)
        resolver.start()
        if done.wait(2.35) and addresses:
            result = tr("DNS works, but Internet connection failed")
            deadline = time.monotonic() + 0.55
            for family, socktype, protocol, _canonname, sockaddr in addresses:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    with socket.socket(family, socktype, protocol) as connection:
                        connection.settimeout(remaining)
                        connection.connect(sockaddr)
                    result = tr("DNS and Internet are available")
                    break
                except OSError:
                    continue
        self.completed.emit(result)


class NetworkPanel(QWidget):
    """Diagnóstico de red informativo; no cambia configuración del sistema."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._test_thread: _ConnectivityTestThread | None = None

        style = self.style()
        sp = style.StandardPixmap
        self.refresh_action = QAction(
            QIcon.fromTheme("view-refresh", style.standardIcon(sp.SP_BrowserReload)),
            tr("Refresh"), self)
        self.refresh_action.triggered.connect(self.refresh)
        self.test_action = QAction(
            QIcon.fromTheme("network-transmit-receive", style.standardIcon(sp.SP_DriveNetIcon)),
            tr("Test DNS / Internet (3 s)"), self)
        self.test_action.triggered.connect(self._start_connectivity_test)

        style = self.style()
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
        self._act_simple.triggered.connect(lambda: self._stack.setCurrentIndex(0))
        self._act_advanced.triggered.connect(lambda: self._stack.setCurrentIndex(1))
        self._rows: list[dict] = []
        self._cols = 0
        # MAC ocultas por privacidad; el ojo las muestra (compartido entre vistas).
        self._revealed: set[str] = set()
        self._mac_widgets: list[tuple[str, str, QLabel, QToolButton, str]] = []

        content = QWidget()
        content.setMaximumWidth(1200)
        content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self._columns = ["Interface", "Type", "State", "IPv4", "IPv6", "MAC",
                         "RX", "TX", "Speed", "Driver"]
        self.interfaces_table = QTableWidget(0, len(self._columns))
        self.interfaces_table.setHorizontalHeaderLabels([tr(c) for c in self._columns])
        self.interfaces_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.interfaces_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.interfaces_table.setAlternatingRowColors(True)
        self.interfaces_table.verticalHeader().setVisible(False)
        self.interfaces_table.setMinimumHeight(150)
        self._mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        hdr = self.interfaces_table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)   # IPv6 es la más larga
        for col in (6, 7):
            h = self.interfaces_table.horizontalHeaderItem(col)
            if h is not None:
                h.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # Vista simple: una tarjeta por interfaz
        self._cards_host = QWidget()
        self._cards_grid = QGridLayout(self._cards_host)
        self._cards_grid.setContentsMargins(0, 0, 0, 0)
        self._cards_grid.setSpacing(12)
        cards_wrap = QWidget()
        cards_lay = QVBoxLayout(cards_wrap)
        cards_lay.setContentsMargins(0, 0, 0, 0)
        cards_lay.addWidget(self._cards_host)
        cards_lay.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(cards_wrap)

        self._stack = QStackedWidget()
        self._stack.addWidget(scroll)
        self._stack.addWidget(self.interfaces_table)
        layout.addWidget(self._stack, 1)

        self.route_label = QLabel()
        self.route_label.setWordWrap(True)
        self.route_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        route_group = GroupBox(tr("Default route"))
        route_group.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        QVBoxLayout(route_group).addWidget(self.route_label)

        self.dns_label = QLabel()
        self.dns_label.setWordWrap(True)
        self.dns_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dns_group = GroupBox(tr("DNS servers"))
        dns_group.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        QVBoxLayout(dns_group).addWidget(self.dns_label)

        info_row = QHBoxLayout()
        info_row.setSpacing(10)
        info_row.addWidget(route_group, 1)
        info_row.addWidget(dns_group, 1)
        layout.addLayout(info_row)

        self.test_result_label = QLabel(tr("Connectivity test has not been run"))
        self.test_result_label.setWordWrap(True)
        self.test_result_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.test_result_label)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(content, 1)

        self.refresh()

    def header_actions(self) -> list[QAction]:
        return [self._act_simple, self._act_advanced, self.refresh_action, self.test_action]

    def refresh(self) -> None:
        """Actualiza la vista leyendo contadores, direcciones y archivos del sistema."""
        rows = _interface_data()
        self._rows = rows
        self._drop_mac_widgets("table")
        self.interfaces_table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            values = (row["name"], row["kind_label"], row["state"], row["ipv4"],
                      row["ipv6"], row["mac"], row["rx"], row["tx"],
                      row["speed"], row["driver"])
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if column == 5:
                    item.setText("")     # la MAC solo vive en el widget con ojo
                if column >= 3:
                    item.setFont(self._mono)
                if column in (6, 7):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.interfaces_table.setItem(row_index, column, item)
            if row["mac"] != _NOT_AVAILABLE:
                self.interfaces_table.setCellWidget(
                    row_index, 5, self._make_mac_widget("table", row["name"], row["mac"]))
        self._rebuild_cards()

        route = _default_route()
        self.route_label.setText(route)
        dns = _dns_servers()
        self.dns_label.setText("\n".join(dns) if dns else tr("No DNS servers detected"))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        cols = 2 if self.width() >= 820 else 1
        if cols != self._cols and self._rows:
            self._rebuild_cards()

    def _drop_mac_widgets(self, view: str) -> None:
        self._mac_widgets = [m for m in self._mac_widgets if m[0] != view]

    def _make_mac_widget(self, view: str, name: str, mac: str) -> QWidget:
        """MAC enmascarada con un botón de ojo para mostrarla u ocultarla."""
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(4, 0, 0, 0)
        row.setSpacing(4)
        label = QLabel()
        label.setFont(self._mono)
        row.addWidget(label)
        eye = QToolButton()
        eye.setAutoRaise(True)
        eye.setCursor(Qt.CursorShape.PointingHandCursor)
        eye.clicked.connect(lambda _=False, n=name: self._toggle_mac(n))
        row.addWidget(eye)
        row.addStretch(1)
        self._mac_widgets.append((view, name, label, eye, mac))
        self._refresh_mac(name)
        return box

    def _refresh_mac(self, name: str) -> None:
        shown = name in self._revealed
        for _view, n, label, eye, mac in self._mac_widgets:
            if n != name:
                continue
            label.setText(mac if shown else _MAC_MASK)
            label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse if shown
                else Qt.TextInteractionFlag.NoTextInteraction)
            themed = QIcon.fromTheme("view-hidden" if shown else "view-visible")
            if themed.isNull():           # tema sin iconos de ojo: texto de respaldo
                eye.setIcon(QIcon())
                eye.setText("🙈" if shown else "👁")
            else:
                eye.setText("")
                eye.setIcon(themed)
            eye.setToolTip(tr("Hide MAC address") if shown else tr("Show MAC address"))

    def _toggle_mac(self, name: str) -> None:
        if name in self._revealed:
            self._revealed.discard(name)
        else:
            self._revealed.add(name)
        self._refresh_mac(name)

    def _rebuild_cards(self) -> None:
        self._drop_mac_widgets("card")
        self._cols = 2 if self.width() >= 820 else 1
        while self._cards_grid.count():
            w = self._cards_grid.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        for c in range(2):
            self._cards_grid.setColumnStretch(c, 0)
        for i, record in enumerate(self._rows):
            self._cards_grid.addWidget(self._make_card(record), i // self._cols, i % self._cols)
        for c in range(self._cols):
            self._cards_grid.setColumnStretch(c, 1)

    def _make_card(self, r: dict) -> QFrame:
        card = Frame()
        card.setFrameShape(QFrame.Shape.StyledPanel)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(12)
        icon = QLabel()
        themed = QIcon.fromTheme(r["icon"], self.style().standardIcon(
            self.style().StandardPixmap.SP_DriveNetIcon))
        icon.setPixmap(themed.pixmap(32, 32))
        icon.setFixedSize(36, 36)
        head.addWidget(icon)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        name = QLabel(f"<b>{r['kind_label']}</b>")
        sub = QLabel(r["hardware"] or r["name"])
        sub.setWordWrap(True)
        sub.setForegroundRole(self.palette().ColorRole.PlaceholderText)
        titles.addWidget(name)
        titles.addWidget(sub)
        head.addLayout(titles, 1)
        state = QLabel(f"<b>{r['state']}</b>")
        color = (STATUS_OK if r["up"]
                 else STATUS_WARN if r["state"] == tr("Cable unplugged")
                 else STATUS_MUTED)
        set_text_color(state, QColor(color))
        head.addWidget(state, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(head)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(3)
        facts = [("Interface", r["name"])]
        if r["ssid"]:
            facts.append(("Network", r["ssid"]))
        facts += [("IPv4", r["ipv4"]), ("IPv6", r["ipv6"]), ("MAC", r["mac"])]
        if r["speed"] != _NOT_AVAILABLE:
            facts.append(("Speed", r["speed"]))
        if r["driver"] != _NOT_AVAILABLE:
            facts.append(("Driver", r["driver"]))
        facts.append(("RX / TX", f"{r['rx']} / {r['tx']}"))
        for i, (key, value) in enumerate(facts):
            k = QLabel(tr(key) + ":")
            k.setForegroundRole(self.palette().ColorRole.PlaceholderText)
            grid.addWidget(k, i, 0, Qt.AlignmentFlag.AlignTop)
            if key == "MAC" and value != _NOT_AVAILABLE:
                grid.addWidget(self._make_mac_widget("card", r["name"], value), i, 1)
                continue
            v = QLabel(value)
            v.setFont(self._mono)
            v.setWordWrap(True)
            v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(v, i, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        return card

    def _start_connectivity_test(self) -> None:
        if self._test_thread is not None and self._test_thread.isRunning():
            return
        self.test_action.setEnabled(False)
        self.test_result_label.setText(tr("Testing DNS and Internet…"))
        thread = _ConnectivityTestThread(self)
        self._test_thread = thread
        thread.completed.connect(self._finish_connectivity_test)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._clear_connectivity_thread)
        thread.start()

    def _finish_connectivity_test(self, message: str) -> None:
        self.test_result_label.setText(message)
        self.test_action.setEnabled(True)

    def _clear_connectivity_thread(self) -> None:
        self._test_thread = None
