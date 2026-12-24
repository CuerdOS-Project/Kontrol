"""core/displays.py — Monitores en Wayland (Sway, labwc y otros wlroots): leer, aplicar y guardar.

Sin Qt. Dos vías de control:
  · "sway": swaymsg (IPC nativo de Sway).
  · "wlr" : wlr-randr (cualquier compositor wlroots: labwc, river, wayfire…).

Guardado (persistente entre sesiones):
  · La disposición se anota en config.json (clave "displays").
  · Sway : ~/.config/sway/kontrol-outputs + una línea `include` en la config de Sway.
  · labwc y otros wlroots: ~/.config/kanshi/config (kanshi reaplica el perfil al arrancar y al conectar
    monitores) + un bloque gestionado en ~/.config/labwc/autostart que lanza kanshi.
"""
from __future__ import annotations

import copy
import glob
import json
import os
import re
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from core import engine
from core.paths import CONFIG_DIR, CONFIG_FILE

# Resoluciones estándar, de uso general (VESA/CEA y paneles comunes), agrupadas por relación de aspecto.
# Solo se ofrecen estas: nada de tamaños exóticos que los monitores, tarjetas o compositores no manejan bien.
STANDARD_RESOLUTIONS: dict[str, tuple[tuple[int, int], ...]] = {
    "4:3":   ((640, 480), (800, 600), (1024, 768), (1280, 960), (1600, 1200)),
    "5:4":   ((1280, 1024),),
    "16:10": ((1280, 800), (1440, 900), (1680, 1050), (1920, 1200), (2560, 1600), (2880, 1800),
              (3200, 2000), (3840, 2400)),
    "16:9":  ((1280, 720), (1366, 768), (1600, 900), (1920, 1080), (2560, 1440), (3200, 1800),
              (3840, 2160)),
    "21:9":  ((2560, 1080), (3440, 1440), (3840, 1600), (5120, 2160)),
    "32:9":  ((3840, 1080), (5120, 1440)),
}
COMMON_RESOLUTIONS = tuple(sorted({r for group in STANDARD_RESOLUTIONS.values() for r in group}))

# Frecuencias estándar (mHz) para modos manuales.
STANDARD_REFRESH_MHZ = (30000, 50000, 59940, 60000, 75000, 100000, 120000, 144000, 165000, 240000)

# Escalas que ofrecen los selectores (las que los compositores y las apps manejan bien).
SCALE_PRESETS = (1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)

TRANSFORMS = ("normal", "90", "180", "270",
              "flipped", "flipped-90", "flipped-180", "flipped-270")

MARK_BEGIN = "# >>> kontrol displays (managed, do not edit) >>>"
MARK_END = "# <<< kontrol displays <<<"
XML_BEGIN = "<!-- >>> kontrol displays (managed, do not edit) >>> -->"
XML_END = "<!-- <<< kontrol displays <<< -->"

SWAY_INCLUDE_NAME = "kontrol-outputs"
SCRIPT_NAME = "displays.sh"            # versión anterior: solo se limpia
PRIMARY_SCRIPT_NAME = "primary.sh"
KANSHI_HEADER = "# Generado por Kontrol (Displays)."


# Modelo

@dataclass(frozen=True)
class Mode:
    width: int
    height: int
    refresh_mhz: int
    preferred: bool = False
    custom: bool = False          # modo manual (no anunciado por el monitor)

    @property
    def hz(self) -> float:
        return self.refresh_mhz / 1000.0

    @property
    def arg(self) -> str:
        """Formato aceptado tanto por swaymsg como por wlr-randr."""
        return f"{self.width}x{self.height}@{self.hz:.3f}Hz"

    @property
    def size_label(self) -> str:
        return f"{self.width}×{self.height}"


