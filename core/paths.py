"""Rutas del proyecto y del usuario (fuente única de verdad)."""
from __future__ import annotations

import os
from pathlib import Path

from core.app_info import APP_ID

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
LOCALES_DIR = ROOT_DIR / "locales"

# Ubicaciones donde un paquete instalado puede dejar los recursos.
_SYSTEM_DATA_DIRS = (Path(f"/usr/share/{APP_ID}"), Path(f"/usr/local/share/{APP_ID}"))

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP_ID
CONFIG_FILE = CONFIG_DIR / "config.json"


def data_file(name: str) -> str:
    """Devuelve la ruta de un recurso (icono, imagen…) o "" si no existe."""
    for base in (DATA_DIR, *_SYSTEM_DATA_DIRS):
        candidate = base / name
        if candidate.is_file():
            return str(candidate)
    return ""
