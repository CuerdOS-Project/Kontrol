"""panels/qt_gtk_panel.py — Variables de entorno Qt/GTK con preajustes por escritorio"""
import os
import re
import shlex
import subprocess
import shutil
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox,
    QComboBox, QFormLayout, QToolButton, QCheckBox, QScrollArea, QFrame,
    QSizePolicy,
)
from PySide6.QtCore import Qt, QStandardPaths, QRectF, QSize
from PySide6.QtGui import QKeySequence, QPainter, QPalette, QShortcut
from core import oomox, theme_preview
from core.translations import tr
from core.widgets      import AuthUnlockBar, report_privileged_error, animate_reveal
from core.theme import Frame, blend
from core.primary_button import PrimaryButton
from core.toast import show_toast
from core.paths import data_file

DE_PRESETS = {
    tr("CuerdOS Pigment (default)"): [
        ("QT_QPA_PLATFORM",      "wayland;xcb"),
        ("QT_QPA_PLATFORMTHEME", "qt6ct"),
        ("QT_STYLE_OVERRIDE",    "oomox"),
        ("GTK_THEME",            "CuerdOS-Viridian"),
    ],
    tr("KDE Plasma"): [
        (tr("QT_QPA_PLATFORM"),      "wayland;xcb"),
        (tr("QT_QPA_PLATFORMTHEME"), "kde"),
        (tr("GTK_THEME"),            tr("Breeze")),
        (tr("XDG_CURRENT_DESKTOP"),  "KDE"),
    ],
    tr("GNOME"): [
        (tr("QT_QPA_PLATFORM"),      "wayland;xcb"),
        (tr("QT_QPA_PLATFORMTHEME"), "gnome"),
        (tr("QT_STYLE_OVERRIDE"),    "adwaita"),
        (tr("GTK_THEME"),            tr("Adwaita")),
        (tr("XDG_CURRENT_DESKTOP"),  tr("GNOME")),
    ],
    tr("Sway / wlroots"): [
        (tr("QT_QPA_PLATFORM"),      "wayland;xcb"),
        (tr("QT_STYLE_OVERRIDE"),    "kvantum"),
        (tr("GTK_THEME"),            tr("Adwaita:dark")),
        (tr("XDG_CURRENT_DESKTOP"),  "sway"),
        (tr("WAYLAND_DISPLAY"),      "wayland-1"),
        (tr("QT_WAYLAND_DISABLE_WINDOWDECORATION"), "1"),
    ],
    tr("Hyprland"): [
        (tr("QT_QPA_PLATFORM"),      "wayland;xcb"),
        (tr("QT_QPA_PLATFORMTHEME"), "qt5ct"),
        (tr("QT_STYLE_OVERRIDE"),    "kvantum"),
        (tr("GTK_THEME"),            tr("Adwaita:dark")),
        (tr("XDG_CURRENT_DESKTOP"),  tr("Hyprland")),
        (tr("QT_WAYLAND_DISABLE_WINDOWDECORATION"), "1"),
    ],
    tr("XFCE"): [
        (tr("QT_QPA_PLATFORM"),      "xcb"),
        (tr("QT_QPA_PLATFORMTHEME"), "gtk2"),
        (tr("QT_STYLE_OVERRIDE"),    "gtk2"),
        (tr("GTK_THEME"),            tr("Greybird")),
        (tr("XDG_CURRENT_DESKTOP"),  tr("XFCE")),
    ],
    tr("Openbox / X11"): [
        (tr("QT_QPA_PLATFORM"),      "xcb"),
        (tr("QT_STYLE_OVERRIDE"),    "fusion"),
        (tr("GTK_THEME"),            tr("Adwaita")),
        (tr("XDG_CURRENT_DESKTOP"),  "openbox"),
    ],
}

ENV_FILE = os.path.join(
    QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ConfigLocation),
    'environment.d', 'yurmime.conf'
)


_VAR_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_PROFILE_BEGIN = "# >>> kontrol env >>>"
_PROFILE_END   = "# <<< kontrol env <<<"
_PROFILE_BLOCK = (
    f'{_PROFILE_BEGIN}\n'
    '[ -r "$HOME/.config/kontrol/env.sh" ] && . "$HOME/.config/kontrol/env.sh"\n'
    f'{_PROFILE_END}\n'
)


def _env_sh_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".config", "kontrol", "env.sh")


def _write_env_sh(variables: dict[str, str]) -> None:
    """environment.d solo lo lee `systemd --user`; en runit/OpenRC/s6 (p."""
    path = _env_sh_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write("# Generado por Kontrol (Qt/GTK). No editar a mano.\n")
        for k, v in variables.items():
            f.write(f"export {k}={shlex.quote(v)}\n")

    home = os.path.expanduser("~")
    targets = [os.path.join(home, ".profile")]
    targets += [p for p in (os.path.join(home, ".xprofile"),
                            os.path.join(home, ".zprofile")) if os.path.exists(p)]
    for t in targets:
        text = ""
        if os.path.exists(t):
            with open(t, encoding='utf-8', errors='replace') as f:
                text = f.read()
        if _PROFILE_BEGIN in text:
            continue
        if text and not text.endswith("\n"):
            text += "\n"
        with open(t, 'w', encoding='utf-8') as f:
            f.write(text + "\n" + _PROFILE_BLOCK)