@dataclass
class Output:
    name: str
    make: str = ""
    model: str = ""
    serial: str = ""
    enabled: bool = True
    modes: list[Mode] = field(default_factory=list)
    mode: Mode | None = None          # modo elegido (o el actual)
    x: int = 0
    y: int = 0
    scale: float = 1.0
    transform: str = "normal"
    primary: bool = False
    vrr: bool = False                 # sincronización adaptativa (FreeSync / G-Sync compatible)
    vrr_supported: bool = False       # el compositor informó de ella al leer

    @property
    def title(self) -> str:
        parts = " ".join(p for p in (self.make, self.model) if p and p.lower() != "unknown")
        return f"{self.name} — {parts}" if parts else self.name

    @property
    def ident(self) -> str:
        """Identificador estable «Make Model Serial» de Sway, o "" si no es fiable."""
        vals = (self.make, self.model, self.serial)
        if any(not v or v.lower() == "unknown" for v in vals):
            return ""
        return " ".join(vals)

    def logical_size(self) -> tuple[int, int]:
        """Tamaño en el espacio lógico del compositor (con giro y escala aplicados)."""
        if self.mode is None:
            return 1920, 1080
        w, h = self.mode.width, self.mode.height
        if self.transform.endswith(("90", "270")):
            w, h = h, w
        s = self.scale if self.scale > 0 else 1.0
        return max(1, round(w / s)), max(1, round(h / s))

    def add_common_modes(self) -> None:
        """Añade las resoluciones habituales (≤ la mayor del monitor) que él no anuncia, como modos manuales."""
        if not self.modes:
            return
        max_w = max(m.width for m in self.modes)
        max_h = max(m.height for m in self.modes)
        have = {(m.width, m.height) for m in self.modes}
        for w, h in COMMON_RESOLUTIONS:
            if (w, h) not in have and w <= max_w and h <= max_h:
                self.modes += [Mode(w, h, r, custom=True) for r in self.custom_refresh_choices(w, h)]

    def native_mode(self) -> Mode | None:
        """Modo recomendado por el monitor o, si no lo marca, el de mayor resolución."""
        pref = [m for m in self.modes if m.preferred and not m.custom]
        pool = pref or [m for m in self.modes if not m.custom] or self.modes
        return max(pool, key=lambda m: (m.preferred, m.width * m.height, m.refresh_mhz), default=None)

    def custom_resolution_choices(self, same_aspect: bool = True) -> list[tuple[int, int]]:
        """Resoluciones estándar que se pueden fijar como modo manual en este monitor.

        Nunca superan la resolución máxima del monitor; con `same_aspect` solo se ofrecen las que
        conservan su relación de aspecto (no estiran la imagen).
        """
        if not self.modes:
            return []
        max_w = max(m.width for m in self.modes)
        max_h = max(m.height for m in self.modes)
        nat = self.native_mode()
        ratio = nat.width / nat.height if nat else None
        out = []
        for w, h in COMMON_RESOLUTIONS:
            if w > max_w or h > max_h:
                continue
            if same_aspect and ratio and abs(w / h - ratio) > 0.02:
                continue
            out.append((w, h))
        return sorted(out, key=lambda r: (-r[0] * r[1], -r[0]))

    def custom_refresh_choices(self, width: int = 0, height: int = 0) -> list[int]:
        """Frecuencias estándar (mHz) razonables para un modo manual de `width`×`height`.

        Nunca por encima de la máxima que el monitor anuncia para esa resolución o una mayor, ni por
        debajo de la mínima que anuncia (como mucho 59,94 Hz): así no salen 30 Hz ni valores imposibles.
        """
        real = [m for m in self.modes if not m.custom] or self.modes
        if not real:
            return [60000]
        pool = [m for m in real if m.width >= width and m.height >= height] or real
        top = max(m.refresh_mhz for m in pool)
        low = min(59940, min(m.refresh_mhz for m in real))
        vals = [r for r in STANDARD_REFRESH_MHZ if low <= r <= top + 500]
        if not any(59900 <= m.refresh_mhz <= 59990 for m in real):
            vals = [r for r in vals if r != 59940]          # 59,94 Hz solo si el monitor la anuncia
        return sorted(vals or [top], reverse=True)

    def validate_custom_mode(self, width: int, height: int, refresh_mhz: int) -> str:
        """"" si el modo manual es razonable; si no, un texto (en inglés, clave de traducción) con el motivo."""
        if (width, height) not in COMMON_RESOLUTIONS:
            return "That resolution is not a standard one."
        if self.modes:
            if width > max(m.width for m in self.modes) or height > max(m.height for m in self.modes):
                return "That resolution is larger than the monitor supports."
        if refresh_mhz not in self.custom_refresh_choices(width, height):
            return "That refresh rate is not supported by this monitor."
        return ""

    def recommended_scale(self) -> float | None:
        """Escala sugerida según el tamaño físico (EDID) y la resolución nativa; None si no se conoce."""
        nat = self.native_mode()
        size = physical_size_mm(self.name)
        if nat is None or size is None:
            return None
        dpi = nat.width / (size[0] / 25.4)
        want = dpi / 96.0
        pick = min(SCALE_PRESETS, key=lambda s: abs(s - want))
        while pick > 1.0 and nat.width / pick < 1280:       # nunca dejes un escritorio diminuto
            pick = SCALE_PRESETS[SCALE_PRESETS.index(pick) - 1]
        return pick

    def resolutions(self) -> list[tuple[int, int]]:
        seen: dict[tuple[int, int], None] = {}
        for m in sorted(self.modes, key=lambda m: (-m.width * m.height, -m.width, -m.refresh_mhz)):
            seen.setdefault((m.width, m.height), None)
        return list(seen)

    def refreshes(self, width: int, height: int) -> list[Mode]:
        return sorted((m for m in self.modes if (m.width, m.height) == (width, height)),
                      key=lambda m: -m.refresh_mhz)


