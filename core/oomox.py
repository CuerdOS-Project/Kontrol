"""core/oomox.py — Temas Oomox para Qt, GTK y Labwc."""
import glob
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from core import engine

ENV_FILE = "/etc/environment"
GTK_VAR = "GTK_THEME"
LEGACY_GTK_VAR = "OOMOX_GTK_THEME"
QT_VAR = "OOMOX_QTSTYLEPLUGIN_THEME"
STYLE_VAR = "QT_STYLE_OVERRIDE"
STYLE_VALUE = "oomox"
VARS = (GTK_VAR, LEGACY_GTK_VAR, QT_VAR, STYLE_VAR)
KDE_ENV_FILE = "oomox.sh"
_OWNED = ("kontrol-oomox.sh", "50-kontrol-oomox.conf")


def _config_home() -> str:
    return os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config")


def profile_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".profile")


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _has(folder: str, *binaries: str) -> bool:
    return os.path.isdir(folder) or any(shutil.which(b) for b in binaries)


def _user_targets() -> list[tuple[str, str]]:
    cfg = _config_home()
    out = [(profile_path(), "sh")]
    labwc = os.path.join(cfg, "labwc")
    if _has(labwc, "labwc"):
        out.append((os.path.join(labwc, "environment"), "plain"))
    plasma = os.path.join(cfg, "plasma-workspace")
    if _has(plasma, "plasmashell"):
        out.append((os.path.join(plasma, "env", KDE_ENV_FILE), "sh"))
    lxqt = os.path.join(cfg, "lxqt")
    if _has(lxqt, "startlxqt", "lxqt-session"):
        out.append((os.path.join(lxqt, "session.conf"), "ini"))
    return out


def kde_env_path() -> str:
    return os.path.join(_config_home(), "plasma-workspace", "env", KDE_ENV_FILE)


def apply_kde_env(theme: str) -> list[str]:
    """KDE Plasma: exporta OOMOX_QTSTYLEPLUGIN_THEME en ~/.config/plasma-workspace/env/oomox.sh (solo esa variable…"""
    theme = theme.strip()
    if not theme:
        return []
    path = kde_env_path()
    text = _read(path) or ""
    new = _update(text, {QT_VAR: theme}, "sh")
    if new == text:
        return []
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(new)
    return [path]


def _ini_add(text: str, line: str) -> str:
    header = re.search(r"^\[Environment\][ \t]*\n?", text, re.M)
    if not header:
        sep = "\n" if text and not text.endswith("\n") else ""
        return f"{text}{sep}[Environment]\n{line}\n"
    nxt = re.search(r"^\[", text[header.end():], re.M)
    end = header.end() + nxt.start() if nxt else len(text)
    pos = header.end() + len(text[header.end():end].rstrip())
    prefix, rest = text[:pos], text[pos:]
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    return prefix + line + (rest or "\n")


def _render(value: str, old: str, shell: bool) -> str:
    if not shell:
        if re.fullmatch(r"[\w.+@%/:-]+", value):
            return value
        return '"' + value.replace('"', '\\"') + '"'
    quote = old.strip()[:1]
    if quote and quote in "\"'" and old.strip()[-1:] == quote:
        return f"{quote}{value}{quote}"
    return shlex.quote(value)


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def _update(text: str, variables: dict[str, str], fmt: str) -> str:
    shell = fmt == "sh"
    for var, value in variables.items():
        pat = re.compile(rf"^(\s*(?:export\s+)?{var}=)(.*)$", re.M)
        if pat.search(text):
            text = pat.sub(
                lambda m: m.group(1) + _render(value, m.group(2), shell), text)
        elif fmt == "ini":
            text = _ini_add(text, f"{var}={value}")
        else:
            if text and not text.endswith("\n"):
                text += "\n"
            prefix = "export " if shell else ""
            text += f"{prefix}{var}={_render(value, '', shell)}\n"
    return text


def _write_system(text: str) -> None:
    engine.run_privileged_stdin(["tee", ENV_FILE], text.rstrip("\n"))


