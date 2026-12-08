"""core/theme_preview.py — Vistas previas de temas GTK, Qt e iconos."""
from __future__ import annotations

import configparser
import glob
import os
import re
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (QColor, QFont, QIcon, QPainter, QPainterPath, QPalette,
                           QPen, QPixmap)
from PySide6.QtWidgets import QSizePolicy, QWidget

from core import oomox
from core.theme import blend, line_color
from core.translations import tr

# Utilidades de rutas


def _data_roots(sub: str, legacy: str = "") -> list[str]:
    home = os.path.expanduser("~")
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    data_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    roots = [os.path.join(data_home, sub)]
    if legacy:
        roots.append(os.path.join(home, legacy))
    roots.extend(os.path.join(p, sub) for p in data_dirs.split(":") if p)
    return list(dict.fromkeys(roots))


# Colores GTK

_DEFAULT_LIGHT = dict(bg="#f6f5f4", fg="#2e3436", base="#ffffff", text="#2e3436",
                      sel_bg="#3584e4", sel_fg="#ffffff", button="#e8e6e3",
                      header_bg="#ebe9e7", header_fg="#2e3436")
_DEFAULT_DARK = dict(bg="#303030", fg="#eeeeec", base="#242424", text="#ffffff",
                     sel_bg="#3584e4", sel_fg="#ffffff", button="#3d3d3d",
                     header_bg="#262626", header_fg="#eeeeec")

_GTK_KEYS = dict(
    bg=("theme_bg_color", "window_bg_color", "bg_color"),
    fg=("theme_fg_color", "window_fg_color", "fg_color"),
    base=("theme_base_color", "view_bg_color", "base_color"),
    text=("theme_text_color", "view_fg_color", "text_color"),
    sel_bg=("theme_selected_bg_color", "accent_bg_color", "selected_bg_color"),
    sel_fg=("theme_selected_fg_color", "accent_fg_color", "selected_fg_color"),
    button=("button_bg_color", "theme_button_bg_color", "insensitive_bg_color"),
    header_bg=("headerbar_bg_color", "theme_header_bg_color", "titlebar_bg_color"),
    header_fg=("headerbar_fg_color", "theme_header_fg_color", "titlebar_fg_color"),
)

