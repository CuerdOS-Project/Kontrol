"""core/cuerdcare.py — ¿Es esta una instalación genuina de CuerdOS? (certificación CuerdCare+)

Fuentes, de más a menos fiable:
  1. os-prober (necesita root): se mira la entrada de la partición raíz («/») y se busca «cuerdos» en ella.
     Solo cuenta esa entrada: otro CuerdOS en otro disco no certifica este sistema.
  2. /etc/os-release del sistema en ejecución (sin privilegios), si os-prober no se ejecutó o no lista la raíz.

Sin PySide6: se puede probar desde la terminal con `python3 -m core.cuerdcare`.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass

from core import engine

_KEY = "cuerdos"


@dataclass(frozen=True)
class Verdict:
    genuine: bool
    source: str            # "os-prober" | "os-release"
    prober_ran: bool       # os-prober llegó a ejecutarse y dio salida


def _says_cuerdos(text: str) -> bool:
    return _KEY in (text or "").lower().replace(" ", "")


def os_release_says_cuerdos() -> bool:
    info = engine.get_os_release()
    return _says_cuerdos(" ".join(info.get(k, "") for k in
                                  ("ID", "ID_LIKE", "NAME", "PRETTY_NAME", "VARIANT_ID")))


def prober_available() -> bool:
    return bool(engine.which_tool("os-prober"))


def root_device() -> str:
    """Dispositivo montado en «/» (sin el sufijo [/@subvol] de btrfs), resuelto a su ruta real."""
    try:
        out = subprocess.run(["findmnt", "-no", "SOURCE", "/"], capture_output=True, text=True,
                             timeout=5).stdout.strip().splitlines()
    except (OSError, subprocess.SubprocessError):
        return ""
    src = (out[0] if out else "").split("[", 1)[0].strip()
    return os.path.realpath(src) if src.startswith("/") else src


def parse_osprober(raw: str) -> list[tuple[str, str]]:
    """Líneas `dispositivo:nombre largo:nombre corto:tipo` → [(dispositivo real, texto completo)]."""
    rows = []
    for line in (raw or "").splitlines():
        parts = line.strip().split(":")
        if len(parts) >= 3 and parts[0].startswith("/dev/"):
            dev = parts[0].split("@", 1)[0]          # «/dev/sda1@/boot/efi…» en algunas versiones
            rows.append((os.path.realpath(dev), line))
    return rows


def prober_verdict(raw: str, root: str) -> bool | None:
    """True/False según la entrada de la raíz; None si os-prober no la lista."""
    for dev, line in parse_osprober(raw):
        if root and dev == root:
            return _says_cuerdos(line)
    return None


def detect(allow_auth: bool = False) -> Verdict:
    """Decide sin bloquear la interfaz si se llama desde run_async.

    allow_auth=False: solo usa os-prober si la sesión administrativa ya está autenticada (no pide contraseña).
    """
    raw = None
    if prober_available() and (allow_auth or engine.privileged_session_active()):
        try:
            raw = engine.run_privileged_shell("os-prober 2>/dev/null; true")
        except Exception:                           # AuthRejected / RuntimeError: se cae a os-release
            raw = None
    if raw is not None:
        verdict = prober_verdict(raw, root_device())
        if verdict is not None:
            return Verdict(verdict, "os-prober", True)
    return Verdict(os_release_says_cuerdos(), "os-release", raw is not None)


if __name__ == "__main__":
    print(detect())