def _update_gtk_settings(values: dict[str, str]) -> list[str]:
    cfg_home = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ConfigLocation)
    changed = []
    for ver in ("gtk-3.0", "gtk-4.0"):
        path = os.path.join(cfg_home, ver, "settings.ini")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lines = []
        if os.path.exists(path):
            with open(path, encoding='utf-8', errors='replace') as f:
                lines = f.read().splitlines()
        old = "\n".join(lines) + ("\n" if lines else "")
        out, in_sec, seen, sec_found = [], False, set(), False
        for ln in lines:
            st = ln.strip()
            if st.startswith("[") and st.endswith("]"):
                if in_sec:                      # cerrar [Settings]: añadir lo que falte
                    out += [f"{k}={v}" for k, v in values.items() if k not in seen]
                in_sec = (st == "[Settings]")
                sec_found = sec_found or in_sec
            elif in_sec and "=" in st and not st.startswith("#"):
                k = st.split("=", 1)[0].strip()
                if k in values:
                    ln = f"{k}={values[k]}"
                    seen.add(k)
            out.append(ln)
        if not sec_found:
            out += ["[Settings]"] + [f"{k}={v}" for k, v in values.items()]
        elif in_sec:
            out += [f"{k}={v}" for k, v in values.items() if k not in seen]
        new = "\n".join(out) + "\n"
        if new == old:
            continue
        with open(path, 'w', encoding='utf-8') as f:
            f.write(new)
        changed.append(path)
    return changed


def _sync_gtk_settings(theme: str, icon_theme: str = "") -> list[str]:
    """Escribe preferencias GTK2/3/4 para temas GTK e iconos."""
    values = {}
    if theme:
        name = theme.partition(":")[0].strip()
        values["gtk-theme-name"] = name
    if icon_theme:
        values["gtk-icon-theme-name"] = icon_theme
    if not values:
        return []
    changed = _update_gtk_settings(values)
    changed += oomox.apply_gtk2_settings(values)
    if theme:
        changed += oomox.link_gtk4_theme(theme)
    return changed


def _set_ini_value(path: str, section: str, key: str, value: str) -> bool:
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    old = "\n".join(lines) + ("\n" if lines else "")
    out, active, found_section, found_key = [], False, False, False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if active and not found_key:
                out.append(f"{key}={value}")
                found_key = True
            active = stripped == f"[{section}]"
            found_section = found_section or active
        if active and "=" in stripped and not stripped.startswith(("#", ";")):
            if stripped.split("=", 1)[0].strip() == key:
                if not found_key:
                    out.append(f"{key}={value}")
                    found_key = True
                continue
        out.append(line)
    if active and not found_key:
        out.append(f"{key}={value}")
        found_key = True
    if not found_section:
        if out and out[-1] != "":
            out.append("")
        out.extend([f"[{section}]", f"{key}={value}"])
    new = "\n".join(out) + "\n"
    if new == old:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(new)
    return True


_QUICK = [
    ("QT_QPA_PLATFORM",      "Qt platform",       ["wayland;xcb", "wayland", "xcb"]),
    ("QT_QPA_PLATFORMTHEME", "Qt platform theme", ["kde", "gnome", "qt5ct", "qt6ct", "gtk2"]),
    ("QT_STYLE_OVERRIDE",    "Qt style",          ["Fusion", "adwaita", "kvantum", "gtk2", "oomox"]),
    ("GTK_THEME",            "GTK theme",         []),
]


def _gtk_themes() -> list[str]:
    found = set()
    home = os.path.expanduser("~")
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    data_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    bases = [os.path.join(data_home, "themes"), os.path.join(home, ".themes"),
             "/opt/share/themes"]
    bases.extend(os.path.join(path, "themes") for path in data_dirs.split(":") if path)
    for base in dict.fromkeys(bases):
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            d = os.path.join(base, name)
            if os.path.isdir(os.path.join(d, "gtk-3.0")) or os.path.isdir(os.path.join(d, "gtk-4.0")):
                found.add(name)
    return sorted(found)


def _pigments_icon_themes() -> set[str]:
    """Devuelve iconos Pigments instalados, no iconos genéricos del sistema."""
    home = os.path.expanduser("~")
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    data_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    roots = [os.path.join(data_home, "icons"), os.path.join(home, ".icons")]
    roots.extend(os.path.join(p, "icons") for p in data_dirs.split(":") if p)
    found = set()

    # En CuerdOS Debian, el manifiesto del paquete detecta nombres aunque cambien entre variantes del escritorio o…
    dpkg_query = shutil.which("dpkg-query")
    if dpkg_query:
        for package in ("cuerdos-colors-icon-theme", "cuerdos-pigments",
                        "cuerdos-pigments-icon-theme"):
            result = subprocess.run([dpkg_query, "-L", package],
                                    capture_output=True, text=True)
            if result.returncode == 0:
                found.update(os.path.basename(os.path.dirname(path.strip()))
                             for path in result.stdout.splitlines()
                             if path.strip().endswith("/index.theme"))

    for root in roots:
        if not os.path.isdir(root):
            continue
        try:
            names = os.listdir(root)
        except OSError:
            continue
        for name in names:
            index = os.path.join(root, name, "index.theme")
            if not os.path.isfile(index):
                continue
            lowered = name.lower()
            if lowered.startswith(("elementary-xfce-", "cuerdos-pigments-",
                                   "cuerdos-colors-")) or "pigments" in lowered:
                found.add(name)
                continue
            try:
                with open(index, encoding="utf-8", errors="replace") as f:
                    metadata = f.read(8192).lower()
            except OSError:
                continue
            if "cuerdos" in metadata or "pigments" in metadata:
                found.add(name)
    return found