def clone(outputs: list[Output]) -> list[Output]:
    return copy.deepcopy(outputs)


def physical_size_mm(name: str) -> tuple[int, int] | None:
    """Tamaño físico (ancho, alto) en mm leído del EDID del conector en /sys/class/drm; None si no existe."""
    for path in sorted(glob.glob(f"/sys/class/drm/card*-{glob.escape(name)}/edid")):
        try:
            edid = Path(path).read_bytes()
        except OSError:
            continue
        if len(edid) >= 23 and edid[21] and edid[22]:      # en cm; 0 = desconocido / proyector
            return edid[21] * 10, edid[22] * 10
    return None


# Detección

def _which(name: str) -> str | None:
    return engine.which_tool(name)


def _env_desktop() -> str:
    return " ".join(os.environ.get(v, "") for v in
                    ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")).lower()


def is_labwc() -> bool:
    return "labwc" in _env_desktop() or bool(os.environ.get("LABWC_PID"))


def backend() -> str:
    """\"sway\", \"wlr\" o \"\" si la sesión no permite gestionar monitores."""
    if engine.is_sway() and _which("swaymsg"):
        return "sway"
    if is_labwc():
        return "wlr"
    if os.environ.get("WAYLAND_DISPLAY") and _which("wlr-randr"):
        return "wlr"
    return ""


def compositor() -> str:
    if backend() == "sway":
        return "sway"
    return "labwc" if is_labwc() else "wlroots"


# Subprocesos

def _run(cmd: list[str], timeout: int = 15) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"{os.path.basename(cmd[0])}: {e}") from e


def _fail(cmd0: str, r: subprocess.CompletedProcess) -> RuntimeError:
    detail = (r.stderr or r.stdout or "").strip().splitlines()
    return RuntimeError(f"{os.path.basename(cmd0)} ({r.returncode})"
                        + (f": {detail[-1]}" if detail else ""))


# Lectura

def _transform(value) -> str:
    value = str(value or "normal").lower()
    return value if value in TRANSFORMS else "normal"


def _pick_mode(modes: list[Mode], current: Mode | None) -> Mode | None:
    if current is not None:
        return current
    pref = [m for m in modes if m.preferred]
    if pref:
        return pref[0]
    return max(modes, key=lambda m: (m.width * m.height, m.refresh_mhz), default=None)


def _read_sway() -> list[Output]:
    exe = _which("swaymsg")
    if not exe:
        raise RuntimeError("swaymsg not found")
    r = _run([exe, "-t", "get_outputs", "-r"])
    if r.returncode != 0:
        raise _fail(exe, r)
    try:
        data = json.loads(r.stdout)
    except ValueError as e:
        raise RuntimeError(f"swaymsg: {e}") from e
    outs: list[Output] = []
    for o in data:
        if o.get("non_desktop"):
            continue
        modes = [Mode(int(m["width"]), int(m["height"]), int(m["refresh"]))
                 for m in o.get("modes", [])]
        cm = o.get("current_mode")
        current = Mode(int(cm["width"]), int(cm["height"]), int(cm["refresh"])) if cm else None
        if current is not None:                      # usa la instancia de la lista
            if current not in modes:                 # p. ej. un modo manual
                modes.append(current)
            current = next(m for m in modes if m == current)
        rect = o.get("rect") or {}
        active = bool(o.get("active"))
        outs.append(Output(
            name=o["name"], make=o.get("make", ""), model=o.get("model", ""),
            serial=o.get("serial", ""), enabled=active, modes=modes,
            mode=_pick_mode(modes, current if active else None),
            x=int(rect.get("x", 0)) if active else 0,
            y=int(rect.get("y", 0)) if active else 0,
            scale=float(o.get("scale") or 1.0), transform=_transform(o.get("transform")),
            vrr=o.get("adaptive_sync_status") == "enabled",
            vrr_supported=o.get("adaptive_sync_status") in ("enabled", "disabled"),
        ))
    return outs


