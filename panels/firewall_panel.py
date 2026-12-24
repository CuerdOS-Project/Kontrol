"""panels/firewall_panel.py — Panel gráfico de UFW (Uncomplicated Firewall) para Kontrol."""
import configparser
import ipaddress
import os
import re
import shlex
import socket

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QKeySequence, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog, QFormLayout, QFrame, QGridLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QListWidget, QListWidgetItem, QPlainTextEdit,
    QPushButton, QRadioButton, QScrollArea, QStackedWidget, QStyle, QTabBar, QTableWidget, QTableWidgetItem, QToolButton,
    QVBoxLayout, QWidget,
)

from core.bg import run_async
from core.common import cached_icon
from core.dialogs import MsgBox, StyledDialog
from core.engine import (
    AuthRejected, is_runit_system, is_void_linux, run_privileged_shell, which_tool,
)
from core.settings_list import SettingsGroup, SettingsRow
from core.palette import STATUS_ERROR, STATUS_MUTED, STATUS_OK, STATUS_WARN
from core.paths import data_file
from core.theme import FrameLabel, blend, line_color, muted_label
from core.translations import ftr, tr
from core.widgets import AuthUnlockBar, ToggleSwitch, report_privileged_error, svg_pixmap

_SPLIT = "@@KC_UFW_SPLIT@@"
_LOG_LEVELS = ["off", "low", "medium", "high", "full"]
_SHIELD_SIZE = 52
_SHIELD_COLORS = {"ok": STATUS_OK, "warn": STATUS_WARN, "off": STATUS_ERROR, "unknown": STATUS_MUTED}

# Formato de puerto que acepta ufw: uno, una lista separada por comas y/o un rango con ':'
_PORT_RX = re.compile(r"^\d{1,5}(:\d{1,5})?(,\d{1,5}(:\d{1,5})?)*$")
_SERVICE_RX = re.compile(r"^[A-Za-z][\w.-]*$")


def _common_services() -> list[tuple[str, str, str]]:
    """Servicios habituales (etiqueta, puerto, protocolo) para rellenar una regla con un clic."""
    return [
        ("SSH", "22", "tcp"), (tr("HTTP"), "80", "tcp"), (tr("HTTPS"), "443", "tcp"),
        (tr("Samba"), "445", "tcp"), (tr("Printing (CUPS)"), "631", "tcp"),
        ("mDNS", "5353", "udp"), ("FTP", "21", "tcp"), (tr("Syncthing"), "22000", "tcp"),
    ]


def _list_network_interfaces() -> list[str]:
    """Interfaces de red reales, leídas sin privilegios."""
    try:
        names = sorted(name for _, name in socket.if_nameindex())
        if names:
            return names
    except (AttributeError, OSError):
        pass
    try:
        return sorted(os.listdir("/sys/class/net"))
    except OSError:
        return []


def is_ufw_installed() -> bool:
    return bool(which_tool("ufw"))


def _install_ufw_snippet() -> str:
    return "command -v ufw >/dev/null 2>&1 || xbps-install -Sy ufw"


def _explain_ufw_error(detail: str) -> str:
    """`ufw`/`iptables-legacy` fallan a veces con salidas técnicas muy largas: se resumen."""
    low = (detail or "").lower()
    if "module ip_tables not found" in low or ("modprobe" in low and "ip_tables" in low):
        return tr("Missing ip_tables kernel module")
    if len(detail) > 600:
        return detail[:600] + "\n…"
    return detail


# En Void (runit) `ufw enable` solo aplica las reglas en caliente: el servicio debe quedar enlazado para el próximo arranque.
_RUNIT_ENABLE_SNIPPET = (
    "(svdir=\"\"; "
    "for d in /var/service /run/runit/service; do "
    "[ -d \"$d\" ] && svdir=\"$d\" && break; done; "
    "[ -n \"$svdir\" ] && [ -d /etc/sv/ufw ] && [ ! -e \"$svdir/ufw\" ] "
    "&& ln -s /etc/sv/ufw \"$svdir/ufw\"; true)"
)


# Lectura local (sin privilegios): primer pintado inmediato y respaldo de las políticas
_POLICY_NAMES = {"DROP": "deny", "ACCEPT": "allow", "REJECT": "reject"}


def read_local_state() -> tuple[bool | None, str, str]:
    """(activo|None, política entrante, política saliente) leídos de /etc/ufw y /etc/default/ufw."""
    active: bool | None = None
    policies = {"INPUT": "deny", "OUTPUT": "allow"}
    try:
        with open("/etc/ufw/ufw.conf", encoding="utf-8") as f:
            active = re.search(r"^ENABLED=yes", f.read(), re.M | re.I) is not None
    except OSError:
        pass
    try:
        with open("/etc/default/ufw", encoding="utf-8") as f:
            text = f.read()
        for key in policies:
            m = re.search(rf'^DEFAULT_{key}_POLICY="?(\w+)"?', text, re.M)
            if m:
                policies[key] = _POLICY_NAMES.get(m.group(1).upper(), policies[key])
    except OSError:
        pass
    return active, policies["INPUT"], policies["OUTPUT"]


# Ejecución de ufw: TODO en una sola invocación privilegiada
_FILE_MARK = "@@KC_UFW_FILE@@"
# Vuelca (solo lectura) los ficheros que definen las opciones: /etc/default/ufw, las líneas activas de
# sysctl.conf y las reglas de «ping» de before.rules / before6.rules. Nunca debe fallar (la cadena es con &&).
_OPT_PROBE = (
    "{ cat /etc/default/ufw; "
    f"echo {_FILE_MARK}; grep -vE '^[[:space:]]*(#|$)' /etc/ufw/sysctl.conf; "
    f"echo {_FILE_MARK}; grep -hE 'ufw6?-before-input .*echo-request' /etc/ufw/before.rules /etc/ufw/before6.rules; "
    "true; } 2>/dev/null"
)


def _run_ufw(action_cmds: list[list[str]], pre: str = "") -> tuple[str, str, str]:
    """Ejecuta los comandos `ufw` (encadenados con `&&`) y relee `status verbose`, `status numbered` y las opciones."""
    parts = [pre] if pre else []
    parts += ["ufw " + " ".join(shlex.quote(a) for a in cmd) for cmd in action_cmds]
    parts += [f"echo {_SPLIT}", "LC_ALL=C ufw status verbose",
              f"echo {_SPLIT}", "LC_ALL=C ufw status numbered",
              f"echo {_SPLIT}", _OPT_PROBE]
    out = run_privileged_shell(" && ".join(parts))
    sections = out.split(_SPLIT)
    return tuple((sections[i] if len(sections) > i else "") for i in (1, 2, 3))


# Opciones de red que ufw guarda en /etc/ufw/sysctl.conf: (id, grupo, título, descripción, claves, valor «activado», valor «desactivado»)
_SYSCTL_OPTIONS = (
    ("ip_forward", "routing", "Forward IPv4 traffic",
     "Lets this computer route packets between networks (needed to share a connection).",
     ("net/ipv4/ip_forward",), "1", "0"),
    ("ip6_forward", "routing", "Forward IPv6 traffic",
     "Lets this computer route IPv6 packets between networks.",
     ("net/ipv6/conf/default/forwarding", "net/ipv6/conf/all/forwarding"), "1", "0"),
    ("bcast", "protect", "Ignore broadcast pings",
     "Protects against smurf amplification attacks.",
     ("net/ipv4/icmp_echo_ignore_broadcasts",), "1", "0"),
    ("syncookies", "protect", "SYN flood protection",
     "Uses SYN cookies when the connection queue is full.",
     ("net/ipv4/tcp_syncookies",), "1", "0"),
    ("rp_filter", "protect", "Anti-spoofing (reverse path filter)",
     "Drops packets whose source address could not arrive through that interface. "
     "It can break some VPNs and asymmetric routing.",
     ("net/ipv4/conf/default/rp_filter", "net/ipv4/conf/all/rp_filter"), "1", "0"),
    ("srcroute", "protect", "Ignore source-routed packets",
     "Refuses packets that dictate their own route through the network.",
     ("net/ipv4/conf/default/accept_source_route", "net/ipv4/conf/all/accept_source_route"), "0", "1"),
    ("redirects", "protect", "Ignore ICMP redirects",
     "Prevents other hosts from changing this computer's routes.",
     ("net/ipv4/conf/default/accept_redirects", "net/ipv4/conf/all/accept_redirects"), "0", "1"),
    ("martians", "protect", "Log impossible addresses",
     "Logs packets whose source address cannot be valid (martians).",
     ("net/ipv4/conf/all/log_martians",), "1", "0"),
)


def _kv_snippet(path: str, key: str, value: str) -> str:
    """Fragmento de shell que fija `key=value` en `path` (reemplaza la línea, aunque esté comentada, o la añade).

    `key` y `value` son siempre constantes del programa (letras, cifras, «/» y «_»), nunca texto de la persona.
    """
    line = f"{key}={value}"
    return (f"(if grep -Eq '^[#[:space:]]*{key}[[:space:]]*=' {path}; "
            f"then sed -i -E 's|^[#[:space:]]*{key}[[:space:]]*=.*|{line}|' {path}; "
            f"else echo '{line}' >> {path}; fi)")