_PIGMENTS_COLOR_ALIASES = {
    "aquamarine": {"aquamarine", "aqua", "cyan", "teal"},
    "blue": {"blue", "navy"},
    "lime": {"lime", "green", "yellowgreen"},
    "orange": {"orange", "amber"},
    "pink": {"pink", "magenta", "rose"},
    "red": {"red", "crimson"},
    "violet": {"violet", "purple", "plum"},
}


def _matching_pigments_icon(theme: str, icon_themes: set[str]) -> str:
    """Busca primero nombre idéntico y después el color de la variante."""
    theme = theme.strip()
    if not theme:
        return ""
    exact = next((name for name in icon_themes if name.casefold() == theme.casefold()), "")
    if exact:
        return exact
    tokens = set(re.split(r"[^a-z0-9]+", theme.casefold()))
    for color, aliases in _PIGMENTS_COLOR_ALIASES.items():
        if tokens.intersection(aliases):
            matching = sorted(name for name in icon_themes
                              if color in set(re.split(r"[^a-z0-9]+", name.casefold())))
            if len(matching) == 1:
                return matching[0]
            if matching:
                return matching[0]
    return ""


def _gtk_settings_value(key: str) -> str:
    cfg_home = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ConfigLocation)
    for ver in ("gtk-3.0", "gtk-4.0"):
        path = os.path.join(cfg_home, ver, "settings.ini")
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        match = re.search(
            rf"(?ms)^\[Settings\][^\[]*?^{re.escape(key)}\s*=\s*(.*?)\s*$", text)
        if match:
            return match.group(1)
    return ""


def _gtk_settings_theme() -> str:
    return _gtk_settings_value("gtk-theme-name")


def _current_gtk_variant() -> str:
    """Conserva dark si ya lo pide GTK o el esquema activo del escritorio."""
    for value in (os.environ.get(oomox.GTK_VAR, ""),
                  oomox.read_var(oomox.GTK_VAR),
                  oomox.read_var(oomox.LEGACY_GTK_VAR)):
        if value.partition(":")[2].strip().casefold() == "dark":
            return "dark"

    gsettings = shutil.which("gsettings")
    if gsettings:
        result = subprocess.run(
            [gsettings, "get", "org.gnome.desktop.interface", "color-scheme"],
            capture_output=True, text=True)
        if result.returncode == 0 and "prefer-dark" in result.stdout.casefold():
            return "dark"

    if _gtk_settings_value("gtk-application-prefer-dark-theme").strip().lower() in (
            "1", "true", "yes"):
        return "dark"
    if re.search(r"(?:^|[-_ ])(?:dark|night)(?:$|[-_ ])",
                 _gtk_settings_theme().casefold()):
        return "dark"
    cfg_home = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ConfigLocation)
    for path in (os.path.join(cfg_home, "kdeglobals"),
                 os.path.join(cfg_home, "lxqt", "lxqt.conf")):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        if re.search(r"(?im)^\s*(?:ColorScheme|theme|gtk-theme-name)\s*=\s*[^\n]*(?:dark|night)", text):
            return "dark"
    xfconf = shutil.which("xfconf-query")
    if xfconf:
        result = subprocess.run(
            [xfconf, "-c", "xsettings", "-p", "/Net/ThemeName"],
            capture_output=True, text=True)
        if result.returncode == 0 and "dark" in result.stdout.casefold():
            return "dark"
    if gsettings:
        result = subprocess.run(
            [gsettings, "get", "org.gnome.desktop.interface", "gtk-theme"],
            capture_output=True, text=True)
        if result.returncode == 0 and re.search(
                r"(?:^|[-_ ])(?:dark|night)(?:$|[-_ ])", result.stdout.casefold()):
            return "dark"
    return ""