def _truthy(value) -> bool:
    return value is True or str(value).lower() in ("enabled", "yes", "true", "on")


def _read_wlr_json(exe: str) -> list[Output] | None:
    r = _run([exe, "--json"])
    if r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout)
    except ValueError:
        return None
    outs: list[Output] = []
    for o in data:
        modes, current = [], None
        for m in o.get("modes", []):
            mode = Mode(int(m["width"]), int(m["height"]),
                        round(float(m["refresh"]) * 1000), bool(m.get("preferred")))
            modes.append(mode)
            if m.get("current"):
                current = mode
        pos = o.get("position") or {}
        enabled = bool(o.get("enabled"))
        outs.append(Output(
            name=o["name"], make=o.get("make", ""), model=o.get("model", ""),
            serial=o.get("serial", ""), enabled=enabled, modes=modes,
            mode=_pick_mode(modes, current),
            x=int(pos.get("x", 0)), y=int(pos.get("y", 0)),
            scale=float(o.get("scale") or 1.0), transform=_transform(o.get("transform")),
            vrr=_truthy(o.get("adaptive_sync")), vrr_supported="adaptive_sync" in o,
        ))
    return outs


_RE_HEAD = re.compile(r'^(\S+)\s+"')
_RE_MODE = re.compile(r"^\s+(\d+)x(\d+)\s+px,\s+([\d.]+)\s+Hz(?:\s+\(([^)]*)\))?")


def _read_wlr_text(exe: str) -> list[Output]:
    """Para wlr-randr antiguos sin --json."""
    r = _run([exe])
    if r.returncode != 0:
        raise _fail(exe, r)
    outs: list[Output] = []
    cur: Output | None = None
    current_mode: Mode | None = None

    def close():
        if cur is not None:
            cur.mode = _pick_mode(cur.modes, current_mode)
            outs.append(cur)

    for line in r.stdout.splitlines():
        m = _RE_HEAD.match(line)
        if m:
            close()
            cur, current_mode = Output(name=m.group(1), enabled=False), None
            continue
        if cur is None:
            continue
        mm = _RE_MODE.match(line)
        if mm:
            flags = (mm.group(4) or "").split(",")
            flags = [f.strip() for f in flags]
            mode = Mode(int(mm.group(1)), int(mm.group(2)),
                        round(float(mm.group(3)) * 1000), "preferred" in flags)
            cur.modes.append(mode)
            if "current" in flags:
                current_mode = mode
            continue
        key, _, val = line.strip().partition(":")
        val = val.strip()
        if key == "Make":
            cur.make = val
        elif key == "Model":
            cur.model = val
        elif key == "Serial":
            cur.serial = val
        elif key == "Enabled":
            cur.enabled = val.lower() == "yes"
        elif key == "Position":
            try:
                cur.x, cur.y = (int(v) for v in val.split(","))
            except ValueError:
                pass
        elif key == "Transform":
            cur.transform = _transform(val)
        elif key == "Scale":
            try:
                cur.scale = float(val)
            except ValueError:
                pass
        elif key == "Adaptive Sync":
            cur.vrr, cur.vrr_supported = _truthy(val), True
    close()
    return outs


def _read_wlr() -> list[Output]:
    exe = _which("wlr-randr")
    if not exe:
        raise RuntimeError("wlr-randr not found")
    return _read_wlr_json(exe) or _read_wlr_text(exe)


def read_outputs() -> list[Output]:
    """Monitores y su estado actual. RuntimeError si no se pueden leer."""
    b = backend()
    if b == "sway":
        outs = _read_sway()
    elif b == "wlr":
        outs = _read_wlr()
    else:
        raise RuntimeError("No supported Wayland compositor")
    _mark_primary(outs)
    return outs