# Marca en /etc/default/ufw: el valor de IPV6 ya lo fijó Kontrol (por defecto) o la persona, y no se vuelve a pisar.
_IPV6_MARK = "# kontrol-ipv6"


def _ipv6_snippet(enabled: bool) -> str:
    """Fija IPV6 en /etc/default/ufw y deja la marca de que ya está decidido."""
    path = "/etc/default/ufw"
    return (f"{_kv_snippet(path, 'IPV6', 'yes' if enabled else 'no')} && "
            f"(grep -qx '{_IPV6_MARK}' {path} || printf '\\n%s\\n' '{_IPV6_MARK}' >> {path})")


def _ipv6_default_snippet() -> str:
    """IPv6 apagado por defecto: solo actúa si todavía no se ha decidido."""
    return f"(grep -qx '{_IPV6_MARK}' /etc/default/ufw || {{ {_ipv6_snippet(False)}; }})"


def _sysctl_snippet(keys: tuple[str, ...], value: str) -> str:
    """Guarda las claves en sysctl.conf (se aplican al arrancar el firewall) y las aplica ya, sin reiniciar."""
    parts = []
    for key in keys:
        parts.append(_kv_snippet("/etc/ufw/sysctl.conf", key, value))
        parts.append(f"(sysctl -qw {key}={value} 2>/dev/null; true)")
    return " && ".join(parts)


def _ping_snippet(allow: bool) -> str:
    """Acepta o descarta las peticiones de eco ICMP (ping) entrantes, en IPv4 e IPv6."""
    verb = "ACCEPT" if allow else "DROP"
    return ("(for f in /etc/ufw/before.rules /etc/ufw/before6.rules; do "
            "[ -f \"$f\" ] && sed -i -E '/^-A ufw6?-before-input .*echo-request/ "
            f"s/-j (ACCEPT|DROP)/-j {verb}/' \"$f\"; done; true)")


