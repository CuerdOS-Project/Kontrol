"""Panel Limine: personalización segura y edición de limine.conf."""
from __future__ import annotations

import difflib
import os
import re
import shlex
import shutil
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QRegularExpression, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QIcon, QPainter, QPalette,
    QRegularExpressionValidator, QTextCharFormat, QTextCursor,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QColorDialog, QComboBox,
    QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLayout, QLineEdit, QListWidget, QListWidgetItem,
    QMenu, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
    QSplitter, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTabWidget,
    QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from core import engine
from core.common import cached_icon
from core.primary_button import PrimaryButton
from core.translations import tr
from core.widgets import AuthUnlockBar, report_privileged_error
from core.theme import GroupBox


_CONFIG_CANDIDATES = [
    "/boot/EFI/BOOT/limine.conf",
    "/boot/EFI/limine/limine.conf",
    "/boot/EFI/Limine/limine.conf",
    "/boot/limine/limine.conf",
    "/boot/limine.conf",
    "/boot/efi/EFI/BOOT/limine.conf",
    "/boot/efi/EFI/limine/limine.conf",
    "/boot/efi/EFI/Limine/limine.conf",
    "/efi/EFI/BOOT/limine.conf",
    "/efi/EFI/limine/limine.conf",
    "/efi/EFI/Limine/limine.conf",
    "/efi/limine/limine.conf",
    "/limine/limine.conf",
    "/limine.conf",
]
_IMAGE_EXTENSIONS = {".bmp", ".png", ".jpg", ".jpeg", ".qoi"}
_OPTION_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*:\s*(.*?)\s*$")
_ENTRY_RE = re.compile(r"^\s*/+\+?.+\s*$")
_MACRO_RE = re.compile(r"^\s*\$\{[A-Za-z0-9_]+\}\s*=.*$")


def find_config_files() -> list[str]:
    """Detecta configs en las ubicaciones estándar de Limine, sin asumir una ESP."""
    found: list[str] = []
    for candidate in _CONFIG_CANDIDATES:
        if os.path.isfile(candidate):
            real = os.path.realpath(candidate)
            if real not in found:
                found.append(real)

    # FAT suele ser insensible a mayúsculas.
    roots = ("/boot", "/efi", "/boot/efi")
    for root in roots:
        if not os.path.isdir(root):
            continue
        for current, dirs, files in os.walk(root):
            rel = os.path.relpath(current, root)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            dirs[:] = [d for d in dirs if d not in {"proc", "sys", "dev"}]
            if depth >= 5:
                dirs[:] = []
            for name in files:
                if name.lower() == "limine.conf":
                    path = os.path.realpath(os.path.join(current, name))
                    if path not in found:
                        found.append(path)
    return found


def _global_end(lines: list[str]) -> int:
    for i, line in enumerate(lines):
        if _ENTRY_RE.match(line.rstrip("\r\n")):
            return i
    return len(lines)


def read_global_options(text: str) -> dict[str, str]:
    lines = text.splitlines()
    end = _global_end(lines)
    values: dict[str, str] = {}
    for line in lines[:end]:
        match = _OPTION_RE.match(line)
        if match:
            values[match.group(1).lower()] = match.group(2)
    return values


def update_global_options(text: str, updates: dict[str, str | None]) -> str:
    """Actualiza opciones globales conservando comentarios y entradas de menú."""
    lines = text.splitlines(keepends=True)
    end = _global_end([line.rstrip("\r\n") for line in lines])
    normalized = {key.lower(): value for key, value in updates.items()}
    seen: set[str] = set()
    prefix: list[str] = []
    for line in lines[:end]:
        match = _OPTION_RE.match(line.rstrip("\r\n"))
        if not match or match.group(1).lower() not in normalized:
            prefix.append(line)
            continue
        key = match.group(1).lower()
        value = normalized[key]
        if value is None:
            continue
        if key not in seen:
            prefix.append(f"{match.group(1)}: {value}\n")
            seen.add(key)
        # Limine permite varias opciones wallpaper; para la edición de tema se conserva solo la opción elegida por Kontrol.

    added = [f"{key}: {value}\n" for key, value in updates.items()
             if value is not None and key.lower() not in seen]
    # Las opciones nuevas van dentro del bloque global, antes de la línea en blanco que lo separa de las entradas de menú.
    trailing: list[str] = []
    while prefix and not prefix[-1].strip():
        trailing.insert(0, prefix.pop())
    if prefix and not prefix[-1].endswith("\n"):
        prefix[-1] += "\n"
    rest = lines[end:]
    if rest and not trailing:
        trailing = ["\n"]
    result = prefix + added + trailing + rest
    joined = "".join(result)
    if joined and not joined.endswith("\n"):
        joined += "\n"
    return joined


def validate_config(text: str) -> tuple[list[str], list[str]]:
    """Validación defensiva de estructura; no intenta sustituir al parser Limine."""
    errors: list[str] = []
    warnings: list[str] = []
    seen_entry = False
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r\n")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if len(line) > 4095:
            errors.append(tr("Limine line too long").format(line=number))
            continue
        if _ENTRY_RE.match(line):
            seen_entry = True
            continue
        if _MACRO_RE.match(line):
            if seen_entry:
                warnings.append(tr("Limine global option order warning").format(line=number))
            continue
        if _OPTION_RE.match(line):
            if seen_entry:
                match = _OPTION_RE.match(line)
                if match and match.group(1).lower() in {
                    "timeout", "quiet", "graphics", "wallpaper", "wallpaper_style",
                    "interface_branding", "interface_branding_colour",
                    "interface_branding_color", "interface_help_colour",
                    "interface_help_color", "interface_resolution", "editor_enabled",
                }:
                    warnings.append(tr("Limine global option order warning").format(line=number))
            continue
        warnings.append(tr("Limine syntax warning").format(line=number))
    return errors, list(dict.fromkeys(warnings))


def _mount_root(path: str) -> str:
    """Devuelve el punto de montaje que contiene path, leyendo /proc/mounts."""
    target = os.path.realpath(path)
    matches: list[str] = []
    try:
        with open("/proc/self/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                fields = line.split()
                if len(fields) < 2:
                    continue
                mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[1])
                mount = os.path.realpath(mount)
                if target == mount or target.startswith(mount.rstrip(os.sep) + os.sep):
                    matches.append(mount)
    except OSError:
        pass
    return max(matches, key=len) if matches else "/"


def _wallpaper_path(config_path: str, wallpaper: str) -> str:
    root = _mount_root(config_path)
    relative = os.path.relpath(wallpaper, root).replace(os.sep, "/")
    return f"boot():/{relative.lstrip('/')}"