def read_var(var: str) -> str:
    for path in [p for p, _f in _user_targets()] + [ENV_FILE]:
        text = _read(path)
        if text is None:
            continue
        found = re.findall(rf"^\s*(?:export\s+)?{var}=(.*)$", text, re.M)
        if found:
            return _unquote(found[-1])
    return ""


def system_enabled() -> bool:
    text = _read(ENV_FILE) or ""
    return any(_is_oomox_line(ln) or _is_var_line(ln, GTK_VAR)
               for ln in text.split("\n"))


def _is_var_line(line: str, variable: str) -> bool:
    return bool(re.match(rf"\s*(?:export\s+)?{re.escape(variable)}=", line))


def _is_oomox_line(line: str) -> bool:
    m = (re.match(r"\s*(?:export\s+)?(\w+)=(.*)$", line)
         or re.match(r"\s*env\s*=\s*(\w+)\s*,(.*)$", line))
    if not m:
        return False
    var, value = m.group(1), _unquote(m.group(2))
    # GTK_THEME también se usa para ajustes GTK genéricos: no debe eliminarse al limpiar variables antiguas de Oomox.
    return var in (LEGACY_GTK_VAR, QT_VAR) or (var == STYLE_VAR and value == STYLE_VALUE)


def _strip(text: str) -> str:
    return "\n".join(ln for ln in text.split("\n") if not _is_oomox_line(ln))


def _strip_legacy_gtk(text: str) -> str:
    return "\n".join(ln for ln in text.split("\n")
                      if not _is_var_line(ln, LEGACY_GTK_VAR))


def apply(variables: dict[str, str], system: bool) -> list[str]:
    changed = []
    if system:
        text = _read(ENV_FILE) or ""
        text = _strip_legacy_gtk(text)
        new = _update(text, variables, "plain")
        if new != text:
            _write_system(new)
            changed.append(ENV_FILE)
        cleanup_legacy()
    else:
        targets = _user_targets()
        for path, fmt in targets:
            text = _read(path) or ""
            text = _strip_legacy_gtk(text)
            new = _update(text, variables, fmt)
            if new != text:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(new)
                changed.append(path)
        cleanup_legacy(keep={p for p, _f in targets})
        text = _read(ENV_FILE)
        if text is not None and _strip(text) != text:
            _write_system(_strip(text))
            changed.append(ENV_FILE)
    return changed


def _legacy_files() -> list[str]:
    home = os.path.expanduser("~")
    cfg = _config_home()
    files = [
        os.path.join(cfg, "labwc", "environment"),
        *sorted(glob.glob(os.path.join(cfg, "plasma-workspace", "env", "*.sh"))),
        os.path.join(cfg, "lxqt", "session.conf"),
        os.path.join(cfg, "hypr", "hyprland.conf"),
        os.path.join(cfg, "openbox", "environment"),
        os.path.join(cfg, "environment.d", "50-kontrol-oomox.conf"),
        os.path.join(cfg, "environment.d", "yurmime.conf"),
        os.path.join(cfg, "kontrol", "env.sh"),
        os.path.join(cfg, "xfce4", "xinitrc"),
    ]
    files += [os.path.join(home, n)
              for n in (".profile", ".xprofile", ".zprofile", ".xsessionrc")]
    return files


def cleanup_legacy(keep: set[str] = frozenset()) -> list[str]:
    cleaned = []
    for path in _legacy_files():
        if path in keep:
            continue
        text = _read(path)
        if text is None:
            continue
        new = _strip(text)
        if new == text:
            continue
        try:
            if not new.strip() and os.path.basename(path) in _OWNED:
                os.remove(path)
            else:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(new)
        except OSError:
            continue
        cleaned.append(path)
    return cleaned


def _theme_dirs() -> list[str]:
    home = os.path.expanduser("~")
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    data_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    roots = [os.path.join(data_home, "themes"), os.path.join(home, ".themes")]
    roots.extend(os.path.join(p, "themes") for p in data_dirs.split(":") if p)
    roots.append("/opt/share/themes")
    return list(dict.fromkeys(roots))