def _mark_primary(outs: list[Output]) -> None:
    """Wayland no tiene «monitor principal»: se recuerda el elegido en config.json; si no hay, el del origen."""
    enabled = [o for o in outs if o.enabled]
    if not enabled:
        return
    want = (_read_all().get("displays") or {}).get("primary")
    chosen = next((o for o in enabled if o.name == want), None)
    if chosen is None:
        chosen = min(enabled, key=lambda o: (o.x, o.y))
    for o in outs:
        o.primary = o is chosen


def primary_of(outputs: list[Output]) -> Output | None:
    enabled = [o for o in outputs if o.enabled]
    return next((o for o in enabled if o.primary), enabled[0] if enabled else None)


# Normalización

def normalize(outputs: list[Output]) -> list[Output]:
    """Copia con las posiciones de los monitores activos desplazadas para que la esquina superior izquierda sea (0, 0)."""
    outs = clone(outputs)
    active = [o for o in outs if o.enabled]
    if active:
        dx, dy = min(o.x for o in active), min(o.y for o in active)
        for o in active:
            o.x, o.y = o.x - dx, o.y - dy
    return outs


# Aplicar

def _sway_quote(value: str) -> str:
    if re.search(r'["\\\n\r;,]', value):
        raise RuntimeError(f"Unsupported output name: {value!r}")
    return f'"{value}"'


def _sway_line(o: Output, use_ident: bool = False) -> str:
    target = _sway_quote(o.ident if use_ident and o.ident else o.name)
    if not o.enabled or o.mode is None:
        return f"output {target} disable"
    flag = "--custom " if o.mode.custom else ""
    vrr = (f" adaptive_sync {'on' if o.vrr else 'off'}" if o.vrr_supported else "")
    return (f"output {target} enable mode {flag}{o.mode.arg} position {o.x} {o.y} "
            f"scale {o.scale:g} transform {o.transform}{vrr}")


def _apply_sway(outputs: list[Output]) -> None:
    exe = _which("swaymsg")
    if not exe:
        raise RuntimeError("swaymsg not found")
    ordered = sorted(outputs, key=lambda o: not o.enabled)      # primero los que se activan
    cmd = "; ".join(_sway_line(o) for o in ordered)
    r = _run([exe, "-r", "--", cmd])
    try:
        results = json.loads(r.stdout or "[]")
    except ValueError:
        results = []
    errors = [x.get("error", "") for x in results if isinstance(x, dict) and not x.get("success", True)]
    if r.returncode != 0 or errors:
        raise RuntimeError("swaymsg: " + ("; ".join(e for e in errors if e) or f"({r.returncode})"))


def _wlr_args(outputs: list[Output]) -> list[str]:
    args: list[str] = []
    for o in sorted(outputs, key=lambda o: not o.enabled):
        args += ["--output", o.name]
        if not o.enabled or o.mode is None:
            args.append("--off")
            continue
        args += ["--on", "--custom-mode" if o.mode.custom else "--mode", o.mode.arg, "--pos", f"{o.x},{o.y}",
                 "--scale", f"{o.scale:g}", "--transform", o.transform]
        if o.vrr_supported:
            args += ["--adaptive-sync", "enabled" if o.vrr else "disabled"]
    return args


def _apply_wlr(outputs: list[Output]) -> None:
    exe = _which("wlr-randr")
    if not exe:
        raise RuntimeError("wlr-randr not found")
    r = _run([exe, *_wlr_args(outputs)])
    if r.returncode != 0:
        raise _fail(exe, r)


def apply(outputs: list[Output]) -> None:
    """Aplica la disposición en la sesión en marcha. RuntimeError si falla."""
    if not any(o.enabled for o in outputs):
        raise RuntimeError("At least one monitor must stay enabled.")
    b = backend()
    outs = normalize(outputs)
    if b == "sway":
        _apply_sway(outs)
    elif b == "wlr":
        _apply_wlr(outs)
    else:
        raise RuntimeError("No supported Wayland compositor")
    _apply_primary(outs, b)