def _sysctl_value(conf: dict[str, str], key: str) -> str | None:
    """Valor configurado en sysctl.conf o, si no está, el valor vivo del kernel (legible sin privilegios)."""
    if key in conf:
        return conf[key]
    try:
        with open(f"/proc/sys/{key}", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return None


def _parse_options(raw: str) -> dict:
    """Salida de `_OPT_PROBE` → {'ipv6': bool|None, 'forward_policy': str|None, 'ping': bool|None, 'sysctl': {id: bool|None}}."""
    chunks = (raw.split(_FILE_MARK) + ["", "", ""])[:3]
    defaults, sysctl_txt, icmp_txt = chunks
    m = re.search(r'^IPV6\s*=\s*"?(\w+)"?', defaults, re.M | re.I)
    ipv6 = (m.group(1).lower() == "yes") if m else None
    m = re.search(r'^DEFAULT_FORWARD_POLICY\s*=\s*"?(\w+)"?', defaults, re.M)
    policy = _POLICY_NAMES.get(m.group(1).upper()) if m else None
    ipv6_set = _IPV6_MARK in defaults.splitlines()
    conf = {k.replace(".", "/"): v for k, v in
            re.findall(r"^\s*([\w/.-]+)\s*=\s*(\S+)", sysctl_txt, re.M)}
    actions = re.findall(r"-j\s+(ACCEPT|DROP|REJECT)", icmp_txt)
    ping = None if not actions else all(a == "ACCEPT" for a in actions)
    states: dict[str, bool | None] = {}
    for oid, _grp, _t, _d, keys, on, _off in _SYSCTL_OPTIONS:
        values = [v for v in (_sysctl_value(conf, k) for k in keys) if v is not None]
        states[oid] = (all(v == on for v in values)) if values else None
    return {"ipv6": ipv6, "ipv6_set": ipv6_set, "forward_policy": policy, "ping": ping, "sysctl": states}


def _fetch_log(lines: int = 200) -> str:
    """Últimas líneas del registro de ufw: archivo propio, socklog (Void) o journal del kernel."""
    script = (
        f"if [ -f /var/log/ufw.log ]; then tail -n {lines} /var/log/ufw.log; "
        f"elif [ -f /var/log/socklog/kernel/current ]; then "
        f"grep -h UFW /var/log/socklog/kernel/current | tail -n {lines}; "
        f"elif command -v journalctl >/dev/null 2>&1; then "
        f"journalctl -k --no-pager -n {lines * 4} | grep -i ufw | tail -n {lines}; "
        f"else echo __KC_NO_LOG__; fi"
    )
    return run_privileged_shell(script)


def _set_log_level(level: str) -> str:
    return run_privileged_shell(f"ufw logging {shlex.quote(level)}")


def _fetch_ports() -> str:
    """Sockets en escucha, con el proceso dueño (requiere privilegios para ver los de otros usuarios)."""
    return run_privileged_shell("ss -tulpn")


# Análisis de la salida de ufw / ss
def _parse_active(raw: str) -> bool:
    m = re.search(r"^Status:\s*(\w+)", raw, re.MULTILINE)
    return bool(m and m.group(1).lower() == "active")


def _parse_defaults(raw: str) -> tuple[str, str]:
    """(entrante, saliente) en minúsculas. Con el cortafuegos inactivo `ufw status` no las muestra: se leen de /etc/default/ufw."""
    m = re.search(r"^Default:\s*(\w+)\s*\(incoming\),\s*(\w+)\s*\(outgoing\)", raw, re.MULTILINE)
    if m:
        return m.group(1).lower(), m.group(2).lower()
    _, incoming, outgoing = read_local_state()
    return incoming, outgoing


def _parse_routed_default(raw: str) -> str | None:
    """Política para tráfico enrutado en `ufw status verbose` («disabled» = reenvío desactivado: se ignora)."""
    m = re.search(r"^Default:.*?(\w+)\s*\(routed\)", raw, re.MULTILINE)
    value = m.group(1).lower() if m else ""
    return value if value in ("allow", "deny", "reject") else None


def _parse_log_level(raw: str) -> str:
    m = re.search(r"^Logging:\s*(\w+)(?:\s*\((\w+)\))?", raw, re.MULTILINE)
    if not m or m.group(1).lower() == "off":
        return "off"
    return (m.group(2) or "low").lower()


def _parse_rules_ext(raw: str) -> list[dict]:
    """`ufw status numbered` → dicts con número, destino, acción, dirección (IN/OUT/FWD), origen y comentario."""
    rules = []
    rx = re.compile(r"^\[\s*(\d+)\]\s+(.+?)\s{2,}(\S+(?:\s+(?:IN|OUT|FWD))?)\s{2,}(.+)$")
    for line in raw.splitlines():
        m = rx.match(line.rstrip())
        if not m:
            continue
        frm = m.group(4).strip()
        comment = ""
        cm = re.search(r"\s+#\s?(.*)$", frm)
        if cm:
            comment = cm.group(1).strip()
            frm = frm[:cm.start()].strip()
        action_full = m.group(3).strip()
        parts = action_full.split()
        direction, action = "IN", action_full
        if len(parts) > 1 and parts[-1] in ("IN", "OUT", "FWD"):
            direction = parts[-1]
            action = " ".join(parts[:-1])
        rules.append(dict(number=m.group(1), to=m.group(2).strip(), action=action,
                          direction=direction, source=frm, comment=comment))
    return rules


def _parse_ports(raw: str) -> list[tuple[str, str, int, str]]:
    """`ss -tulpn` → (protocolo, dirección local, puerto, procesos), ordenado por puerto."""
    rows = []
    for line in raw.splitlines():
        cols = line.split(None, 6)
        if len(cols) < 6 or cols[0] not in ("tcp", "udp"):
            continue
        addr, _, port = cols[4].rpartition(":")
        if not port.isdigit():
            continue
        procs = ", ".join(dict.fromkeys(re.findall(r'\("([^"]+)"', cols[6] if len(cols) > 6 else "")))
        rows.append((cols[0], addr.strip("[]") or "*", int(port), procs))
    return sorted(set(rows), key=lambda r: (r[2], r[0], r[1]))


def _is_net(text: str) -> bool:
    try:
        ipaddress.ip_network(text, strict=False)
        return True
    except ValueError:
        return False


def _decompose_rule(to_text: str, action_text: str, from_text: str) -> dict:
    """Reconstruye, de forma aproximada, los campos del formulario a partir de una fila de `ufw status`."""
    up = action_text.upper()
    action = next((a.lower() for a in ("ALLOW", "DENY", "REJECT", "LIMIT") if a in up), "allow")

    def clean(text: str) -> tuple[str, str]:
        text = re.sub(r"\s*\(v6\)\s*$", "", text.strip())
        m = re.search(r"\s+on\s+(\S+)$", text)
        return (text[:m.start()].strip(), m.group(1)) if m else (text, "")

    to_text, iface = clean(to_text)
    from_text, iface2 = clean(from_text)
    iface = iface or iface2

    to_addr, spec = "", ""
    tokens = to_text.split()
    if len(tokens) == 2 and _is_net(tokens[0]):
        to_addr, spec = tokens
    elif len(tokens) == 1 and tokens[0].lower() != "anywhere":
        if _is_net(tokens[0]) and not tokens[0].isdigit():
            to_addr = tokens[0]
        else:
            spec = tokens[0]
    port, proto = spec, "any"
    if "/" in spec:
        port, proto = spec.rsplit("/", 1)
        proto = proto.lower() if proto.lower() in ("tcp", "udp") else "any"

    source = "" if from_text.lower() == "anywhere" else from_text
    return {"action": action, "port": port, "proto": proto, "source": source,
            "interface": iface, "to_addr": to_addr}


# Escudo de estado
_shield_cache: dict[tuple, QPixmap] = {}


def shield_pixmap(kind: str, size: int = _SHIELD_SIZE) -> QPixmap:
    """Escudo SVG de data/ teñido con el color semántico del estado (ok / warn / off / unknown)."""
    kind = kind if kind in _SHIELD_COLORS else "unknown"
    key = (kind, size)
    if key not in _shield_cache:
        _shield_cache[key] = svg_pixmap(data_file(f"fw-shield-{kind}.svg"),
                                        QColor(_SHIELD_COLORS[kind]), size)
    return _shield_cache[key]


def protection_kind(active: bool | None, incoming: str) -> str:
    if active is None:
        return "unknown"
    if not active:
        return "off"
    return "ok" if incoming in ("deny", "reject") else "warn"


def _dot_icon(color: str, size: int = 12) -> QIcon:
    px = QPixmap(size * 2, size * 2)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(QRectF(size * 0.5, size * 0.5, size, size))
    p.end()
    px.setDevicePixelRatio(2.0)
    return QIcon(px)


# ══════════════════════════════════════════════════════════════════════════════
_LAN_RANGES = ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")
_PROFILES_DIR = "/etc/ufw/applications.d"


def _ufw_app_profiles() -> list[dict]:
    """Perfiles de aplicación de UFW: [{'kind','name','ports': [(puertos, proto)]}]."""
    apps: list[dict] = []
    try:
        files = sorted(os.listdir(_PROFILES_DIR))
    except OSError:
        return apps
    for fname in files:
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read(os.path.join(_PROFILES_DIR, fname), encoding="utf-8")
        except (configparser.Error, OSError, UnicodeDecodeError):
            continue
        for name in parser.sections():
            ports = []
            for part in parser.get(name, "ports", fallback="").split("|"):
                part = part.strip()
                if not part:
                    continue
                spec, _, proto = part.partition("/")
                ports.append((spec, proto.lower() if proto.lower() in ("tcp", "udp") else "any"))
            if ports:
                apps.append({"kind": "profile", "name": name, "ports": ports})
    return apps


def _process_apps(rows: list[tuple]) -> list[dict]:
    """Aplicaciones en ejecución con sockets accesibles desde la red (se ignora el loopback)."""
    by_name: dict[str, dict[str, set[int]]] = {}
    for proto, addr, port, procs in rows:
        if not procs or addr.startswith("127.") or addr == "::1":
            continue
        for name in procs.split(", "):
            by_name.setdefault(name, {}).setdefault(proto, set()).add(port)
    return [{"kind": "process", "name": name,
             "ports": [(",".join(str(p) for p in sorted(ports)), proto) for proto, ports in sorted(d.items())]}
            for name, d in sorted(by_name.items(), key=lambda kv: kv[0].lower())]


def _ports_summary(ports: list[tuple[str, str]], limit: int = 36) -> str:
    text = ", ".join(f"{spec}/{proto}" if proto != "any" else spec for spec, proto in ports)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _chunks(spec: str, size: int = 15) -> list[str]:
    """ufw admite como mucho 15 puertos por regla con lista."""
    items = spec.split(",")
    return [",".join(items[i:i + size]) for i in range(0, len(items), size)]


class RuleDialog(StyledDialog):
    """Alta/edición de reglas: por aplicación (como el cortafuegos de Windows) o por puerto/servicio."""

    def __init__(self, parent=None, initial: dict | None = None, editing: bool = False,
                 apps: list[dict] | None = None):
        super().__init__(tr("Edit rule") if editing else tr("Add rule"), parent, min_width=640,
                         subtitle=tr("Choose what to allow or block."))
        initial = initial or {}
        self._apps = apps or []

        self.mode_app = QRadioButton(tr("Application"))
        self.mode_port = QRadioButton(tr("Port or service"))
        modes = QHBoxLayout()
        modes.addWidget(self.mode_app)
        modes.addWidget(self.mode_port)
        modes.addStretch(1)
        if not editing:
            self.add_body_layout(modes)

        self.action = QComboBox()
        for label, value in ((tr("Allow"), "allow"), (tr("Deny"), "deny"),
                             (tr("Reject"), "reject"), (tr("Limit"), "limit")):
            self.action.addItem(label, value)
        self.direction = QComboBox()
        self.direction.addItem(tr("Incoming"), "in")
        self.direction.addItem(tr("Outgoing"), "out")
        common = QHBoxLayout()
        common.setSpacing(8)
        for label, combo in ((tr("Action"), self.action), (tr("Direction"), self.direction)):
            common.addWidget(QLabel(label))
            common.addWidget(combo, 1)
            common.addSpacing(10)
        self.add_body_layout(common)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_app_page())
        self.stack.addWidget(self._build_port_page())
        self.add_body_widget(self.stack)

        self.hint = QLabel()
        self.hint.setObjectName("InfoLabel")
        self.hint.setWordWrap(True)
        self.add_body_widget(self.hint)
        self.preview = FrameLabel()
        self.preview.setWordWrap(True)
        self.preview.setMargin(6)
        self.preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.preview.setFrameShape(QFrame.Shape.StyledPanel)
        self.add_body_widget(self.preview)

        self.add_footer_buttons(ok=True, cancel=True, ok_label=tr("Save") if editing else tr("Add"),
                                ok_slot=self._accept_if_valid)
        buttons = self._footer_w.findChildren(QPushButton)
        self._ok = buttons[-1]
        self._ok.setDefault(True)
        for b in buttons[:-1]:
            b.setAutoDefault(False)

        self._prefill(initial)
        use_ports = editing or not self._apps or any(initial.get(k) for k in ("port", "source", "to_addr"))
        (self.mode_port if use_ports else self.mode_app).setChecked(True)
        self.mode_app.toggled.connect(self._mode_changed)
        self._mode_changed()

        for w in (self.port, self.source, self.from_port, self.to_addr, self.insert, self.comment):
            w.textChanged.connect(self._refresh)
        for w in (self.action, self.direction, self.proto, self.iface, self.log, self.scope):
            w.currentIndexChanged.connect(self._refresh)
        self.app_list.currentItemChanged.connect(self._refresh)
        self._refresh()

    # Páginas
    def _build_app_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search application…"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter_apps)
        lay.addWidget(self.search)
        self.app_list = QListWidget()
        self.app_list.setMinimumHeight(170)
        for app in self._apps:
            item = QListWidgetItem(f"{app['name']}  —  {_ports_summary(app['ports'])}")
            item.setData(Qt.ItemDataRole.UserRole, app)
            self.app_list.addItem(item)
        lay.addWidget(self.app_list, 1)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("From")))
        self.scope = QComboBox()
        self.scope.addItem(tr("Anywhere"), "any")
        self.scope.addItem(tr("Local network only"), "lan")
        row.addWidget(self.scope, 1)
        lay.addLayout(row)
        note = QLabel(tr("Rules for an application apply to the ports it uses.") if self._apps
                      else tr("No applications detected yet."))
        note.setObjectName("InfoLabel")
        note.setWordWrap(True)
        lay.addWidget(note)
        return page

    def _build_port_page(self) -> QWidget:
        page = QWidget()
        grid = QGridLayout(page)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        self.preset = QComboBox()
        self.preset.addItem(tr("Custom"), None)
        for label, port, proto in _common_services():
            self.preset.addItem(f"{label} ({port}/{proto})", (port, proto))
        self.preset.activated.connect(self._apply_preset)
        self.proto = QComboBox()
        self.proto.addItem(tr("Any protocol"), "any")
        self.proto.addItem("TCP", "tcp")
        self.proto.addItem("UDP", "udp")
        self.port = QLineEdit()
        self.port.setPlaceholderText(tr("Port placeholder optional"))
        self.source = QLineEdit()
        self.source.setPlaceholderText(tr("Address placeholder any"))

        grid.addWidget(QLabel(tr("Common services")), 0, 0)
        grid.addWidget(self.preset, 0, 1, 1, 3)
        grid.addWidget(QLabel(tr("Protocol")), 1, 0)
        grid.addWidget(self.proto, 1, 1)
        grid.addWidget(QLabel(tr("Port")), 1, 2)
        grid.addWidget(self.port, 1, 3)
        grid.addWidget(QLabel(tr("From address")), 2, 0)
        grid.addWidget(self.source, 2, 1, 1, 3)

        self.adv_toggle = QToolButton()
        self.adv_toggle.setText(tr("Advanced options"))
        self.adv_toggle.setCheckable(True)
        self.adv_toggle.setAutoRaise(True)
        self.adv_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.adv_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.adv_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.adv_toggle.toggled.connect(self._toggle_advanced)
        grid.addWidget(self.adv_toggle, 3, 0, 1, 4, Qt.AlignmentFlag.AlignLeft)

        self.adv = QWidget()
        ag = QGridLayout(self.adv)
        ag.setContentsMargins(0, 0, 0, 0)
        ag.setHorizontalSpacing(10)
        ag.setVerticalSpacing(8)
        ag.setColumnStretch(1, 1)
        ag.setColumnStretch(3, 1)
        self.iface = QComboBox()
        self.iface.addItem(tr("All interfaces"), "")
        for name in _list_network_interfaces():
            self.iface.addItem(name, name)
        self.log = QComboBox()
        self.log.addItem(tr("No logging"), "")
        self.log.addItem(tr("Log this rule"), "log")
        self.log.addItem(tr("Log all packets"), "log-all")
        self.from_port = QLineEdit()
        self.from_port.setPlaceholderText(tr("Port placeholder optional"))
        self.to_addr = QLineEdit()
        self.to_addr.setPlaceholderText(tr("Address placeholder any"))
        self.insert = QLineEdit()
        self.insert.setPlaceholderText(tr("Insert placeholder"))
        self.comment = QLineEdit()
        self.comment.setPlaceholderText(tr("Comment placeholder"))
        for r, (l1, w1, l2, w2) in enumerate((
                (tr("Network interface"), self.iface, tr("Logging"), self.log),
                (tr("From port (optional)"), self.from_port, tr("To address"), self.to_addr),
                (tr("Insert at position (optional)"), self.insert, tr("Comment (optional)"), self.comment))):
            ag.addWidget(QLabel(l1), r, 0)
            ag.addWidget(w1, r, 1)
            ag.addWidget(QLabel(l2), r, 2)
            ag.addWidget(w2, r, 3)
        self.adv.setVisible(False)
        grid.addWidget(self.adv, 4, 0, 1, 4)
        grid.setRowStretch(5, 1)
        return page

    # Datos
    def _prefill(self, initial: dict):
        def pick(combo: QComboBox, value):
            idx = combo.findData(value)
            if idx >= 0:
                combo.setCurrentIndex(idx)

        pick(self.action, initial.get("action", "allow"))
        pick(self.direction, initial.get("direction", "in"))
        pick(self.proto, initial.get("proto", "any"))
        pick(self.iface, initial.get("interface", ""))
        pick(self.log, initial.get("log", ""))
        self.port.setText(initial.get("port", ""))
        self.source.setText(initial.get("source", ""))
        self.to_addr.setText(initial.get("to_addr", ""))
        self.comment.setText(initial.get("comment", ""))
        if any(initial.get(k) for k in ("interface", "to_addr", "comment", "log")):
            self.adv_toggle.setChecked(True)

    def _apply_preset(self, index: int):
        data = self.preset.itemData(index)
        if not data:
            return
        port, proto = data
        self.port.setText(port)
        self.proto.setCurrentIndex(max(self.proto.findData(proto), 0))

    def _toggle_advanced(self, on: bool):
        self.adv_toggle.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
        self.adv.setVisible(on)
        self.animate_resize()

    def _mode_changed(self, *_):
        app_mode = self.mode_app.isChecked()
        self.stack.setCurrentIndex(0 if app_mode else 1)
        (self.search if app_mode else self.port).setFocus()
        self._refresh()
        self.animate_resize()

    def _filter_apps(self, text: str):
        needle = text.strip().lower()
        for i in range(self.app_list.count()):
            item = self.app_list.item(i)
            item.setHidden(bool(needle) and needle not in item.text().lower())

    # Comandos
    def _build_port_command(self) -> list[str]:
        proto = self.proto.currentData()
        iface = self.iface.currentData() or ""
        from_port = self.from_port.text().strip()
        to_port = self.port.text().strip()
        insert = self.insert.text().strip()
        comment = self.comment.text().strip()
        log = self.log.currentData()

        cmd: list[str] = ["insert", insert] if insert else []
        cmd.append(self.action.currentData())
        if log:
            cmd.append(log)
        cmd.append(self.direction.currentData())
        if iface:
            cmd += ["on", iface]
        cmd += ["from", self.source.text().strip() or "any"]
        if from_port:
            cmd += ["port", from_port]
        cmd += ["to", self.to_addr.text().strip() or "any"]
        if to_port:
            cmd += ["port", to_port]
        if proto != "any":
            cmd += ["proto", proto]
        if comment:
            cmd += ["comment", comment]
        return cmd

    def _build_app_commands(self) -> list[list[str]]:
        item = self.app_list.currentItem()
        if not item:
            return []
        app = item.data(Qt.ItemDataRole.UserRole)
        action, direction = self.action.currentData(), self.direction.currentData()
        sources = _LAN_RANGES if self.scope.currentData() == "lan" else ("any",)
        cmds: list[list[str]] = []
        for src in sources:
            if app["kind"] == "profile":
                cmds.append([action, direction, "from", src, "to", "any", "app", app["name"]])
                continue
            for spec, proto in app["ports"]:
                for chunk in _chunks(spec):
                    cmds.append([action, direction, "from", src, "to", "any", "port", chunk,
                                 "proto", proto, "comment", app["name"]])
        return cmds

    def build_commands(self) -> list[list[str]]:
        return self._build_app_commands() if self.mode_app.isChecked() else [self._build_port_command()]

    def _error(self) -> str:
        if self.mode_app.isChecked():
            return "" if self.app_list.currentItem() else tr("Select an application")
        proto = self.proto.currentData()
        for edit in (self.port, self.from_port):
            text = edit.text().strip()
            if text and not (_PORT_RX.match(text) or _SERVICE_RX.match(text)):
                return tr("Port format hint")
            if ("," in text or ":" in text) and proto == "any":
                return tr("Port ranges and lists need TCP or UDP")
        for edit in (self.source, self.to_addr):
            text = edit.text().strip()
            if text and text.lower() != "any" and not _is_net(text):
                return tr("Invalid address or network")
        insert = self.insert.text().strip()
        if insert and not insert.isdigit():
            return tr("Insert format hint")
        if not any(e.text().strip() for e in (self.port, self.from_port, self.source, self.to_addr)):
            return tr("Rule needs port or source")
        return ""

    def _refresh(self, *_):
        error = self._error()
        self.hint.setText(error)
        self.hint.setVisible(bool(error))
        self._ok.setEnabled(not error)
        cmds = [("ufw " + shlex.join(c)) for c in self.build_commands()]
        shown = cmds[:3] + (["…"] if len(cmds) > 3 else [])
        self.preview.setText("\n".join(shown) if shown else "ufw …")

    def _accept_if_valid(self):
        if not self._error():
            self.accept()


