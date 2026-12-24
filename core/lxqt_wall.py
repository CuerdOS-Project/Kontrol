"""core/lxqt_wall.py — Fondo de escritorio de LXQt, gestionado por pcmanfm-qt.

Sin PySide6 salvo QSettings (solo lectura de la configuración actual).
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from core import engine

BINARY = "pcmanfm-qt"

# (valor de --wallpaper-mode, texto traducible), en el orden de las preferencias de pcmanfm-qt
MODES: tuple[tuple[str, str], ...] = (
    ("zoom", "Fill the screen"),
    ("fit", "Fit"),
    ("stretch", "Stretch"),
    ("center", "Center"),
    ("tile", "Tile"),
    ("color", "Solid colour only"),
)
DEFAULT_MODE = "zoom"
_PROFILES = ("lxqt", "default")


def available() -> bool:
    return bool(engine.which_tool(BINARY))


def _settings_files() -> list[Path]:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "pcmanfm-qt"
    return [base / p / "settings.conf" for p in _PROFILES]


def current() -> tuple[str, str]:
    """(ruta del fondo, modo) que tiene pcmanfm-qt ahora; ('', DEFAULT_MODE) si no se puede leer."""
    from PySide6.QtCore import QSettings
    for path in _settings_files():
        if not path.is_file():
            continue
        cfg = QSettings(str(path), QSettings.Format.IniFormat)
        wall = str(cfg.value("Desktop/Wallpaper", "") or "")
        mode = str(cfg.value("Desktop/WallpaperMode", "") or "").lower()
        return wall, (mode if mode in dict(MODES) else DEFAULT_MODE)
    return "", DEFAULT_MODE


def apply(image: str, mode: str) -> None:
    """Fija el fondo en el escritorio de pcmanfm-qt que está en marcha. RuntimeError si falla."""
    exe = engine.which_tool(BINARY)
    if not exe:
        raise RuntimeError(f"{BINARY} not found")
    if mode not in dict(MODES):
        mode = DEFAULT_MODE
    cmd = [exe, f"--profile={_PROFILES[0]}", f"--set-wallpaper={image}", f"--wallpaper-mode={mode}"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"{BINARY}: {e}") from e
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError(f"{BINARY} ({r.returncode})" + (f": {detail[-1]}" if detail else ""))


def open_preferences() -> bool:
    """Abre la página de escritorio de las preferencias de pcmanfm-qt."""
    exe = engine.which_tool(BINARY)
    if not exe:
        return False
    try:
        subprocess.Popen([exe, "--desktop-pref=desktop", f"--profile={_PROFILES[0]}"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        return False
    return True