def labwc_theme_exists(theme: str) -> bool:
    theme = theme.partition(":")[0].strip()
    if not theme:
        return False
    return any(os.path.isdir(os.path.join(root, theme, subdir))
               for root in _theme_dirs() for subdir in ("labwc", "openbox-3"))


def apply_labwc_theme(theme: str, icon_theme: str = "") -> list[str]:
    """Aplica el tema Labwc homónimo si existe; el icono es opcional."""
    cfg = os.path.join(_config_home(), "labwc")
    if not _has(cfg, "labwc"):
        return []
    theme = theme.partition(":")[0].strip()
    icon_theme = icon_theme.partition(":")[0].strip()
    use_theme = theme if labwc_theme_exists(theme) else ""
    if not use_theme and not icon_theme:
        return []

    path = os.path.join(cfg, "rc.xml")
    old = _read(path)
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    if old is None:
        tree = ET.ElementTree(ET.Element("labwc_config"))
    else:
        try:
            root = ET.fromstring(old, parser=parser)
        except ET.ParseError as e:
            raise OSError(f"No se pudo leer la configuración de Labwc ({path}): {e}") from e
        if root.tag != "labwc_config":
            raise OSError(f"La raíz de {path} no es <labwc_config>.")
        tree = ET.ElementTree(root)

    root = tree.getroot()
    section = root.find("theme")
    if section is None:
        section = ET.SubElement(root, "theme")

    def set_child(key: str, value: str) -> None:
        child = section.find(key)
        if child is None:
            child = ET.SubElement(section, key)
        child.text = value

    if use_theme:
        set_child("name", use_theme)
    if icon_theme:
        set_child("icon", icon_theme)

    ET.indent(tree, space="  ")
    fd, temp_path = tempfile.mkstemp(prefix=".rc.xml.", dir=cfg)
    try:
        with os.fdopen(fd, "wb") as f:
            tree.write(f, encoding="utf-8", xml_declaration=True)
            f.write(b"\n")
        if old is not None:
            os.chmod(temp_path, stat.S_IMODE(os.stat(path).st_mode))
        with open(temp_path, "rb") as f:
            new = f.read().decode("utf-8")
        if old == new:
            os.unlink(temp_path)
            return []
        if old is not None:
            backup = path + ".kontrol.bak"
            if not os.path.exists(backup):
                shutil.copy2(path, backup)
        os.replace(temp_path, path)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    return [path]


def reconfigure_labwc() -> bool:
    command = shutil.which("labwc")
    if not command:
        return False
    try:
        result = subprocess.run([command, "--reconfigure"], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=3, check=False)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def qt_plugins() -> list[str]:
    found = []
    for ver in (5, 6):
        patterns = (f"/usr/lib*/qt{ver}/plugins/styles/*oomox*",
                    f"/usr/lib/*/qt{ver}/plugins/styles/*oomox*")
        if any(glob.glob(p) for p in patterns):
            found.append(f"Qt{ver}")
    return found


def qt_themes() -> list[str]:
    # El plugin upstream resuelve los CSS desde ~/.config de forma fija (QDir::homePath()), aunque Kontrol respete…
    folder = os.path.join(os.path.expanduser("~"), ".config",
                          "oomox-qtstyleplugin", "themes")
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return sorted(n[:-4] for n in names if n.endswith(".css"))


def _plugin_dir() -> str:
    return os.path.join(os.path.expanduser("~"), ".config", "oomox-qtstyleplugin")