def _wallpapers(root: str) -> list[str]:
    images: list[str] = []
    if not os.path.isdir(root):
        return images
    root = os.path.realpath(root)
    root_prune = {
        "proc", "sys", "dev", "run", "tmp", "var", "usr", "home", "root",
        "etc", "opt", "media", "mnt", "srv",
    }
    for current, dirs, files in os.walk(root):
        rel = os.path.relpath(current, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth >= 5:
            dirs[:] = []
        dirs[:] = [d for d in dirs if not d.startswith((".", "lost+found"))
                   and not (root == "/" and depth == 0 and d in root_prune)]
        for name in files:
            if Path(name).suffix.lower() in _IMAGE_EXTENSIONS:
                images.append(os.path.join(current, name))
    return sorted(images, key=str.casefold)


# Formatos de Kontrol para Limine
LSAV_EXT, LMI_EXT, LME_EXT = ".lsav", ".lmi", ".lme"
_THEME_KEYS = frozenset({
    "wallpaper", "wallpaper_style", "backdrop", "graphics",
    "interface_branding", "interface_branding_colour", "interface_branding_color",
    "interface_help_colour", "interface_help_color",
    "interface_help_colour_bright", "interface_help_color_bright",
    "interface_resolution", "term_font", "term_font_size", "term_font_scale",
    "term_font_spacing", "term_align", "term_margin", "term_margin_gradient",
    "term_palette", "term_palette_bright", "term_background", "term_foreground",
    "term_background_bright", "term_foreground_bright",
})
_COLOR_ALIASES = {"colour": "color", "color": "colour"}
_MAX_PACK_BYTES = 1024 * 1024


def _alias_key(key: str) -> str | None:
    """interface_*_colour <-> interface_*_color (Limine acepta ambas)."""
    for a, b in _COLOR_ALIASES.items():
        if a in key:
            return key.replace(a, b)
    return None


def pack_theme(path: str, options: dict[str, str]) -> None:
    """Escribe un tema .lme: opciones globales de Limine, una por línea."""
    lines = [f"{k}: {v}" for k, v in options.items() if k in _THEME_KEYS and v != ""]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def read_theme_pack(path: str) -> dict[str, str]:
    """Lee un .lme (texto con opciones «clave: valor», # comentarios)."""
    if os.path.getsize(path) > _MAX_PACK_BYTES:
        raise ValueError("theme pack too large")
    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(str(e)) from e
    opts: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.rstrip("\r\n")
        if not line.strip() or line.strip().startswith("#"):
            continue
        if _ENTRY_RE.match(line) or _MACRO_RE.match(line):
            raise ValueError("a theme pack cannot contain boot entries or macros")
        m = _OPTION_RE.match(line)
        if not m:
            raise ValueError(f"invalid line: {line[:60]}")
        key, value = m.group(1).lower(), m.group(2)
        if key not in _THEME_KEYS:
            continue
        if ("colour" in key or "color" in key or key == "backdrop"
                or key.startswith("term_background") or key.startswith("term_foreground")):
            for part in value.strip().strip('"').split(";"):
                part = part.strip().lstrip("#")
                if part and not re.fullmatch(r"[0-9A-Fa-f]{6,8}", part):
                    raise ValueError(f"invalid color in {key}")
        opts[key] = value
    if not opts:
        raise ValueError("no theme options found")
    return opts


def list_backups(config_path: str) -> list[str]:
    """Copias .lsav (y las .kontrol-backup-* antiguas) junto a la configuración, de la más reciente a la más antigua."""
    folder = os.path.dirname(config_path) or "/"
    base = os.path.basename(config_path)
    found = []
    try:
        for name in os.listdir(folder):
            if name.startswith(base + ".") and (
                    name.endswith(LSAV_EXT) or ".kontrol-backup-" in name):
                found.append(os.path.join(folder, name))
    except OSError:
        pass
    return sorted(found, key=lambda f: os.path.getmtime(f), reverse=True)


# Entradas de arranque
_ENTRY_HEADER_RE = re.compile(r"^(/+)(\+?)\s*(.*?)\s*$")

_ENTRY_TEMPLATES = {
    "linux": ("protocol: linux\n"
              "path: boot():/vmlinuz-linux\n"
              "cmdline: root=UUID=XXXX rw quiet\n"
              "module_path: boot():/initramfs-linux.img\n"),
    "efi": ("protocol: efi\n"
            "path: boot():/EFI/Microsoft/Boot/bootmgfw.efi\n"),
    "custom": "protocol: \n",
}


def parse_entries(text: str) -> tuple[list[str], list[dict]]:
    """Separa el texto en (líneas globales, entradas)."""
    lines = text.splitlines(keepends=True)
    end = _global_end([ln.rstrip("\r\n") for ln in lines])
    entries: list[dict] = []
    for number, line in enumerate(lines[end:], end + 1):
        m = _ENTRY_HEADER_RE.match(line.rstrip("\r\n"))
        if m and _ENTRY_RE.match(line.rstrip("\r\n")):
            entries.append({"level": len(m.group(1)), "expanded": bool(m.group(2)),
                            "name": m.group(3), "header": line, "body": [], "line": number})
        elif entries:
            entries[-1]["body"].append(line)
    return lines[:end], entries


def build_entries_text(prefix: list[str], entries: list[dict]) -> str:
    out = list(prefix)
    for e in entries:
        header = "/" * e["level"] + ("+" if e["expanded"] else "") + e["name"] + "\n"
        out.append(header)
        out.extend(e["body"])
    joined = "".join(out)
    if joined and not joined.endswith("\n"):
        joined += "\n"
    return joined


def format_entry_body(body: str) -> list[str]:
    """Convierte el texto libre del diálogo en líneas indentadas (4 espacios)."""
    result = []
    for raw in body.splitlines():
        stripped = raw.strip()
        result.append(f"    {stripped}\n" if stripped else "\n")
    return result


# Análisis de entradas, validación y rutas de arranque
_LINUX_LIKE = {"linux"}
_PATH_REQUIRED = {"linux", "multiboot", "multiboot1", "multiboot2", "limine",
                  "efi", "efi_chainload"}
_PATH_KEYS = ("path", "kernel_path", "image_path", "module_path", "dtb_path")
_CMDLINE_KEYS = ("cmdline", "kernel_cmdline")
_FALLBACK_RE = re.compile(r"fallback|recovery|rescue|respaldo|safe[-_ ]?mode|snapshot",
                          re.IGNORECASE)
_DEBUG_RE = re.compile(
    r"(?:^|\s)(?:debug|single|emergency|rd\.break|rd\.debug|ignore_loglevel|"
    r"init=/\S*sh|systemd\.unit=(?:rescue|emergency)\S*|loglevel=[5-7]|"
    r"systemd\.log_level=(?:debug|info)|earlyprintk\S*)(?=\s|$)")
_UUID_RE = re.compile(
    r"^(?:[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
    r"|[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}|[0-9A-Fa-f]{16})$")
_PARTUUID_RE = re.compile(
    r"^(?:[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
    r"|[0-9A-Fa-f]{8}-[0-9A-Fa-f]{2})$")
_BOOT_PATH_RE = re.compile(r"^(boot|hdd|odd|guid|uuid|fslabel)\(([^)]*)\):(.*)$")
_DEFAULT_HEX = "00aaaa"          # color por defecto de interface_branding_colour


def entry_options(body) -> list[tuple[str, str]]:
    """Pares (clave, valor) de las líneas «clave: valor» del cuerpo de una entrada."""
    opts: list[tuple[str, str]] = []
    for raw in body:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _OPTION_RE.match(line)
        if m:
            opts.append((m.group(1).lower(), m.group(2)))
    return opts


def entry_info(body) -> dict:
    """Resumen de una entrada: protocolo, kernel/ejecutable, cmdline, módulos e insignias."""
    opts = entry_options(body)

    def first(keys) -> str:
        for k, v in opts:
            if k in keys:
                return v
        return ""

    info = {
        "protocol": first(("protocol",)).lower(),
        "path": first(("path", "kernel_path", "image_path")),
        "cmdline": first(_CMDLINE_KEYS),
        "modules": [v for k, v in opts if k == "module_path"],
    }
    return info


def entry_badges(name: str, info: dict) -> list[str]:
    """Insignias discretas: «fallback» (respaldo) y «debug» (parámetros de depuración)."""
    badges: list[str] = []
    haystack = " ".join([name, info.get("path", ""), *info.get("modules", [])])
    if _FALLBACK_RE.search(haystack):
        badges.append("fallback")
    if _DEBUG_RE.search(info.get("cmdline", "")):
        badges.append("debug")
    return badges


def _cmdline_ids(cmdline: str) -> list[tuple[str, str]]:
    """Valores root=UUID=… / root=PARTUUID=… de la línea de comandos."""
    found = []
    for token in cmdline.split():
        m = re.match(r'^root="?(UUID|PARTUUID)=([^"]*)"?$', token, re.IGNORECASE)
        if m:
            found.append((m.group(1).upper(), m.group(2)))
    return found


def validate_entry(body) -> tuple[list[str], list[str]]:
    """Valida una entrada (errores bloqueantes, avisos) sin tocar el disco."""
    errors: list[str] = []
    warnings: list[str] = []
    info = entry_info(body)
    proto = info["protocol"]
    if not proto:
        errors.append(tr("Missing protocol option. Fix: add a line such as “protocol: linux” (or “protocol: efi”) inside the entry."))
        return errors, warnings
    if proto in _PATH_REQUIRED and not info["path"].strip():
        errors.append(tr("Missing path. Fix: add a “path:” line with the kernel or program to start, for example boot():/vmlinuz-linux."))
    for key, value in entry_options(body):
        if key == "module_path" and not value.strip():
            warnings.append(tr("module_path is empty. Fix: write the initramfs file after “module_path:” or delete that line."))
    if proto in _LINUX_LIKE:
        cmd = info["cmdline"].strip()
        if not cmd:
            warnings.append(tr("The command line is empty; Linux usually needs root=… Fix: add “cmdline: root=UUID=… rw” (see the UUID column of the command “lsblk -f”)."))
        elif not re.search(r"(?:^|\s)root=", cmd):
            warnings.append(tr("The command line has no root= parameter. Fix: add root=UUID=<id of your system partition> unless the kernel has it built in."))
        for kind, value in _cmdline_ids(cmd):
            regex = _PARTUUID_RE if kind == "PARTUUID" else _UUID_RE
            if not regex.match(value):
                warnings.append(tr("The {kind} \"{value}\" in the command line is malformed. Fix: copy the exact value from the command “lsblk -f”.")
                                .format(kind=kind, value=value))
    return errors, warnings


def resolve_boot_path(value: str, root: str) -> str | None:
    """Ruta local de un path Limine «boot():/…»; None si no se puede comprobar."""
    v = value.strip().strip('"')
    if "${" in v:
        return None
    m = _BOOT_PATH_RE.match(v)
    if not m or m.group(1) != "boot" or m.group(2).strip():
        return None
    rel = m.group(3).split("#", 1)[0].lstrip("/")
    if not rel:
        return None
    return os.path.join(root, rel)


def _entry_has_children(entries: list[dict], idx: int) -> bool:
    return idx + 1 < len(entries) and entries[idx + 1]["level"] > entries[idx]["level"]


def entry_path(entries: list[dict], idx: int) -> str:
    """Ruta «Padre/Hijo» de una entrada, con #N para nombres duplicados entre hermanas."""
    chain: list[int] = []
    level = entries[idx]["level"]
    i = idx
    chain.append(i)
    while level > 1:
        i -= 1
        while i >= 0 and entries[i]["level"] >= level:
            i -= 1
        if i < 0:
            break
        level = entries[i]["level"]
        chain.append(i)
    parts = []
    for i in reversed(chain):
        name, lvl = entries[i]["name"], entries[i]["level"]
        # hermanas anteriores con el mismo nombre (mismo padre)
        dup = 0
        j = i - 1
        while j >= 0 and entries[j]["level"] >= lvl:
            if entries[j]["level"] == lvl and entries[j]["name"] == name:
                dup += 1
            j -= 1
        parts.append(name if not dup else f"{name}#{dup + 1}")
    return "/".join(parts)


def resolve_default_entry(entries: list[dict], value: str) -> int | None:
    """Índice (en `entries`) al que apunta default_entry: número 1-based o ruta «A/B»."""
    value = (value or "1").strip().strip('"')
    if value.isdigit():
        top = [i for i, e in enumerate(entries) if e["level"] == 1]
        n = int(value)
        return top[n - 1] if 1 <= n <= len(top) else None
    level, start, end, found = 1, 0, len(entries), None
    for part in value.split("/"):
        name, _, nth = part.partition("#")
        want = int(nth) if nth.isdigit() else 1
        count, found = 0, None
        i = start
        while i < end:
            e = entries[i]
            if e["level"] < level:
                break
            if e["level"] == level and e["name"] == name:
                count += 1
                if count == want:
                    found = i
                    break
            i += 1
        if found is None:
            return None
        start = found + 1
        end = start
        while end < len(entries) and entries[end]["level"] > level:
            end += 1
        level += 1
    return found


def default_entry_value(entries: list[dict], idx: int) -> str:
    """Valor de default_entry para la entrada idx: número si es de primer nivel, ruta si no."""
    if entries[idx]["level"] == 1:
        return str(sum(1 for e in entries[:idx + 1] if e["level"] == 1))
    return entry_path(entries, idx)


def diagnose_config(text: str, config_path: str | None) -> dict:
    """Diagnóstico completo: sintaxis, entradas, default_entry y existencia de archivos.

    Devuelve errors / warnings (sintaxis, como validate_config), issues (entradas,
    rutas y default_entry) y contadores de rutas comprobadas.
    """
    errors, warnings = validate_config(text)
    issues: list[str] = []
    checked = found = missing = skipped = 0
    root = _mount_root(config_path) if config_path else ""
    options = read_global_options(text)
    _prefix, entries = parse_entries(text)

    def check(label: str, key: str, value: str, line: int | None = None) -> None:
        nonlocal checked, found, missing, skipped
        if not value.strip():
            return
        local = resolve_boot_path(value, root) if root else None
        if local is None:
            skipped += 1
            return
        checked += 1
        if os.path.exists(local):
            found += 1
        else:
            missing += 1
            where = f"({tr('line {line}').format(line=line)}) " if line else ""
            issues.append(label + where + tr(
                "{key}: file not found ({path}). Fix: check the file name on the boot partition, "
                "or pick an installed kernel with “Add system or kernel…”.").format(key=key, path=local))

    for i, e in enumerate(entries):
        head = e.get("line")
        label = f"[{e['name']}] " + (f"({tr('line {line}').format(line=head)}) " if head else "")
        info = entry_info(e["body"])
        if _entry_has_children(entries, i) and not info["protocol"]:
            continue                      # carpeta de sub-entradas
        e_errors, e_warnings = validate_entry(e["body"])
        issues.extend(label + m for m in e_errors + e_warnings)
        for offset, raw in enumerate(e["body"], 1):
            m = _OPTION_RE.match(raw.strip())
            if m and m.group(1).lower() in _PATH_KEYS and head:
                check(f"[{e['name']}] ", m.group(1).lower(), m.group(2), head + offset)
    if "wallpaper" in options:
        check("", "wallpaper", options["wallpaper"])
    raw_default = options.get("default_entry")
    if raw_default is not None and entries and resolve_default_entry(entries, raw_default) is None:
        issues.append(tr("default_entry: {value} does not match any entry. Fix: use “Use as default” "
                         "on the entry you want.").format(value=raw_default))
    return {"errors": errors, "warnings": warnings, "issues": issues, "root": root,
            "checked": checked, "found": found, "missing": missing, "skipped": skipped}


def backup_origin(path: str) -> str:
    return "kontrol" if ".kontrol-backup-" in os.path.basename(path) else "lsav"


def format_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def select_backups_to_prune(items: list[tuple[str, float]], keep_last: int,
                            keep_days: int, now: float | None = None) -> list[str]:
    """Rutas a borrar: se conservan las `keep_last` más recientes (mínimo 1) y las de los últimos `keep_days` días."""
    now = time.time() if now is None else now
    ordered = sorted(items, key=lambda it: it[1], reverse=True)
    keep_last = max(1, keep_last)
    prune = []
    for pos, (path, mtime) in enumerate(ordered):
        if pos < keep_last:
            continue
        if keep_days > 0 and now - mtime <= keep_days * 86400:
            continue
        prune.append(path)
    return prune


def backup_diff(current: str, backup: str, limit: int = 400) -> tuple[list[str], bool]:
    """Diff unificado actual → copia (lo que cambiaría al restaurarla). Devuelve (líneas, truncado)."""
    lines = list(difflib.unified_diff(
        current.splitlines(), backup.splitlines(),
        fromfile="current", tofile="backup", n=2, lineterm=""))
    return (lines[:limit], True) if len(lines) > limit else (lines, False)


def _blend(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(int(a.red() * t + b.red() * (1 - t)), int(a.green() * t + b.green() * (1 - t)),
                  int(a.blue() * t + b.blue() * (1 - t)))


def _luminance(c: QColor) -> float:
    def ch(v: int) -> float:
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(c.red()) + 0.7152 * ch(c.green()) + 0.0722 * ch(c.blue())


def contrast_ratio(a: QColor, b: QColor) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def readable_muted(fg: QColor, bg: QColor, minimum: float = 4.5) -> QColor:
    """Color atenuado del texto secundario que mantiene al menos `minimum`:1 de contraste."""
    for t in (0.75, 0.82, 0.9, 1.0):
        c = _blend(fg, bg, t)
        if contrast_ratio(c, bg) >= minimum:
            return c
    return fg


_KERNEL_RE = re.compile(r"^(?:vmlinuz|bzImage|vmlinux|kernel)(?:-(.+))?$")


def detect_kernels(root: str) -> list[dict]:
    """Kernels instalados en el volumen de arranque (raíz y /boot): ruta, versión e initramfs asociados."""
    found: list[dict] = []
    for sub in ("", "boot"):
        folder = os.path.join(root, sub)
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        ucode = [n for n in names if n in ("intel-ucode.img", "amd-ucode.img")]
        for name in names:
            m = _KERNEL_RE.match(name)
            if not m or not os.path.isfile(os.path.join(folder, name)):
                continue
            version = m.group(1) or ""
            initrds = []
            if version:
                for cand in (f"initramfs-{version}.img", f"initrd.img-{version}",
                             f"initrd-{version}.img", f"initramfs-{version}"):
                    if cand in names:
                        initrds.append(cand)
                        break
            elif "initramfs-linux.img" in names:
                initrds.append("initramfs-linux.img")
            prefix = f"boot():/{sub}/" if sub else "boot():/"
            found.append({"name": name, "version": version, "path": prefix + name,
                          "initrds": [prefix + n for n in ucode + initrds]})
    return found


def detect_efi_apps(root: str) -> list[dict]:
    """Programas UEFI de otros sistemas (Windows, otras distros) en la ESP."""
    apps: list[dict] = []
    base = os.path.join(root, "EFI")
    try:
        vendors = sorted(os.listdir(base))
    except OSError:
        return apps
    nice = {"microsoft": "Windows", "boot": None, "limine": None}
    for vendor in vendors:
        label = nice.get(vendor.lower(), vendor)
        if label is None:
            continue
        top = os.path.join(base, vendor)
        for current, dirs, files in os.walk(top):
            dirs.sort()
            if os.path.relpath(current, top).count(os.sep) >= 2:
                dirs[:] = []
            for fname in sorted(files):
                low = fname.lower()
                if low.endswith(".efi") and "limine" not in low and low != "bootx64.efi":
                    rel = os.path.relpath(os.path.join(current, fname), base).replace(os.sep, "/")
                    apps.append({"label": label, "file": fname, "path": f"boot():/EFI/{rel}"})
    return apps


def reusable_cmdline(entries: list[dict]) -> str:
    """Línea de comandos a reutilizar: la de la primera entrada Linux o, si no hay, la del kernel en marcha."""
    for e in entries:
        info = entry_info(e["body"])
        if info["protocol"] == "linux" and info["cmdline"].strip():
            return info["cmdline"].strip()
    try:
        raw = Path("/proc/cmdline").read_text(encoding="utf-8").split()
    except OSError:
        return ""
    return " ".join(t for t in raw if not t.startswith(("BOOT_IMAGE=", "initrd=")))


def build_linux_body(kernel_path: str, initrds: list[str], cmdline: str) -> str:
    lines = ["protocol: linux", f"path: {kernel_path}"]
    if cmdline.strip():
        lines.append(f"cmdline: {cmdline.strip()}")
    lines += [f"module_path: {m}" for m in initrds]
    return "\n".join(lines) + "\n"


def build_efi_body(path: str) -> str:
    return f"protocol: efi\npath: {path}\n"


def friendly_subtitle(info: dict) -> str:
    """Descripción sin jerga para el modo sencillo: «Linux 7.3.6» o «Aplicación UEFI (bootmgfw.efi)»."""
    path = info.get("path", "")
    base = os.path.basename(path.split("#", 1)[0])
    if info.get("protocol") == "linux":
        m = _KERNEL_RE.match(base)
        version = m.group(1) if m and m.group(1) else ""
        return f"Linux {version}".strip()
    if info.get("protocol") in ("efi", "efi_chainload"):
        return tr("UEFI application") + (f" ({base})" if base else "")
    return info.get("protocol", "")


def human_summary(text: str) -> str:
    """Resumen en lenguaje llano de lo que hará el menú tras guardar."""
    opts = read_global_options(text)
    _prefix, entries = parse_entries(text)
    idx = resolve_default_entry(entries, opts.get("default_entry", "1")) if entries else None
    if idx is None:
        return tr("The configuration was saved.")
    name = entries[idx]["name"]
    timeout = opts.get("timeout", "5").strip().lower()
    m = re.match(r"\s*(\d+(?:\.\d+)?)", timeout)
    if timeout == "no":
        return tr("{name} is the default system. The boot menu will wait until you choose.").format(name=name)
    seconds = float(m.group(1)) if m else 5.0
    if seconds == 0:
        return tr("{name} will start immediately, without showing the menu.").format(name=name)
    return tr("{name} will start by default after {seconds} seconds.").format(
        name=name, seconds=format(seconds, ".2f").rstrip("0").rstrip("."))


class EntryDialog(QDialog):
    """Alta / edición de una entrada del menú de arranque."""

    def __init__(self, parent=None, name: str = "", body: str = "",
                 level: int = 1, editing: bool = False, is_folder: bool = False):
        super().__init__(parent)
        self._is_folder = is_folder     # entrada que agrupa sub-entradas: sin protocolo propio
        self.setWindowTitle(tr("Edit boot entry") if editing else tr("Add boot entry"))
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(name)
        self.name_edit.setMaxLength(200)
        form.addRow(tr("Entry name"), self.name_edit)
        self.sub_check = QCheckBox(tr("Sub-entry of the previous entry"))
        self.sub_check.setChecked(level > 1)
        form.addRow(self.sub_check)
        self.template = QComboBox()
        if not editing:
            for label, key in ((tr("Linux kernel"), "linux"),
                               (tr("UEFI application (chainload)"), "efi"),
                               (tr("Custom"), "custom")):
                self.template.addItem(label, key)
            self.template.currentIndexChanged.connect(self._apply_template)
            form.addRow(tr("Entry type"), self.template)
        lay.addLayout(form)
        lay.addWidget(QLabel(tr("Entry options (one per line)")))
        self.body_edit = QPlainTextEdit()
        font = self.body_edit.font()
        font.setFamily("monospace")
        self.body_edit.setFont(font)
        self.body_edit.setPlainText(body if editing else _ENTRY_TEMPLATES["linux"])
        lay.addWidget(self.body_edit, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _apply_template(self) -> None:
        self.body_edit.setPlainText(_ENTRY_TEMPLATES[self.template.currentData()])

    def _accept(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, tr("Invalid entry"), tr("The entry needs a name."))
            return
        if not self._is_folder:
            errors, warnings = validate_entry(self.body_edit.toPlainText().splitlines())
            if errors:
                QMessageBox.warning(self, tr("Check the entry"),
                                    tr("Fix these problems before saving:") + "\n\n• "
                                    + "\n• ".join(errors))
                return
            if warnings:
                answer = QMessageBox.warning(
                    self, tr("Check the entry"),
                    tr("Review these warnings:") + "\n\n• " + "\n• ".join(warnings)
                    + "\n\n" + tr("Keep the entry as it is?"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel)
                if answer != QMessageBox.StandardButton.Yes:
                    return
        self.accept()

    def values(self) -> tuple[str, int, str]:
        return (self.name_edit.text().strip(),
                2 if self.sub_check.isChecked() else 1,
                self.body_edit.toPlainText())


class AddSystemWizard(QDialog):
    """Asistente guiado para añadir otro kernel u otro sistema, con vista previa."""

    def __init__(self, parent, root: str, entries: list[dict]):
        super().__init__(parent)
        self.setWindowTitle(tr("Add system or kernel…"))
        self.setMinimumWidth(560)
        self._cmdline = reusable_cmdline(entries)
        self._kernels = detect_kernels(root)
        self._efi = detect_efi_apps(root)
        used = {entry_info(e["body"])["path"].strip() for e in entries}
        self._kernels = [k for k in self._kernels if k["path"] not in used]
        self._efi = [a for a in self._efi if a["path"] not in used]

        lay = QVBoxLayout(self)
        intro = QLabel(tr("Choose what to add. Kontrol finds what is installed and writes the technical lines for you."))
        intro.setWordWrap(True)
        lay.addWidget(intro)
        form = QFormLayout()
        self.kind = QComboBox()
        self.kind.addItem(tr("Another Linux kernel"), "linux")
        self.kind.addItem(tr("Another operating system (Windows, other distribution)"), "efi")
        self.kind.setAccessibleName(tr("What to add"))
        form.addRow(tr("What to add"), self.kind)
        self.choice = QComboBox()
        self.choice.setAccessibleName(tr("Detected on this computer"))
        form.addRow(tr("Detected on this computer"), self.choice)
        self.name_edit = QLineEdit()
        self.name_edit.setMaxLength(200)
        self.name_edit.setAccessibleName(tr("Name shown in the boot menu"))
        form.addRow(tr("Name shown in the boot menu"), self.name_edit)
        self.same_params = QCheckBox(tr("Use the same startup parameters as the current system"))
        self.same_params.setChecked(bool(self._cmdline))
        form.addRow(self.same_params)
        lay.addLayout(form)

        self.advanced = QGroupBox(tr("Advanced parameters / cmdline"))
        self.advanced.setCheckable(True)
        self.advanced.setChecked(False)
        adv = QVBoxLayout(self.advanced)
        self.cmdline_edit = QLineEdit(self._cmdline)
        self.cmdline_edit.setAccessibleName(tr("Advanced parameters / cmdline"))
        adv.addWidget(self.cmdline_edit)
        self.advanced.toggled.connect(lambda on: self.cmdline_edit.setVisible(on))
        self.cmdline_edit.setVisible(False)
        lay.addWidget(self.advanced)

        self.sentence = QLabel()
        self.sentence.setWordWrap(True)
        lay.addWidget(self.sentence)
        lay.addWidget(QLabel(tr("How the entry will be written")))
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setMaximumHeight(120)
        self.preview.setAccessibleName(tr("How the entry will be written"))
        mono = self.preview.font()
        mono.setFamily("monospace")
        self.preview.setFont(mono)
        lay.addWidget(self.preview)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                        QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)

        self.kind.currentIndexChanged.connect(self._fill_choices)
        self.choice.currentIndexChanged.connect(self._choice_changed)
        for w in (self.name_edit, self.cmdline_edit):
            w.textChanged.connect(self._update_preview)
        self.same_params.toggled.connect(self._update_preview)
        self._fill_choices()

    def _fill_choices(self) -> None:
        kind = self.kind.currentData()
        self.choice.blockSignals(True)
        self.choice.clear()
        if kind == "linux":
            for k in self._kernels:
                label = f"Linux {k['version']}".strip() + f" — {k['name']}"
                self.choice.addItem(label, k)
        else:
            for a in self._efi:
                self.choice.addItem(f"{a['label']} — {a['file']}", a)
        self.choice.blockSignals(False)
        self.same_params.setVisible(kind == "linux")
        self.advanced.setVisible(kind == "linux")
        self._choice_changed()

    def _choice_changed(self) -> None:
        data = self.choice.currentData()
        if data is None:
            self.name_edit.setText("")
        elif self.kind.currentData() == "linux":
            self.name_edit.setText(f"Linux {data['version']}".strip())
        else:
            self.name_edit.setText(data["label"])
        self._update_preview()

    def _current_body(self) -> str:
        data = self.choice.currentData()
        if data is None:
            return ""
        if self.kind.currentData() == "linux":
            cmd = self._cmdline if self.same_params.isChecked() and not self.advanced.isChecked() \
                else self.cmdline_edit.text()
            return build_linux_body(data["path"], data["initrds"], cmd)
        return build_efi_body(data["path"])

    def _update_preview(self) -> None:
        body = self._current_body()
        name = self.name_edit.text().strip()
        self.preview.setPlainText(f"/{name}\n" + "".join("    " + ln + "\n" for ln in body.splitlines())
                                  if body else tr("Nothing was detected for this option."))
        self.sentence.setText(tr("It will appear in the boot menu as “{name}”.").format(name=name)
                              if body and name else "")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(body and name))

    def _accept(self) -> None:
        errors, warnings = validate_entry(self._current_body().splitlines())
        if errors:
            QMessageBox.warning(self, tr("Check the entry"),
                                tr("Fix these problems before saving:") + "\n\n• " + "\n• ".join(errors))
            return
        if warnings:
            answer = QMessageBox.warning(
                self, tr("Check the entry"),
                tr("Review these warnings:") + "\n\n• " + "\n• ".join(warnings)
                + "\n\n" + tr("Keep the entry as it is?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.accept()

    def values(self) -> tuple[str, int, str]:
        return self.name_edit.text().strip(), 1, self._current_body()


_ROLE_SUB = Qt.ItemDataRole.UserRole + 1
_ROLE_BADGES = Qt.ItemDataRole.UserRole + 2
_ROLE_LEVEL = Qt.ItemDataRole.UserRole + 3
_ROLE_DEFAULT = Qt.ItemDataRole.UserRole + 4


def _scaled_font(font: QFont, factor: float) -> QFont:
    f = QFont(font)
    if font.pointSizeF() > 0:
        f.setPointSizeF(max(6.0, font.pointSizeF() * factor))
    elif font.pixelSize() > 0:
        f.setPixelSize(max(8, int(font.pixelSize() * factor)))
    return f


class _EntryDelegate(QStyledItemDelegate):
    """Fila de dos líneas: título (con insignias a la derecha) y subtítulo kernel · cmdline."""

    def sizeHint(self, option, index):
        return QSize(0, option.fontMetrics.height() + option.fontMetrics.height() * 9 // 10 + 14)

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        title = opt.text
        opt.text = ""
        widget = opt.widget
        style = widget.style() if widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)

        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        enabled = bool(opt.state & QStyle.StateFlag.State_Enabled)
        group = QPalette.ColorGroup.Normal if enabled else QPalette.ColorGroup.Disabled
        role = QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
        fg = opt.palette.color(group, role)
        bg_role = QPalette.ColorRole.Highlight if selected else QPalette.ColorRole.Base
        muted = readable_muted(fg, opt.palette.color(group, bg_role))

        level = index.data(_ROLE_LEVEL) or 1
        rect = opt.rect.adjusted(10 + (level - 1) * 22, 5, -10, -5)
        is_default = bool(index.data(_ROLE_DEFAULT))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        tfont = QFont(opt.font)
        tfont.setBold(is_default)
        tfm = QFontMetrics(tfont)

        # insignias, de derecha a izquierda
        bfont = _scaled_font(opt.font, 0.8)
        bfm = QFontMetrics(bfont)
        right = rect.right()
        painter.setFont(bfont)
        for text in reversed(index.data(_ROLE_BADGES) or []):
            w = bfm.horizontalAdvance(text) + 12
            h = bfm.height() + 2
            box = rect.adjusted(0, 0, 0, 0)
            box.setLeft(right - w)
            box.setRight(right)
            box.setTop(rect.top() + (tfm.height() - h) // 2)
            box.setHeight(h)
            painter.setPen(muted)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(box.adjusted(0, 0, -1, -1), h / 2, h / 2)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
            right -= w + 6

        painter.setFont(tfont)
        painter.setPen(fg)
        avail = max(20, right - rect.left())
        painter.drawText(rect.left(), rect.top() + tfm.ascent(),
                         tfm.elidedText(title, Qt.TextElideMode.ElideRight, avail))

        sub = index.data(_ROLE_SUB) or ""
        if sub:
            sfont = _scaled_font(opt.font, 0.9)
            sfm = QFontMetrics(sfont)
            painter.setFont(sfont)
            painter.setPen(muted)
            painter.drawText(rect.left(), rect.top() + tfm.height() + 2 + sfm.ascent(),
                             sfm.elidedText(sub, Qt.TextElideMode.ElideRight, rect.width()))
        painter.restore()


class PruneBackupsDialog(QDialog):
    """Limpieza de copias antiguas: conserva las N más recientes y/o las de los últimos X días."""

    def __init__(self, parent, backups: list[str]):
        super().__init__(parent)
        self.setWindowTitle(tr("Clean old backups…"))
        self.setMinimumWidth(460)
        self._items = []
        for path in backups:
            try:
                st = os.stat(path)
                self._items.append((path, st.st_mtime, st.st_size))
            except OSError:
                pass
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.keep_last = QSpinBox()
        self.keep_last.setRange(1, 999)
        self.keep_last.setValue(10)
        self.keep_last.setSuffix(" " + tr("backups"))
        form.addRow(tr("Keep the newest"), self.keep_last)
        self.days_check = QCheckBox(tr("Also keep backups from the last"))
        self.days_check.setChecked(True)
        self.keep_days = QSpinBox()
        self.keep_days.setRange(1, 3650)
        self.keep_days.setValue(30)
        self.keep_days.setSuffix(" " + tr("days"))
        row = QHBoxLayout()
        row.addWidget(self.days_check)
        row.addWidget(self.keep_days)
        row.addStretch(1)
        form.addRow(row)
        lay.addLayout(form)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setMaximumHeight(140)
        lay.addWidget(self.preview)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.delete_btn = self.buttons.addButton(
            tr("Delete"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        for w in (self.keep_last, self.keep_days):
            w.valueChanged.connect(self._update)
        self.days_check.toggled.connect(self._update)
        self._update()

    def paths(self) -> list[str]:
        days = self.keep_days.value() if self.days_check.isChecked() else 0
        return select_backups_to_prune([(p, m) for p, m, _s in self._items],
                                       self.keep_last.value(), days)

    def _update(self) -> None:
        self.keep_days.setEnabled(self.days_check.isChecked())
        doomed = set(self.paths())
        freed = sum(s for p, _m, s in self._items if p in doomed)
        if doomed:
            self.summary.setText(tr("{count} of {total} backups will be deleted, freeing {size}.")
                                 .format(count=len(doomed), total=len(self._items),
                                         size=format_size(freed)))
        else:
            self.summary.setText(tr("Nothing to delete."))
        self.preview.setPlainText("\n".join(os.path.basename(p) for p, _m, _s in self._items
                                            if p in doomed))
        self.delete_btn.setEnabled(bool(doomed))


class LiminePanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._config_path: str | None = None
        self._config_files: list[str] = []
        self._busy = False
        self._settings = QSettings("CuerdOS", "Kontrol")
        self._advanced = self._settings.value("limine/advanced", False, type=bool)
        self._contrast_was_on = False
        self._disk_text = ""          # contenido de limine.conf tal como está en disco
        self._backup_count = 0
        self._entries_timer = QTimer(self)
        self._entries_timer.setSingleShot(True)
        self._entries_timer.setInterval(250)
        self._entries_timer.timeout.connect(lambda: self._refresh_entries())

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)
        self._auth_bar = AuthUnlockBar(self)
        root.addWidget(self._auth_bar)

        path_row = QHBoxLayout()
        self.path_label = QLabel(tr("Limine configuration file"))
        self.path_value = QLabel("—")
        self.path_value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.path_value.setWordWrap(True)
        path_row.addWidget(self.path_label)
        path_row.addWidget(self.path_value, 1)
        self.choose_config_btn = QPushButton(tr("Choose configuration file…"))
        self.choose_config_btn.clicked.connect(self._choose_config)
        path_row.addWidget(self.choose_config_btn)
        root.addLayout(path_row)

        mode_row = QHBoxLayout()
        self.restore_btn = QPushButton(tr("Restore last working configuration"))
        self.restore_btn.clicked.connect(self._restore_last_good)
        mode_row.addWidget(self.restore_btn)
        mode_row.addStretch(1)
        self.advanced_check = QCheckBox(tr("Advanced mode"))
        self.advanced_check.setToolTip(tr("Show technical options: editor, manual entry tools and extra theme settings."))
        self.advanced_check.setChecked(self._advanced)
        self.advanced_check.toggled.connect(self._set_advanced)
        mode_row.addWidget(self.advanced_check)
        root.addLayout(mode_row)

        self.notice = QLabel()
        self.notice.setWordWrap(True)
        root.addWidget(self.notice)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self.tabs.addTab(self._build_theme_tab(), tr("Limine themes"))
        self.tabs.addTab(self._build_entries_tab(), tr("Boot entries"))
        self._editor_tab = self.tabs.addTab(self._build_editor_tab(), tr("Configuration editor"))
        self.tabs.addTab(self._build_backups_tab(), tr("Backups"))
        self._setup_accessibility()
        self._apply_mode()

        self.load()

    def _set_advanced(self, on: bool) -> None:
        self._advanced = bool(on)
        self._settings.setValue("limine/advanced", self._advanced)
        self._apply_mode()

    def _apply_mode(self) -> None:
        adv = self._advanced
        self.tabs.setTabVisible(self._editor_tab, adv)
        if not adv and self.tabs.currentIndex() == self._editor_tab:
            self.tabs.setCurrentIndex(1)
        self.entry_tools.setVisible(adv)
        self.use_default_btn.setVisible(not adv)
        try:
            self._theme_form.setRowVisible(self._term_align_row, adv)
        except (AttributeError, TypeError):
            pass
        self._refresh_entries()

    def _setup_accessibility(self) -> None:
        """Nombres/descripciones accesibles y orden de tabulación lógico en todas las pestañas."""
        def name(w, n: str, d: str = "") -> None:
            w.setAccessibleName(n)
            if d:
                w.setAccessibleDescription(d)
        name(self.entries_list, tr("Boot entries"), tr("Limine entries hint"))
        name(self.entry_details, tr("Advanced parameters / cmdline"))
        name(self.use_default_btn, tr("Use as default"),
             tr("Mark the selected entry as the one booted automatically (updates default_entry)."))
        name(self.add_system_btn, tr("Add system or kernel…"))
        name(self.backups_list, tr("Backups"), tr("Limine backups hint"))
        name(self.backup_diff_view, tr("Changes if restored (current → backup)"))
        name(self.editor, tr("Configuration editor"), tr("Limine configuration code"))
        name(self.validation_view, tr("Validate configuration"))
        name(self.restore_btn, tr("Restore last working configuration"),
             tr("Restore the newest backup that passes validation. The current configuration is saved first."))
        name(self.advanced_check, tr("Advanced mode"))
        name(self.term_align_combo, tr("Menu alignment (term_align)"), tr("term_align note"))
        name(self.font_scale_combo, tr("Text size in the boot menu"))
        name(self.contrast_check, tr("High contrast boot menu"))
        order = [self.restore_btn, self.advanced_check, self.choose_config_btn, self.tabs]
        for a, b in zip(order, order[1:]):
            self.setTabOrder(a, b)
        chain = [self.entries_list, self.details_btn, self.entry_details, self.use_default_btn,
                 self.add_system_btn, self.entry_default_btn, self.entry_add_btn, self.entry_edit_btn,
                 self.entry_remove_btn, self.entry_up_btn, self.entry_down_btn]
        for a, b in zip(chain, chain[1:]):
            self.setTabOrder(a, b)
        chain = [self.editor, self.validation_view, self.lmi_menu_btn, self.validate_btn,
                 self.reload_btn, self.save_btn]
        for a, b in zip(chain, chain[1:]):
            self.setTabOrder(a, b)
        chain = [self.backups_list, self.backup_diff_view, self.backup_create_btn, self.backup_use_btn,
                 self.backup_import_btn, self.backup_export_btn, self.backup_delete_btn,
                 self.backup_prune_btn]
        for a, b in zip(chain, chain[1:]):
            self.setTabOrder(a, b)

    # restaurar la última configuración que pasa la validación
    def _last_good_backup(self) -> str | None:
        if not self._config_path:
            return None
        try:
            current = Path(self._config_path).read_bytes()
        except OSError:
            return None
        for f in list_backups(self._config_path):
            try:
                data = Path(f).read_bytes()
            except OSError:
                continue
            if data == current:
                continue
            report = diagnose_config(data.decode("utf-8", errors="replace"), self._config_path)
            if not report["errors"] and not report["issues"]:
                return f
        return None

    def _update_restore_btn(self) -> None:
        good = self._last_good_backup()
        self.restore_btn.setEnabled(good is not None)
        self.restore_btn.setToolTip(
            tr("Restore the newest backup that passes validation. The current configuration is saved first.")
            if good else tr("There is no earlier backup that passes validation."))

    def _restore_last_good(self) -> None:
        good = self._last_good_backup()
        if not good:
            QMessageBox.information(self, tr("Restore last working configuration"),
                                    tr("There is no earlier backup that passes validation."))
            return
        try:
            text = Path(good).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            QMessageBox.critical(self, tr("Error"), str(e))
            return
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(good)))
        if QMessageBox.question(
                self, tr("Restore last working configuration"),
                tr("The configuration from {when} will be restored. All the files it uses were found. "
                   "The current configuration is saved first as a new backup.").format(when=when)
                + "\n\n" + human_summary(text),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        self._save_text(text, skip_confirm=True)

    @staticmethod
    def _with_hint(inner, hint: str) -> QVBoxLayout:
        """Campo con una línea de ayuda en lenguaje llano debajo."""
        box = QVBoxLayout()
        box.setSpacing(2)
        box.setContentsMargins(0, 0, 0, 0)
        if isinstance(inner, QLayout):
            box.addLayout(inner)
        else:
            box.addWidget(inner)
        label = QLabel(hint)
        label.setWordWrap(True)
        label.setFont(_scaled_font(label.font(), 0.92))
        box.addWidget(label)
        return box

    @staticmethod
    def _icon_btn(names: tuple[str, ...], fallback, tooltip: str, slot,
                  description: str = "") -> QToolButton:
        b = QToolButton()
        icon = QIcon()
        for n in names:
            icon = cached_icon(n)
            if not icon.isNull():
                break
        if icon.isNull():
            icon = QApplication.style().standardIcon(fallback)
        b.setIcon(icon)
        tip = f"{tooltip}\n{description}" if description else tooltip
        b.setToolTip(tip)
        b.setProperty("baseTip", tip)
        b.setAccessibleName(tooltip)
        b.setAccessibleDescription(description)
        b.clicked.connect(slot)
        return b

    def _color_field(self, placeholder: str, accessible: str = ""):
        """Campo RRGGBB con muestra de color, validación al escribir y valor «por defecto» claro."""
        edit = QLineEdit()
        edit.setMaxLength(7)
        edit.setPlaceholderText(placeholder)
        edit.setClearButtonEnabled(True)
        edit.setMinimumWidth(edit.fontMetrics().horizontalAdvance(placeholder + "#FFFFFF") + 56)
        edit.setAccessibleName(accessible or placeholder)
        edit.setValidator(QRegularExpressionValidator(QRegularExpression(r"#?[0-9A-Fa-f]{0,6}")))
        swatch = QLabel()
        swatch.setFixedSize(24, 24)
        swatch.setAccessibleName(tr("Color preview"))
        button = QPushButton(tr("Choose color…"))
        button.clicked.connect(lambda: self._choose_color(edit))

        def refresh(text: str = "") -> None:
            value = text.strip().lstrip("#")
            if re.fullmatch(r"[0-9A-Fa-f]{6}", value):
                swatch.setStyleSheet(f"background: #{value}; border: 1px solid palette(mid);"
                                     "border-radius: 4px;")
                swatch.setToolTip("#" + value.upper())
                swatch.setAccessibleDescription("#" + value.upper())
            else:
                swatch.setStyleSheet("background: transparent; border: 1px dashed palette(mid);"
                                     "border-radius: 4px;")
                swatch.setToolTip(placeholder if not value else tr("Limine color format note"))

        edit.textChanged.connect(refresh)
        refresh("")
        row = QHBoxLayout()
        row.addWidget(edit)
        row.addWidget(swatch)
        row.addWidget(button)
        row.addStretch(1)
        return edit, button, row

    def _build_theme_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        layout.addWidget(scroll)

        body = QWidget()
        form_box = GroupBox(tr("Boot menu appearance"))
        form = QFormLayout(form_box)
        self.wallpaper_combo = QComboBox()
        self.wallpaper_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.wallpaper_style = QComboBox()
        for label, value in ((tr("Stretched"), "stretched"),
                             (tr("Centered"), "centered"),
                             (tr("Tiled"), "tiled")):
            self.wallpaper_style.addItem(label, value)
        wallpaper_row = QHBoxLayout()
        wallpaper_row.addWidget(self.wallpaper_combo, 1)
        self.browse_wallpaper_btn = QPushButton(tr("Choose image…"))
        self.browse_wallpaper_btn.clicked.connect(self._choose_wallpaper)
        wallpaper_row.addWidget(self.browse_wallpaper_btn)
        form.addRow(tr("Wallpaper"), self._with_hint(
            wallpaper_row, tr("Image shown behind the boot menu. It is copied to the boot partition if needed.")))
        form.addRow(tr("Wallpaper layout"), self._with_hint(
            self.wallpaper_style, tr("How the image fills the screen: stretched, centered or repeated.")))
        self.branding_edit = QLineEdit()
        self.branding_edit.setMaxLength(200)
        self.branding_edit.setPlaceholderText(tr("Optional text shown above the boot menu"))
        form.addRow(tr("Boot menu title"), self._with_hint(
            self.branding_edit, tr("Text shown above the list of systems, such as the name of your distribution.")))

        self.brand_color_edit, self.pick_color_btn, brand_row = self._color_field(
            tr("Default ({value})").format(value=_DEFAULT_HEX.upper()), tr("Branding color (RRGGBB)"))
        form.addRow(tr("Branding color (RRGGBB)"), self._with_hint(
            brand_row, tr("Color of the title text. Six-digit code such as FF8800 (the # is optional); use the color button if unsure.")))
        self.help_color_edit, self.help_color_btn, help_color_row = self._color_field(
            tr("Default"), tr("Menu help color (RRGGBB)"))
        form.addRow(tr("Menu help color (RRGGBB)"), self._with_hint(
            help_color_row, tr("Color of the hint line with the keyboard shortcuts at the bottom of the menu.")))
        self.backdrop_color_edit, self.backdrop_color_btn, backdrop_color_row = self._color_field(
            tr("Default"), tr("Centered wallpaper backdrop (RRGGBB)"))
        form.addRow(tr("Centered wallpaper backdrop (RRGGBB)"), self._with_hint(
            backdrop_color_row, tr("Color around the image when it is centered and does not cover the whole screen.")))

        self.term_align_combo = QComboBox()
        self.term_align_combo.setEditable(True)
        self.term_align_combo.lineEdit().setPlaceholderText(tr("Not set"))
        self.term_align_combo.addItem("", "")
        for value in ("left", "center", "right"):
            self.term_align_combo.addItem(value, value)
        self.term_align_combo.setToolTip(tr("term_align note"))
        self._term_align_row = self._with_hint(
            self.term_align_combo, tr("Technical option: where the menu block sits on screen. Leave empty unless your Limine build supports it."))
        form.addRow(tr("Menu alignment (term_align)"), self._term_align_row)
        self._theme_form = form

        self.graphics_check = QCheckBox(tr("Use graphical boot menu"))
        form.addRow(self.graphics_check)

        access_box = GroupBox(tr("Accessibility"))
        access_form = QFormLayout(access_box)
        self.font_scale_combo = QComboBox()
        for label, value in ((tr("Normal"), ""), (tr("Larger text"), "2x2"),
                             (tr("Extra large text"), "3x3")):
            self.font_scale_combo.addItem(label, value)
        access_form.addRow(tr("Text size in the boot menu"), self._with_hint(
            self.font_scale_combo, tr("Makes the letters of the boot menu bigger (term_font_scale). Useful on high-resolution screens.")))
        self.contrast_check = QCheckBox(tr("High contrast boot menu"))
        access_form.addRow(self._with_hint(
            self.contrast_check, tr("White text on a black background in the menu. Hide the wallpaper too if it makes reading harder.")))

        timeout_box = GroupBox(tr("Startup behavior"))
        timeout_form = QFormLayout(timeout_box)
        self.timeout_spin = QDoubleSpinBox()
        self.timeout_spin.setRange(0, 9999)
        self.timeout_spin.setDecimals(2)
        self.timeout_spin.setSingleStep(0.25)
        self.timeout_spin.setSuffix(" " + tr("seconds"))
        timeout_form.addRow(tr("Automatic boot delay"), self.timeout_spin)
        self.no_timeout_check = QCheckBox(tr("Disable automatic boot"))
        timeout_form.addRow(self.no_timeout_check)

        self.theme_apply_btn = QPushButton(tr("Apply theme and settings"))
        self.theme_apply_btn.clicked.connect(self._apply_theme)
        form_actions = QHBoxLayout()
        self.theme_import_btn = self._icon_btn(
            ("document-import", "document-open", "folder-open"),
            QStyle.StandardPixmap.SP_DialogOpenButton,
            tr("Import theme pack (.lme)…"), self._import_theme_pack)
        self.theme_export_btn = self._icon_btn(
            ("document-export", "document-save-as", "document-save"),
            QStyle.StandardPixmap.SP_DialogSaveButton,
            tr("Export theme pack (.lme)…"), self._export_theme_pack)
        form_actions.addWidget(self.theme_import_btn)
        form_actions.addWidget(self.theme_export_btn)
        form_actions.addStretch(1)
        form_actions.addWidget(self.theme_apply_btn)

        v = QVBoxLayout(body)
        v.setContentsMargins(12, 12, 12, 12)
        v.setSpacing(12)
        v.addWidget(form_box)
        v.addWidget(access_box)
        v.addWidget(timeout_box)
        v.addLayout(form_actions)
        v.addStretch(1)
        scroll.setWidget(body)
        return page

    def _build_entries_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        hint = QLabel(tr("Limine entries hint"))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.default_note = QLabel()
        self.default_note.setWordWrap(True)
        self.default_note.setVisible(False)
        layout.addWidget(self.default_note)
        self.entries_list = QListWidget()
        self.entries_list.setItemDelegate(_EntryDelegate(self.entries_list))
        self.entries_list.setUniformItemSizes(True)
        self.entries_list.itemSelectionChanged.connect(self._update_entry_buttons)
        self.entries_list.itemDoubleClicked.connect(lambda _i: self._edit_entry())
        layout.addWidget(self.entries_list, 1)
        self.details_btn = QToolButton()
        self.details_btn.setText(tr("Advanced parameters / cmdline"))
        self.details_btn.setCheckable(True)
        self.details_btn.setArrowType(Qt.ArrowType.RightArrow)
        self.details_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.entry_details = QPlainTextEdit()
        self.entry_details.setReadOnly(True)
        self.entry_details.setMaximumHeight(110)
        self.entry_details.setVisible(False)
        mono = self.entry_details.font()
        mono.setFamily("monospace")
        self.entry_details.setFont(mono)
        self.details_btn.toggled.connect(self._toggle_details)
        layout.addWidget(self.details_btn)
        layout.addWidget(self.entry_details)
        self.entry_tools = QWidget()
        row = QHBoxLayout(self.entry_tools)
        row.setContentsMargins(0, 0, 0, 0)
        self.entry_default_btn = self._icon_btn(
            ("emblem-default", "starred", "object-select"), QStyle.StandardPixmap.SP_DialogApplyButton,
            tr("Set as default"), self._set_default_entry,
            tr("Mark the selected entry as the one booted automatically (updates default_entry)."))
        self.entry_add_btn = self._icon_btn(
            ("list-add", "document-new"), QStyle.StandardPixmap.SP_FileDialogNewFolder,
            tr("Add entry…"), self._add_entry,
            tr("Add a new boot entry from a template."))
        self.entry_edit_btn = self._icon_btn(
            ("document-edit", "edit", "accessories-text-editor"), QStyle.StandardPixmap.SP_FileDialogDetailedView,
            tr("Edit entry…"), self._edit_entry,
            tr("Edit the name and options of the selected entry."))
        self.entry_remove_btn = self._icon_btn(
            ("list-remove", "edit-delete", "user-trash"), QStyle.StandardPixmap.SP_TrashIcon,
            tr("Remove entry"), self._remove_entry,
            tr("Remove the selected entry (and its sub-entries)."))
        self.entry_up_btn = self._icon_btn(
            ("go-up", "arrow-up"), QStyle.StandardPixmap.SP_ArrowUp, tr("Move up"),
            lambda: self._move_entry(-1), tr("Move the selected entry one position up."))
        self.entry_down_btn = self._icon_btn(
            ("go-down", "arrow-down"), QStyle.StandardPixmap.SP_ArrowDown, tr("Move down"),
            lambda: self._move_entry(1), tr("Move the selected entry one position down."))
        for b in (self.entry_default_btn, self.entry_add_btn, self.entry_edit_btn,
                  self.entry_remove_btn, self.entry_up_btn, self.entry_down_btn):
            row.addWidget(b)
        main_row = QHBoxLayout()
        self.use_default_btn = PrimaryButton(tr("Use as default"))
        self.use_default_btn.setProperty(
            "baseTip", tr("Mark the selected entry as the one booted automatically (updates default_entry)."))
        self.use_default_btn.clicked.connect(self._set_default_entry)
        self.add_system_btn = QPushButton(tr("Add system or kernel…"))
        self.add_system_btn.setToolTip(tr("Guided: finds installed kernels and other systems and shows a preview."))
        self.add_system_btn.clicked.connect(self._add_system)
        main_row.addWidget(self.use_default_btn)
        main_row.addWidget(self.add_system_btn)
        main_row.addStretch(1)
        main_row.addWidget(self.entry_tools)
        layout.addLayout(main_row)
        self._update_entry_buttons()
        return page

    # entradas de arranque
    def _toggle_details(self, on: bool) -> None:
        self.details_btn.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
        self.entry_details.setVisible(on)

    def _update_entry_details(self, entries: list[dict], idx: int | None) -> None:
        if idx is None or idx >= len(entries):
            self.entry_details.clear()
            return
        lines = [ln.strip() for ln in entries[idx]["body"] if ln.strip()]
        self.entry_details.setPlainText("\n".join(lines))

    def _add_system(self) -> None:
        if not self._config_path:
            return
        _prefix, entries = parse_entries(self.editor.toPlainText())
        dlg = AddSystemWizard(self, _mount_root(self._config_path), entries)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._append_entry(*dlg.values())

    def _default_entry_index(self, entries: list[dict], text: str) -> int | None:
        raw = read_global_options(text).get("default_entry")
        return resolve_default_entry(entries, raw if raw is not None else "1")

    def _schedule_entries_refresh(self) -> None:
        """Mantiene la lista de entradas sincronizada con el texto del editor mientras se escribe."""
        self._entries_timer.start()
        self._update_editor_state()

    def _refresh_entries(self, select: int | None = None) -> None:
        text = self.editor.toPlainText()
        _prefix, entries = parse_entries(text)
        raw_default = read_global_options(text).get("default_entry")
        default_idx = self._default_entry_index(entries, text)
        if select is None:
            select = self._selected_entry()
        self.entries_list.blockSignals(True)
        self.entries_list.clear()
        for i, e in enumerate(entries):
            info = entry_info(e["body"])
            is_default = i == default_idx
            item = QListWidgetItem(("★ " if is_default else "") + e["name"])
            if _entry_has_children(entries, i) and not info["protocol"]:
                count = 0
                j = i + 1
                while j < len(entries) and entries[j]["level"] > e["level"]:
                    count += 1
                    j += 1
                sub = tr("{count} sub-entries").format(count=count)
            else:
                if self._advanced:
                    path = info["path"].replace("boot():", "", 1) if info["path"] else ""
                    sub = " · ".join(x for x in (info["protocol"], path, info["cmdline"]) if x)
                else:
                    sub = friendly_subtitle(info)
            badges = []
            if is_default:
                badges.append("✔ " + tr("default"))
            icons = {"fallback": "↺ ", "debug": "⚙ "}
            badges += [icons[b] + tr(b) for b in entry_badges(e["name"], info)]
            item.setData(Qt.ItemDataRole.UserRole, i)
            item.setData(_ROLE_SUB, sub)
            item.setData(_ROLE_BADGES, badges)
            item.setData(_ROLE_LEVEL, e["level"])
            item.setData(_ROLE_DEFAULT, is_default)
            tip = [e["name"]]
            if info["protocol"]:
                tip.append(f"protocol: {info['protocol']}")
            if info["path"]:
                tip.append(f"path: {info['path']}")
            tip += [f"module_path: {m}" for m in info["modules"]]
            if info["cmdline"]:
                tip.append(f"cmdline: {info['cmdline']}")
            if is_default:
                tip.append(f"default_entry: {raw_default if raw_default is not None else '1'}")
            item.setToolTip("\n".join(tip))
            item.setData(Qt.ItemDataRole.AccessibleTextRole,
                         ", ".join([e["name"], *( [sub] if sub else []), *[b[2:] if b[:1] in "✔↺⚙" else b for b in badges]]))
            self.entries_list.addItem(item)
        if select is not None and 0 <= select < self.entries_list.count():
            self.entries_list.setCurrentRow(select)
        self.entries_list.blockSignals(False)
        if entries and default_idx is None:
            self.default_note.setText("⚠ " + tr("default_entry: {value} does not match any entry. Fix: use “Use as default” "
                         "on the entry you want.").format(value=raw_default))
            self.default_note.setVisible(True)
        else:
            self.default_note.setVisible(False)
        self._update_entry_buttons()

    def _selected_entry(self) -> int | None:
        item = self.entries_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    @staticmethod
    def _set_btn(button: QToolButton, enabled: bool, reason: str = "") -> None:
        button.setEnabled(enabled)
        base = button.property("baseTip") or ""
        button.setToolTip(base if enabled or not reason else f"{base}\n⚠ {reason}")

    def _update_entry_buttons(self) -> None:
        has_cfg = self._config_path is not None
        idx = self._selected_entry() if has_cfg else None
        entries: list[dict] = []
        if idx is not None:
            text = self.editor.toPlainText()
            _prefix, entries = parse_entries(text)
            if idx >= len(entries):
                idx = None
        self.entries_list.setEnabled(has_cfg)
        self._update_entry_details(entries, idx)
        self.add_system_btn.setEnabled(has_cfg)
        self._set_btn(self.entry_add_btn, has_cfg, tr("No Limine configuration found"))
        pick = tr("Select an entry in the list first.")
        if idx is None:
            for b in (self.entry_default_btn, self.use_default_btn, self.entry_edit_btn,
                      self.entry_remove_btn, self.entry_up_btn, self.entry_down_btn):
                self._set_btn(b, False, pick if has_cfg else tr("No Limine configuration found"))
            return
        default_idx = self._default_entry_index(entries, self.editor.toPlainText())
        for b in (self.entry_default_btn, self.use_default_btn):
            self._set_btn(b, idx != default_idx, tr("This entry is already the default."))
        self._set_btn(self.entry_edit_btn, True)
        self._set_btn(self.entry_remove_btn, True)
        self._set_btn(self.entry_up_btn, self._move_target(entries, idx, -1) is not None,
                      tr("Already the first entry at its level."))
        self._set_btn(self.entry_down_btn, self._move_target(entries, idx, 1) is not None,
                      tr("Already the last entry at its level."))

    def _commit_entries(self, prefix, entries, select=None, extra=None) -> None:
        text = build_entries_text(prefix, entries)
        if extra:
            text = update_global_options(text, extra)
        before = self.editor.toPlainText()
        self._save_text(text)
        # _save_text no cambia el editor si el usuario cancela o falla
        if self.editor.toPlainText() != before:
            self._refresh_entries(select)

    def _default_after(self, text: str, old_entries: list[dict],
                       new_entries: list[dict]) -> dict | None:
        """Reescribe default_entry si reordenar/renombrar/borrar movió la entrada predeterminada."""
        raw = read_global_options(text).get("default_entry")
        old_idx = resolve_default_entry(old_entries, raw if raw is not None else "1")
        if old_idx is None:
            return None
        target = old_entries[old_idx]
        for i, e in enumerate(new_entries):
            if e is target:
                value = default_entry_value(new_entries, i)
                if value == (raw if raw is not None else "1"):
                    return None
                return {"default_entry": value}
        return None

    def _set_default_entry(self) -> None:
        idx = self._selected_entry()
        if idx is None:
            return
        text = self.editor.toPlainText()
        prefix, entries = parse_entries(text)
        self._commit_entries(prefix, entries, idx,
                             {"default_entry": default_entry_value(entries, idx)})

    def _add_entry(self) -> None:
        dlg = EntryDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._append_entry(*dlg.values())

    def _append_entry(self, name: str, level: int, body: str) -> None:
        prefix, entries = parse_entries(self.editor.toPlainText())
        if level > 1 and not entries:
            level = 1
        lines = format_entry_body(body)
        if entries and entries[-1]["body"] and entries[-1]["body"][-1].strip():
            entries[-1]["body"].append("\n")
        entries.append({"level": level, "expanded": False, "name": name,
                        "header": "", "body": lines + ["\n"]})
        self._commit_entries(prefix, entries, len(entries) - 1)

    def _edit_entry(self) -> None:
        idx = self._selected_entry()
        if idx is None:
            return
        text = self.editor.toPlainText()
        prefix, entries = parse_entries(text)
        old_entries = list(entries)
        e = entries[idx]
        body = "".join(ln.strip() + "\n" for ln in e["body"] if ln.strip())
        dlg = EntryDialog(self, e["name"], body, e["level"], editing=True,
                          is_folder=_entry_has_children(entries, idx))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name, level, new_body = dlg.values()
        e["name"], e["level"] = name, (1 if idx == 0 else level)
        e["body"] = format_entry_body(new_body) + ["\n"]
        # el nombre/nivel pueden cambiar la numeración o la ruta de default_entry
        self._commit_entries(prefix, entries, idx,
                             self._default_after(text, old_entries, entries)
                             if (name, e["level"]) != (old_entries[idx]["name"], old_entries[idx]["level"])
                             else None)

    def _remove_entry(self) -> None:
        idx = self._selected_entry()
        if idx is None:
            return
        text = self.editor.toPlainText()
        prefix, entries = parse_entries(text)
        old_entries = list(entries)
        name = entries[idx]["name"]
        if QMessageBox.question(
                self, tr("Remove entry"), tr("Remove boot entry confirm").format(name=name),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        # una entrada de nivel 1 arrastra a sus sub-entradas
        end = idx + 1
        if entries[idx]["level"] == 1:
            while end < len(entries) and entries[end]["level"] > 1:
                end += 1
        del entries[idx:end]
        self._commit_entries(prefix, entries, min(idx, len(entries) - 1) if entries else None,
                             self._default_after(text, old_entries, entries))

    @staticmethod
    def _move_target(entries: list[dict], idx: int, delta: int):
        """(nueva lista, nuevo índice) al mover idx; None si ya está en el extremo de su nivel."""
        # bloque = entrada de nivel 1 + sus sub-entradas; las sub-entradas se mueven entre hermanas
        def block(i):
            j = i + 1
            if entries[i]["level"] == 1:
                while j < len(entries) and entries[j]["level"] > 1:
                    j += 1
            return i, j
        a, b = block(idx)
        if delta < 0:
            k = a - 1
            while k >= 0 and entries[k]["level"] > entries[idx]["level"]:
                k -= 1
            if k < 0 or entries[k]["level"] != entries[idx]["level"]:
                return None
            ka, _kb = block(k)
            return entries[:ka] + entries[a:b] + entries[ka:a] + entries[b:], ka
        if b >= len(entries) or entries[b]["level"] != entries[idx]["level"]:
            return None
        _na, nb = block(b)
        return entries[:a] + entries[b:nb] + entries[a:b] + entries[nb:], a + (nb - b)

    def _move_entry(self, delta: int) -> None:
        idx = self._selected_entry()
        if idx is None:
            return
        text = self.editor.toPlainText()
        prefix, entries = parse_entries(text)
        target = self._move_target(entries, idx, delta)
        if target is None:
            return
        new_entries, new_idx = target
        # al reordenar, el número de default_entry apuntaría a otra entrada: se reescribe
        self._commit_entries(prefix, new_entries, new_idx,
                             self._default_after(text, entries, new_entries))

    # instalación de archivos (con root si hace falta)
    @staticmethod
    def _install_file(src: str, dst: str) -> None:
        folder = os.path.dirname(dst) or "/"
        if os.access(folder, os.W_OK):
            shutil.copyfile(src, dst)
            os.chmod(dst, 0o644)
        else:
            engine.run_privileged(["install", "-m0644", "--", src, dst])

    @staticmethod
    def _remove_file(path: str) -> None:
        try:
            os.remove(path)
        except PermissionError:
            engine.run_privileged(["rm", "-f", "--", path])

    @staticmethod
    def _stamp() -> str:
        return time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 1_000_000:06d}"

    # packs de tema .lme
    def _export_theme_pack(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, tr("Export theme pack (.lme)…"), "theme" + LME_EXT,
            tr("Kontrol theme packs") + f" (*{LME_EXT})")
        if not path:
            return
        if not path.endswith(LME_EXT):
            path += LME_EXT
        try:
            current = read_global_options(self.editor.toPlainText())
            pack_theme(path, {k: v for k, v in current.items() if k in _THEME_KEYS})
        except Exception as e:
            QMessageBox.critical(self, tr("Error"), str(e))
            return
        self.notice.setText(tr("Theme pack exported: {path}").format(path=path))

    def _import_theme_pack(self) -> None:
        if not self._config_path:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Import theme pack (.lme)…"), "",
            tr("Kontrol theme packs") + f" (*{LME_EXT})")
        if not path:
            return
        try:
            opts = read_theme_pack(path)
        except (ValueError, OSError) as e:
            QMessageBox.critical(self, tr("Invalid theme pack"), str(e))
            return
        updates: dict[str, str | None] = dict(opts)
        for key in opts:                       # evitar duplicados colour/color
            alias = _alias_key(key)
            if alias and alias not in opts:
                updates[alias] = None
        # Sin branding en el pack → se omite: el existente no se toca
        text = update_global_options(self.editor.toPlainText(), updates)
        self._save_text(text)

    # configuración .lmi
    def _export_lmi(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, tr("Export configuration (.lmi)…"), "limine" + LMI_EXT,
            tr("Kontrol Limine configurations") + f" (*{LMI_EXT})")
        if not path:
            return
        if not path.endswith(LMI_EXT):
            path += LMI_EXT
        try:
            Path(path).write_text(self.editor.toPlainText(), encoding="utf-8")
        except OSError as e:
            QMessageBox.critical(self, tr("Error"), str(e))

    def _import_lmi(self) -> None:
        if not self._config_path:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Import configuration (.lmi)…"), "",
            tr("Kontrol Limine configurations") + f" (*{LMI_EXT})")
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            QMessageBox.critical(self, tr("Error"), str(e))
            return
        self._save_text(text)      # valida, confirma y guarda una copia .lsav

    # copias de seguridad .lsav
    def _build_backups_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        hint = QLabel(tr("Limine backups hint"))
        hint.setWordWrap(True)
        layout.addWidget(hint)

        split = QSplitter(Qt.Orientation.Vertical)
        self.backups_list = QTreeWidget()
        self.backups_list.setColumnCount(5)
        self.backups_list.setHeaderLabels([tr("Date"), tr("Origin"), tr("Size"),
                                           tr("Status"), tr("File")])
        self.backups_list.setRootIsDecorated(False)
        self.backups_list.setAlternatingRowColors(True)
        self.backups_list.setUniformRowHeights(True)
        self.backups_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.backups_list.header()
        for col in range(4):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.backups_list.itemSelectionChanged.connect(self._update_backup_buttons)
        split.addWidget(self.backups_list)

        diff_box = QWidget()
        diff_lay = QVBoxLayout(diff_box)
        diff_lay.setContentsMargins(0, 4, 0, 0)
        diff_lay.addWidget(QLabel(tr("Changes if restored (current → backup)")))
        self.backup_diff_view = QPlainTextEdit()
        self.backup_diff_view.setReadOnly(True)
        self.backup_diff_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        mono = self.backup_diff_view.font()
        mono.setFamily("monospace")
        self.backup_diff_view.setFont(mono)
        self.backup_diff_view.setPlaceholderText(tr("Select a backup to preview its differences."))
        diff_lay.addWidget(self.backup_diff_view, 1)
        split.addWidget(diff_box)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)

        row = QHBoxLayout()
        self.backup_create_btn = self._icon_btn(
            ("document-save", "list-add"), QStyle.StandardPixmap.SP_DialogSaveButton,
            tr("Create backup now"), self._create_backup,
            tr("Copy the current configuration next to limine.conf as a new .lsav backup."))
        self.backup_use_btn = self._icon_btn(
            ("document-revert", "edit-undo", "view-restore"),
            QStyle.StandardPixmap.SP_BrowserReload,
            tr("Use this backup (saves the current one first)"), self._use_backup,
            tr("Restore the selected backup; the current configuration is saved as a new backup first."))
        self.backup_import_btn = self._icon_btn(
            ("document-import", "document-open", "folder-open"),
            QStyle.StandardPixmap.SP_DialogOpenButton,
            tr("Import backup (.lsav)…"), self._import_backup,
            tr("Copy an .lsav file from elsewhere into the backup list."))
        self.backup_export_btn = self._icon_btn(
            ("document-export", "document-save-as"), QStyle.StandardPixmap.SP_DialogSaveButton,
            tr("Export backup (.lsav)…"), self._export_backup,
            tr("Save a copy of the selected backup to another location."))
        self.backup_delete_btn = self._icon_btn(
            ("edit-delete", "list-remove", "user-trash"), QStyle.StandardPixmap.SP_TrashIcon,
            tr("Delete backup"), self._delete_backup,
            tr("Permanently delete the selected backup."))
        self.backup_prune_btn = self._icon_btn(
            ("edit-clear-all", "edit-clear", "edit-delete"), QStyle.StandardPixmap.SP_DialogResetButton,
            tr("Clean old backups…"), self._prune_backups,
            tr("Delete old backups, keeping the most recent ones, to free space on the EFI partition."))
        for b in (self.backup_create_btn, self.backup_use_btn, self.backup_import_btn,
                  self.backup_export_btn, self.backup_delete_btn, self.backup_prune_btn):
            row.addWidget(b)
        row.addStretch(1)
        self.backups_summary = QLabel()
        row.addWidget(self.backups_summary)
        layout.addLayout(row)
        self._update_backup_buttons()
        return page

    def _refresh_backups(self) -> None:
        self.backups_list.clear()
        self._backup_count = 0
        self.backups_summary.clear()
        if self._config_path:
            try:
                current = Path(self._config_path).read_bytes()
            except OSError:
                current = None
            files = list_backups(self._config_path)
            total = 0
            for pos, f in enumerate(files):
                try:
                    st = os.stat(f)
                except OSError:
                    continue
                total += st.st_size
                status = []
                if pos == 0:
                    status.append("🕑 " + tr("Latest"))
                if current is not None and st.st_size == len(current):
                    try:
                        if Path(f).read_bytes() == current:
                            status.append("≡ " + tr("Identical to current"))
                    except OSError:
                        pass
                origin = tr("Kontrol backup") if backup_origin(f) == "kontrol" else tr("Limine .lsav")
                item = QTreeWidgetItem([
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                    origin, format_size(st.st_size), " · ".join(status), os.path.basename(f)])
                item.setTextAlignment(2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item.setData(0, Qt.ItemDataRole.UserRole, f)
                item.setToolTip(4, f)
                self.backups_list.addTopLevelItem(item)
            self._backup_count = self.backups_list.topLevelItemCount()
            folder = os.path.dirname(self._config_path) or "/"
            try:
                free = format_size(shutil.disk_usage(folder).free)
            except OSError:
                free = "?"
            self.backups_summary.setText(
                tr("{count} backups · {size} · {free} free in {path}").format(
                    count=self._backup_count, size=format_size(total), free=free, path=folder))
        self._update_backup_buttons()
        self._update_restore_btn()

    def _selected_backup(self) -> str | None:
        item = self.backups_list.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def _update_backup_buttons(self) -> None:
        has_cfg = self._config_path is not None
        sel = has_cfg and self._selected_backup() is not None
        self.backup_create_btn.setEnabled(has_cfg)
        self.backup_import_btn.setEnabled(has_cfg)
        for b in (self.backup_use_btn, self.backup_export_btn, self.backup_delete_btn):
            self._set_btn(b, sel, tr("Select a backup first."))
        self._set_btn(self.backup_prune_btn, has_cfg and getattr(self, "_backup_count", 0) > 1,
                      tr("There are no old backups to clean."))
        self._update_backup_diff()

    def _update_backup_diff(self) -> None:
        view = self.backup_diff_view
        view.clear()
        path = self._selected_backup()
        if not path or not self._config_path:
            return
        try:
            if os.path.getsize(path) > _MAX_PACK_BYTES:
                view.setPlainText(tr("Preview too large to display."))
                return
            backup_text = Path(path).read_text(encoding="utf-8", errors="replace")
            current_text = Path(self._config_path).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            view.setPlainText(str(e))
            return
        diff, truncated = backup_diff(current_text, backup_text)
        if not diff:
            view.setPlainText(tr("No differences with the current configuration."))
            return
        cursor = QTextCursor(view.document())
        plain = QTextCharFormat()
        add = QTextCharFormat()
        add.setBackground(QColor(40, 170, 70, 70))
        rem = QTextCharFormat()
        rem.setBackground(QColor(210, 60, 60, 70))
        head = QTextCharFormat()
        head.setFontWeight(QFont.Weight.Bold)
        for line in diff:
            if line.startswith(("+++", "---", "@@")):
                fmt = head
            elif line.startswith("+"):
                fmt = add
            elif line.startswith("-"):
                fmt = rem
            else:
                fmt = plain
            cursor.insertText(line + "\n", fmt)
        if truncated:
            cursor.insertText("…\n" + tr("(showing the first {n} lines)").format(n=len(diff)), plain)
        view.moveCursor(QTextCursor.MoveOperation.Start)

    def _prune_backups(self) -> None:
        if not self._config_path:
            return
        dlg = PruneBackupsDialog(self, list_backups(self._config_path))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        paths = dlg.paths()
        blocked = []
        for path in paths:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except PermissionError:
                blocked.append(path)
        if blocked:
            try:
                engine.run_privileged(["rm", "-f", "--", *blocked])
            except Exception as e:
                report_privileged_error(self, e)
        deleted = sum(1 for path in paths if not os.path.exists(path))
        self._refresh_backups()
        self.notice.setText(tr("{count} backups deleted.").format(count=deleted))

    def _create_backup(self) -> None:
        if not self._config_path:
            return
        dst = f"{self._config_path}.{self._stamp()}{LSAV_EXT}"
        try:
            self._install_file(self._config_path, dst)
        except Exception as e:
            report_privileged_error(self, e)
            return
        self._refresh_backups()
        self.notice.setText(tr("Backup created: {path}").format(path=dst))

    def _use_backup(self) -> None:
        path = self._selected_backup()
        if not path or not self._config_path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            QMessageBox.critical(self, tr("Error"), str(e))
            return
        # _save_text valida, pide confirmación y guarda la configuración actual como una nueva copia .lsav antes de sustituirla.
        self._save_text(text)

    def _import_backup(self) -> None:
        if not self._config_path:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Import backup (.lsav)…"), "",
            tr("Kontrol Limine backups") + f" (*{LSAV_EXT})")
        if not path:
            return
        dst = f"{self._config_path}.{self._stamp()}{LSAV_EXT}"
        try:
            self._install_file(path, dst)
        except Exception as e:
            report_privileged_error(self, e)
            return
        self._refresh_backups()

    def _export_backup(self) -> None:
        src = self._selected_backup()
        if not src:
            return
        name = os.path.basename(src)
        if not name.endswith(LSAV_EXT):
            name += LSAV_EXT
        path, _ = QFileDialog.getSaveFileName(
            self, tr("Export backup (.lsav)…"), name,
            tr("Kontrol Limine backups") + f" (*{LSAV_EXT})")
        if not path:
            return
        try:
            shutil.copyfile(src, path)
        except OSError as e:
            QMessageBox.critical(self, tr("Error"), str(e))

    def _delete_backup(self) -> None:
        path = self._selected_backup()
        if not path:
            return
        if QMessageBox.question(
                self, tr("Delete backup"),
                tr("Delete backup confirm").format(name=os.path.basename(path)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        try:
            self._remove_file(path)
        except Exception as e:
            report_privileged_error(self, e)
        self._refresh_backups()

    def _build_editor_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.editor_warning = QLabel(tr("Limine editor safety note"))
        self.editor_warning.setWordWrap(True)
        layout.addWidget(self.editor_warning)
        self.editor = QPlainTextEdit()
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.editor.setTabStopDistance(4 * self.editor.fontMetrics().horizontalAdvance(" "))
        self.editor.setPlaceholderText(tr("Limine configuration code"))
        layout.addWidget(self.editor, 1)
        self.validation_view = QPlainTextEdit()
        self.validation_view.setReadOnly(True)
        self.validation_view.setMaximumHeight(150)
        self.validation_view.setVisible(False)
        layout.addWidget(self.validation_view)

        row = QHBoxLayout()
        # Jerarquía: archivo (importar/exportar) · comprobar · recargar ····· aviso + Guardar (primario)
        self.lmi_menu_btn = QToolButton()
        self.lmi_menu_btn.setText(tr("Import / export"))
        self.lmi_menu_btn.setToolTip(tr("Import or export the whole configuration as an .lmi file."))
        self.lmi_menu_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.lmi_menu_btn)
        menu.addAction(tr("Import configuration (.lmi)…"), self._import_lmi)
        menu.addAction(tr("Export configuration (.lmi)…"), self._export_lmi)
        self.lmi_menu_btn.setMenu(menu)
        self.validate_btn = QPushButton(tr("Validate configuration"))
        self.validate_btn.setToolTip(
            tr("Check the syntax, the entries and that every referenced file exists on the boot volume."))
        self.validate_btn.clicked.connect(self._validate_clicked)
        self.reload_btn = QPushButton(tr("Reload from disk"))
        self.reload_btn.setToolTip(tr("Discard the editor contents and read the file again."))
        self.reload_btn.clicked.connect(self._reload_clicked)
        self.dirty_label = QLabel()
        self.save_btn = PrimaryButton(tr("Save configuration"))
        self.save_btn.clicked.connect(self._save_editor)
        row.addWidget(self.lmi_menu_btn)
        row.addWidget(self.validate_btn)
        row.addWidget(self.reload_btn)
        row.addStretch(1)
        row.addWidget(self.dirty_label)
        row.addWidget(self.save_btn)
        layout.addLayout(row)
        self.editor.textChanged.connect(self._schedule_entries_refresh)
        self._update_editor_state()
        return page

    def _is_dirty(self) -> bool:
        return self._config_path is not None and self.editor.toPlainText() != self._disk_text

    def _update_editor_state(self) -> None:
        if not hasattr(self, "save_btn"):
            return
        has = self._config_path is not None and self.editor.isEnabled()
        dirty = has and self._is_dirty()
        self.dirty_label.setText("● " + tr("Unsaved changes") if dirty else "")
        self.save_btn.setEnabled(dirty)
        self.save_btn.setToolTip(tr("Validate, back up and write the configuration.") if dirty
                                 else tr("No changes to save."))
        self.validate_btn.setEnabled(has)
        self.lmi_menu_btn.setEnabled(has)
        self.reload_btn.setEnabled(self._config_path is not None)

    def _reload_clicked(self) -> None:
        if self._is_dirty() and QMessageBox.question(
                self, tr("Discard unsaved changes?"),
                tr("You have unsaved changes in the editor. Reloading from disk will discard them."),
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Discard:
            return
        self.load()

    def _validate_clicked(self) -> None:
        report = diagnose_config(self.editor.toPlainText(), self._config_path)
        lines = ["✖ " + m for m in report["errors"]]
        lines += ["⚠ " + m for m in report["warnings"] + report["issues"]]
        if not lines:
            lines.append("✔ " + tr("No problems found."))
        if report["root"]:
            lines.append("")
            lines.append(tr("Checked {checked} file paths on {root}: {found} found, "
                            "{missing} missing; {skipped} could not be verified.").format(
                checked=report["checked"], root=report["root"], found=report["found"],
                missing=report["missing"], skipped=report["skipped"]))
        self.validation_view.setPlainText("\n".join(lines))
        self.validation_view.setVisible(True)

    def load(self) -> None:
        self._config_files = find_config_files()
        if self._config_path and os.path.isfile(self._config_path):
            config = self._config_path
        elif self._config_files:
            config = self._config_files[0]
        else:
            config = None
        self._set_config(config)

    def _set_config(self, path: str | None) -> None:
        self._config_path = os.path.realpath(path) if path else None
        self.path_value.setText(self._config_path or tr("No Limine configuration found"))
        self.path_value.setToolTip(self._config_path or "")
        enabled = self._config_path is not None
        self.editor.setEnabled(enabled)
        self.theme_apply_btn.setEnabled(enabled)
        self.validation_view.setVisible(False)
        self.entries_list.clear() if not enabled else None
        for w in (self.theme_import_btn, self.theme_export_btn):
            w.setEnabled(enabled)
        if not enabled:
            self.backups_list.clear()
            self._update_restore_btn()
        self._update_backup_buttons()
        self._update_entry_buttons()
        self.browse_wallpaper_btn.setEnabled(enabled)
        self.wallpaper_combo.setEnabled(enabled)
        self.wallpaper_style.setEnabled(enabled)
        self.branding_edit.setEnabled(enabled)
        self.brand_color_edit.setEnabled(enabled)
        self.pick_color_btn.setEnabled(enabled)
        self.help_color_edit.setEnabled(enabled)
        self.help_color_btn.setEnabled(enabled)
        self.backdrop_color_edit.setEnabled(enabled)
        self.backdrop_color_btn.setEnabled(enabled)
        self.term_align_combo.setEnabled(enabled)
        self.font_scale_combo.setEnabled(enabled)
        self.contrast_check.setEnabled(enabled)
        self.graphics_check.setEnabled(enabled)
        self.timeout_spin.setEnabled(enabled)
        self.no_timeout_check.setEnabled(enabled)

        if not enabled:
            self.editor.clear()
            self._disk_text = ""
            self._update_editor_state()
            self.notice.setText(tr("Limine configuration not detected note"))
            return
        try:
            text = Path(self._config_path).read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            self.editor.clear()
            self.editor.setEnabled(False)
            self._disk_text = ""
            self._update_editor_state()
            self.theme_apply_btn.setEnabled(False)
            for widget in (
                self.browse_wallpaper_btn, self.wallpaper_combo, self.wallpaper_style,
                self.branding_edit, self.brand_color_edit, self.pick_color_btn,
                self.help_color_edit, self.help_color_btn,
                self.backdrop_color_edit, self.backdrop_color_btn, self.term_align_combo,
                self.font_scale_combo, self.contrast_check, self.graphics_check, self.timeout_spin, self.no_timeout_check,
            ):
                widget.setEnabled(False)
            self.notice.setText(tr("Could not read Limine configuration: {error}").format(
                error=str(error)))
            return
        self.editor.setPlainText(text)
        self._disk_text = self.editor.toPlainText()
        self._update_editor_state()
        if len(self._config_files) > 1:
            self.notice.setText(tr("Multiple Limine configs found note").format(
                count=len(self._config_files), path=self._config_path))
        else:
            self.notice.setText(tr("Limine backup note"))
        self._populate_theme_controls(text)
        self._refresh_entries()
        self._refresh_backups()

    def _populate_theme_controls(self, text: str) -> None:
        options = read_global_options(text)
        config_root = _mount_root(self._config_path or "/boot/limine.conf")
        current_wallpaper = options.get("wallpaper", "").strip()
        self.wallpaper_combo.blockSignals(True)
        self.wallpaper_combo.clear()
        self.wallpaper_combo.addItem(tr("No wallpaper"), "")
        wallpapers = _wallpapers(config_root)
        for path in wallpapers:
            self.wallpaper_combo.addItem(os.path.relpath(path, config_root), path)
        index = self.wallpaper_combo.findData("")
        wallpaper_found = not current_wallpaper
        for i in range(1, self.wallpaper_combo.count()):
            path = self.wallpaper_combo.itemData(i)
            if _wallpaper_path(self._config_path or "", path) == current_wallpaper:
                index = i
                wallpaper_found = True
                break
        if not wallpaper_found and current_wallpaper:
            self.wallpaper_combo.addItem(current_wallpaper, current_wallpaper)
            index = self.wallpaper_combo.count() - 1
        self.wallpaper_combo.setCurrentIndex(max(0, index))
        self.wallpaper_combo.blockSignals(False)

        style = options.get("wallpaper_style", "stretched").lower()
        style_idx = self.wallpaper_style.findData(style)
        self.wallpaper_style.setCurrentIndex(max(0, style_idx))
        self.branding_edit.setText(options.get("interface_branding", ""))
        self.brand_color_edit.setText(options.get("interface_branding_colour",
                                                 options.get("interface_branding_color", "")))
        self.help_color_edit.setText(options.get("interface_help_colour",
                                                 options.get("interface_help_color", "")))
        self.backdrop_color_edit.setText(options.get("backdrop", ""))
        align = options.get("term_align", "").strip()
        align_idx = self.term_align_combo.findText(align)
        if align_idx < 0:
            self.term_align_combo.addItem(align, align)
            align_idx = self.term_align_combo.count() - 1
        self.term_align_combo.setCurrentIndex(align_idx)
        scale = options.get("term_font_scale", "").strip().lower()
        scale_idx = self.font_scale_combo.findData(scale)
        if scale_idx < 0:
            self.font_scale_combo.addItem(scale, scale)
            scale_idx = self.font_scale_combo.count() - 1
        self.font_scale_combo.setCurrentIndex(scale_idx)
        self._contrast_was_on = (options.get("term_foreground", "").strip().lower() == "ffffff"
                                 and options.get("term_background", "").strip().lower()
                                 in ("ff000000", "000000"))
        self.contrast_check.setChecked(self._contrast_was_on)
        self.graphics_check.setChecked(options.get("graphics", "yes").lower() != "no")
        timeout = options.get("timeout", "5").strip()
        self.no_timeout_check.setChecked(timeout.lower() == "no")
        if timeout.lower() != "no":
            match = re.match(r"\s*(\d+(?:\.\d+)?)", timeout)
            self.timeout_spin.setValue(min(9999.0, float(match.group(1))) if match else 5.0)

    def _choose_config(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Choose Limine configuration"), "/boot",
            tr("Limine configuration files") + " (limine.conf)")
        if path:
            self._set_config(path)

    def _choose_wallpaper(self) -> None:
        root = _mount_root(self._config_path or "/boot/limine.conf")
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Choose wallpaper image"), root,
            tr("Supported image files") + " (*.png *.jpg *.jpeg *.bmp *.qoi)")
        if not path:
            return
        if _mount_root(path) != root:
            answer = QMessageBox.question(
                self, tr("Copy image to boot partition?"),
                tr("Wallpaper copy prompt"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Yes)
            if answer != QMessageBox.StandardButton.Yes:
                return
            try:
                path = self._copy_image_to_boot(path, root)
            except Exception as e:
                QMessageBox.critical(self, tr("Error"), str(e))
                return
        self._populate_wallpaper_combo(path)

    def _populate_wallpaper_combo(self, selected: str) -> None:
        root = _mount_root(self._config_path or "/boot/limine.conf")
        self.wallpaper_combo.blockSignals(True)
        index = self.wallpaper_combo.findData(selected)
        if index < 0:
            self.wallpaper_combo.addItem(os.path.relpath(selected, root), selected)
            index = self.wallpaper_combo.count() - 1
        self.wallpaper_combo.setCurrentIndex(index)
        self.wallpaper_combo.blockSignals(False)

    def _copy_image_to_boot(self, source: str, boot_root: str) -> str:
        name = os.path.basename(source)
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", name) or "wallpaper.png"
        destination_dir = os.path.join(boot_root, "kontrol-themes")
        destination = os.path.join(destination_dir, safe_name)
        if os.path.exists(destination):
            stem, ext = os.path.splitext(safe_name)
            destination = os.path.join(destination_dir, f"{stem}-kontrol{ext}")
        fd, temp_path = tempfile.mkstemp(prefix="kontrol-wallpaper-")
        try:
            with os.fdopen(fd, "wb") as out, open(source, "rb") as inp:
                shutil.copyfileobj(inp, out)
            if not os.path.isdir(destination_dir):
                try:
                    os.makedirs(destination_dir, mode=0o755, exist_ok=True)
                except PermissionError:
                    engine.run_privileged(["install", "-d", "-m0755", destination_dir])
            if os.access(destination_dir, os.W_OK):
                shutil.copyfile(temp_path, destination)
                os.chmod(destination, 0o644)
            else:
                engine.run_privileged(["install", "-m0644", temp_path, destination])
        finally:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
        return destination

    def _choose_color(self, target: QLineEdit) -> None:
        current = target.text().strip().lstrip("#")
        color = QColor("#" + current) if re.fullmatch(r"[0-9A-Fa-f]{6}", current) else QColor()
        selected = QColorDialog.getColor(color, self, tr("Choose color…"))
        if selected.isValid():
            target.setText(selected.name().lstrip("#").upper())

    def _apply_theme(self) -> None:
        if not self._config_path:
            return
        colors = {
            "interface_branding_colour": self.brand_color_edit.text().strip().lstrip("#"),
            "interface_help_colour": self.help_color_edit.text().strip().lstrip("#"),
            "backdrop": self.backdrop_color_edit.text().strip().lstrip("#"),
        }
        if any(value and not re.fullmatch(r"[0-9A-Fa-f]{6}", value)
               for value in colors.values()):
            QMessageBox.warning(self, tr("Invalid color"), tr("Limine color format note"))
            return
        selected = self.wallpaper_combo.currentData() or ""
        wallpaper = _wallpaper_path(self._config_path, selected) if selected and os.path.isfile(selected) else (
            selected if selected.startswith(("boot(", "uuid(", "guid(", "fslabel(")) else "")
        updates = {
            "wallpaper": wallpaper or None,
            "wallpaper_style": self.wallpaper_style.currentData() or "stretched",
            "interface_branding": self.branding_edit.text().strip() or None,
            "term_align": self.term_align_combo.currentText().strip() or None,
            "term_font_scale": self.font_scale_combo.currentData() or None,
            **{key: value.lower() if value else None for key, value in colors.items()},
            "graphics": "yes" if self.graphics_check.isChecked() else "no",
            "timeout": "no" if self.no_timeout_check.isChecked() else
                       format(self.timeout_spin.value(), ".2f").rstrip("0").rstrip("."),
        }
        if self.contrast_check.isChecked():
            updates["term_foreground"] = "ffffff"
            updates["term_background"] = "ff000000"
        elif self._contrast_was_on:
            updates["term_foreground"] = None
            updates["term_background"] = None
        candidate = update_global_options(self.editor.toPlainText(), updates)
        self._save_text(candidate)

    def _save_editor(self) -> None:
        if self._config_path:
            self._save_text(self.editor.toPlainText())

    def _save_text(self, text: str, skip_confirm: bool = False) -> None:
        if not self._config_path or self._busy:
            return
        report = diagnose_config(text, self._config_path)
        errors = report["errors"]
        if errors:
            QMessageBox.warning(self, tr("Invalid Limine configuration"), "\n".join(errors))
            return
        # Los problemas de entradas/rutas que ya existían en disco no se repiten en cada guardado.
        known = set(diagnose_config(self._disk_text, self._config_path)["issues"]) \
            if self._disk_text else set()
        warnings = report["warnings"] + [m for m in report["issues"] if m not in known]
        if warnings:
            shown = warnings[:15]
            if len(warnings) > len(shown):
                shown.append(tr("…and {count} more.").format(count=len(warnings) - len(shown)))
            answer = QMessageBox.warning(
                self, tr("Limine syntax warnings"), "\n".join(shown) + "\n\n" +
                tr("Save despite validation warnings?"),
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Save:
                return
        if not skip_confirm:
            answer = QMessageBox.warning(
                self, tr("Confirm boot configuration change"),
                tr("Limine save confirmation"),
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Save:
                return

        timestamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 1_000_000:06d}"
        backup_path = f"{self._config_path}.{timestamp}{LSAV_EXT}"
        fd, temp_path = tempfile.mkstemp(prefix="kontrol-limine-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text if text.endswith("\n") else text + "\n")
            if os.path.isfile(self._config_path):
                os.chmod(temp_path, os.stat(self._config_path).st_mode & 0o777)
            parent = os.path.dirname(self._config_path) or "/"
            needs_root = not (os.access(parent, os.W_OK) and
                              (not os.path.exists(self._config_path) or os.access(self._config_path, os.W_OK)))
            if needs_root:
                backup = (f"cp -a -- {shlex.quote(self._config_path)} {shlex.quote(backup_path)} && "
                          if os.path.isfile(self._config_path) else "")
                command = (backup +
                           f"install -D -m0644 -- {shlex.quote(temp_path)} "
                           f"{shlex.quote(self._config_path)}")
                engine.run_privileged_shell(command)
            else:
                if os.path.isfile(self._config_path):
                    shutil.copy2(self._config_path, backup_path)
                os.replace(temp_path, self._config_path)
                temp_path = ""
        except Exception as e:
            report_privileged_error(self, e)
            return
        finally:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

        self.editor.setPlainText(text if text.endswith("\n") else text + "\n")
        self._disk_text = self.editor.toPlainText()
        self._update_editor_state()
        self.validation_view.setVisible(False)
        self._populate_theme_controls(self.editor.toPlainText())
        self._refresh_entries()
        self._refresh_backups()
        self.notice.setText(tr("Limine config saved backup note").format(path=backup_path))
        QMessageBox.information(
            self, tr("Configuration saved"),
            human_summary(text) + "\n\n"
            + tr("Restore point saved: {name}").format(name=os.path.basename(backup_path)))
