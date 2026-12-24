"""common.py — Utilidades compartidas de Kontrol (iconos, MIME, usuarios)"""
import os
import re
import subprocess
import configparser
from collections import defaultdict
import grp

from PySide6.QtCore  import QStandardPaths
from PySide6.QtGui   import QIcon
from PySide6.QtWidgets import QApplication

# Caché de iconos
_icon_cache: dict = {}

def cached_icon(name: str) -> QIcon:
    if not name:
        return QIcon()
    if name not in _icon_cache and name.endswith(".svg"):
        # Icono propio de data/: se tiñe con el color de texto de la paleta.
        from PySide6.QtGui import QPalette
        from core.paths import data_file
        from core.widgets import svg_pixmap
        px = svg_pixmap(data_file(name),
                        QApplication.palette().color(QPalette.ColorRole.Text), 64)
        _icon_cache[name] = QIcon(px) if not px.isNull() else QIcon()
    if name not in _icon_cache:
        ico = QIcon.fromTheme(name)
        _icon_cache[name] = ico if not ico.isNull() else QIcon()
    return _icon_cache[name]

def std_icon(sp) -> QIcon:
    return QApplication.style().standardIcon(sp)

from core.engine import detect_desktop_environment


def desktop_environment_icon(de: str | None = None) -> str:
    de = de or detect_desktop_environment()
    return {
        "KDE": "kde", "GNOME": "gnome", "XFCE": "xfce4",
        "LXQt": "lxqt", "LXDE": "lxde", "MATE": "mate",
        "Cinnamon": "cinnamon", "Sway": "sway", "Hyprland": "hyprland",
        "Budgie": "budgie-desktop", "Deepin": "deepin", "Enlightenment": "enlightenment",
    }.get(de, "preferences-desktop")

# Refrescar cachés MIME / .desktop según el entorno
def refresh_mime_caches(extra_dirs: list[str] | None = None) -> list[str]:
    """Tras escribir mimeapps.list o crear/editar un .desktop, las distintas bases de escritorio mantienen sus…"""
    import shutil as _sh
    done: list[str] = []

    dirs = set(extra_dirs or [])
    dirs.add(QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.ApplicationsLocation))
    for d in QStandardPaths.standardLocations(
            QStandardPaths.StandardLocation.GenericDataLocation):
        dirs.add(os.path.join(d, 'applications'))

    # GNOME / XFCE / LXQt / MATE / Cinnamon — todas leen mimeinfo.cache, generado por update-desktop-database…
    udd = _sh.which("update-desktop-database")
    if udd:
        for d in dirs:
            if os.path.isdir(d):
                try:
                    subprocess.run([udd, d], capture_output=True, text=True, timeout=10)
                except Exception:
                    pass
        done.append("update-desktop-database")

    # KDE Plasma — necesita reconstruir la caché sycoca (KSycoca) para que KDE detecte nuevos .desktop y cambios de…
    for kb in ("kbuildsycoca6", "kbuildsycoca5"):
        path = _sh.which(kb)
        if path:
            try:
                subprocess.run([path], capture_output=True, text=True, timeout=15)
                done.append(kb)
            except Exception:
                pass
            break

    return done

# Caché de .desktop
_all_desktops_cache: dict | None = None
_desktop_mime_cache: dict | None = None
_visible_apps_cache: list | None = None

def _read_desktop_file(path: str) -> configparser.ConfigParser:
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        cfg.read_file(f)
    return cfg

def applications_dirs() -> list[str]:
    """Todos los directorios `applications/` donde puede haber .desktop, en orden de prioridad (usuario primero)."""
    home = os.path.expanduser("~")
    cand: list[str] = [QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.ApplicationsLocation)]
    cand += QStandardPaths.standardLocations(
        QStandardPaths.StandardLocation.ApplicationsLocation)
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    cand += [os.path.join(data_home, "applications")]
    cand += [os.path.join(d, "applications") for d in data_dirs if d]
    cand += [
        "/usr/local/share/applications", "/usr/share/applications",
        os.path.join(data_home, "flatpak", "exports", "share", "applications"),
        "/var/lib/flatpak/exports/share/applications",
        "/var/lib/snapd/desktop/applications",
        os.path.join(home, ".nix-profile", "share", "applications"),
        "/run/current-system/sw/share/applications",
    ]
    out, seen = [], set()
    for d in cand:
        d = os.path.normpath(d)
        if d not in seen and os.path.isdir(d):
            seen.add(d)
            out.append(d)
    return out