def _apply_primary(outputs: list[Output], b: str) -> None:
    """Mejor esfuerzo: solo marca el principal para las apps de XWayland.

    No toca el foco ni el puntero ni mueve ventanas: dónde abre cada cosa lo decide el compositor
    (el monitor con el foco / el puntero) y no Kontrol.
    """
    prim = primary_of(outputs)
    if prim is None:
        return
    try:
        xr = _which("xrandr")
        disp = os.environ.get("DISPLAY") or next(
            (f":{f[1:]}" for f in sorted(os.listdir("/tmp/.X11-unix")) if f.startswith("X")), "") \
            if os.path.isdir("/tmp/.X11-unix") else os.environ.get("DISPLAY", "")
        if xr and disp:
            _run([xr, "--output", prim.name, "--primary"], timeout=5)
    except RuntimeError:
        pass


# Guardado

def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def sway_dir() -> Path:
    return _config_home() / "sway"


def sway_include_file() -> Path:
    return sway_dir() / SWAY_INCLUDE_NAME


def sway_config_file() -> Path:
    return sway_dir() / "config"


def kanshi_config() -> Path:
    return _config_home() / "kanshi" / "config"


def _kanshi_managed() -> bool:
    try:
        return KANSHI_HEADER in kanshi_config().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def labwc_rc() -> Path:
    return _config_home() / "labwc" / "rc.xml"


def labwc_autostart() -> Path:
    return _config_home() / "labwc" / "autostart"