# ══════════════════════════════════════════════════════════════════════════════
class _StatusHeader(QWidget):
    """Cabecera compacta: escudo de estado (clicable), mensaje de protección, interruptor y políticas."""

    shield_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._kind = "unknown"
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 8, 14, 8)
        row.setSpacing(12)

        self.shield = QToolButton()
        self.shield.setAutoRaise(True)
        self.shield.setIconSize(QSize(_SHIELD_SIZE, _SHIELD_SIZE))
        self.shield.setCursor(Qt.CursorShape.PointingHandCursor)
        self.shield.clicked.connect(self.shield_clicked)
        row.addWidget(self.shield, 0, Qt.AlignmentFlag.AlignVCenter)

        text = QVBoxLayout()
        text.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setSpacing(10)
        self.title = QLabel()
        f = self.title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() + 2)
        self.title.setFont(f)
        self.status_switch = ToggleSwitch()
        self.status_switch.setFixedSize(34, 19)
        title_row.addWidget(self.title)
        title_row.addWidget(self.status_switch)
        title_row.addStretch(1)
        self.sub = QLabel()
        self.sub.setWordWrap(True)
        text.addStretch(1)
        text.addLayout(title_row)
        text.addWidget(self.sub)
        text.addStretch(1)
        row.addLayout(text, 1)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        self.incoming_combo = QComboBox()
        for label, key, color in ((tr("Deny"), "deny", STATUS_ERROR), (tr("Allow"), "allow", STATUS_OK),
                                  (tr("Reject"), "reject", STATUS_WARN)):
            self.incoming_combo.addItem(_dot_icon(color), label, key)
        self.outgoing_combo = QComboBox()
        for label, key, color in ((tr("Allow"), "allow", STATUS_OK), (tr("Deny"), "deny", STATUS_ERROR),
                                  (tr("Reject"), "reject", STATUS_WARN)):
            self.outgoing_combo.addItem(_dot_icon(color), label, key)
        for r, (text_, combo) in enumerate(((tr("Incoming traffic"), self.incoming_combo),
                                            (tr("Outgoing traffic"), self.outgoing_combo))):
            combo.setMinimumWidth(104)
            grid.addWidget(QLabel(text_), r, 0, Qt.AlignmentFlag.AlignRight)
            grid.addWidget(combo, r, 1)
        row.addLayout(grid)

    def set_state(self, kind: str, title: str, sub: str, tip: str = ""):
        self._kind = kind if kind in _SHIELD_COLORS else "unknown"
        self.shield.setIcon(QIcon(shield_pixmap(self._kind)))
        self.shield.setToolTip(tip or sub)
        self.shield.setAccessibleName(title)
        self.title.setText(title)
        self.sub.setText(sub)
        self.update()

    def paintEvent(self, _):
        c = QColor(_SHIELD_COLORS[self._kind])
        window = self.palette().color(QPalette.ColorRole.Window)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setBrush(blend(window, c, 0.10))
        p.setPen(QPen(blend(window, c, 0.55), 1))
        p.drawRoundedRect(r, 8, 8)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(0.5, 8, 4, self.height() - 16), 2, 2)
        p.end()