def get_desktop_caches():
    """Devuelve (todos, por_mime): todos    {desktop-id: ruta}  — todas las apps instaladas (incluye subcarpetas)…"""
    global _all_desktops_cache, _desktop_mime_cache, _visible_apps_cache
    if _all_desktops_cache is not None:
        return _all_desktops_cache, _desktop_mime_cache
    _all_desktops_cache = {}
    _desktop_mime_cache = defaultdict(list)
    visible: list[str] = []
    for d in applications_dirs():
        for root, _dirs, files in os.walk(d):
            rel = os.path.relpath(root, d)
            prefix = "" if rel == "." else rel.replace(os.sep, "-") + "-"
            for f in files:
                if not f.endswith('.desktop'):
                    continue
                did = prefix + f
                if did in _all_desktops_cache:
                    continue
                path = os.path.join(root, f)
                try:
                    cfg = _read_desktop_file(path)
                    if 'Desktop Entry' not in cfg:
                        continue
                    e = cfg['Desktop Entry']
                    if e.get('Hidden', '').lower() == 'true':
                        continue
                    if e.get('Type', 'Application') != 'Application':
                        continue
                    _all_desktops_cache[did] = path
                    if e.get('NoDisplay', '').lower() != 'true':
                        visible.append(did)
                    for m in e.get('MimeType', '').split(';'):
                        m = m.strip()
                        if m and did not in _desktop_mime_cache[m]:
                            _desktop_mime_cache[m].append(did)
                except Exception:
                    pass
    _visible_apps_cache = visible
    return _all_desktops_cache, _desktop_mime_cache

def all_visible_apps() -> list[str]:
    """IDs de todas las aplicaciones instaladas que un menú mostraría (sin NoDisplay), ordenadas por nombre."""
    get_desktop_caches()
    ad = _all_desktops_cache or {}
    def key(a):
        return MimeAppsIO.desktop_info(ad.get(a, ''))[0].lower()
    return sorted(_visible_apps_cache or [], key=key)

def invalidate_desktop_cache():
    global _all_desktops_cache, _desktop_mime_cache, _visible_apps_cache
    _all_desktops_cache = None
    _desktop_mime_cache = None
    _visible_apps_cache = None

# MimeAppsIO
_mimeapps_cache: dict = {}

def _desktop_names() -> list[str]:
    cur = os.environ.get("XDG_CURRENT_DESKTOP", "")
    return [x.strip().lower() for x in cur.split(":") if x.strip()]