def _atomic_write(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    real = Path(os.path.realpath(path))              # respeta enlaces simbólicos (dotfiles)
    tmp = real.with_name(real.name + ".kontrol-tmp")
    tmp.write_text(text, encoding="utf-8")
    if mode is not None:
        tmp.chmod(mode)
    elif real.exists():
        tmp.chmod(stat.S_IMODE(real.stat().st_mode))
    os.replace(tmp, real)


def _backup_once(path: Path) -> None:
    bak = path.with_name(path.name + ".kontrol.bak")
    if path.is_file() and not bak.exists():
        bak.write_text(path.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")


def _strip_block(text: str) -> str:
    pat = re.compile(rf"^[ \t]*{re.escape(MARK_BEGIN)}.*?{re.escape(MARK_END)}[ \t]*\n?",
                     re.S | re.M)
    out = pat.sub("", text)
    if out != text:                                   # no deja huecos al final
        out = out.rstrip("\n") + "\n" if out.strip() else ""
    return out


def _quote_path(p: Path) -> str:
    s = str(p)
    return f'"{s}"' if re.search(r"\s", s) else s


# Sway

LEGACY_SCRIPTS = (SCRIPT_NAME, PRIMARY_SCRIPT_NAME, "primary-placer.py")


def _sway_file_text(outputs: list[Output]) -> str:
    """Solo directivas declarativas, como nwg-displays: salidas y espacio de trabajo 1."""
    idents = [o.ident for o in outputs if o.ident]
    lines = ["# Generado por Kontrol (Displays). No lo edites a mano: se reescribe al guardar.", ""]
    for o in sorted(outputs, key=lambda o: o.name):
        unique = bool(o.ident) and idents.count(o.ident) == 1
        lines.append(_sway_line(o, use_ident=unique))
    prim = primary_of(outputs)
    if prim is not None and len([o for o in outputs if o.enabled]) > 1:
        lines += ["", f"workspace 1 output {_sway_quote(prim.name)}"]
    return "\n".join(lines) + "\n"


def _ensure_sway_include() -> None:
    cfg = sway_config_file()
    inc = f"include {_quote_path(sway_include_file())}"
    block = f"{MARK_BEGIN}\n{inc}\n{MARK_END}\n"
    if cfg.is_file():
        text = cfg.read_text(encoding="utf-8", errors="replace")
        if MARK_BEGIN in text and inc in text:
            return
        _backup_once(cfg)
        text = _strip_block(text)
        if text and not text.endswith("\n"):
            text += "\n"
        _atomic_write(cfg, text + "\n" + block)
    else:
        # Sin config propia Sway usa /etc/sway/config: se conserva incluyéndola.
        base = "include /etc/sway/config\n\n" if os.path.isfile("/etc/sway/config") else ""
        _atomic_write(cfg, base + block)


def _save_sway(outputs: list[Output]) -> list[str]:
    _remove_legacy_scripts()
    _atomic_write(sway_include_file(), _sway_file_text(outputs))
    _ensure_sway_include()
    return [str(sway_include_file())]


# wlr-randr (labwc y compañía)

def _kq(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _kanshi_output(o: Output, x: int | None = None, y: int | None = None) -> str:
    crit = _kq(o.ident or o.name)
    if not o.enabled or o.mode is None:
        return f"output {crit} disable"
    mode = ("--custom " if o.mode.custom else "") + o.mode.arg
    px, py = (o.x, o.y) if x is None else (x, y)
    vrr = " adaptive_sync on" if o.vrr else ""           # por defecto está apagada: no hace falta decirlo
    return (f"output {crit} enable mode {mode} position {px},{py} "
            f"scale {o.scale:g} transform {o.transform}{vrr}")


def _kanshi_text(outputs: list[Output]) -> str:
    """Perfil completo + uno por monitor activo (kanshi exige que el perfil cubra todos los conectados)."""
    def profile(name: str, lines: list[str]) -> str:
        body = "".join(f"\t{ln}\n" for ln in lines)
        return f"profile {name} {{\n{body}}}\n"

    active = [o for o in outputs if o.enabled and o.mode is not None]
    blocks = [profile("kontrol", [_kanshi_output(o) for o in outputs])]
    if len(active) > 1:
        for n, o in enumerate(active, 1):
            blocks.append(profile(f"kontrol-solo-{n}", [_kanshi_output(o, 0, 0)]))
    return (f"{KANSHI_HEADER} No lo edites a mano: se reescribe al guardar.\n"
            "# Un perfil por si algún monitor no está conectado.\n\n" + "\n".join(blocks))


def _kanshi_running() -> bool:
    try:
        return _run(["pgrep", "-x", "kanshi"], timeout=5).returncode == 0
    except (RuntimeError, OSError):
        return False


def _reload_kanshi() -> None:
    """Recarga kanshi si ya corre; si no, lo lanza (mejor esfuerzo)."""
    try:
        if _kanshi_running():
            ctl = _which("kanshictl")
            if ctl:
                _run([ctl, "reload"], timeout=5)
            else:
                _run(["pkill", "-HUP", "-x", "kanshi"], timeout=5)
        else:
            subprocess.Popen([_which("kanshi") or "kanshi"], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (RuntimeError, OSError):
        pass


def _strip_xml_block(text: str) -> str:
    pat = re.compile(rf"\n?[ \t]*{re.escape(XML_BEGIN)}.*?{re.escape(XML_END)}", re.S)
    return pat.sub("", text)


def _reload_labwc() -> None:
    try:
        exe = _which("labwc")
        if exe:
            _run([exe, "--reconfigure"], timeout=5)
        else:
            _run(["pkill", "-HUP", "-x", "labwc"], timeout=5)
    except (RuntimeError, OSError):
        pass


def _remove_labwc_rule() -> None:
    """Quita de rc.xml la regla de versiones anteriores."""
    path = labwc_rc()
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8", errors="replace")
    new = _strip_xml_block(text)
    if new == text:
        return
    _backup_once(path)
    _atomic_write(path, new)
    _reload_labwc()


def _remove_kanshi_hooks() -> bool:
    """Quita los exec que escribían versiones anteriores."""
    if not _kanshi_managed():
        return False
    text = kanshi_config().read_text(encoding="utf-8", errors="replace")
    new = re.sub(rf"^[ \t]*exec sh .*{re.escape(PRIMARY_SCRIPT_NAME)}.*\n", "", text, flags=re.M)
    if new == text:
        return False
    _atomic_write(kanshi_config(), new)
    return True


def _remove_legacy_scripts() -> bool:
    changed = False
    for name in LEGACY_SCRIPTS:
        path = CONFIG_DIR / name
        if not path.is_file():
            continue
        if name.endswith(".py") and _which("pkill"):
            _run(["pkill", "-f", re.escape(str(path))], timeout=5)
        path.unlink()
        changed = True
    return changed


def _clean_autostart() -> bool:
    """Un bloque antiguo que no lanza kanshi se sustituye o se quita."""
    path = labwc_autostart()
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8", errors="replace")
    if MARK_BEGIN not in text or f"{MARK_BEGIN}\nkanshi >/dev/null 2>&1 &\n{MARK_END}" in text:
        return False
    if _kanshi_managed():
        _ensure_labwc_autostart()
    else:
        _backup_once(path)
        _atomic_write(path, _strip_block(text))
    return True


def _clean_sway_include() -> bool:
    path = sway_include_file()
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8", errors="replace")
    new = re.sub(r"^(?:# (?:Apps nuevas|Monitor principal).*|exec(?:_always)? .*|for_window .*)\n", "", text, flags=re.M)
    if new == text:
        return False
    _atomic_write(path, new)
    return True


def _ensure_labwc_autostart() -> None:
    path = labwc_autostart()
    block = f"{MARK_BEGIN}\nkanshi >/dev/null 2>&1 &\n{MARK_END}\n"
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    if block in text:
        return
    _backup_once(path)
    text = _strip_block(text)
    if text.startswith("#!"):                          # tras el shebang
        first, _, rest = text.partition("\n")
        text = first + "\n" + block + rest
    else:
        text = block + text
    _atomic_write(path, text)


def _save_wlr(outputs: list[Output]) -> list[str]:
    if not _which("kanshi"):
        raise RuntimeError("kanshi not found")
    cfg = kanshi_config()
    if cfg.is_file() and not _kanshi_managed():
        _backup_once(cfg)                              # no pisa una config de kanshi ajena sin copia
    _atomic_write(cfg, _kanshi_text(outputs))
    _remove_legacy_scripts()
    paths = [str(cfg)]
    if is_labwc():
        _ensure_labwc_autostart()
        paths.append(str(labwc_autostart()))
        _remove_labwc_rule()
    _reload_kanshi()
    return paths


def _read_all() -> dict:
    try:
        with open(CONFIG_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_all(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _atomic_write(CONFIG_FILE, json.dumps(data, ensure_ascii=False, indent=2))


def clean_legacy() -> bool:
    """Elimina lo que dejaron versiones anteriores. Devuelve True si cambió algo. Nunca lanza."""
    changed = False
    steps = (_clean_autostart, _remove_kanshi_hooks, _clean_sway_include, _remove_legacy_scripts)
    try:
        rc = labwc_rc()
        if rc.is_file() and XML_BEGIN in rc.read_text(encoding="utf-8", errors="replace"):
            _remove_labwc_rule()
            changed = True
        for step in steps:
            changed = step() or changed
        data = _read_all()
        disp = data.get("displays")
        if isinstance(disp, dict):
            old = [k for k in ("windows_on_primary", "open_on_primary") if k in disp]
            for k in old:
                del disp[k]
            if old:
                _write_all(data)
                changed = True
    except (OSError, RuntimeError):
        pass
    return changed


def save(outputs: list[Output]) -> list[str]:
    """Guarda la disposición para los próximos inicios de sesión. Devuelve las rutas escritas.

    Lanza RuntimeError si no se puede escribir.
    """
    if not any(o.enabled for o in outputs):
        raise RuntimeError("At least one monitor must stay enabled.")
    outs = normalize(outputs)
    b = backend()
    try:
        paths = _save_sway(outs) if b == "sway" else _save_wlr(outs)
        data = _read_all()
        prim = primary_of(outs)
        data["displays"] = {"primary": prim.name if prim else "", "outputs": [
            {"name": o.name, "ident": o.ident, "enabled": o.enabled,
             "mode": o.mode.arg if o.mode else "", "x": o.x, "y": o.y,
             "scale": o.scale, "transform": o.transform, "vrr": o.vrr} for o in outs]}
        _write_all(data)
    except OSError as e:
        raise RuntimeError(str(e)) from e
    return paths


def saved_paths() -> list[str]:
    """Archivos de guardado que existen ahora mismo."""
    if backend() == "sway":
        cands = [sway_include_file()]
    else:
        cands = [kanshi_config()] if _kanshi_managed() else []
    return [str(p) for p in cands if p.is_file()]


def is_saved() -> bool:
    return bool(saved_paths())


def forget() -> None:
    """Quita todo lo que `save` dejó: archivos, include/autostart y la entrada de config.json."""
    try:
        for cfg in (sway_config_file(), labwc_autostart()):
            if cfg.is_file():
                text = cfg.read_text(encoding="utf-8", errors="replace")
                if MARK_BEGIN in text:
                    _atomic_write(cfg, _strip_block(text))
        rc = labwc_rc()
        if rc.is_file() and XML_BEGIN in rc.read_text(encoding="utf-8", errors="replace"):
            _remove_labwc_rule()
        if _kanshi_managed():
            kanshi_config().unlink()
        _remove_legacy_scripts()
        sway_include_file().unlink(missing_ok=True)
        data = _read_all()
        if data.pop("displays", None) is not None:
            _write_all(data)
    except OSError as e:
        raise RuntimeError(str(e)) from e