def read_plugin_theme() -> str:
    for name, pattern in (("config", re.compile(r"^theme=(.*)$", re.M)),
                          ("current_theme", None)):
        try:
            with open(os.path.join(_plugin_dir(), name), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        if pattern is None:
            return text.strip()
        found = pattern.findall(text)
        if found:
            return _unquote(found[-1])
    return ""


def apply_plugin_theme(theme: str) -> list[str]:
    folder = _plugin_dir()
    os.makedirs(folder, exist_ok=True)
    changed = []

    config = os.path.join(folder, "config")
    try:
        with open(config, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except FileNotFoundError:
        text = ""
    pat = re.compile(r"^theme=.*$", re.M)
    if pat.search(text):
        new = pat.sub(lambda _m: f"theme={theme}", text)
    else:
        new = text + ("\n" if text and not text.endswith("\n") else "") + f"theme={theme}\n"
    if new != text:
        with open(config, "w", encoding="utf-8") as f:
            f.write(new)
        changed.append(config)

    current = os.path.join(folder, "current_theme")
    try:
        with open(current, encoding="utf-8", errors="replace") as f:
            old = f.read()
    except FileNotFoundError:
        old = None
    if old != theme:
        with open(current, "w", encoding="utf-8") as f:
            f.write(theme)
        changed.append(current)
    return changed


def _set_kde_config_value(path: str, group: str, key: str, value: str) -> bool:
    """Actualiza una clave KConfig sin descartar otras preferencias de Plasma."""
    text = _read(path) or ""
    lines = text.splitlines()
    out: list[str] = []
    active = False
    group_found = False
    key_written = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if active and not key_written:
                out.append(f"{key}={value}")
                key_written = True
            active = stripped == f"[{group}]"
            group_found = group_found or active
        if active and "=" in stripped and not stripped.startswith(("#", ";")):
            if stripped.split("=", 1)[0].strip() == key:
                if not key_written:
                    out.append(f"{key}={value}")
                    key_written = True
                continue
        out.append(line)
    if active and not key_written:
        out.append(f"{key}={value}")
    if not group_found:
        if out and out[-1] != "":
            out.append("")
        out.extend((f"[{group}]", f"{key}={value}"))
    new = "\n".join(out) + "\n"
    if new == text:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix=".kdeglobals.", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new)
        if os.path.exists(path):
            os.chmod(temp_path, stat.S_IMODE(os.stat(path).st_mode))
        os.replace(temp_path, path)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    return True


def apply_kde_qt_style(theme: str) -> list[str]:
    """Selecciona Oomox como estilo de widgets Qt en KDE Plasma."""
    desktop = " ".join(os.environ.get(k, "") for k in (
        "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")).casefold()
    if "kde" not in desktop and "plasma" not in desktop:
        return []
    path = os.path.join(_config_home(), "kdeglobals")
    if _read_kde_config_value(path, "KDE", "widgetStyle").casefold() == "oomox":
        return []
    # Usar el nombre publicado por QStylePlugin::keys(), no el alias CLI.
    if _set_kde_config_value(path, "KDE", "widgetStyle", "Oomox"):
        return [path]
    return []


def refresh_kde_environment(variables: dict[str, str] | None = None) -> list[str]:
    """Actualiza el entorno de activación de Plasma para aplicaciones nuevas."""
    desktop = " ".join(os.environ.get(k, "") for k in (
        "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")).casefold()
    if "kde" not in desktop and "plasma" not in desktop:
        return []
    names = (QT_VAR,)
    values = {name: os.environ[name] for name in names if os.environ.get(name)}
    values.update({name: value for name, value in (variables or {}).items()
                   if name in names and value})
    for name, value in values.items():
        os.environ[name] = value
    dbus_update = shutil.which("dbus-update-activation-environment")
    if dbus_update and values:
        try:
            result = subprocess.run(
                [dbus_update, "--systemd", *values], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=5, check=False)
            if result.returncode == 0:
                return ["KDE/D-Bus/systemd activation environment"]
        except (OSError, subprocess.TimeoutExpired):
            pass
    systemctl = shutil.which("systemctl")
    if systemctl and values:
        try:
            result = subprocess.run(
                [systemctl, "--user", "import-environment", *values],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5, check=False)
            if result.returncode == 0:
                return ["KDE/systemd user environment"]
        except (OSError, subprocess.TimeoutExpired):
            pass
    return []


def is_kde_session() -> bool:
    desktop = " ".join(os.environ.get(k, "") for k in (
        "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")).casefold()
    return ("kde" in desktop or "plasma" in desktop
            or os.environ.get("KDE_FULL_SESSION", "").casefold() == "true")


def _clear_kde_qt_overrides() -> list[str]:
    changed = []
    files = list(dict.fromkeys(_legacy_files() + [p for p, _fmt in _user_targets()]))
    for path in files:
        text = _read(path)
        if text is None:
            continue
        new = _strip(text)
        if new == text:
            continue
        try:
            if not new.strip() and os.path.basename(path) in _OWNED:
                os.remove(path)
            else:
                with open(path, "w", encoding="utf-8") as stream:
                    stream.write(new)
        except OSError:
            continue
        changed.append(path)
    env_text = _read(ENV_FILE)
    if env_text is not None and _strip(env_text) != env_text:
        _write_system(_strip(env_text))
        changed.append(ENV_FILE)
    os.environ.pop(QT_VAR, None)
    os.environ.pop(STYLE_VAR, None)
    os.environ.pop(LEGACY_GTK_VAR, None)
    dbus_update = shutil.which("dbus-update-activation-environment")
    if dbus_update:
        try:
            result = subprocess.run(
                [dbus_update, "--systemd", f"{QT_VAR}=", f"{STYLE_VAR}="],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5, check=False)
            if result.returncode == 0:
                changed.append("KDE activation environment cleared")
        except (OSError, subprocess.TimeoutExpired):
            pass
    systemctl = shutil.which("systemctl")
    if systemctl:
        try:
            subprocess.run([systemctl, "--user", "unset-environment", QT_VAR, STYLE_VAR],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return changed


def _color_scheme_dirs() -> list[str]:
    home = os.path.expanduser("~")
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    data_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    roots = [os.path.join(data_home, "color-schemes")]
    roots.extend(os.path.join(p, "color-schemes") for p in data_dirs.split(":") if p)
    return list(dict.fromkeys(roots))


def kde_color_schemes() -> dict[str, str]:
    """Esquemas de color CuerdOS ya instalados (nombre -> ruta)."""
    found: dict[str, str] = {}
    for root in _color_scheme_dirs():
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for name in names:
            stem = name[:-len(".colors")]
            if (name.endswith(".colors") and stem.casefold().startswith("cuerdos")
                    and stem not in found):
                found[stem] = os.path.join(root, name)
    return found


def pigments_names() -> set[str]:
    return set(qt_themes()) | set(kde_color_schemes())


def available_qt_themes() -> list[str]:
    return sorted(kde_color_schemes()) if is_kde_session() else qt_themes()


def current_kde_color_scheme() -> str:
    return _read_kde_config_value(os.path.join(_config_home(), "kdeglobals"),
                                  "General", "ColorScheme")


def apply_kde_color_scheme(theme: str) -> list[str]:
    """Aplica en Plasma un esquema `.colors` ya instalado; no genera ninguno."""
    if not is_kde_session():
        return []
    if theme not in kde_color_schemes():
        raise OSError(f"No se encontró el esquema de color instalado: {theme}.colors")
    kdeglobals = os.path.join(_config_home(), "kdeglobals")
    plasma_apply = shutil.which("plasma-apply-colorscheme")
    if plasma_apply:
        try:
            result = subprocess.run([plasma_apply, theme], capture_output=True,
                                    text=True, timeout=15, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise OSError(f"No se pudo ejecutar plasma-apply-colorscheme: {exc}") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise OSError("Plasma no pudo aplicar el esquema de color"
                          + (f": {detail}" if detail else "."))
    _set_kde_config_value(kdeglobals, "General", "ColorScheme", theme)
    return [kdeglobals]


def _read_kde_config_value(path: str, group: str, key: str) -> str:
    text = _read(path) or ""
    active = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            active = stripped == f"[{group}]"
        elif active and "=" in stripped and not stripped.startswith(("#", ";")):
            name, value = stripped.split("=", 1)
            if name.strip() == key:
                return value.strip()
    return ""


_GTK2_KEYS = ("gtk-theme-name", "gtk-icon-theme-name")
_GTK4_LINKS = ("gtk.css", "gtk-dark.css", "assets")


def apply_gtk2_settings(values: dict[str, str]) -> list[str]:
    """Escribe tema e iconos en ~/.gtkrc-2.0 conservando el resto del archivo."""
    values = {k: v for k, v in values.items() if k in _GTK2_KEYS and v}
    if not values:
        return []
    path = os.path.join(os.path.expanduser("~"), ".gtkrc-2.0")
    text = _read(path) or ""
    new = text
    for key, value in values.items():
        line = f'{key}="{value}"'
        pat = re.compile(rf"^[ \t]*{re.escape(key)}[ \t]*=.*$", re.M)
        if pat.search(new):
            new = pat.sub(lambda _m: line, new)
        else:
            if new and not new.endswith("\n"):
                new += "\n"
            new += line + "\n"
    if new == text:
        return []
    with open(path, "w", encoding="utf-8") as f:
        f.write(new)
    return [path]


def link_gtk4_theme(theme: str) -> list[str]:
    """libadwaita ignora gtk-theme-name: enlaza gtk.css, gtk-dark.css y assets del tema en ~/.config/gtk-4.0."""
    theme = theme.partition(":")[0].strip()
    if not theme:
        return []
    source = next((os.path.join(root, theme, "gtk-4.0") for root in _theme_dirs()
                   if os.path.isdir(os.path.join(root, theme, "gtk-4.0"))), "")
    folder = os.path.join(_config_home(), "gtk-4.0")
    changed = []
    for name in _GTK4_LINKS:
        target = os.path.join(source, name) if source else ""
        dest = os.path.join(folder, name)
        if os.path.lexists(dest) and not os.path.islink(dest):
            continue
        if target and os.path.exists(target):
            if os.path.islink(dest) and os.readlink(dest) == target:
                continue
            os.makedirs(folder, exist_ok=True)
            temp = f"{dest}.kontrol-tmp"
            if os.path.lexists(temp):
                os.remove(temp)
            os.symlink(target, temp)
            os.replace(temp, dest)
            changed.append(dest)
        elif os.path.islink(dest):
            os.remove(dest)
            changed.append(dest)
    return changed


# Acento de loaf (gestor de archivos)

def loaf_accent_name(theme: str) -> str:
    """«Cobalt» → «cuerdos-cobalt»."""
    name = theme.partition(":")[0].strip().lower().replace(" ", "-")
    if name.startswith("cuerdos-"):
        name = name[len("cuerdos-"):]
    return f"cuerdos-{name}" if name else ""


def apply_loaf_accent(theme: str) -> list[str]:
    """Pone "accentName": "cuerdos-<tema>" en ~/.config/loaf/config.json."""
    import json
    accent = loaf_accent_name(theme)
    folder = os.path.join(_config_home(), "loaf")
    path = os.path.join(folder, "config.json")
    if not accent or not os.path.isdir(folder):
        return []
    data: dict = {}
    try:
        with open(path, encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            data = loaded
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        return []              # JSON ilegible: mejor no pisarlo
    if data.get("accentName") == accent:
        return []
    data["accentName"] = accent
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except OSError:
        return []
    return [path]


# Recarga de Qt

def reload_qt() -> list[str]:
    """Pide a las aplicaciones Qt en marcha que vuelvan a leer tema, paleta e iconos, sin cerrar la sesión: •…"""
    done: list[str] = []
    for tool in ("qt5ct", "qt6ct"):
        path = os.path.join(_config_home(), tool, f"{tool}.conf")
        try:
            with open(path, "rb") as fh:
                data = fh.read()
            with open(path, "wb") as fh:
                fh.write(data)
            done.append(path)
        except OSError:
            continue
    sender = shutil.which("dbus-send")
    if sender:
        signals = [(0, 0), (2, 0)] + [(4, group) for group in range(4)]
        sent = False
        for change, arg in signals:
            try:
                rc = subprocess.run(
                    [sender, "--session", "--type=signal", "/KGlobalSettings",
                     "org.kde.KGlobalSettings.notifyChange",
                     f"int32:{change}", f"int32:{arg}"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=5, check=False).returncode
                sent = sent or rc == 0
            except (OSError, subprocess.TimeoutExpired):
                break
        if sent:
            done.append("D-Bus: org.kde.KGlobalSettings")
    return done

