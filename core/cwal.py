"""core/cwal.py — Paleta de colores del fondo de Sway con cwal + favnyr…"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

# Carpeta pública donde ReGreet lee los colores y el fondo
PYWAL_SHARE = "/usr/share/pywal"
WALLPAPER_DEST = os.path.join(PYWAL_SHARE, "wal", "wallpaper")

WAL_CACHE = Path.home() / ".cache/wal"
WAL_COLORS = WAL_CACHE / "colors.json"
FAVNYR_TOML = WAL_CACHE / "colors-favnyr.toml"
FAVNYR_THEMES = Path.home() / ".local/share/favnyr/themes"

# Kaze (Quickshell): archivo de salida.
KAZE_OUT = Path.home() / ".config/quickshell/colors.json"


def _run(cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _mix(a: str, b: str, t: float) -> str:
    """Mezcla a hacia b: t=0 devuelve a, t=1 devuelve b."""
    return "#%02x%02x%02x" % tuple(
        round(x + (y - x) * t) for x, y in zip(_rgb(a), _rgb(b)))


def update_kaze() -> None:
    """Genera el colors.json de Quickshell/kaze desde la paleta de cwal."""
    c = json.loads(WAL_COLORS.read_text())["colors"]
    bg = c["color0"]
    theme = {
        "mode": "dark",
        "bg": bg,
        "surface": _mix(bg, "#ffffff", 0.04),
        "raised": _mix(bg, "#ffffff", 0.08),
        "hover": _mix(bg, "#ffffff", 0.15),
        "text": c["color7"],
        "muted": c["color8"],
        "dim": _mix(c["color8"], bg, 0.32),
        "accent": c["color1"],
        "accent2": c["color5"],
        "warn": c["color4"],
        "shadow": _mix(bg, "#000000", 0.5),
    }
    KAZE_OUT.parent.mkdir(parents=True, exist_ok=True)
    KAZE_OUT.write_text(json.dumps(theme, indent=4) + "\n")


def apply_palette(image: str) -> list[str]:
    """Aplica `image` como fondo/paleta."""
    if not shutil.which("cwal"):
        raise RuntimeError("cwal not found")
    try:
        r = _run(["cwal", "-i", image, "-n"])
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"cwal: {e}") from e
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError(f"cwal ({r.returncode})"
                           + (f": {detail[-1]}" if detail else ""))

    warnings: list[str] = []

    def step(name: str, fn) -> bool:
        try:
            fn()
            return True
        except (OSError, KeyError, ValueError, RuntimeError,
                subprocess.TimeoutExpired) as e:
            warnings.append(f"{name}: {e}")
            return False

    def share():
        r = _run(["cp", "-r", f"{WAL_CACHE}/", f"{PYWAL_SHARE}/"])
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "cp").strip())

    def favnyr():
        FAVNYR_THEMES.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FAVNYR_TOML, FAVNYR_THEMES / FAVNYR_TOML.name)

    def sway():
        r = _run(["swaymsg", "reload"], timeout=10)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "swaymsg").strip())

    def greeter_wallpaper():
        shutil.copyfile(image, WALLPAPER_DEST)
        os.chmod(WALLPAPER_DEST, 0o644)

    shared = step("/usr/share/pywal", share)
    step("favnyr", favnyr)
    step("swaymsg reload", sway)
    step("kaze", update_kaze)
    # El destino existe solo después de copiar la paleta a la carpeta pública.
    if shared:
        step("ReGreet", greeter_wallpaper)
    return warnings