_DEFINE = re.compile(r"@define-color\s+([\w-]+)\s+([^;]+);")
_IMPORT = re.compile(r"@import\s+(?:url\()?\s*[\"']?([^\"')\s;]+)")
_HEX = re.compile(r"^#([0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_RGB = re.compile(r"^rgba?\(\s*([\d.]+%?)\s*,\s*([\d.]+%?)\s*,\s*([\d.]+%?)\s*(?:,\s*([\d.]+)\s*)?\)$")


def _split_args(s: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    out.append(cur.strip())
    return out


def _resolve(value: str, table: dict[str, str], depth: int = 0) -> QColor | None:
    value = value.strip()
    if depth > 10 or not value:
        return None
    if value.startswith("@"):
        ref = table.get(value[1:])
        return _resolve(ref, table, depth + 1) if ref else None
    if _HEX.match(value):
        return QColor(value)
    m = _RGB.match(value)
    if m:
        def ch(v: str) -> int:
            return round(float(v[:-1]) * 2.55) if v.endswith("%") else round(float(v))
        c = QColor(ch(m.group(1)), ch(m.group(2)), ch(m.group(3)))
        if m.group(4):
            c.setAlphaF(float(m.group(4)))
        return c
    f = re.match(r"^(\w+)\((.*)\)$", value)
    if f:
        name, args = f.group(1), _split_args(f.group(2))
        try:
            if name in ("shade", "darker", "lighter") and args:
                c = _resolve(args[0], table, depth + 1)
                if c is None:
                    return None
                k = float(args[1]) if len(args) > 1 else (0.9 if name == "darker" else 1.1)
                if k >= 1:
                    return c.lighter(int(k * 100))
                return c.darker(int(100 / max(k, 0.01)))
            if name == "alpha" and len(args) == 2:
                c = _resolve(args[0], table, depth + 1)
                if c is None:
                    return None
                c.setAlphaF(float(args[1]))
                return c
            if name == "mix" and len(args) == 3:
                a = _resolve(args[0], table, depth + 1)
                b = _resolve(args[1], table, depth + 1)
                if a is None or b is None:
                    return None
                return blend(b, a, float(args[2]))
        except ValueError:
            return None
        return None
    c = QColor(value)
    return c if c.isValid() else None


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _collect_defines(path: str, table: dict[str, str], seen: set[str], depth: int = 0) -> None:
    if depth > 4 or path in seen:
        return
    seen.add(path)
    text = _read(path)
    if not text:
        return
    base = os.path.dirname(path)
    for imp in _IMPORT.findall(text):
        if "://" in imp or imp.startswith("resource:"):
            continue
        target = imp if os.path.isabs(imp) else os.path.join(base, imp)
        _collect_defines(os.path.normpath(target), table, seen, depth + 1)
    for name, val in _DEFINE.findall(text):
        table[name] = val.strip()


def _theme_folder(theme: str) -> str:
    for root in oomox._theme_dirs():
        d = os.path.join(root, theme)
        if os.path.isdir(d):
            return d
    return ""


@lru_cache(maxsize=64)
def gtk_colors(theme: str, dark: bool = False) -> dict[str, QColor]:
    """Colores principales del tema GTK; los que falten usan valores por defecto."""
    theme = theme.partition(":")[0].strip()
    table: dict[str, str] = {}
    d = _theme_folder(theme)
    if d:
        seen: set[str] = set()
        for ver in ("gtk-3.0", "gtk-4.0"):
            names = ["gtk.css", "colors.css"] + (["gtk-dark.css"] if dark else [])
            for n in names:
                _collect_defines(os.path.join(d, ver, n), table, seen)
            for extra in sorted(glob.glob(os.path.join(d, ver, "*.css"))):
                if extra.endswith("-dark.css") and not dark:
                    continue
                _collect_defines(extra, table, seen)
    defaults = dict(_DEFAULT_DARK if dark else _DEFAULT_LIGHT)
    if d and not any(a in table for a in _GTK_KEYS["sel_bg"]):
        defaults.update(_scan_css_colors(d, dark))
    out = {}
    for key, aliases in _GTK_KEYS.items():
        color = None
        for a in aliases:
            if a in table:
                color = _resolve(table[a], table)
                if color is not None:
                    break
        out[key] = color or QColor(defaults[key])
    return out


_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_BG = re.compile(r"(?<![\w-])background(?:-color)?\s*:\s*(#[0-9a-fA-F]{3,8}|rgba?\([^)]*\))")
_FG = re.compile(r"(?<![\w-])color\s*:\s*(#[0-9a-fA-F]{3,8}|rgba?\([^)]*\))")


def _scan_css_colors(folder: str, dark: bool) -> dict[str, str]:
    """Temas sin @define-color (CSS ya generado): saca los colores de las reglas de selección, ventana y vista."""
    out: dict[str, str] = {}
    for ver in ("gtk-3.0", "gtk-4.0"):
        files = [os.path.join(folder, ver, "gtk.css")]
        if dark:
            files.insert(0, os.path.join(folder, ver, "gtk-dark.css"))
        for path in files:
            text = _read(path)
            if not text:
                continue
            for sel, body in _RULE.findall(text):
                sel = sel.strip().lower()
                bg, fg = _BG.search(body), _FG.search(body)
                if re.search(r":selected|(^|[\s,])selection\b|\.suggested-action", sel):
                    if bg and "sel_bg" not in out:
                        out["sel_bg"] = bg.group(1)
                    if fg and "sel_fg" not in out:
                        out["sel_fg"] = fg.group(1)
                elif re.fullmatch(r"(\*|window|\.background|window\.background)", sel):
                    if bg and "bg" not in out:
                        out["bg"] = bg.group(1)
                    if fg and "fg" not in out:
                        out["fg"] = fg.group(1)
                elif re.fullmatch(r"(\.view|textview text|entry|\.view, textview text)", sel):
                    if bg and "base" not in out:
                        out["base"] = bg.group(1)
                    if fg and "text" not in out:
                        out["text"] = fg.group(1)
    res = {}
    for k, v in out.items():
        c = _resolve(v, {})
        if c is not None:
            c.setAlpha(255)
            res[k] = c.name()
    return res


def has_gtk_colors(theme: str, dark: bool = False) -> bool:
    return bool(_theme_folder(theme.partition(":")[0].strip()))


# Colores Qt

_KDE_MAP = dict(
    bg=("Colors:Window", "BackgroundNormal"),
    fg=("Colors:Window", "ForegroundNormal"),
    base=("Colors:View", "BackgroundNormal"),
    text=("Colors:View", "ForegroundNormal"),
    sel_bg=("Colors:Selection", "BackgroundNormal"),
    sel_fg=("Colors:Selection", "ForegroundNormal"),
    button=("Colors:Button", "BackgroundNormal"),
    header_bg=("WM", "activeBackground"),
    header_fg=("WM", "activeForeground"),
)


def _rgb_triplet(value: str) -> QColor | None:
    parts = [p.strip() for p in value.split(",")]
    if len(parts) >= 3 and all(p.isdigit() for p in parts[:3]):
        return QColor(int(parts[0]), int(parts[1]), int(parts[2]))
    return None


@lru_cache(maxsize=64)
def qt_colors(theme: str, dark: bool = False) -> dict[str, QColor]:
    """Colores del tema Qt: esquema KDE `.colors`, CSS del plugin Oomox o, como último recurso, los del tema GTK del…"""
    theme = theme.strip()
    fallback = gtk_colors(theme, dark)
    path = oomox.kde_color_schemes().get(theme, "")
    if path:
        cp = configparser.RawConfigParser(strict=False, interpolation=None)
        cp.optionxform = str
        try:
            cp.read(path, encoding="utf-8")
        except (configparser.Error, OSError):
            cp = configparser.RawConfigParser()
        out = {}
        for key, (sec, opt) in _KDE_MAP.items():
            color = None
            if cp.has_option(sec, opt):
                color = _rgb_triplet(cp.get(sec, opt))
            out[key] = color or fallback[key]
        if not cp.has_option("WM", "activeBackground"):
            out["header_bg"] = blend(out["bg"], out["fg"], 0.06)
            out["header_fg"] = out["fg"]
        return out

    css = _read(os.path.join(os.path.expanduser("~"), ".config",
                             "oomox-qtstyleplugin", "themes", f"{theme}.css"))
    if css:
        found: dict[str, str] = {}
        for name, val in re.findall(r"([\w-]+)\s*[:=]\s*(#[0-9a-fA-F]{3,8})", css):
            found.setdefault(name.lower().replace("-", "_"), val)
        for name, val in _DEFINE.findall(css):
            found.setdefault(name.lower(), val.strip())
        look = dict(
            bg=("bg", "bg_color", "theme_bg_color", "window_bg_color", "window"),
            fg=("fg", "fg_color", "theme_fg_color", "window_fg_color", "windowtext"),
            base=("base", "base_color", "view_bg_color", "theme_base_color"),
            text=("text", "text_color", "view_fg_color", "theme_text_color"),
            sel_bg=("selected_bg", "selected_bg_color", "highlight", "accent_bg_color"),
            sel_fg=("selected_fg", "selected_fg_color", "highlightedtext", "accent_fg_color"),
            button=("btn_bg", "button_bg", "button_bg_color", "button"),
        )
        out = dict(fallback)
        for key, names in look.items():
            for n in names:
                if n in found:
                    c = QColor(found[n])
                    if c.isValid():
                        out[key] = c
                        break
        out["header_bg"] = blend(out["bg"], out["fg"], 0.06)
        out["header_fg"] = out["fg"]
        return out
    return fallback


# Iconos


@lru_cache(maxsize=32)
def _theme_dir(theme: str) -> str:
    for root in _data_roots("icons", ".icons"):
        d = os.path.join(root, theme)
        if os.path.isfile(os.path.join(d, "index.theme")):
            return d
    return ""


@lru_cache(maxsize=256)
def find_icon(theme: str, name: str, size: int = 48, _depth: int = 0) -> str:
    """Ruta del icono `name` en `theme` (siguiendo Inherits), o ''."""
    d = _theme_dir(theme)
    if not d or _depth > 4:
        return ""
    cp = configparser.RawConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    try:
        cp.read(os.path.join(d, "index.theme"), encoding="utf-8")
    except (configparser.Error, OSError):
        pass
    sec = "Icon Theme"
    dirs = []
    for opt in ("Directories", "ScaledDirectories"):
        if cp.has_option(sec, opt):
            dirs += [x.strip() for x in cp.get(sec, opt).split(",") if x.strip()]
    best, best_score = "", 10 ** 9
    for sub in dirs:
        try:
            kind = cp.get(sub, "Type", fallback="Threshold") if cp.has_section(sub) else ""
            dsize = int(cp.get(sub, "Size", fallback="0")) if cp.has_section(sub) else 0
        except ValueError:
            continue
        for ext in ("svg", "png"):
            p = os.path.join(d, sub, f"{name}.{ext}")
            if os.path.isfile(p):
                score = 0 if kind == "Scalable" else abs(dsize - size) + 1
                if ext == "svg":
                    score -= 1
                if score < best_score:
                    best, best_score = p, score
    if not best:
        hits = sorted(glob.glob(os.path.join(d, "**", "places", "**", f"{name}.*"),
                                recursive=True))
        hits += sorted(glob.glob(os.path.join(d, "**", f"{name}.svg"), recursive=True))
        best = next((h for h in hits if h.endswith((".svg", ".png"))), "")
    if best:
        return best
    inherits = cp.get(sec, "Inherits", fallback="") if cp.has_section(sec) else ""
    for parent in (x.strip() for x in inherits.split(",") if x.strip()):
        if parent.lower() == "hicolor":
            continue
        found = find_icon(parent, name, size, _depth + 1)
        if found:
            return found
    return ""


def icon_pixmap(theme: str, name: str, size: int, dpr: float = 1.0) -> QPixmap:
    path = find_icon(theme, name, size)
    if not path:
        return QPixmap()
    px = QIcon(path).pixmap(QSize(size, size) * dpr)
    px.setDevicePixelRatio(dpr)
    return px


def folder_combo_icon(theme: str, size: int = 24) -> QIcon:
    path = find_icon(theme, "folder", size)
    return QIcon(path) if path else QIcon()


def swatch_icon(color: QColor, size: int = 16) -> QIcon:
    px = QPixmap(size * 2, size * 2)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor(0, 0, 0, 60), 1.5))
    p.setBrush(color)
    p.drawEllipse(QRectF(3, 3, size * 2 - 6, size * 2 - 6))
    p.end()
    px.setDevicePixelRatio(2.0)
    return QIcon(px)


