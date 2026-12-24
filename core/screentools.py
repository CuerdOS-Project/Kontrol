"""core/screentools.py — Brillo y luz nocturna. Sin Qt.

  · Brillo       : brightnessctl (retroiluminación del portátil o del panel integrado).
  · Luz nocturna : gammastep en modo manual (`-O TEMPERATURA`), válido en Wayland wlroots.
                   Solo dura la sesión: se lanza al activarla y se detiene al desactivarla.
"""
from __future__ import annotations

import os
import signal
import subprocess
from dataclasses import dataclass

from core import engine

NIGHT_MIN_K = 2500
NIGHT_MAX_K = 6500
NIGHT_DEFAULT_K = 4000
_NIGHT_ARGV0 = "gammastep"


def _run(cmd: list[str], timeout: int = 8) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"{os.path.basename(cmd[0])}: {e}") from e


# Brillo

@dataclass(frozen=True)
class Backlight:
    device: str
    percent: int


def brightness_available() -> bool:
    return bool(engine.which_tool("brightnessctl"))


def read_backlight() -> Backlight | None:
    """Primera retroiluminación detectada (clase «backlight»), o None si no hay."""
    exe = engine.which_tool("brightnessctl")
    if not exe:
        return None
    try:
        r = _run([exe, "-m", "-c", "backlight", "info"])
    except RuntimeError:
        return None
    if r.returncode != 0:
        return None
    for line in r.stdout.splitlines():
        parts = line.strip().split(",")           # dispositivo,clase,actual,porcentaje,máximo
        if len(parts) >= 5 and parts[1] == "backlight":
            try:
                return Backlight(parts[0], int(parts[3].rstrip("%")))
            except ValueError:
                continue
    return None


def set_brightness(device: str, percent: int) -> None:
    exe = engine.which_tool("brightnessctl")
    if not exe:
        raise RuntimeError("brightnessctl not found")
    percent = min(max(int(percent), 1), 100)             # 0 % apaga el panel en muchos equipos
    r = _run([exe, "-d", device, "set", f"{percent}%"])
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError(f"brightnessctl ({r.returncode})" + (f": {detail[-1]}" if detail else ""))


# Luz nocturna

def night_available() -> bool:
    return bool(engine.which_tool(_NIGHT_ARGV0))


def _night_pids() -> list[int]:
    try:
        r = _run(["pgrep", "-u", str(os.getuid()), "-x", _NIGHT_ARGV0], timeout=4)
    except RuntimeError:
        return []
    return [int(x) for x in r.stdout.split() if x.isdigit()] if r.returncode == 0 else []


def night_active() -> bool:
    return bool(_night_pids())


def stop_night() -> None:
    for pid in _night_pids():
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def start_night(kelvin: int) -> None:
    """(Re)activa la luz nocturna a `kelvin`. RuntimeError si gammastep no está o no arranca."""
    exe = engine.which_tool(_NIGHT_ARGV0)
    if not exe:
        raise RuntimeError("gammastep not found")
    kelvin = min(max(int(kelvin), NIGHT_MIN_K), NIGHT_MAX_K)
    stop_night()
    try:
        proc = subprocess.Popen([exe, "-O", str(kelvin)], start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except OSError as e:
        raise RuntimeError(str(e)) from e
    try:
        proc.wait(timeout=1.5)                     # si termina enseguida, falló (p. ej. sin gamma control)
    except subprocess.TimeoutExpired:
        return
    err = (proc.stderr.read().decode(errors="replace") if proc.stderr else "").strip().splitlines()
    if proc.returncode not in (0, None):
        raise RuntimeError("gammastep" + (f": {err[-1]}" if err else f" ({proc.returncode})"))


def reset_gamma() -> None:
    """Quita la luz nocturna y devuelve el color a la normalidad."""
    stop_night()