class MimeAppsIO:
    @staticmethod
    def _config_home() -> str:
        return QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ConfigLocation)

    @staticmethod
    def user_path() -> str:
        return os.path.join(MimeAppsIO._config_home(), 'mimeapps.list')

    @staticmethod
    def user_override_paths() -> list[str]:
        """Ficheros `<escritorio>-mimeapps.list` del usuario."""
        out = []
        for de in _desktop_names():
            p = os.path.join(MimeAppsIO._config_home(), f'{de}-mimeapps.list')
            if os.path.exists(p):
                out.append(p)
        return out

    @staticmethod
    def system_paths() -> list[str]:
        """Ficheros de sistema, de mayor a menor prioridad."""
        names = _desktop_names()
        dirs: list[str] = []
        for d in (os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":"):
            if d: dirs.append(d)
        dirs.append("/etc")
        data = [os.path.join(MimeAppsIO._data_home(), 'applications')]
        for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":"):
            if d: data.append(os.path.join(d, 'applications'))
        out = []
        for base in dirs + data:
            for fn in [f'{n}-mimeapps.list' for n in names] + ['mimeapps.list']:
                p = os.path.join(base, fn)
                if os.path.exists(p) and p not in out and p != MimeAppsIO.user_path():
                    out.append(p)
        return out

    @staticmethod
    def _data_home() -> str:
        return os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")

    @staticmethod
    def lookup_paths() -> list[str]:
        """Orden real de consulta de GLib/XDG (de mayor a menor prioridad)."""
        return MimeAppsIO.user_override_paths() + [MimeAppsIO.user_path()] + MimeAppsIO.system_paths()

    @staticmethod
    def _parse(path: str) -> dict:
        result = {'defaults': {}, 'added': {}, 'removed': {}, 'extra': []}
        if not os.path.exists(path):
            return result
        section = None
        extra_sec = None
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith('#'):
                    continue
                if line.startswith('[') and line.endswith(']'):
                    section = line[1:-1]
                    if section not in ('Default Applications', 'Added Associations',
                                       'Removed Associations'):
                        extra_sec = [section]
                        result['extra'].append(extra_sec)
                    else:
                        extra_sec = None
                    continue
                if extra_sec is not None:
                    extra_sec.append(line)
                    continue
                if '=' not in line:
                    continue
                k, v = line.split('=', 1)
                k, v = k.strip(), v.strip()
                if section == 'Default Applications':
                    result['defaults'][k] = v
                elif section == 'Added Associations':
                    result['added'][k] = [x.strip() for x in v.split(';') if x.strip()]
                elif section == 'Removed Associations':
                    result['removed'][k] = [x.strip() for x in v.split(';') if x.strip()]
        return result

    @staticmethod
    def read(path: str) -> dict:
        """Lee el fichero; se vuelve a leer si cambió en disco (mtime)."""
        try:
            mt = os.stat(path).st_mtime_ns
        except OSError:
            mt = None
        hit = _mimeapps_cache.get(path)
        if hit is None or hit[0] != mt:
            hit = (mt, MimeAppsIO._parse(path))
            _mimeapps_cache[path] = hit
        return hit[1]

    @staticmethod
    def write(path: str, defaults: dict, added: dict):
        """Escribe las secciones gestionadas conservando 'Removed Associations' y cualquier otra sección que ya hubiera…"""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        old = MimeAppsIO._parse(path)
        tmp = path + '.kontrol-tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write('[Default Applications]\n')
            for m, a in sorted(defaults.items()):
                f.write(f'{m}={a}\n')
            f.write('\n[Added Associations]\n')
            for m, apps in sorted(added.items()):
                if apps:
                    f.write(f'{m}={";".join(apps)};\n')
            if old['removed']:
                f.write('\n[Removed Associations]\n')
                for m, apps in sorted(old['removed'].items()):
                    f.write(f'{m}={";".join(apps)};\n')
            for sec in old['extra']:
                f.write(f'\n[{sec[0]}]\n')
                for l in sec[1:]:
                    f.write(l + '\n')
        os.replace(tmp, path)
        _mimeapps_cache.pop(path, None)

    @staticmethod
    def sync_overrides(defaults: dict):
        """Propaga los predeterminados elegidos a los `<DE>-mimeapps.list` del usuario que ya existan (solo los tipos…"""
        for p in MimeAppsIO.user_override_paths():
            cur = MimeAppsIO._parse(p)
            changed = False
            for m, a in defaults.items():
                if m in cur['defaults'] and cur['defaults'][m] != a:
                    cur['defaults'][m] = a
                    changed = True
            if changed:
                MimeAppsIO.write(p, cur['defaults'], cur['added'])

    @staticmethod
    def get_default(mime: str) -> str | None:
        """Aplicación predeterminada efectiva: la primera de la lista de la entrada de mayor prioridad que esté…"""
        ad, _ = get_desktop_caches()
        fallback = None
        for p in MimeAppsIO.lookup_paths():
            v = MimeAppsIO.read(p)['defaults'].get(mime)
            if not v:
                continue
            ids = [x.strip() for x in v.split(';') if x.strip()]
            for a in ids:
                if a in ad:
                    return a
            fallback = fallback or (ids[0] if ids else None)
        return fallback

    @staticmethod
    def mime_family(mime: str) -> tuple[list[str], list[str]]:
        """(propios, heredados): el propio tipo + alias, y sus tipos padre (p."""
        from PySide6.QtCore import QMimeDatabase
        db = QMimeDatabase()
        own, inherited = [mime], []
        t = db.mimeTypeForName(mime)
        if t.isValid():
            own = [t.name()] + [a for a in t.aliases() if a != t.name()]
            if mime not in own:
                own.append(mime)
            inherited = [a for a in t.allAncestors()
                         if a not in own and a != 'application/octet-stream']
        return own, inherited

    @staticmethod
    def apps_for(mime: str, extra: dict | None = None, include_inherited: bool = True) -> list[str]:
        ad, dc = get_desktop_caches()
        own, inherited = MimeAppsIO.mime_family(mime)
        first: set = set()
        for m in own:
            first.update(dc.get(m, []))
        for p in MimeAppsIO.lookup_paths():
            data = MimeAppsIO.read(p)
            for m in own:
                first.update(data['added'].get(m, []))
        if extra:
            for m in own:
                first.update(extra.get(m, []))
        # Quitar las asociaciones que el usuario eliminó explícitamente.
        removed: set = set()
        for p in MimeAppsIO.lookup_paths():
            for m in own:
                removed.update(MimeAppsIO.read(p)['removed'].get(m, []))
        first -= (removed - set((extra or {}).get(mime, [])))
        second: set = set()
        if include_inherited:
            for m in inherited:
                second.update(dc.get(m, []))
        second -= first
        def ok(a):
            return a in ad or (extra and any(a in extra.get(m, []) for m in own))
        return sorted(a for a in first if ok(a)) + sorted(a for a in second if ok(a))

    @staticmethod
    def desktop_info(path: str) -> tuple:
        if not path or not os.path.exists(path):
            return ('Desconocido', [], '', {})
        try:
            cfg = _read_desktop_file(path)
        except Exception:
            return ('Desconocido', [], '', {})
        if 'Desktop Entry' not in cfg:
            return ('Desconocido', [], '', {})
        e = cfg['Desktop Entry']
        name    = e.get('Name', os.path.basename(path))
        generic = e.get('GenericName', '')
        display = f"{name} ({generic})" if generic else name
        icon    = e.get('Icon', '')
        mime    = e.get('MimeType', '')
        mimes   = [m.strip() for m in mime.split(';') if m.strip()]
        info = {'Name': name, 'GenericName': generic, 'Comment': e.get('Comment', ''),
                'Exec': e.get('Exec', ''), 'Icon': icon,
                'Categories': e.get('Categories', ''), 'MimeType': mime, 'Path': path}
        return display, mimes, icon, info