# Widgets de vista previa

MOCK_W, MOCK_H = 264, 190


def _draw_mock(p: QPainter, r: QRectF, c: dict[str, QColor], gtk: bool, font: QFont) -> None:
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setFont(font)
    fm = p.fontMetrics()
    rad = 10.0 if gtk else 4.0
    border = blend(c["bg"], c["fg"], 0.22)

    clip = QPainterPath()
    clip.addRoundedRect(r, rad, rad)
    p.setClipPath(clip)
    p.fillRect(r, c["bg"])

    # Barra de título
    hh = 30.0
    head = QRectF(r.left(), r.top(), r.width(), hh)
    p.fillRect(head, c["header_bg"])
    p.setPen(QPen(blend(c["header_bg"], c["header_fg"], 0.15), 1))
    p.drawLine(QPointF(r.left(), r.top() + hh), QPointF(r.right(), r.top() + hh))
    p.setPen(c["header_fg"])
    title = "GTK" if gtk else "Qt"
    if gtk:
        p.drawText(head, Qt.AlignmentFlag.AlignCenter, title)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(blend(c["header_bg"], c["header_fg"], 0.18))
        p.drawEllipse(QPointF(r.right() - 18, r.top() + hh / 2), 8, 8)
        p.setPen(QPen(c["header_fg"], 1.4))
        p.drawLine(QPointF(r.right() - 21, r.top() + hh / 2 - 3), QPointF(r.right() - 15, r.top() + hh / 2 + 3))
        p.drawLine(QPointF(r.right() - 21, r.top() + hh / 2 + 3), QPointF(r.right() - 15, r.top() + hh / 2 - 3))
    else:
        p.drawText(head.adjusted(12, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, title)
        p.setPen(QPen(c["header_fg"], 1.3))
        x = r.right() - 14
        y = r.top() + hh / 2
        p.drawLine(QPointF(x - 4, y - 4), QPointF(x + 4, y + 4))
        p.drawLine(QPointF(x - 4, y + 4), QPointF(x + 4, y - 4))
        p.drawRect(QRectF(x - 24, y - 4, 8, 8))
        p.drawLine(QPointF(x - 44, y + 3), QPointF(x - 36, y + 3))

    # Cuerpo
    left, right = r.left() + 12, r.right() - 12
    y = r.top() + hh + 12
    fr = 6.0 if gtk else 3.0

    entry = QRectF(left, y, right - left, 24)
    p.setPen(QPen(border, 1))
    p.setBrush(c["base"])
    p.drawRoundedRect(entry.adjusted(.5, .5, -.5, -.5), fr, fr)
    p.setPen(blend(c["base"], c["text"], 0.55))
    p.drawText(entry.adjusted(9, 0, -6, 0), Qt.AlignmentFlag.AlignVCenter, tr("Search"))
    y += 32

    # Lista: fila normal + fila seleccionada
    lst = QRectF(left, y, right - left, 44)
    p.setPen(QPen(border, 1))
    p.setBrush(c["base"])
    p.drawRoundedRect(lst.adjusted(.5, .5, -.5, -.5), fr, fr)
    p.setPen(c["text"])
    p.drawText(QRectF(lst.left() + 9, lst.top(), lst.width() - 18, 22),
               Qt.AlignmentFlag.AlignVCenter, tr("Documents"))
    sel = QRectF(lst.left() + 3, lst.top() + 22, lst.width() - 6, 19)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(c["sel_bg"])
    p.drawRoundedRect(sel, max(fr - 2, 2), max(fr - 2, 2))
    p.setPen(c["sel_fg"])
    p.drawText(sel.adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignVCenter, tr("Downloads"))
    y += 52

    # Casilla + interruptor / radio
    box = QRectF(left, y + 3, 14, 14)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(c["sel_bg"])
    p.drawRoundedRect(box, 3, 3)
    p.setPen(QPen(c["sel_fg"], 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                  Qt.PenJoinStyle.RoundJoin))
    p.drawPolyline([QPointF(box.left() + 3, box.top() + 7.5),
                    QPointF(box.left() + 6, box.top() + 10.5),
                    QPointF(box.left() + 11, box.top() + 4)])
    p.setPen(c["fg"])
    p.drawText(QRectF(left + 21, y, 90, 20), Qt.AlignmentFlag.AlignVCenter, tr("Enabled"))
    sw = QRectF(right - 34, y + 2, 34, 16)
    if gtk:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c["sel_bg"])
        p.drawRoundedRect(sw, 8, 8)
        p.setBrush(c["sel_fg"])
        p.drawEllipse(QPointF(sw.right() - 8, sw.center().y()), 6, 6)
    else:
        p.setPen(QPen(c["sel_bg"], 1.5))
        p.setBrush(c["base"])
        p.drawEllipse(QPointF(sw.right() - 8, sw.center().y()), 7, 7)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c["sel_bg"])
        p.drawEllipse(QPointF(sw.right() - 8, sw.center().y()), 3.5, 3.5)
    y += 26

    # Botones
    bw, bh = 72.0, 24.0
    b2 = QRectF(right - bw, y, bw, bh)
    b1 = QRectF(b2.left() - bw - 8, y, bw, bh)
    p.setPen(QPen(border, 1))
    p.setBrush(c["button"])
    p.drawRoundedRect(b1.adjusted(.5, .5, -.5, -.5), fr, fr)
    p.setPen(c["fg"])
    p.drawText(b1, Qt.AlignmentFlag.AlignCenter, tr("Cancel"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(c["sel_bg"])
    p.drawRoundedRect(b2, fr, fr)
    p.setPen(c["sel_fg"])
    p.drawText(b2, Qt.AlignmentFlag.AlignCenter, tr("Apply"))
    _ = fm
    p.restore()

    # Borde exterior
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(border, 1))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), rad, rad)