class _EmptyState(QWidget):
    """Marcador centrado para una tabla: cargando / sin datos / sin permisos."""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.setSpacing(8)
        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title = QLabel()
        f = self.title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() + 1)
        self.title.setFont(f)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sub = QLabel()
        self.sub.setWordWrap(True)
        self.sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sub.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        self.button = QPushButton()
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        for w in (self.icon, self.title, self.sub):
            lay.addWidget(w)
        lay.addSpacing(6)
        lay.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)

    def show_state(self, icon: QIcon, title: str, sub: str = "", button: str = ""):
        self.icon.setPixmap(icon.pixmap(QSize(56, 56)) if not icon.isNull() else QPixmap())
        self.title.setText(title)
        self.sub.setText(sub)
        self.sub.setVisible(bool(sub))
        self.button.setText(button)
        self.button.setVisible(bool(button))


class _TableView(QStackedWidget):
    """Tabla y marcador (cargando / vacío / sin permisos) en una pila."""

    def __init__(self, table: QTableWidget, parent=None):
        super().__init__(parent)
        self.table = table
        self.empty = _EmptyState()
        self.kind = "table"
        self.addWidget(table)
        self.addWidget(self.empty)

    def show_table(self):
        self.kind = "table"
        self.setCurrentWidget(self.table)

    def show_message(self, kind: str, icon: QIcon, title: str, sub: str = "", button: str = ""):
        self.kind = kind
        self.empty.show_state(icon, title, sub, button)
        self.setCurrentWidget(self.empty)


def _make_table(headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    return table


# ══════════════════════════════════════════════════════════════════════════════
class _ToolbarTabs(QWidget):
    """Pestañas + barra de herramientas en UNA sola franja con un único borde inferior."""

    currentChanged = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._bar_frame = QFrame()
        self._bar_frame.setObjectName("RulesToolbar")
        self._bar_frame.setFrameShape(QFrame.Shape.NoFrame)
        self._bar_lay = QHBoxLayout(self._bar_frame)
        self._bar_lay.setContentsMargins(0, 0, 0, 0)
        self._bar_lay.setSpacing(8)

        self._bar = QTabBar()
        self._bar.setDrawBase(False)
        self._bar.setExpanding(False)
        self._bar.setDocumentMode(True)
        self._bar_lay.addWidget(self._bar, 0, Qt.AlignmentFlag.AlignBottom)
        self._bar_lay.addStretch(1)
        outer.addWidget(self._bar_frame)

        self._stack = QStackedWidget()
        outer.addWidget(self._stack, 1)

        self._bar.currentChanged.connect(self._stack.setCurrentIndex)
        self._bar.currentChanged.connect(self.currentChanged)
        self._style_line()

    def _style_line(self):
        color = line_color(self.palette()).name()
        self._bar_frame.setStyleSheet(
            f"QFrame#RulesToolbar {{ border: none; border-bottom: 1px solid {color}; }}")

    def changeEvent(self, e):
        if e.type() == QEvent.Type.PaletteChange:
            self._style_line()
        super().changeEvent(e)

    def addTab(self, widget: QWidget, label: str) -> int:
        self._stack.addWidget(widget)
        return self._bar.addTab(label)

    def setCurrentIndex(self, i: int):
        self._bar.setCurrentIndex(i)

    def currentIndex(self) -> int:
        return self._bar.currentIndex()

    def setCornerWidget(self, w: QWidget, _corner=None):
        self._bar_lay.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)


