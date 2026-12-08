"""core/icons.py — Iconos SVG definidos en data/icons.json y teñidos con el color de la paleta."""
import json

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from core.paths import data_file

_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box}" fill="none" stroke="{color}" '
        'stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')
_spec: dict | None = None
_cache: dict[tuple, QPixmap] = {}


def _load() -> dict:
    global _spec
    if _spec is None:
        try:
            with open(data_file("icons.json"), encoding="utf-8") as fh:
                _spec = json.load(fh)
        except (OSError, ValueError):
            _spec = {"viewBox": "0 0 24 24", "stroke_width": 1.8, "icons": {}}
    return _spec


def icon_pixmap(key: str, color: QColor, size: int, dpr: float = 1.0) -> QPixmap:
    cache_key = (key, color.rgba(), size, dpr)
    if cache_key in _cache:
        return _cache[cache_key]
    spec = _load()
    body = spec["icons"].get(key, "")
    px = QPixmap(round(size * dpr), round(size * dpr))
    px.setDevicePixelRatio(dpr)
    px.fill(Qt.GlobalColor.transparent)
    if body:
        svg = _SVG.format(box=spec["viewBox"], color=color.name(), width=spec["stroke_width"], body=body)
        painter = QPainter(px)
        QSvgRenderer(svg.encode("utf-8")).render(painter, QRectF(0, 0, size, size))
        painter.end()
    _cache[cache_key] = px
    return px


def themed_icon(key: str, color: QColor, size: int = 20) -> QIcon:
    return QIcon(icon_pixmap(key, color, size, 2.0))