class ThemePreview(QWidget):
    """Ventana de muestra pintada con los colores de un tema GTK o Qt."""

    def __init__(self, toolkit: str, parent=None):
        super().__init__(parent)
        self._gtk = toolkit == "gtk"
        self._colors: dict[str, QColor] | None = None
        self.setFixedSize(MOCK_W, MOCK_H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_colors(self, colors: dict[str, QColor] | None) -> None:
        self._colors = colors
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        r = QRectF(self.rect())
        if self._colors is None:
            pal = self.palette()
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(line_color(pal), 1, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), 10, 10)
            p.setPen(pal.color(QPalette.ColorRole.PlaceholderText))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, tr("Select a theme to preview"))
            p.end()
            return
        font = QFont(self.font())
        font.setPointSizeF(max(7.5, font.pointSizeF() * 0.92))
        _draw_mock(p, r, self._colors, self._gtk, font)
        p.end()


class IconPreview(QWidget):
    """Fila de carpetas del tema de iconos elegido."""

    NAMES = ("folder", "folder-documents", "folder-download", "folder-pictures")

    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme = ""
        self._items: list[tuple[QPixmap, str]] = []
        self.setFixedSize(MOCK_W, MOCK_H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_theme(self, theme: str) -> None:
        self._theme = theme.strip()
        self._items = []
        if self._theme:
            dpr = self.devicePixelRatioF()
            for n in self.NAMES:
                px = icon_pixmap(self._theme, n, 56, dpr)
                if not px.isNull():
                    self._items.append((px, n))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        r = QRectF(self.rect())
        base = pal.color(QPalette.ColorRole.Base)
        p.setPen(QPen(line_color(pal), 1))
        p.setBrush(base)
        p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), 10, 10)
        if not self._items:
            p.setPen(pal.color(QPalette.ColorRole.PlaceholderText))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter,
                       tr("Select a theme to preview") if not self._theme
                       else tr("No folder icon found"))
            p.end()
            return
        # Carpeta principal grande + resto en fila
        main_px, _ = self._items[0]
        big = 84
        p.drawPixmap(QRectF((r.width() - big) / 2, 16, big, big).toRect(), main_px)
        p.setPen(pal.color(QPalette.ColorRole.WindowText))
        p.drawText(QRectF(0, 16 + big + 4, r.width(), 18), Qt.AlignmentFlag.AlignCenter,
                   self._theme)
        rest = self._items[1:]
        if rest:
            small, gap = 40, 14
            total = len(rest) * small + (len(rest) - 1) * gap
            x = (r.width() - total) / 2
            y = r.height() - small - 14
            for px, _n in rest:
                p.drawPixmap(QRectF(x, y, small, small).toRect(), px)
                x += small + gap
        p.end()
