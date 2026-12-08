"""panels/portals_panel.py — Configuración de portales XDG"""
import os
import configparser
from collections import defaultdict

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QMessageBox, QComboBox,
)
from PySide6.QtCore import QStandardPaths
from core.translations import tr
from core.widgets      import (
    AuthUnlockBar, report_privileged_error, RowCard, RowList, row_text,
)
from core.theme import GroupBox

PORTAL_DIRS = [
    "/usr/share/xdg-desktop-portal/portals",
    "/usr/local/share/xdg-desktop-portal/portals",
    os.path.expanduser("~/.local/share/xdg-desktop-portal/portals"),
]

IFACE_NAMES = {
    "org.freedesktop.portal.FileChooser":     tr("File chooser"),
    "org.freedesktop.portal.OpenURI":         tr("Open URI / links"),
    "org.freedesktop.portal.Print":           tr("Printing"),
    "org.freedesktop.portal.Screenshot":      tr("Screenshot"),
    "org.freedesktop.portal.Background":      tr("Background execution"),
    "org.freedesktop.portal.RemoteDesktop":   tr("Remote desktop"),
    "org.freedesktop.portal.Inhibit":         tr("Inhibit suspend"),
    "org.freedesktop.portal.Notification":    tr("Notifications"),
    "org.freedesktop.portal.Settings":        tr("System settings"),
    "org.freedesktop.portal.Account":         tr("Account info"),
    "org.freedesktop.portal.Email":           tr("Email"),
    "org.freedesktop.portal.DynamicLauncher": tr("Dynamic launcher"),
    "org.freedesktop.portal.Camera":          tr("Camera"),
    "org.freedesktop.portal.Location":        tr("Location / GPS"),
    "org.freedesktop.portal.GlobalShortcuts": tr("Global shortcuts"),
    "org.freedesktop.portal.Secret":          tr("Secret store"),
    "org.freedesktop.portal.Wallpaper":       tr("Wallpaper"),
    "org.freedesktop.portal.Clipboard":       tr("Clipboard"),
    "org.freedesktop.portal.InputCapture":    tr("Input capture"),
}

_BY_SUFFIX = {k.rsplit('.', 1)[1]: v for k, v in IFACE_NAMES.items()}


def friendly_name(iface: str) -> str:
    suffix = iface.rsplit('.', 1)[-1]
    return IFACE_NAMES.get(iface) or _BY_SUFFIX.get(suffix) or suffix


CONF_DIR  = os.path.join(
    QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ConfigLocation),
    'xdg-desktop-portal')
CONF_FILE = os.path.join(CONF_DIR, 'portals.conf')

_IMPL = "org.freedesktop.impl.portal."
_FRONT = "org.freedesktop.portal."


def _to_impl(iface: str) -> str:
    """xdg-desktop-portal lee en portals.conf los nombres *impl* de interfaz."""
    return _IMPL + iface[len(_FRONT):] if iface.startswith(_FRONT) else iface


def _to_front(key: str) -> str:
    return _FRONT + key[len(_IMPL):] if key.startswith(_IMPL) else key


def _override_files() -> list[str]:
    """`<ESCRITORIO>-portals.conf` del usuario: tienen prioridad sobre portals.conf."""
    out = []
    for de in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":"):
        de = de.strip()
        if not de:
            continue
        for name in (de, de.lower()):
            p = os.path.join(CONF_DIR, f"{name}-portals.conf")
            if os.path.exists(p) and p not in out:
                out.append(p)
    return out


def _new_parser() -> configparser.ConfigParser:
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    cfg.optionxform = str          # las claves distinguen mayúsculas/minúsculas
    return cfg


def scan_portals():
    info:  dict = {}
    iface: dict = defaultdict(list)
    for d in PORTAL_DIRS:
        if not os.path.isdir(d):
            continue
        for fname in sorted(os.listdir(d)):
            if not fname.endswith('.portal'):
                continue
            name = fname[:-7]
            try:
                cfg = configparser.ConfigParser(interpolation=None, strict=False)
                cfg.read(os.path.join(d, fname))
                sec = next((s for s in cfg.sections() if s.lower() == 'portal'), None)
                if not sec:
                    continue
                ifaces  = [i.strip() for i in cfg.get(sec, 'Interfaces', fallback='').split(';') if i.strip()]
                use_in  = [u.strip() for u in cfg.get(sec, 'UseIn',       fallback='').split(';') if u.strip()]
                dbus    = cfg.get(sec, 'DBusName', fallback='')
                if name not in info:
                    info[name] = {'interfaces': ifaces, 'use_in': use_in, 'dbus': dbus}
                    for i in ifaces:
                        iface[i].append(name)
            except Exception:
                pass
    return info, iface


class _PortalRow(RowCard):
    def __init__(self, iface: str, tip: str, portal: str, make_combo, on_change, parent=None):
        super().__init__(parent)
        self._iface = iface
        self._make_combo = make_combo
        self._on_change = on_change
        self._combo = None
        self.setToolTip(tip)

        lay = self.layout()
        lay.addLayout(row_text(friendly_name(iface), iface), 1)
        self._value = QLabel()
        self._btn = QPushButton(tr("Change"))
        self._btn.setObjectName("SecBtn")
        self._btn.clicked.connect(self._edit)
        lay.addWidget(self._value)
        lay.addWidget(self._btn)
        self.set_portal(portal)

    def set_portal(self, portal: str):
        self._portal = portal
        self._value.setText(portal or tr("System default"))
        if self._combo is not None:
            idx = self._combo.findData(portal)
            if idx >= 0:
                self._combo.blockSignals(True)
                self._combo.setCurrentIndex(idx)
                self._combo.blockSignals(False)

    def _edit(self):
        self._combo = self._make_combo(self._portal)
        self._combo.currentIndexChanged.connect(self._combo_changed)
        lay = self.layout()
        lay.insertWidget(lay.indexOf(self._value), self._combo)
        self._value.hide()
        self._btn.hide()
        self._combo.showPopup()

    def _combo_changed(self):
        portal = self._combo.currentData() or ""
        self._portal = portal
        self._value.setText(portal or tr("System default"))
        self._on_change(self._iface, portal)


class PortalsPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.portals_info, self.iface_portals = scan_portals()
        self.portal_names  = sorted(self.portals_info)
        self.all_ifaces    = sorted(set(self.iface_portals) | set(IFACE_NAMES))
        self._prefs: dict[str, str] = {}
        self._rows: dict[str, _PortalRow] = {}

        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.setContentsMargins(12, 12, 12, 12)

        self._auth_bar = AuthUnlockBar(self)
        lay.addWidget(self._auth_bar)
        self._auth_bar.unlocked.connect(self.load)

        info = QLabel(tr("XDG portal info").format(file=CONF_FILE))
        info.setObjectName("InfoLabel"); info.setWordWrap(True)
        lay.addWidget(info)

        if not self.portal_names:
            w = QLabel(tr("No portals found"))
            w.setObjectName("WarnLabel"); w.setWordWrap(True)
            lay.addWidget(w)

        grp = GroupBox(tr("Global default portal"))
        gl = QHBoxLayout(grp)
        gl.addWidget(QLabel(tr("Default:")))
        self.global_combo = self._make_combo()
        apply_all = QPushButton(tr("Apply to all"))
        apply_all.setObjectName("SecBtn")
        apply_all.clicked.connect(self._apply_all)
        gl.addWidget(self.global_combo, 1)
        gl.addWidget(apply_all)
        lay.addWidget(grp)

        self.list = RowList()
        lay.addWidget(self.list, 1)

        btns = QHBoxLayout()
        rscan      = QPushButton(tr("Rescan"));  rscan.setObjectName("SecBtn");      rscan.clicked.connect(self._rescan)
        reload_btn = QPushButton(tr("Reload"));  reload_btn.setObjectName("SecBtn"); reload_btn.clicked.connect(self.load)
        btns.addWidget(rscan); btns.addStretch(); btns.addWidget(reload_btn)
        lay.addLayout(btns)

        self.load()

    def _make_combo(self, current=""):
        c = QComboBox()
        c.addItem(tr("System default"), "")
        for n in self.portal_names:
            c.addItem(n, n)
        if current and current not in self.portal_names:
            c.addItem(tr("Not installed portal").format(name=current), current)
        if current:
            idx = c.findData(current)
            if idx >= 0: c.setCurrentIndex(idx)
        return c

    def _set_pref(self, iface: str, portal: str):
        if portal:
            self._prefs[iface] = portal
        else:
            self._prefs.pop(iface, None)

    def load(self):
        cfg = _new_parser()
        cfg.read([CONF_FILE] + _override_files(), encoding='utf-8')
        self._prefs = {}
        global_def = ""
        if cfg.has_section('preferred'):
            for k, v in cfg.items('preferred'):
                if k.lower() == 'default':
                    global_def = v
                else:
                    k = _to_front(k)
                    canon = next((i for i in self.all_ifaces if i.lower() == k.lower()), k)
                    self._prefs[canon] = v
        if not global_def:
            self.global_combo.setCurrentIndex(0)
        if global_def:
            idx = self.global_combo.findData(global_def)
            if idx < 0:
                self.global_combo.addItem(tr("Not installed portal").format(name=global_def), global_def)
                idx = self.global_combo.count() - 1
            self.global_combo.setCurrentIndex(idx)

        self.list.clear()
        self._rows = {}
        for iface in self.all_ifaces:
            sup = self.iface_portals.get(iface, [])
            tip = friendly_name(iface) + (
                "\n" + tr("Supported by").format(names=", ".join(sup)) if sup else "")
            row = _PortalRow(iface, tip, self._prefs.get(iface, ""),
                             self._make_combo, self._set_pref)
            self._rows[iface] = row
            self.list.add(row)

    def _apply_all(self):
        portal = self.global_combo.currentData()
        if not portal: return
        for iface, row in self._rows.items():
            self._set_pref(iface, portal)
            row.set_portal(portal)

    def save(self):
        prefs = {}
        gp = self.global_combo.currentData()
        if gp: prefs['default'] = gp
        for iface, portal in self._prefs.items():
            prefs[_to_impl(iface)] = portal
        os.makedirs(CONF_DIR, exist_ok=True)
        try:
            # portals.conf + los <ESCRITORIO>-portals.conf existentes (que mandan).
            for path in [CONF_FILE] + _override_files():
                cfg = _new_parser()
                cfg.read(path, encoding='utf-8')
                cfg['preferred'] = prefs      # reemplaza solo la sección gestionada
                with open(path, 'w', encoding='utf-8') as f:
                    f.write("# XDG Portals — Kontrol\n")
                    cfg.write(f)
            QMessageBox.information(self, tr("Saved"), tr("Portal conf saved").format(file=CONF_FILE))
        except Exception as e:
            report_privileged_error(self, e)

    def _rescan(self):
        self.portals_info, self.iface_portals = scan_portals()
        self.portal_names = sorted(self.portals_info)
        self.all_ifaces   = sorted(set(self.iface_portals) | set(IFACE_NAMES))
        self.global_combo.clear()
        self.global_combo.addItem(tr("System default"), "")
        for n in self.portal_names: self.global_combo.addItem(n, n)
        self.load()
        QMessageBox.information(self, tr("Rescan"),
            tr("Rescan result").format(p=len(self.portal_names), i=len(self.all_ifaces)))
