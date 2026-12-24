"""core/xscale.py — Escalado de apps X11 (XWayland) y del cursor. Sin Qt.

Los compositores wlroots (Sway, labwc…) agrandan las ventanas de XWayland según la escala del monitor,
pero el texto, los iconos y el cursor de las apps X11 pueden quedar pequeños, grandes o borrosos. Aquí se
ajustan con los mecanismos estándar de X11 / toolkits:

  · Xft.dpi y Xcursor.size  → ~/.config/kontrol/xscale.Xresources, que se fusiona con `xrdb -merge`
                              (lo leen GTK y Qt en X11, Electron, Java/Swing con Xft…).
  · XCURSOR_SIZE, GDK_SCALE, QT_SCALE_FACTOR (opcionales)
                            → ~/.config/kontrol/xscale.sh  (perfil de shell)
                              ~/.config/environment.d/62-kontrol-xscale.conf  (systemd --user)

Guardado entre sesiones: la config se anota en config.json (clave "xscale") y se reaplica al iniciar la
sesión: en Sway con un include propio, en labwc con un bloque gestionado en el autostart.
Los cambios de variables de entorno solo afectan a apps nuevas tras volver a iniciar sesión; Xft.dpi y el
cursor se aplican al momento a las apps que se abran después.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
from dataclasses import dataclass, asdict
from pathlib import Path

from core import displays, engine
from core.paths import CONFIG_DIR, CONFIG_FILE

DPI_PRESETS = (96, 120, 144, 168, 192, 240, 288)
CURSOR_PRESETS = (16, 24, 32, 48, 64, 96)
GDK_SCALES = (1, 2)
QT_FACTORS = (1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)

DEFAULT_DPI = 96
DEFAULT_CURSOR = 24

BEGIN = "# >>> kontrol xscale (managed, do not edit) >>>"
END = "# <<< kontrol xscale <<<"
PROFILE_BEGIN = "# >>> kontrol xscale env >>>"
PROFILE_END = "# <<< kontrol xscale env <<<"

SH_NAME = "xscale.sh"
XRES_NAME = "xscale.Xresources"
APPLY_NAME = "xscale-apply.sh"
SWAY_INCLUDE = "kontrol-xscale"
ENVD_NAME = "62-kontrol-xscale.conf"
HEADER = "# Generado por Kontrol (Displays · apps X11)."


@dataclass
class XScale:
    enabled: bool = False
    dpi: int = DEFAULT_DPI
    cursor: int = DEFAULT_CURSOR
    gdk_scale: int = 1                 # GDK_SCALE: solo enteros
    qt_factor: float = 1.0             # QT_SCALE_FACTOR: afecta también a las apps Qt nativas de Wayland

    def sanitized(self) -> "XScale":
        return XScale(
            bool(self.enabled),
            min(max(int(self.dpi), 48), 480),
            min(max(int(self.cursor), 8), 128),
            2 if int(self.gdk_scale) >= 2 else 1,
            min(max(round(float(self.qt_factor) * 4) / 4, 0.5), 4.0),
        )

    @classmethod
    def from_scale(cls, scale: float) -> "XScale":
        """Valores que siguen la escala de un monitor (útil como punto de partida)."""
        s = max(1.0, float(scale))
        near = lambda seq, v: min(seq, key=lambda p: abs(p - v))  # noqa: E731
        return cls(True, near(DPI_PRESETS, round(DEFAULT_DPI * s)),
                   near(CURSOR_PRESETS, round(DEFAULT_CURSOR * s)), 2 if s >= 2 else 1)


# Rutas

def sh_file() -> Path:
    return CONFIG_DIR / SH_NAME


def xres_file() -> Path:
    return CONFIG_DIR / XRES_NAME


def apply_script() -> Path:
    return CONFIG_DIR / APPLY_NAME


def sway_include_file() -> Path:
    return displays.sway_dir() / SWAY_INCLUDE


def envd_file() -> Path:
    return displays._config_home() / "environment.d" / ENVD_NAME


# Texto de los archivos

def env_vars(cfg: XScale) -> dict[str, str]:
    cfg = cfg.sanitized()
    env = {"XCURSOR_SIZE": str(cfg.cursor)}
    if cfg.gdk_scale > 1:
        env["GDK_SCALE"] = str(cfg.gdk_scale)
    if cfg.qt_factor != 1.0:
        env["QT_SCALE_FACTOR"] = f"{cfg.qt_factor:g}"
    return env


def xresources_text(cfg: XScale) -> str:
    cfg = cfg.sanitized()
    return f"! {HEADER[2:]}\nXft.dpi: {cfg.dpi}\nXcursor.size: {cfg.cursor}\n"


def sh_text(cfg: XScale) -> str:
    lines = [f"{HEADER} No lo edites a mano."]
    lines += [f"export {k}={shlex.quote(v)}" for k, v in env_vars(cfg).items()]
    return "\n".join(lines) + "\n"


def envd_text(cfg: XScale) -> str:
    return f"{HEADER}\n" + "".join(f"{k}={v}\n" for k, v in env_vars(cfg).items())


def apply_script_text() -> str:
    """Espera a XWayland y fusiona el recurso (en Sway/labwc XWayland arranca bajo demanda)."""
    return ("#!/bin/sh\n"
            f"{HEADER} Fusiona Xft.dpi y el tamaño del cursor en XWayland.\n"
            'f="$1"\n'
            '[ -r "$f" ] || exit 0\n'
            "command -v xrdb >/dev/null 2>&1 || exit 0\n"
            "n=0\n"
            'while [ "$n" -lt 10 ]; do\n'
            '  d=${DISPLAY:-$(ls /tmp/.X11-unix 2>/dev/null | sed -n "s/^X/:/p" | head -n1)}\n'
            '  if [ -n "$d" ] && DISPLAY="$d" xrdb -merge "$f" >/dev/null 2>&1; then exit 0; fi\n'
            "  n=$((n + 1))\n"
            "  sleep 1\n"
            "done\n")


# Ficheros gestionados

def _quote(p: Path) -> str:
    s = str(p)
    return f'"{s}"' if re.search(r"\s", s) else s


def _block_re(begin: str, end: str) -> re.Pattern:
    return re.compile(rf"^[ \t]*{re.escape(begin)}.*?{re.escape(end)}[ \t]*\n?", re.S | re.M)


def _strip(text: str, begin: str, end: str) -> str:
    out = _block_re(begin, end).sub("", text)
    if out != text:
        out = out.rstrip("\n") + "\n" if out.strip() else ""
    return out


def _put_block(path: Path, begin: str, end: str, body: str | None, after_shebang: bool = False) -> None:
    """Escribe (o quita si body es None) un bloque gestionado dentro de un archivo ajeno."""
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    clean = _strip(text, begin, end)
    if body is None:
        new = clean
    else:
        block = f"{begin}\n{body.rstrip()}\n{end}\n"
        if after_shebang and clean.startswith("#!"):
            first, _, rest = clean.partition("\n")
            new = first + "\n" + block + rest
        elif after_shebang:
            new = block + clean
        else:
            new = (clean + ("\n" if clean and not clean.endswith("\n") else "") + ("\n" if clean else "") + block)
    if new == text:
        return
    if text:
        displays._backup_once(path)
    displays._atomic_write(path, new)


def _profile_targets() -> list[Path]:
    home = Path.home()
    targets = [home / ".profile"]
    targets += [p for p in (home / ".xprofile", home / ".zprofile") if p.exists()]
    return targets


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


# Aplicar / guardar / quitar

def _x_display() -> str:
    d = os.environ.get("DISPLAY", "")
    if d:
        return d
    try:
        return next((f":{f[1:]}" for f in sorted(os.listdir("/tmp/.X11-unix")) if f.startswith("X")), "")
    except OSError:
        return ""


def apply_now(cfg: XScale) -> bool:
    """Fusiona Xft.dpi y el cursor en el XWayland en marcha. True si se aplicó (False: no hay xrdb o X)."""
    exe = engine.which_tool("xrdb")
    disp = _x_display()
    if not exe or not disp:
        return False
    cfg = cfg.sanitized()
    data = f"Xft.dpi: {cfg.dpi}\nXcursor.size: {cfg.cursor}\n"
    try:
        r = subprocess.run([exe, "-merge", "-"], input=data, text=True, capture_output=True, timeout=10,
                           env={**os.environ, "DISPLAY": disp})
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def _hook_session(on: bool) -> None:
    """Reaplica los recursos al iniciar la sesión (Sway: include propio; labwc: autostart)."""
    cmd = f"sh {shlex.quote(str(apply_script()))} {shlex.quote(str(xres_file()))}"
    if engine.is_sway() or displays.sway_config_file().is_file():
        inc = sway_include_file()
        if on:
            displays._atomic_write(inc, f"{HEADER} No lo edites a mano.\nexec_always {cmd}\n")
            _put_block(displays.sway_config_file(), BEGIN, END, f"include {_quote(inc)}")
        else:
            _unlink(inc)
            if displays.sway_config_file().is_file():
                _put_block(displays.sway_config_file(), BEGIN, END, None)
    if displays.is_labwc() or displays.labwc_autostart().is_file():
        _put_block(displays.labwc_autostart(), BEGIN, END, f"{cmd} &" if on else None, after_shebang=True)


def save(cfg: XScale) -> list[str]:
    """Guarda y reaplica la configuración. Devuelve las rutas escritas. RuntimeError si falla."""
    cfg = cfg.sanitized()
    if not cfg.enabled:
        forget()
        return []
    try:
        displays._atomic_write(xres_file(), xresources_text(cfg))
        displays._atomic_write(apply_script(), apply_script_text(), mode=0o755)
        displays._atomic_write(sh_file(), sh_text(cfg))
        displays._atomic_write(envd_file(), envd_text(cfg))
        block = f'[ -r {shlex.quote(str(sh_file()))} ] && . {shlex.quote(str(sh_file()))}'
        for t in _profile_targets():
            _put_block(t, PROFILE_BEGIN, PROFILE_END, block)
        _hook_session(True)
        data = displays._read_all()
        data["xscale"] = asdict(cfg)
        displays._write_all(data)
    except OSError as e:
        raise RuntimeError(str(e)) from e
    apply_now(cfg)
    return [str(xres_file()), str(sh_file()), str(envd_file())]


def forget(reset_running: bool = True) -> None:
    """Quita todo lo que `save` dejó y devuelve DPI y cursor a sus valores por defecto en la sesión."""
    try:
        for t in _profile_targets():
            if t.is_file() and PROFILE_BEGIN in t.read_text(encoding="utf-8", errors="replace"):
                _put_block(t, PROFILE_BEGIN, PROFILE_END, None)
        _hook_session(False)
        for p in (xres_file(), apply_script(), sh_file(), envd_file()):
            _unlink(p)
        data = displays._read_all()
        if data.pop("xscale", None) is not None:
            displays._write_all(data)
    except OSError as e:
        raise RuntimeError(str(e)) from e
    if reset_running:
        apply_now(XScale(True, DEFAULT_DPI, DEFAULT_CURSOR))


def load() -> XScale:
    raw = displays._read_all().get("xscale") or {}
    try:
        return XScale(bool(raw.get("enabled", False)), int(raw.get("dpi", DEFAULT_DPI)),
                      int(raw.get("cursor", DEFAULT_CURSOR)), int(raw.get("gdk_scale", 1)),
                      float(raw.get("qt_factor", 1.0))).sanitized()
    except (TypeError, ValueError):
        return XScale()


def is_saved() -> bool:
    return xres_file().is_file()


def available() -> bool:
    """Hay XWayland disponible (o al menos xrdb para aplicar los cambios)."""
    return bool(engine.which_tool("xrdb")) or bool(engine.which_tool("Xwayland"))