# ══════════════════════════════════════════════════════════════════════════════
class FirewallPanel(QWidget):
    """Panel de UFW: escudo de estado, políticas, reglas, puertos en escucha y registro."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._syncing = False
        self._busy = False
        self._loading = False
        self._locked = False
        self._ports_busy = False
        self._log_busy = False
        self._ports_loaded = False
        self._log_loaded = False
        self._listening: list[tuple] = []
        self._ufw = is_ufw_installed()
        # Instalar ufw automáticamente solo es posible en Void (xbps-install)
        self._can_install = is_void_linux() and not self._ufw

        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.setContentsMargins(16, 12, 16, 12)

        self._auth_bar = AuthUnlockBar(self)
        lay.addWidget(self._auth_bar)
        self._auth_bar.unlocked.connect(self.load)

        self.header = _StatusHeader()
        lay.addWidget(self.header)
        self.status_switch = self.header.status_switch
        self.incoming_combo = self.header.incoming_combo
        self.outgoing_combo = self.header.outgoing_combo
        self.status_switch.toggled.connect(self._on_status_switch)
        self.incoming_combo.currentIndexChanged.connect(self._on_policy_changed)
        self.outgoing_combo.currentIndexChanged.connect(self._on_policy_changed)
        self.header.shield_clicked.connect(self._on_shield_clicked)

        self.tabs = _ToolbarTabs()
        lay.addWidget(self.tabs, 1)
        self.tabs.addTab(self._build_rules_tab(), tr("Rules"))
        self.tabs.addTab(self._build_ports_tab(), tr("Listening ports"))
        self.tabs.addTab(self._build_log_tab(), tr("Log"))
        self.tabs.addTab(self._build_options_tab(), tr("Options"))
        self.tabs.setCornerWidget(self._build_toolbar())
        self.tabs.currentChanged.connect(self._tab_changed)
        lay.addWidget(self._build_cmd_bar())

        if self._ufw:
            active, incoming, outgoing = read_local_state()      # primer pintado inmediato, sin privilegios
            self._sync_controls(active, incoming, outgoing)
            self._show_state(active, incoming, tr("Loading rules…"))
            self.rules_view.show_message("loading", self._tool_icon("view-list-details", QStyle.StandardPixmap.SP_FileDialogListView),
                                         tr("Loading rules…"))
        else:
            sub = tr("Firewall not installed offer install") if self._can_install else tr("Firewall not detected")
            self.header.set_state("unknown", tr("UFW is not installed"), sub)
            self.rules_view.show_message("missing", self._shield_icon("unknown"), tr("UFW is not installed"),
                                         tr("Enable the firewall to install it.") if self._can_install
                                         else tr("Firewall not detected"))
        self._tab_changed(0)
        self._refresh_enabled()
        self.load()

    # Construcción
    @staticmethod
    def _tool_icon(theme_name: str, fallback) -> QIcon:
        ic = cached_icon(theme_name)
        return ic if not ic.isNull() else QApplication.style().standardIcon(fallback)

    @staticmethod
    def _shield_icon(kind: str) -> QIcon:
        return QIcon(shield_pixmap(kind, 48))

    def _build_rules_tab(self) -> QWidget:
        table = _make_table(["#", tr("To"), tr("Action"), tr("Direction"), tr("From"), tr("Comment")])
        hh = table.horizontalHeader()
        for col, mode in enumerate((QHeaderView.ResizeMode.ResizeToContents, QHeaderView.ResizeMode.Stretch,
                                    QHeaderView.ResizeMode.ResizeToContents, QHeaderView.ResizeMode.ResizeToContents,
                                    QHeaderView.ResizeMode.Stretch, QHeaderView.ResizeMode.Stretch)):
            hh.setSectionResizeMode(col, mode)
        table.itemSelectionChanged.connect(self._refresh_enabled)
        table.doubleClicked.connect(lambda _i: self._start_edit_rule())
        self.rules_view = _TableView(table)
        self.rules_table = table
        self.rules_view.empty.button.clicked.connect(self._empty_button_clicked)

        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 10, 0, 0)
        lay.addWidget(self.rules_view, 1)
        return page

    def _build_ports_tab(self) -> QWidget:
        table = _make_table([tr("Protocol"), tr("Local address"), tr("Port"), tr("Process")])
        hh = table.horizontalHeader()
        for col, mode in enumerate((QHeaderView.ResizeMode.ResizeToContents, QHeaderView.ResizeMode.Stretch,
                                    QHeaderView.ResizeMode.ResizeToContents, QHeaderView.ResizeMode.Stretch)):
            hh.setSectionResizeMode(col, mode)
        table.doubleClicked.connect(lambda _i: self._rule_from_port())
        self.ports_view = _TableView(table)
        self.ports_view.empty.button.clicked.connect(self._reload_ports)
        self.ports_table = table

        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 10, 0, 0)
        lay.setSpacing(8)
        hint = QLabel(tr("Double-click a port to create a rule for it."))
        hint.setObjectName("InfoLabel")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        lay.addWidget(self.ports_view, 1)
        return page

    def _build_log_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 10, 0, 0)
        lay.setSpacing(12)

        level_row = QHBoxLayout()
        level_row.addWidget(QLabel(tr("Logging level")))
        self.log_level_combo = QComboBox()
        for lvl in _LOG_LEVELS:
            self.log_level_combo.addItem(ftr("Log level {lvl}", lvl=lvl), lvl)
        self.log_level_combo.currentIndexChanged.connect(self._apply_log_level)
        level_row.addWidget(self.log_level_combo)
        level_row.addStretch()
        lay.addLayout(level_row)

        note = QLabel(tr("Log note"))
        note.setObjectName("InfoLabel")
        note.setWordWrap(True)
        lay.addWidget(note)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log_view.setPlaceholderText(tr("No log yet"))
        lay.addWidget(self.log_view, 1)
        return page

    def _build_options_tab(self) -> QWidget:
        """Opciones avanzadas: IPv6, reenvío, protecciones de red y mantenimiento."""
        self._opt_syncing = False
        self._opts: dict = {}
        self.options_host = QWidget()
        col = QVBoxLayout(self.options_host)
        col.setContentsMargins(0, 6, 8, 12)
        col.setSpacing(6)

        def heading(text: str) -> QLabel:
            label = muted_label(text)
            label.setContentsMargins(6, 10, 0, 0)
            return label

        def switch(slot) -> ToggleSwitch:
            sw = ToggleSwitch()
            sw.clicked.connect(slot)          # solo clics de la persona, no los cambios al sincronizar
            return sw

        col.addWidget(heading(tr("Protocols")))
        group = SettingsGroup()
        self.opt_ipv6 = switch(self._on_ipv6)
        group.add_row(SettingsRow(tr("IPv6"), tr("Apply the rules to IPv6 traffic too. When off, IPv6 traffic is blocked. "
                                                 "The firewall restarts to apply the change."),
                                  trailing=self.opt_ipv6))
        self.opt_ping = switch(self._on_ping)
        group.add_row(SettingsRow(tr("Respond to ping (ICMP echo)"),
                                  tr("When off, other computers get no reply to ping, which makes this one "
                                     "less visible. It does not block other traffic."),
                                  trailing=self.opt_ping))
        col.addWidget(group)

        self.opt_sysctl: dict[str, ToggleSwitch] = {}

        def add_sysctl_group(name: str):
            grp = SettingsGroup()
            for oid, g, title, desc, _keys, _on, _off in _SYSCTL_OPTIONS:
                if g != name:
                    continue
                sw = switch(lambda checked, o=oid: self._on_sysctl(o, checked))
                self.opt_sysctl[oid] = sw
                grp.add_row(SettingsRow(tr(title), tr(desc), trailing=sw))
            return grp

        col.addWidget(heading(tr("Forwarding")))
        group = add_sysctl_group("routing")
        self.opt_forward_policy = QComboBox()
        for label, key in ((tr("Deny"), "deny"), (tr("Allow"), "allow"), (tr("Reject"), "reject")):
            self.opt_forward_policy.addItem(label, key)
        self.opt_forward_policy.currentIndexChanged.connect(self._on_forward_policy)
        group.add_row(SettingsRow(tr("Default forward policy"),
                                  tr("What to do with traffic routed through this computer."),
                                  trailing=self.opt_forward_policy))
        col.addWidget(group)

        col.addWidget(heading(tr("Network protection")))
        col.addWidget(add_sysctl_group("protect"))
        note = muted_label(tr("These options are saved in /etc/ufw/sysctl.conf and /etc/default/ufw, "
                              "and are applied each time the firewall starts."))
        note.setContentsMargins(6, 4, 0, 0)
        col.addWidget(note)

        col.addWidget(heading(tr("Maintenance")))
        group = SettingsGroup()
        for title, sub, slot in (
                (tr("Reload firewall rules"), tr("Applies the saved rules again."),
                 lambda: self._run_and_apply([["reload"]], tr("Firewall reloaded"))),
                (tr("Export rules…"), tr("Saves your rules as a script you can run to restore them."),
                 self._export_rules),
                (tr("Reset firewall") + "…", tr("Deletes every rule and turns the firewall off."),
                 self._reset_firewall)):
            row = group.add_row(SettingsRow(title, sub, clickable=True))
            row.clicked.connect(slot)
        col.addWidget(group)
        col.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.options_host)
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.addWidget(scroll)
        return page

    def _apply_options(self, raw: str, verbose: str = ""):
        """Sincroniza los interruptores con lo que hay realmente en los ficheros de ufw."""
        opts = _parse_options(raw)
        routed = _parse_routed_default(verbose)
        self._opts = opts
        self._opt_syncing = True
        # Sin decidir y con el cortafuegos apagado, al activarlo IPv6 quedará desactivado: se muestra así.
        ipv6 = opts["ipv6"] and (opts["ipv6_set"] or _parse_active(verbose))
        for sw, value in ((self.opt_ipv6, ipv6), (self.opt_ping, opts["ping"])):
            sw.setChecked(bool(value))
        for oid, sw in self.opt_sysctl.items():
            sw.setChecked(bool(opts["sysctl"].get(oid)))
        policy = routed or opts["forward_policy"] or "deny"
        self.opt_forward_policy.setCurrentIndex(max(self.opt_forward_policy.findData(policy), 0))
        self._opt_syncing = False

    def _on_ipv6(self, checked: bool):
        cmds = [["--force", "disable"], ["--force", "enable"]] if self.status_switch.isChecked() else []
        self._run_and_apply(cmds, tr("IPv6 enabled") if checked else tr("IPv6 disabled"),
                            pre=_ipv6_snippet(checked))

    def _on_ping(self, checked: bool):
        self._run_and_apply([["reload"]], tr("Ping replies enabled") if checked else tr("Ping replies disabled"),
                            pre=_ping_snippet(checked))

    def _on_sysctl(self, oid: str, checked: bool):
        _id, _grp, _t, _d, keys, on, off = next(o for o in _SYSCTL_OPTIONS if o[0] == oid)
        self._run_and_apply([], tr("Option applied"), pre=_sysctl_snippet(keys, on if checked else off))

    def _on_forward_policy(self, _idx: int = -1):
        if self._opt_syncing:
            return
        self._run_and_apply([["default", self.opt_forward_policy.currentData(), "routed"]],
                            tr("Firewall policies applied"))

    def _export_rules(self):
        path, _ = QFileDialog.getSaveFileName(self, tr("Export rules…"), "ufw-rules.sh",
                                              "Shell script (*.sh);;*")
        if not path:
            return

        def job():
            try:
                return ("ok", run_privileged_shell("ufw show added"))
            except AuthRejected as e:
                return ("auth", e)
            except Exception as e:
                return ("err", e)

        def done(result):
            if not result or result[0] != "ok":
                if result:
                    report_privileged_error(self, result[1])
                return
            cmds = [ln.strip() for ln in result[1].splitlines() if ln.strip().startswith("ufw ")]
            if not cmds:
                MsgBox.info(self, tr("Export rules…"), tr("No rules to export."))
                return
            try:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write("#!/bin/sh\n# Rules exported from Kontrol. Run as root to restore them.\n"
                             + "\n".join(cmds) + "\n")
                os.chmod(path, 0o755)
            except OSError as e:
                MsgBox.error(self, tr("Error"), str(e))
                return
            self._notify(tr("Rules exported to {path}").format(path=path))

        run_async(job, done)

    def _build_toolbar(self) -> QWidget:
        self.toolbar = QWidget()
        tools = QHBoxLayout(self.toolbar)
        tools.setContentsMargins(0, 4, 0, 6)
        tools.setSpacing(8)

        def tool(icon, tip, slot) -> QToolButton:
            b = QToolButton()
            b.setIcon(icon)
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedSize(28, 28)
            b.setIconSize(QSize(16, 16))
            b.clicked.connect(slot)
            tools.addWidget(b)
            return b

        S = QStyle.StandardPixmap
        self.add_rule_btn = tool(self._tool_icon("list-add", S.SP_FileIcon), tr("Add rule"),
                                 lambda: self._open_rule_dialog())
        self.edit_rule_btn = tool(self._tool_icon("document-edit", S.SP_FileDialogDetailedView),
                                  tr("Edit rule"), self._start_edit_rule)
        self.delete_rule_btn = tool(self._tool_icon("list-remove", S.SP_TrashIcon),
                                    tr("Delete selected rule"), self._delete_selected_rule)
        self.reload_btn = tool(self._tool_icon("view-refresh", S.SP_BrowserReload), tr("Reload"),
                               self._reload_current)

        self.more_btn = QToolButton()
        self.more_btn.setText("⋯")
        self.more_btn.setToolTip(tr("More actions"))
        self.more_btn.setAccessibleName(tr("More actions"))
        self.more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_btn.setFixedSize(28, 28)
        self.more_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.more_btn)
        menu.addAction(tr("Reload firewall rules"),
                       lambda: self._run_and_apply([["reload"]], tr("Firewall reloaded")))
        menu.addAction(tr("Reset firewall") + "…", self._reset_firewall)
        menu.addSeparator()
        self.act_cmd = QAction(tr("Command bar"), self)
        self.act_cmd.setCheckable(True)
        self.act_cmd.setShortcut(QKeySequence("Ctrl+K"))
        self.act_cmd.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.act_cmd.toggled.connect(self._toggle_cmd_bar)
        self.addAction(self.act_cmd)
        menu.addAction(self.act_cmd)
        self.more_btn.setMenu(menu)
        tools.addWidget(self.more_btn)
        return self.toolbar

    def _build_cmd_bar(self) -> QWidget:
        self.cmd_bar = QWidget()
        row = QHBoxLayout(self.cmd_bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText(tr("UFW command (e.g. allow 22/tcp)"))
        self.cmd_input.returnPressed.connect(self._run_command)
        self.cmd_run = QPushButton(tr("Run"))
        self.cmd_run.clicked.connect(self._run_command)
        row.addWidget(self.cmd_input, 1)
        row.addWidget(self.cmd_run)
        self.cmd_bar.setVisible(False)
        return self.cmd_bar

    # Estado visible
    def _show_state(self, active: bool | None, incoming: str, sub: str | None = None):
        kind = protection_kind(active, incoming)
        if active is None:
            title = tr("Firewall status unknown")
        else:
            title = tr("Firewall active") if active else tr("Firewall inactive")
        text = {"ok": tr("Alert protected"), "warn": tr("Alert partial"),
                "off": tr("Alert unprotected")}.get(kind, "")
        tip = ""
        if active is not None and self._ufw:
            hint = tr("Click to turn the firewall off") if active else tr("Click to turn the firewall on")
            tip = f"{text}\n{hint}"
        self.header.set_state(kind, title, sub if sub is not None else text, tip)

    def _sync_controls(self, active: bool | None, incoming: str, outgoing: str):
        self._syncing = True
        self.status_switch.setChecked(bool(active))
        self.incoming_combo.setCurrentIndex(max(self.incoming_combo.findData(incoming), 0))
        self.outgoing_combo.setCurrentIndex(max(self.outgoing_combo.findData(outgoing), 0))
        self._syncing = False

    def _refresh_enabled(self):
        live = self._ufw and not self._locked
        free = not self._busy
        can_toggle = free and (live or self._can_install)
        self.status_switch.setEnabled(can_toggle)
        self.header.shield.setEnabled(can_toggle)
        has_sel = self.rules_table.currentRow() >= 0
        on_rules = self.tabs.currentIndex() == 0
        for w in (self.incoming_combo, self.outgoing_combo, self.add_rule_btn, self.more_btn,
                  self.log_level_combo, self.cmd_bar, self.options_host):
            w.setEnabled(live and free)
        self.edit_rule_btn.setEnabled(live and free and on_rules and has_sel)
        self.delete_rule_btn.setEnabled(live and free and on_rules and has_sel)
        self.reload_btn.setEnabled(live and free)

    def _set_busy(self, busy: bool):
        self._busy = busy
        self.setCursor(Qt.CursorShape.BusyCursor if busy else Qt.CursorShape.ArrowCursor)
        sb = self._status_bar()
        if busy and sb:
            sb.showMessage(tr("Working…"))
        self._refresh_enabled()

    def _status_bar(self):
        w = self.window()
        return w.statusBar() if hasattr(w, "statusBar") else None

    def _notify(self, message: str):
        sb = self._status_bar()
        if sb and message:
            sb.showMessage(message)

    # Pestañas
    def _tab_changed(self, index: int):
        for b in (self.add_rule_btn, self.edit_rule_btn, self.delete_rule_btn):
            b.setVisible(index == 0)
        if index == 1 and not self._ports_loaded:
            self._reload_ports()
        elif index == 2 and not self._log_loaded:
            self._reload_log()
        self._refresh_enabled()

    def _reload_current(self):
        {0: self.load, 1: self._reload_ports, 2: self._reload_log, 3: self.load}[self.tabs.currentIndex()]()

    def _empty_button_clicked(self):
        if self.rules_view.kind == "empty":
            self._open_rule_dialog()
        elif self.rules_view.kind == "locked":
            self.load()

    # Carga y aplicación del estado
    def load(self):
        """Releer estado y reglas con una sola invocación privilegiada."""
        if not self._ufw or self._loading or self._busy:
            return
        self._loading = True
        if self.rules_view.kind != "table":
            self.rules_view.show_message("loading", self._tool_icon("view-list-details",
                                         QStyle.StandardPixmap.SP_FileDialogListView), tr("Loading rules…"))
        run_async(self._status_worker, self._loaded)

    @staticmethod
    def _status_worker():
        try:
            return ("ok", *_run_ufw([]))
        except AuthRejected as e:
            return ("auth", e)
        except Exception as e:
            return ("err", RuntimeError(_explain_ufw_error(str(e))))

    def _loaded(self, result):
        self._loading = False
        if not result:
            return
        kind = result[0]
        if kind == "auth":
            self._locked = True
            self._show_state(None, "deny", tr("Read-only: not authenticated. Unlock to view and change the firewall."))
            self.rules_view.show_message("locked", self._shield_icon("unknown"), tr("Not authenticated"),
                                         tr("Rules cannot be read without administrator permissions."), tr("Unlock"))
            self._auth_bar.show_bar()
        elif kind == "err":
            self._show_state(None, "deny", str(result[1]))
            self.rules_view.show_message("locked", self._shield_icon("off"), tr("Error"), str(result[1]), tr("Reload"))
        else:
            self._locked = False
            self._apply_status(result[1])
            self._apply_rules(result[2])
            self._apply_options(result[3], result[1])
            if not self._ports_loaded:
                self._reload_ports()          # prepara en segundo plano la lista de aplicaciones
        self._refresh_enabled()

    def _apply_status(self, verbose: str):
        has_status = re.search(r"^Status:", verbose, re.MULTILINE) is not None
        active = _parse_active(verbose) if has_status else read_local_state()[0]
        incoming, outgoing = _parse_defaults(verbose)
        self._sync_controls(active, incoming, outgoing)
        self._syncing = True
        self.log_level_combo.setCurrentIndex(max(self.log_level_combo.findData(_parse_log_level(verbose)), 0))
        self._syncing = False
        self._show_state(active, incoming)

    def _apply_rules(self, numbered: str):
        rules = _parse_rules_ext(numbered)
        dir_names = {"IN": tr("Incoming"), "OUT": tr("Outgoing"), "FWD": tr("Forward")}
        act_names = {"ALLOW": tr("Allow"), "DENY": tr("Deny"), "REJECT": tr("Reject"), "LIMIT": tr("Limit")}
        colors = {"ALLOW": STATUS_OK, "DENY": STATUS_ERROR, "REJECT": STATUS_WARN, "LIMIT": STATUS_WARN}
        table = self.rules_table
        table.setUpdatesEnabled(False)
        table.clearSelection()
        table.setRowCount(len(rules))
        for row, r in enumerate(rules):
            num = QTableWidgetItem(r["number"])
            num.setForeground(QColor(STATUS_MUTED))
            table.setItem(row, 0, num)
            to_item = QTableWidgetItem(r["to"])
            to_item.setData(Qt.ItemDataRole.UserRole, r["number"])
            to_item.setData(Qt.ItemDataRole.UserRole + 1, r)
            table.setItem(row, 1, to_item)
            up = r["action"].upper()
            action = QTableWidgetItem(act_names.get(up, r["action"]))
            if up in colors:
                action.setForeground(QColor(colors[up]))
                action.setIcon(_dot_icon(colors[up]))
            table.setItem(row, 2, action)
            table.setItem(row, 3, QTableWidgetItem(dir_names.get(r["direction"], r["direction"])))
            table.setItem(row, 4, QTableWidgetItem(r["source"]))
            table.setItem(row, 5, QTableWidgetItem(r["comment"]))
        table.setUpdatesEnabled(True)
        if rules:
            self.rules_view.show_table()
        else:
            self.rules_view.show_message(
                "empty", self._shield_icon("ok"), tr("No rules configured"),
                tr("Add a rule to allow or block specific traffic."), tr("Add first rule"))

    # Acciones privilegiadas (asíncronas: la interfaz no se bloquea)
    def _run_and_apply(self, action_cmds: list[list[str]], ok_message: str = "", pre: str = "",
                       after=None):
        if self._busy:
            return
        self._set_busy(True)
        run_async(lambda: self._action_worker(action_cmds, pre),
                  lambda res: self._applied(res, ok_message, after))

    @staticmethod
    def _action_worker(action_cmds, pre):
        try:
            return ("ok", *_run_ufw(action_cmds, pre=pre))
        except AuthRejected as e:
            return ("auth", e)
        except Exception as e:
            return ("err", RuntimeError(_explain_ufw_error(str(e))))

    def _applied(self, result, ok_message: str, after):
        self._set_busy(False)
        if not result:
            return
        kind = result[0]
        if kind == "ok":
            self._locked = False
            self._apply_status(result[1])
            self._apply_rules(result[2])
            self._apply_options(result[3], result[1])
            self._refresh_enabled()
            self._notify(ok_message)
            if after:
                after()
            return
        report_privileged_error(self, result[1])
        self.load()                      # resincroniza los controles con el estado real

    def _on_shield_clicked(self):
        if self.status_switch.isEnabled():
            self.status_switch.click()

    def _on_status_switch(self, checked: bool):
        if self._syncing:
            return
        if checked:
            self._enable_firewall()
        else:
            self._disable_firewall()

    def _revert_switch(self, value: bool):
        self._syncing = True
        self.status_switch.setChecked(value)
        self._syncing = False

    def _enable_firewall(self):
        needs_install = not self._ufw
        if needs_install and not self._can_install:
            self._revert_switch(False)
            return
        title = tr("Install and enable firewall title") if needs_install else tr("Enable firewall title")
        body = tr("Install and enable firewall body") if needs_install else tr("Enable firewall body")
        if not MsgBox.confirm(self, title, body):
            self._revert_switch(False)
            return
        pre_parts = []
        if needs_install:
            pre_parts.append(_install_ufw_snippet())
        pre_parts.append(_ipv6_default_snippet())
        if is_runit_system():
            pre_parts.append(_RUNIT_ENABLE_SNIPPET)

        def installed():
            if needs_install and is_ufw_installed():
                self._ufw = True
                self._can_install = False
                self._refresh_enabled()

        self._run_and_apply([["--force", "enable"]], pre=" && ".join(pre_parts), after=installed)

    def _disable_firewall(self):
        if not MsgBox.confirm(self, tr("Disable firewall title"), tr("Disable firewall body")):
            self._revert_switch(True)
            return
        self._run_and_apply([["--force", "disable"]])

    def _on_policy_changed(self, _idx: int = -1):
        if self._syncing:
            return
        self._run_and_apply(
            [["default", self.incoming_combo.currentData(), "incoming"],
             ["default", self.outgoing_combo.currentData(), "outgoing"]],
            tr("Firewall policies applied"))

    def _reset_firewall(self):
        if MsgBox.confirm(self, tr("Reset firewall"),
                          tr("All rules will be deleted and the firewall will be turned off. Continue?")):
            self._run_and_apply([["--force", "reset"]], tr("Firewall reset"))

    # Reglas
    def _open_rule_dialog(self, editing_number: str | None = None, initial: dict | None = None):
        apps = [] if editing_number is not None else self._app_choices()
        dialog = RuleDialog(self, initial=initial, editing=editing_number is not None, apps=apps)
        if dialog.exec() != RuleDialog.DialogCode.Accepted:
            return
        cmds = dialog.build_commands()
        if editing_number is not None:
            self._run_and_apply([["--force", "delete", str(editing_number)], *cmds], tr("Rule updated"))
        else:
            self._run_and_apply(cmds, tr("Rule added"))

    def _app_choices(self) -> list[dict]:
        """Perfiles de UFW más las aplicaciones que ahora mismo escuchan en la red."""
        profiles = _ufw_app_profiles()
        known = {a["name"].lower() for a in profiles}
        return profiles + [a for a in _process_apps(self._listening) if a["name"].lower() not in known]

    def _start_edit_rule(self):
        row = self.rules_table.currentRow()
        if row < 0:
            return
        item = self.rules_table.item(row, 1)
        r = item.data(Qt.ItemDataRole.UserRole + 1) or {}
        fields = _decompose_rule(r.get("to", item.text()), r.get("action", ""), r.get("source", ""))
        fields["direction"] = "out" if r.get("direction") == "OUT" else "in"
        fields["comment"] = r.get("comment", "")
        self._open_rule_dialog(editing_number=item.data(Qt.ItemDataRole.UserRole), initial=fields)

    def _delete_selected_rule(self):
        row = self.rules_table.currentRow()
        if row < 0:
            return
        item = self.rules_table.item(row, 1)
        if not MsgBox.confirm(self, tr("Delete rule title"), tr("Delete rule body").format(rule=item.text())):
            return
        self._run_and_apply([["--force", "delete", str(item.data(Qt.ItemDataRole.UserRole))]],
                            tr("Rule deleted"))

    def _rule_from_port(self):
        row = self.ports_table.currentRow()
        if row < 0 or self._locked or not self._ufw:
            return
        proto = self.ports_table.item(row, 0).text()
        port = self.ports_table.item(row, 2).text()
        self._open_rule_dialog(initial={"action": "allow", "direction": "in", "proto": proto, "port": port})

    # Barra de comandos
    def _toggle_cmd_bar(self, visible: bool):
        self.cmd_bar.setVisible(visible)
        if visible:
            self.cmd_input.setFocus()

    def _run_command(self):
        text = self.cmd_input.text().strip()
        if not text:
            return
        try:
            parts = shlex.split(text)
        except ValueError as e:
            MsgBox.warn(self, tr("Error"), str(e))
            return
        if parts and parts[0] == "ufw":
            parts = parts[1:]
        if not parts:
            return
        self.cmd_input.clear()
        self._run_and_apply([["--force", *parts]], tr("Command executed"))

    # Puertos en escucha
    def _reload_ports(self):
        if self._ports_busy or not self._ufw or self._locked:
            return
        self._ports_busy = True
        self._ports_loaded = True
        self.ports_view.show_message("loading", self._tool_icon("view-list-details",
                                     QStyle.StandardPixmap.SP_FileDialogListView), tr("Loading…"))
        run_async(self._ports_worker, self._ports_done)

    @staticmethod
    def _ports_worker():
        try:
            return ("ok", _fetch_ports())
        except AuthRejected as e:
            return ("auth", e)
        except Exception as e:
            return ("err", e)

    def _ports_done(self, result):
        self._ports_busy = False
        if not result:
            return
        if result[0] != "ok":
            self._ports_loaded = False
            if result[0] == "auth":
                report_privileged_error(self, result[1])
            self.ports_view.show_message("error", self._shield_icon("unknown"), tr("Error"),
                                         str(result[1]), tr("Reload"))
            return
        rows = _parse_ports(result[1])
        self._listening = rows
        table = self.ports_table
        table.setUpdatesEnabled(False)
        table.setRowCount(len(rows))
        for r, (proto, addr, port, procs) in enumerate(rows):
            for c, value in enumerate((proto, addr, str(port), procs)):
                table.setItem(r, c, QTableWidgetItem(value))
        table.setUpdatesEnabled(True)
        if rows:
            self.ports_view.show_table()
        else:
            self.ports_view.show_message("empty", self._shield_icon("ok"), tr("No listening ports found"))

    # Registro
    def _apply_log_level(self, _idx: int = -1):
        if self._syncing or self._busy:
            return
        level = self.log_level_combo.currentData()
        self._set_busy(True)
        run_async(lambda: self._level_worker(level), self._level_done)

    @staticmethod
    def _level_worker(level):
        try:
            _set_log_level(level)
            return ("ok",)
        except Exception as e:
            return ("err", e)

    def _level_done(self, result):
        self._set_busy(False)
        if result and result[0] == "ok":
            self._notify(tr("Log level applied"))
            self._reload_log()
        elif result:
            report_privileged_error(self, result[1])
            self.load()

    def _reload_log(self):
        if self._log_busy or not self._ufw or self._locked:
            return
        self._log_busy = True
        self._log_loaded = True
        run_async(self._log_worker, self._log_done)

    @staticmethod
    def _log_worker():
        try:
            return ("ok", _fetch_log())
        except AuthRejected as e:
            return ("auth", e)
        except Exception as e:
            return ("err", e)

    def _log_done(self, result):
        self._log_busy = False
        if not result:
            return
        if result[0] != "ok":
            self._log_loaded = False
            report_privileged_error(self, result[1])
            return
        content = result[1]
        if "__KC_NO_LOG__" in content or not content.strip():
            self.log_view.setPlainText(tr("No log found"))
        else:
            self.log_view.setPlainText(content)
            bar = self.log_view.verticalScrollBar()
            bar.setValue(bar.maximum())