def _apply_gtk_theme_live(theme: str) -> list[str]:
    """Actualiza la preferencia nativa del escritorio si admite cambios en vivo."""
    theme = theme.partition(":")[0].strip()
    if not theme:
        return []
    desktop = " ".join(os.environ.get(k, "") for k in (
        "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")).lower()
    if "xfce" in desktop:
        command = shutil.which("xfconf-query")
        if not command:
            return []
        args = [command, "-c", "xsettings", "-p", "/Net/ThemeName", "-s", theme]
        result = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode:
            result = subprocess.run(
                [command, "-c", "xsettings", "-p", "/Net/ThemeName",
                 "-n", "-t", "string", "-s", theme],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return ["xfconf:/Net/ThemeName"] if result.returncode == 0 else []
    if "gnome" in desktop or "cinnamon" in desktop:
        command = shutil.which("gsettings")
        if not command:
            return []
        result = subprocess.run(
            [command, "set", "org.gnome.desktop.interface", "gtk-theme", theme],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return ["gsettings:org.gnome.desktop.interface/gtk-theme"] if result.returncode == 0 else []
    return []


def _desktop_ids() -> str:
    return " ".join(os.environ.get(k, "") for k in (
        "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")).lower()


def _process_running(name: str) -> bool:
    pgrep = shutil.which("pgrep")
    if not pgrep:
        return False
    return subprocess.run([pgrep, "-x", name], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


def _gsettings_set(schema: str, key: str, value: str) -> bool:
    """Escribe una clave GSettings y comprueba que quedó guardada."""
    gsettings = shutil.which("gsettings")
    if not gsettings:
        return False
    quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    try:
        keys = subprocess.run([gsettings, "list-keys", schema],
                              capture_output=True, text=True, timeout=5)
        if keys.returncode or key not in keys.stdout.split():
            return False
        if subprocess.run([gsettings, "set", schema, key, value], **quiet).returncode:
            return False
        got = subprocess.run([gsettings, "get", schema, key],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return got.returncode == 0 and got.stdout.strip().strip("'\"") == value


def _xsettingsd_set(name: str, value: str) -> bool:
    """Actualiza xsettingsd (Openbox, Labwc/Xwayland, i3...) y le pide recargar."""
    binary = shutil.which("xsettingsd")
    cfg_home = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ConfigLocation)
    path = os.path.join(cfg_home, "xsettingsd", "xsettingsd.conf")
    if not binary or not (os.path.exists(path) or _process_running("xsettingsd")):
        return False
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    line = f'{name} "{value}"'
    out, seen = [], False
    for ln in lines:
        if ln.split(None, 1)[:1] == [name]:
            if not seen:
                out.append(line)
                seen = True
            continue
        out.append(ln)
    if not seen:
        out.append(line)
    new = "\n".join(out) + "\n"
    if new != ("\n".join(lines) + "\n" if lines else ""):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(new)
    pkill = shutil.which("pkill")
    if pkill:
        subprocess.run([pkill, "-HUP", "-x", "xsettingsd"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def _xfconf_set(prop: str, value: str) -> bool:
    command = shutil.which("xfconf-query")
    if not command:
        return False
    quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    result = subprocess.run([command, "-c", "xsettings", "-p", prop, "-s", value], **quiet)
    if result.returncode:
        result = subprocess.run([command, "-c", "xsettings", "-p", prop,
                                 "-n", "-t", "string", "-s", value], **quiet)
    return result.returncode == 0


def _apply_qt_icon_theme(theme: str) -> list[str]:
    """Iconos para Qt, aunque el tema de iconos se haya elegido para GTK: qt5ct/qt6ct ([Appearance] icon_theme) y…"""
    cfg = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ConfigLocation)
    platform = os.environ.get("QT_QPA_PLATFORMTHEME", "").lower()
    changed = []
    for tool in ("qt5ct", "qt6ct"):
        path = os.path.join(cfg, tool, f"{tool}.conf")
        if (os.path.exists(path) or os.path.isdir(os.path.dirname(path))
                or platform == tool):
            if _set_ini_value(path, "Appearance", "icon_theme", theme):
                changed.append(path)
    kdeglobals = os.path.join(cfg, "kdeglobals")
    if os.path.exists(kdeglobals) or platform == "kde":
        if _set_ini_value(kdeglobals, "Icons", "Theme", theme):
            changed.append(kdeglobals)
    return changed


def _apply_pigments_icon(theme: str, *, sync_gtk: bool = True,
                         update_labwc: bool = True) -> list[str]:
    """Aplica el tema de iconos por todos los mecanismos que leen GTK/Qt."""
    theme = theme.strip()
    if not theme:
        return []
    changed = _sync_gtk_settings("", theme) if sync_gtk else []
    changed += _apply_qt_icon_theme(theme)
    if oomox.is_kde_session():
        # KDE + GTK únicamente: el resto de entornos no se toca.
        cfg = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ConfigLocation)
        path = os.path.join(cfg, "kdeglobals")
        if _set_ini_value(path, "Icons", "Theme", theme):
            changed.append(path)
        if _gsettings_set("org.gnome.desktop.interface", "icon-theme", theme):
            changed.append("gsettings:org.gnome.desktop.interface/icon-theme")
        return changed
    desktop = _desktop_ids()
    cfg_home = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ConfigLocation)

    # XSETTINGS: Xfce (xfsettingsd) y xsettingsd
    if "xfce" in desktop or _process_running("xfsettingsd"):
        if _xfconf_set("/Net/IconThemeName", theme):
            changed.append("xfconf:/Net/IconThemeName")
    if _xsettingsd_set("Net/IconThemeName", theme):
        changed.append("xsettingsd:Net/IconThemeName")

    # GSettings: GTK en Wayland/libadwaita, sea cual sea el escritorio
    for schema, label in (("org.gnome.desktop.interface", "gnome"),
                          ("org.cinnamon.desktop.interface", "cinnamon"),
                          ("org.mate.interface", "mate")):
        if label == "cinnamon" and "cinnamon" not in desktop:
            continue
        if label == "mate" and "mate" not in desktop:
            continue
        if _gsettings_set(schema, "icon-theme", theme):
            changed.append(f"gsettings:{schema}/icon-theme")

    if "kde" in desktop or "plasma" in desktop:
        path = os.path.join(cfg_home, "kdeglobals")
        if _set_ini_value(path, "Icons", "Theme", theme):
            changed.append(path)
    if "lxqt" in desktop:
        path = os.path.join(cfg_home, "lxqt", "lxqt.conf")
        if _set_ini_value(path, "General", "icon_theme", theme):
            changed.append(path)
    if update_labwc:
        labwc_changed = oomox.apply_labwc_theme("", theme)
        changed += labwc_changed
        if labwc_changed:
            oomox.reconfigure_labwc()
    return changed


class _Card(QWidget):
    """Sección sin bordes: un fondo apenas más claro/oscuro que la ventana separa los grupos (en vez de líneas…"""

    def paintEvent(self, _event):
        pal = self.palette()
        fill = blend(pal.color(QPalette.ColorRole.Window),
                     pal.color(QPalette.ColorRole.WindowText), 0.045)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(self.rect()), 10, 10)
        p.end()


def _section(title: str) -> tuple[QWidget, QVBoxLayout]:
    """Título de sección + tarjeta con aire interior. Devuelve (contenedor, layout)."""
    box = QWidget()
    outer = QVBoxLayout(box)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(8)
    head = QLabel(title)
    f = head.font()
    f.setBold(True)
    head.setFont(f)
    outer.addWidget(head)
    card = _Card()
    inner = QVBoxLayout(card)
    inner.setContentsMargins(20, 18, 20, 18)
    inner.setSpacing(14)
    outer.addWidget(card)
    return box, inner


def _new_form() -> QFormLayout:
    form = QFormLayout()
    form.setContentsMargins(0, 0, 0, 0)
    form.setHorizontalSpacing(18)
    form.setVerticalSpacing(12)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    return form


def _add_row(form: QFormLayout, text: str, field) -> None:
    """Fila con etiqueta de ancho común: todos los controles arrancan en la misma columna."""
    lab = QLabel(text)
    lab.setMinimumWidth(190)
    form.addRow(lab, field)


def _expand(combo: QComboBox) -> QComboBox:
    combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    combo.setMinimumWidth(120)
    combo.setMinimumContentsLength(12)
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    return combo


def _preview_tile(caption: str, widget: QWidget) -> QWidget:
    tile = QWidget()
    v = QVBoxLayout(tile)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(6)
    lab = QLabel(caption)
    lab.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    v.addWidget(lab)
    v.addWidget(widget)
    return tile


class _Reflow(QWidget):
    """Coloca sus hijos en filas y los pasa a la línea siguiente si no caben, para que las vistas previas se adapten…"""

    GAP = 18

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items: list[QWidget] = []
        self._h = 0
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def add(self, w: QWidget) -> None:
        w.setParent(self)
        self._items.append(w)
        w.show()
        self._layout_items()

    def minimumSizeHint(self) -> QSize:
        w = max((i.sizeHint().width() for i in self._items), default=0)
        return QSize(w, self._h)

    def sizeHint(self) -> QSize:
        return QSize(sum(i.sizeHint().width() + self.GAP for i in self._items), self._h)

    def _layout_items(self) -> None:
        x = y = row_h = 0
        width = max(self.width(), 1)
        for it in self._items:
            sz = it.sizeHint()
            if x and x + sz.width() > width:
                x, y, row_h = 0, y + row_h + self.GAP, 0
            it.setGeometry(x, y, sz.width(), sz.height())
            x += sz.width() + self.GAP
            row_h = max(row_h, sz.height())
        h = y + row_h
        if h != self._h:
            self._h = h
            self.setFixedHeight(h)
            self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_items()


class QtGtkPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._hidden_env: dict[str, str] = {}
        self._dark = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(scroll, 1)
        page = QWidget()
        scroll.setWidget(page)
        lay = QVBoxLayout(page)
        lay.setSpacing(22)
        lay.setContentsMargins(24, 20, 24, 20)

        self._auth_bar = AuthUnlockBar(self)
        lay.addWidget(self._auth_bar)
        self._auth_bar.unlocked.connect(self.load)

        # Introducción amable; la ruta técnica queda en un tooltip
        intro_row = QHBoxLayout()
        intro_row.setSpacing(8)
        info = QLabel(tr("Qt/GTK friendly intro"))
        info.setObjectName("InfoLabel")
        info.setWordWrap(True)
        info.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        intro_row.addWidget(info, 1)
        help_btn = QToolButton()
        help_btn.setText("ⓘ")
        help_btn.setAutoRaise(True)
        help_btn.setCursor(Qt.CursorShape.WhatsThisCursor)
        help_btn.setToolTip(tr("Qt/GTK env vars info").format(file=ENV_FILE))
        help_btn.setAccessibleName(tr("Advanced information"))
        intro_row.addWidget(help_btn, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(intro_row)

        # Ajustes rápidos
        quick_box, quick_lay = _section(tr("Quick settings"))
        form = _new_form()
        quick_lay.addLayout(form)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(8)
        self.preset_combo = _expand(QComboBox())
        self.preset_combo.addItem(tr("Select preset"), None)
        for k in DE_PRESETS:
            self.preset_combo.addItem(k, k)
        apply_btn = QPushButton(tr("Apply preset"))
        apply_btn.setFlat(True)               # acción secundaria: estilo de texto
        apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_btn.clicked.connect(self._apply_preset)
        preset_row.addWidget(self.preset_combo, 1)
        preset_row.addWidget(apply_btn)
        _add_row(form, tr("Desktop:"), preset_row)

        qt_themes = oomox.available_qt_themes()
        gtk_pigments_themes = sorted(set(_gtk_themes()).intersection(oomox.pigments_names()))
        self._available_icon_themes = _pigments_icon_themes()
        self._quick: dict[str, QComboBox] = {}
        for var, label, options in _QUICK:
            combo = _expand(QComboBox())
            combo.setEditable(True)
            combo.addItems(gtk_pigments_themes if var == "GTK_THEME" else options)
            combo.setCurrentIndex(-1)
            combo.lineEdit().setPlaceholderText(tr("System default"))
            self._quick[var] = combo
            _add_row(form, tr(label), combo)
        lay.addWidget(quick_box)

        # CuerdOS Pigments
        pig_box, pig_lay = _section(tr("CuerdOS Pigments"))
        pform = _new_form()
        pig_lay.addLayout(pform)
        self.oomox_gtk = _expand(QComboBox())
        self.oomox_qt = _expand(QComboBox())
        self._dark = _current_gtk_variant() == "dark"
        for combo, names, is_gtk in ((self.oomox_gtk, gtk_pigments_themes, True),
                                     (self.oomox_qt, qt_themes, False)):
            combo.setEditable(False)
            for n in names:
                colors = theme_preview.qt_colors(n, self._dark)
                combo.addItem(theme_preview.swatch_icon(colors["sel_bg"]), n)
            combo.setCurrentIndex(-1)
        self.gtk_real_btn = QPushButton(tr("View demo"))
        self.gtk_real_btn.setFlat(True)
        self.gtk_real_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.gtk_real_btn.clicked.connect(self._open_gtk3_preview)
        gtk_row = QHBoxLayout()
        gtk_row.setSpacing(8)
        gtk_row.addWidget(self.oomox_gtk, 1)
        gtk_row.addWidget(self.gtk_real_btn)
        _add_row(pform, tr("GTK theme"), gtk_row)
        _add_row(pform, tr("Qt theme"), self.oomox_qt)
        self.pigments_icon_theme = _expand(QComboBox())
        self.pigments_icon_theme.setEditable(False)
        self.pigments_icon_theme.setIconSize(QSize(22, 22))
        for n in sorted(self._available_icon_themes):
            self.pigments_icon_theme.addItem(theme_preview.folder_combo_icon(n), n)
        self.pigments_icon_theme.setCurrentIndex(-1)
        _add_row(pform, tr("CuerdOS Pigments icon theme"), self.pigments_icon_theme)

        # Vistas previas
        self.icon_preview = theme_preview.IconPreview()
        self.qt_preview = theme_preview.ThemePreview("qt")
        previews = _Reflow()
        previews.add(_preview_tile(tr("Qt theme"), self.qt_preview))
        previews.add(_preview_tile(tr("Icons"), self.icon_preview))
        pig_lay.addSpacing(4)
        pig_lay.addWidget(previews)

        opts = QVBoxLayout()
        opts.setSpacing(10)
        self.pigments_icons = QCheckBox(tr("Apply selected CuerdOS Pigments icon theme"))
        self.pigments_icons.setEnabled(bool(self._available_icon_themes))
        self.oomox_system = QCheckBox(tr("Apply system-wide (all users)"))
        opts.addWidget(self.pigments_icons)
        opts.addWidget(self.oomox_system)
        pig_lay.addSpacing(4)
        pig_lay.addLayout(opts)
        lay.addWidget(pig_box)

        self.oomox_gtk.currentTextChanged.connect(self._update_pigments_checkbox)
        # Elegir a mano un icono (o un GTK con icono homónimo) activa la casilla: antes quedaba desmarcada y «Aplicar»…
        self.pigments_icon_theme.activated.connect(
            lambda _i: self.pigments_icons.setChecked(True))
        self.oomox_gtk.activated.connect(self._gtk_picked_by_user)
        self.oomox_qt.currentTextChanged.connect(self._refresh_previews)
        self.pigments_icon_theme.currentTextChanged.connect(self._refresh_previews)

        self.adv_toggle = QToolButton()
        self.adv_toggle.setText(tr("Advanced mode"))
        self.adv_toggle.setCheckable(True)
        self.adv_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.adv_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.adv_toggle.setAutoRaise(True)
        self.adv_toggle.toggled.connect(self._toggle_advanced)
        lay.addWidget(self.adv_toggle, 0, Qt.AlignmentFlag.AlignLeft)

        self.adv = QWidget()
        al = QVBoxLayout(self.adv)
        al.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([tr("Variable"), tr("Value")])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setMinimumHeight(160)
        al.addWidget(self.table)
        row_btns = QHBoxLayout()
        for key, slot in [(tr("Add row"), self._add_row), (tr("Remove row"), self._remove_row)]:
            b = QPushButton(key)
            b.setFlat(True)
            b.clicked.connect(slot)
            row_btns.addWidget(b)
        row_btns.addStretch()
        al.addLayout(row_btns)
        self.adv.setVisible(False)
        lay.addWidget(self.adv)

        lay.addStretch(1)

        # Barra de acciones fija: una sola acción principal, abajo a la derecha
        footer = QWidget()
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(24, 12, 24, 14)
        fl.setSpacing(10)
        fl.addStretch()
        reload_btn = QPushButton(tr("Reload"))
        reload_btn.setFlat(True)              # secundaria: solo texto
        reload_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reload_btn.clicked.connect(self.load)
        self.apply_primary = PrimaryButton(tr("Apply"))
        self.apply_primary.setMinimumWidth(120)
        self.apply_primary.clicked.connect(self.apply_changes)
        fl.addWidget(reload_btn)
        fl.addWidget(self.apply_primary)
        sep = Frame()
        sep.setFrameShape(QFrame.Shape.HLine)
        root.addWidget(sep)
        root.addWidget(footer)
        QShortcut(QKeySequence.StandardKey.Save, self, activated=self.apply_changes)

        self.load()

    def _open_gtk3_preview(self):
        """Abre una ventana GTK 3 real con el tema elegido (proceso aparte)."""
        theme = self.oomox_gtk.currentText().strip()
        if not theme:
            show_toast(self, tr("Select a theme to preview"), kind="error")
            return
        theme = theme.partition(":")[0].strip()
        helper = data_file("gtk3-preview.py")
        env = dict(os.environ)
        env["GTK_THEME"] = theme
        env.pop("GTK_DEBUG", None)
        for py in dict.fromkeys([shutil.which("python3"), "/usr/bin/python3"]):
            if not py or not helper or not os.path.exists(py):
                continue
            ok = subprocess.run([py, "-c", "import gi;gi.require_version('Gtk','3.0');"
                                 "from gi.repository import Gtk"],
                                capture_output=True).returncode == 0
            if ok:
                subprocess.Popen([py, helper, theme, "GTK 3"], env=env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                return
        show_toast(self, tr("GTK 3 preview needs python3-gi"), kind="error", ms=5000)

    def _refresh_previews(self, *_):
        qt = self.oomox_qt.currentText().strip()
        icon = self.pigments_icon_theme.currentText().strip()
        self.qt_preview.set_colors(theme_preview.qt_colors(qt, self._dark) if qt else None)
        self.icon_preview.set_theme(icon)

    def _toggle_advanced(self, on: bool):
        self.adv_toggle.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
        animate_reveal(self.adv, on)

    def _add_row(self, key="", value=""):
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(key if isinstance(key, str) else ""))
        self.table.setItem(r, 1, QTableWidgetItem(value))

    def _remove_row(self):
        for r in sorted({i.row() for i in self.table.selectedItems()}, reverse=True):
            self.table.removeRow(r)

    def _load_oomox(self):
        self.oomox_system.setChecked(oomox.system_enabled())
        gtk = (oomox.read_var(oomox.GTK_VAR)
               or oomox.read_var(oomox.LEGACY_GTK_VAR)
               or _gtk_settings_theme())
        gtk_name = gtk.partition(":")[0].strip()
        self.oomox_gtk.setCurrentIndex(self.oomox_gtk.findText(gtk_name))
        self._quick[oomox.GTK_VAR].setEditText(gtk)
        qt_theme = (oomox.current_kde_color_scheme() if oomox.is_kde_session()
                    else oomox.read_var(oomox.QT_VAR) or oomox.read_plugin_theme())
        self.oomox_qt.setCurrentIndex(self.oomox_qt.findText(qt_theme))
        selected = self.oomox_gtk.currentText().partition(":")[0].strip()
        self._update_pigments_checkbox(selected)
        icon = _gtk_settings_value("gtk-icon-theme-name")
        if icon in self._available_icon_themes:
            self.pigments_icon_theme.setCurrentIndex(
                self.pigments_icon_theme.findText(icon))
        self.pigments_icons.setChecked(icon in self._available_icon_themes)
        if oomox.read_var(oomox.STYLE_VAR) == oomox.STYLE_VALUE:
            self._quick[oomox.STYLE_VAR].setEditText(oomox.STYLE_VALUE)

    def _gtk_picked_by_user(self, _index: int):
        theme = self.oomox_gtk.currentText().partition(":")[0].strip()
        if _matching_pigments_icon(theme, self._available_icon_themes):
            self.pigments_icons.setChecked(True)

    def _update_pigments_checkbox(self, theme: str):
        self.pigments_icons.setEnabled(bool(self._available_icon_themes))
        matching = _matching_pigments_icon(theme, self._available_icon_themes)
        if matching:
            self.pigments_icon_theme.setCurrentIndex(
                self.pigments_icon_theme.findText(matching))

    def _do_oomox(self) -> list[str] | None:
        """Aplica los temas elegidos. None = no había nada elegido. Lanza OSError."""
        gtk = self.oomox_gtk.currentText().strip()
        qt = self.oomox_qt.currentText().strip()
        gtk = gtk.partition(":")[0].strip()
        gtk_name = gtk.partition(":")[0].strip()
        icon = (self.pigments_icon_theme.currentText().strip()
                if self.pigments_icons.isChecked() else "")
        if icon not in self._available_icon_themes:
            icon = ""
        kde = oomox.is_kde_session()
        if not gtk and not icon and not qt:
            return None
        changed = []
        if kde:
            # KDE: solo OOMOX_QTSTYLEPLUGIN_THEME en plasma-workspace/env/oomox.sh, esquema de color e iconos de Plasma y GTK.
            if qt:
                changed += oomox.apply_kde_env(qt)
                changed += oomox.apply_kde_color_scheme(qt)
                changed += oomox.apply_kde_qt_style(qt)
            if gtk:
                changed += _sync_gtk_settings(gtk, icon)
                changed += _apply_gtk_theme_live(gtk)
            elif icon:
                changed += _sync_gtk_settings("", icon)
            if icon:
                changed += _apply_pigments_icon(icon, sync_gtk=False,
                                                update_labwc=False)
            if qt:
                changed += oomox.refresh_kde_environment({oomox.QT_VAR: qt})
            changed += oomox.apply_loaf_accent(gtk or qt)
            changed += oomox.reload_qt()
            return changed
        variables = {}
        if gtk:
            variables[oomox.GTK_VAR] = gtk
        if qt:
            variables[oomox.QT_VAR] = qt
            variables[oomox.STYLE_VAR] = oomox.STYLE_VALUE
        changed = (oomox.apply(variables, self.oomox_system.isChecked())
                   if variables else [])
        if gtk:
            changed += _sync_gtk_settings(gtk, icon)
            changed += _apply_gtk_theme_live(gtk)
            labwc_changed = oomox.apply_labwc_theme(gtk_name, icon)
            changed += labwc_changed
            if labwc_changed and oomox.reconfigure_labwc():
                changed.append(tr("Labwc theme reloaded"))
        elif icon:
            changed += _sync_gtk_settings("", icon)
            labwc_changed = oomox.apply_labwc_theme("", icon)
            changed += labwc_changed
            if labwc_changed and oomox.reconfigure_labwc():
                changed.append(tr("Labwc theme reloaded"))
        if icon:
            changed += _apply_pigments_icon(icon, sync_gtk=False,
                                            update_labwc=False)
        if qt:
            changed += oomox.apply_plugin_theme(qt)
            changed += oomox.apply_kde_qt_style(qt)
            changed += oomox.refresh_kde_environment(variables)
        if gtk:
            self._quick[oomox.GTK_VAR].setEditText(gtk)
        if qt:
            self._quick[oomox.STYLE_VAR].setEditText(oomox.STYLE_VALUE)
        changed += oomox.apply_loaf_accent(gtk or qt)
        changed += oomox.reload_qt()
        return changed

    def _fill(self, variables: dict[str, str]):
        for var, combo in self._quick.items():
            combo.setEditText(variables.get(var, ""))
        self.table.setRowCount(0)
        for k, v in variables.items():
            if k not in self._quick:
                self._add_row(k, v)

    def _apply_preset(self):
        name = self.preset_combo.currentData()
        if not name:
            return
        if QMessageBox.question(self, tr("Apply preset"),
                tr("Apply preset confirm").format(name=name),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._fill(dict(DE_PRESETS[name]))

    def load(self):
        variables = {}
        self._hidden_env = {}
        if os.path.exists(ENV_FILE):
            try:
                with open(ENV_FILE) as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith('#') and '=' in line:
                            k, _, v = line.partition('=')
                            key, value = k.strip(), v.strip()
                            if key in (oomox.QT_VAR, oomox.LEGACY_GTK_VAR):
                                self._hidden_env[key] = value
                            else:
                                variables[key] = value
            except Exception as e:
                QMessageBox.warning(self, tr("Error"), str(e))
        self._fill(variables)
        self._load_oomox()

    def _do_save_env(self) -> bool:
        """Guarda las variables de entorno. True si se guardó."""
        variables = {}
        for var, combo in self._quick.items():
            v = combo.currentText().strip()
            if v:
                variables[var] = v
        for r in range(self.table.rowCount()):
            ki = self.table.item(r, 0)
            vi = self.table.item(r, 1)
            k = ki.text().strip() if ki else ''
            v = vi.text().strip() if vi else ''
            if k:
                variables.setdefault(k, v)
        variables.update(self._hidden_env)
        bad = [k for k in variables if not _VAR_RE.match(k)]
        if bad:
            show_toast(self, tr("Invalid variable names") + ": " + ", ".join(bad),
                       kind="error", ms=5000)
            return False
        variables = {k: v.replace("\n", " ") for k, v in variables.items()}
        try:
            os.makedirs(os.path.dirname(ENV_FILE), exist_ok=True)
            with open(ENV_FILE, 'w', encoding='utf-8') as f:
                f.write("# Environment variables — Kontrol\n")
                for k, v in variables.items():
                    f.write(f'{k}={v}\n')
            _write_env_sh(variables)
            _sync_gtk_settings(variables.get("GTK_THEME", ""))
            return True
        except Exception as e:
            report_privileged_error(self, e)
            return False

    def apply_changes(self):
        """Acción principal única: aplica los temas elegidos y guarda las variables."""
        try:
            self._do_oomox()
        except OSError as e:
            show_toast(self, str(e), kind="error", ms=5000)
            return
        if not self._do_save_env():
            return
        show_toast(self, tr("Changes applied successfully"),
                   tr("Log out and back in to apply"))