# Categorías MIME
COMMON_MIMES = {
    "text/plain","text/html","text/css","text/javascript","text/xml","text/csv",
    "application/x-shellscript","image/jpeg","image/png","image/gif","image/webp",
    "image/svg+xml","image/bmp","audio/mpeg","audio/ogg","audio/flac","audio/wav",
    "video/mp4","video/webm","video/x-matroska","video/ogg","video/x-msvideo",
    "application/pdf","application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.oasis.opendocument.text",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/zip","application/x-tar","application/x-7z-compressed",
    "application/json","inode/directory","message/rfc822",
}

CATEGORY_INFO = {
    "application": ("Aplicaciones", "application-x-executable"),
    "audio":       ("Audio",        "audio-x-generic"),
    "font":        ("Fuentes",      "font-x-generic"),
    "image":       ("Imágenes",     "image-x-generic"),
    "inode":       ("Nodos",        "drive-harddisk"),
    "message":     ("Mensajes",     "mail-message"),
    "text":        ("Texto",        "text-x-generic"),
    "video":       ("Vídeo",        "video-x-generic"),
}

def cat_display(cat: str) -> tuple:
    info = CATEGORY_INFO.get(cat, (cat, ""))
    return info[0], info[1]

# Usuarios
INVALID_SHELLS = {
    '/usr/sbin/nologin','/bin/false','/sbin/nologin',
    '/usr/bin/nologin','/bin/sync','/usr/bin/false'
}
INVALID_HOMES = {'/nonexistent','/var/lib/libvirt','/'}

def is_real_user(u) -> bool:
    """Solo cuentas humanas: UID >= 1000, shell interactiva, home válido."""
    return (u.pw_uid >= 1000
            and u.pw_shell not in INVALID_SHELLS
            and u.pw_dir not in INVALID_HOMES)

def get_user_groups(username: str) -> list[str]:
    try:
        r = subprocess.run(['id', '-Gn', username], capture_output=True, text=True)
        if r.returncode == 0:
            return r.stdout.strip().split()
    except Exception:
        pass
    return []

def is_admin(username: str) -> bool:
    for g in ('sudo', 'wheel', 'adm'):
        try:
            grp.getgrnam(g)
            if username in get_user_groups(username) and g in get_user_groups(username):
                return True
            # simpler check
            gr = grp.getgrnam(g)
            if username in gr.gr_mem:
                return True
        except KeyError:
            pass
    return False

def get_available_shells() -> list[str]:
    shells = []
    try:
        with open('/etc/shells') as f:
            for line in f:
                s = line.strip()
                if (s and not s.startswith('#') and os.path.exists(s)
                        and s not in INVALID_SHELLS and s not in shells):
                    shells.append(s)
    except Exception:
        pass
    return shells or ['/bin/bash']

def password_strength(pw: str) -> tuple[int, str]:
    if len(pw) < 6:
        return 0, "Muy débil"
    s = 0
    if len(pw) >= 8:               s += 1
    if re.search(r'[A-Z]', pw):    s += 1
    if re.search(r'[0-9]', pw):    s += 1
    if re.search(r'[^A-Za-z0-9]', pw): s += 1
    return s, ["Débil","Regular","Buena","Fuerte","Muy fuerte"][s]

