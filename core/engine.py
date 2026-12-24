"""core/yur_kontrol.py — yur-kontrol · motor interno de Kontrol…"""
from __future__ import annotations

import atexit
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from functools import lru_cache

ENGINE_NAME    = "yur-kontrol"
ENGINE_VERSION = "0.1"

log = logging.getLogger(ENGINE_NAME)


def _tr(key: str) -> str:
    """Traduce `key` si el sistema de traducciones está disponible (necesita PySide6); si no, devuelve la clave tal…"""
    try:
        from core.translations import tr
        return tr(key)
    except Exception:
        return key


# Detección de distro / sistema de inicio
@lru_cache(maxsize=1)
def get_os_release() -> dict:
    info: dict[str, str] = {}
    try:
        with open('/etc/os-release', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                k, v = line.split('=', 1)
                info[k] = v.strip().strip('"')
    except Exception:
        pass
    return info

@lru_cache(maxsize=1)
def is_void_linux() -> bool:
    """True en Void Linux **y en sus derivadas/remasters** (CuerdOS, etc.)."""
    info = get_os_release()
    ident = " ".join(info.get(k, "") for k in
                     ("ID", "ID_LIKE", "NAME", "PRETTY_NAME", "VARIANT_ID")).lower()
    if re.search(r"\bvoid\b", ident):
        return True
    return bool(which_tool("xbps-install")) and (
        os.path.isdir("/var/db/xbps") or os.path.isdir("/etc/xbps.d")
        or os.path.isdir("/usr/share/xbps.d"))


# Directorios donde viven herramientas de administración aunque el PATH de la sesión gráfica (lanzador de menú…
_EXTRA_BIN_DIRS = ("/usr/local/sbin", "/usr/local/bin",
                   "/usr/sbin", "/usr/bin", "/sbin", "/bin")


def which_tool(name: str) -> str | None:
    """Como shutil.which(), pero si no lo halla en PATH también busca en los directorios estándar de binarios (incl."""
    path = shutil.which(name)
    if path:
        return path
    extra = os.pathsep.join(d for d in _EXTRA_BIN_DIRS if os.path.isdir(d))
    return shutil.which(name, path=extra) if extra else None

@lru_cache(maxsize=1)
def detect_init_system() -> str:
    """Devuelve 'runit', 'systemd', 'openrc', 's6' o 'desconocido'."""
    try:
        with open('/proc/1/comm') as f:
            comm = f.read().strip().lower()
        if 'runit' in comm:
            return 'runit'
        if 'systemd' in comm:
            return 'systemd'
        if 's6' in comm:
            return 's6'
    except Exception:
        pass

    import shutil as _sh
    if os.path.isdir('/etc/runit') and (os.path.isdir('/etc/sv') or os.path.isdir('/var/service')):
        return 'runit'
    if _sh.which('systemctl') and os.path.isdir('/run/systemd/system'):
        return 'systemd'
    if os.path.isdir('/etc/init.d') and _sh.which('rc-service'):
        return 'openrc'
    return 'desconocido'

def is_runit_system() -> bool:
    return detect_init_system() == 'runit'


# Polkit
_PKEXEC_HELPER_PATHS = [
    "/usr/lib/kontrol/kontrol-pkexec-helper",
    "/usr/libexec/kontrol/kontrol-pkexec-helper",
]


def _pkexec_helper() -> str | None:
    for p in _PKEXEC_HELPER_PATHS:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


# Agente de autenticación de polkit
_AGENT_CANDIDATES = {
    "gnome": [
        "/usr/libexec/polkit-gnome-authentication-agent-1",
        "/usr/lib/polkit-gnome/polkit-gnome-authentication-agent-1",
        "/usr/lib/polkit-gnome-authentication-agent-1",
        "/usr/libexec/polkit-1/polkit-gnome-authentication-agent-1",
    ],
    "kde": [
        "/usr/libexec/polkit-kde-authentication-agent-1",
        "/usr/lib/polkit-kde-authentication-agent-1",
        "/usr/lib64/libexec/polkit-kde-authentication-agent-1",
        "/usr/lib/x86_64-linux-gnu/libexec/polkit-kde-authentication-agent-1",
    ],
    "lxqt": [
        "/usr/bin/lxqt-policykit-agent",
        "/usr/libexec/lxqt-policykit-agent",
    ],
    "mate": [
        "/usr/libexec/polkit-mate-authentication-agent-1",
        "/usr/lib/mate-polkit/polkit-mate-authentication-agent-1",
    ],
    "xfce": [
        "/usr/bin/xfce-polkit",
        "/usr/lib/xfce-polkit/xfce-polkit",
        "/usr/libexec/xfce-polkit",
    ],
    "misc": [
        "/usr/bin/lxpolkit",
        "/usr/lib/hyprpolkitagent/hyprpolkitagent",
        "/usr/libexec/hyprpolkitagent",
        "/usr/bin/polkit-dumb-agent",
        "/usr/lib/ukui-polkit/polkit-ukui-authentication-agent-1",
    ],
}

_DE_AGENT_ORDER = {
    "KDE":      ["kde", "gnome", "lxqt", "mate", "xfce", "misc"],
    "GNOME":    ["gnome", "kde", "lxqt", "mate", "xfce", "misc"],
    "Cinnamon": ["gnome", "mate", "xfce", "lxqt", "kde", "misc"],
    "Budgie":   ["gnome", "mate", "xfce", "lxqt", "kde", "misc"],
    "XFCE":     ["xfce", "gnome", "mate", "lxqt", "kde", "misc"],
    "LXQt":     ["lxqt", "gnome", "kde", "mate", "xfce", "misc"],
    "LXDE":     ["misc", "gnome", "lxqt", "mate", "xfce", "kde"],
    "MATE":     ["mate", "gnome", "xfce", "lxqt", "kde", "misc"],
}

# Escritorios cuyo propio shell ya incluye un agente de polkit integrado (no existe un proceso "agente" aparte…
_BUILTIN_AGENT_PROCS = {"gnome-shell", "cinnamon"}

_agent_lock = threading.Lock()
_agent_autostart_tried = False


def _proc_names(all_users: bool = False):
    """Itera nombres de ejecutable de los procesos del usuario actual (o de todos, con all_users=True: polkitd corre…"""
    uid = os.getuid()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return
    for pid in entries:
        if not pid.isdigit():
            continue
        try:
            if not all_users and os.stat(f"/proc/{pid}").st_uid != uid:
                continue
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                raw = f.read(512)
        except OSError:
            continue
        parts = [p for p in raw.split(b"\0") if p][:2]
        for p in parts:
            yield os.path.basename(p.decode("utf-8", "replace")).lower()


def _is_agent_name(name: str) -> bool:
    if name in _BUILTIN_AGENT_PROCS:
        return True
    if name in ("polkitd", "polkit-agent-helper-1", "pkexec"):
        return False
    if name in ("lxpolkit", "xfce-polkit", "soteria", "polkit-soteria"):
        return True
    return ("polkit" in name or "policykit" in name) and "agent" in name


def polkit_agent_running() -> bool:
    """True si hay un agente de polkit en la sesión del usuario actual (heurística por nombre de proceso; no…"""
    return any(_is_agent_name(n) for n in _proc_names())


def _agent_candidates() -> list[str]:
    order = _DE_AGENT_ORDER.get(detect_desktop_environment(),
                                ["gnome", "kde", "lxqt", "mate", "xfce", "misc"])
    found: list[str] = []
    for key in order:
        for path in _AGENT_CANDIDATES[key]:
            if os.path.isfile(path) and os.access(path, os.X_OK) and path not in found:
                found.append(path)
    return found


def ensure_polkit_agent() -> None:
    """Si no hay agente de polkit corriendo, intenta lanzar uno de los instalados (una sola vez por ejecución)."""
    global _agent_autostart_tried
    if os.environ.get("KONTROL_NO_AUTOSTART_AGENT"):
        return
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return
    with _agent_lock:
        if polkit_agent_running():
            return
        if _agent_autostart_tried:
            return
        _agent_autostart_tried = True
        for path in _agent_candidates():
            try:
                proc = subprocess.Popen(
                    [path], stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True)   # sobrevive al cierre de la app
            except OSError:
                continue
            # dar hasta ~2 s a que el agente se registre en polkitd
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break                      # murió: probar el siguiente
                time.sleep(0.15)
            else:
                return                         # sigue vivo: agente listo


class AuthRejected(RuntimeError):
    """El usuario canceló el diálogo de contraseña, o polkit rechazó la autorización (contraseña incorrecta /…"""


def _is_config_problem(detail: str) -> bool:
    """True solo si el detalle apunta a un problema de CONFIGURACIÓN del sistema (agente ausente, polkitd caído…"""
    low = (detail or "").lower()
    return bool(
        "no authentication agent" in low
        or "error getting authority" in low
        or "error initializing authority" in low
        or "could not connect" in low
        or "setuid" in low
        or "no such file" in low or "not found" in low
    )


def _is_auth_rejected(detail: str, rc: int | None) -> bool:
    """True si el fallo es 'la sesión administrativa no quedó autenticada' (contraseña cancelada, incorrecta, o…"""
    if _is_config_problem(detail):
        return False
    low = (detail or "").lower()
    return bool(rc in (126, 127) or "dismissed" in low or "not authorized" in low
                or not detail.strip())


def _explain_pkexec_failure(detail: str, rc: int | None) -> str:
    """Traduce el error crudo de pkexec a una causa y una acción concreta."""
    low = (detail or "").lower()
    if rc == 126 or "dismissed" in low:
        return "Autenticación cancelada."
    if "no authentication agent" in low:
        return ("No hay un agente de autenticación de polkit corriendo en "
                "esta sesión, por eso no aparece el diálogo de contraseña. "
                "Instala uno (polkit-gnome, lxqt-policykit, mate-polkit, "
                "xfce-polkit, polkit-kde-agent…) y arráncalo con tu sesión "
                "(autostart de tu escritorio o gestor de ventanas).")
    if ("error getting authority" in low or "error initializing authority" in low
            or "could not connect" in low):
        return ("polkit (polkitd) no está en ejecución o no hay bus D-Bus "
                "del sistema. Activa el servicio, p. ej.:\n"
                "  sudo ln -s /etc/sv/polkitd /var/service/   (runit)\n"
                "  sudo systemctl enable --now polkit          (systemd)\n"
                "y comprueba que dbus esté activo.")
    if "setuid" in low:
        return ("pkexec no tiene el bit setuid. Corrígelo con:\n"
                "  sudo chmod 4755 /usr/bin/pkexec")
    if "not authorized" in low:
        return ("polkit rechazó la autorización: contraseña incorrecta o tu "
                "usuario no es administrador (grupo wheel/sudo).")
    if "no such file" in low or "not found" in low:
        return ("pkexec no pudo ejecutar el helper o el comando "
                f"({detail.strip()}). Revisa que "
                "/usr/lib/kontrol/kontrol-pkexec-helper exista y tenga "
                "permisos 0755.")
    msg = "No se obtuvo acceso administrativo."
    if detail:
        msg += f" Detalle: {detail.strip()}"
    return msg + ("\nPrueba en una terminal de tu sesión gráfica:\n"
                  "  pkexec true\npara ver el error real del sistema, o "
                  "ejecuta:  kontrol --check-auth")


def diagnose_polkit() -> str:
    """Informe de texto con el estado de todo lo necesario para que aparezca el diálogo de autenticación."""
    ok, bad = "[ OK ]", "[FALLA]"
    lines = ["Diagnóstico de autenticación (polkit)", "─" * 40]

    def row(flag, text):
        lines.append(f"{flag} {text}")

    pk = shutil.which("pkexec")
    if not pk:
        row(bad, "pkexec no encontrado en PATH (instala polkit/policykit-1)")
    else:
        mode = os.stat(pk).st_mode
        if mode & 0o4000:
            row(ok, f"pkexec: {pk} (setuid)")
        else:
            row(bad, f"pkexec: {pk} SIN bit setuid → sudo chmod 4755 {pk}")

    names = set(_proc_names(all_users=True))
    row(ok if "polkitd" in names else bad,
        "polkitd " + ("corriendo" if "polkitd" in names else
                      "NO está corriendo (runit: ln -s /etc/sv/polkitd /var/service/)"))

    row(ok if (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        else bad,
        "Sesión gráfica: DISPLAY="
        f"{os.environ.get('DISPLAY', '-')} WAYLAND_DISPLAY="
        f"{os.environ.get('WAYLAND_DISPLAY', '-')}")

    agents = sorted({n for n in _proc_names() if _is_agent_name(n)})
    if agents:
        row(ok, "Agente de polkit corriendo: " + ", ".join(agents))
    else:
        cands = _agent_candidates()
        if cands:
            row(bad, "NO hay agente corriendo, pero hay instalados: "
                     + ", ".join(cands)
                     + "\n         → añade uno al autostart de tu sesión "
                       "(Kontrol intentará lanzarlo solo al pedir contraseña)")
        else:
            row(bad, "NO hay agente corriendo ni instalado "
                     "(polkit-gnome, lxqt-policykit, mate-polkit, xfce-polkit…)")

    helper = _pkexec_helper()
    if helper:
        row(ok, f"Helper instalado: {helper}")
    else:
        row("[INFO]", "Helper de Kontrol no instalado (se usa pkexec directo, "
                      "sin caché de contraseña)")

    policy = "/usr/share/polkit-1/actions/org.cuerdos.kontrol.policy"
    row(ok if os.path.isfile(policy) else "[INFO]",
        f"Política {'instalada' if os.path.isfile(policy) else 'no instalada'}: {policy}")

    pka = shutil.which("loginctl")
    if pka:
        try:
            sid = os.environ.get("XDG_SESSION_ID", "")
            r = subprocess.run(["loginctl", "show-session", sid, "-p", "Active"]
                               if sid else ["loginctl", "show-user",
                                            str(os.getuid()), "-p", "State"],
                               capture_output=True, text=True, timeout=3)
            out = r.stdout.strip() or r.stderr.strip()
            good = "Active=yes" in out or "State=active" in out
            row(ok if good else bad, f"Sesión logind: {out or 'sin datos'}")
        except Exception as e:
            row("[INFO]", f"loginctl no respondió: {e}")
    else:
        row("[INFO]", "loginctl no disponible (sin elogind/systemd-logind, "
                      "polkit puede no reconocer la sesión como activa)")

    lines.append("")
    lines.append("Prueba real: ejecuta  pkexec true  en esta misma sesión.")
    return "\n".join(lines)


class _PrivilegedSession:
    """Sesión root persistente, reutilizada durante toda la vida de la app."""
    _instance: "_PrivilegedSession | None" = None
    _class_lock = threading.Lock()

    # Tiempo que se espera a que pkexec falle "al instante" (sin agente, sin polkitd, sin setuid...).
    _FAST_FAIL_WAIT = 0.8

    def __init__(self):
        self._proc: subprocess.Popen | None = None
        self._call_lock = threading.Lock()
        # True cuando la sesión actual llegó a ejecutar al menos un comando con éxito de autenticación.
        self._authed = False

    @classmethod
    def instance(cls) -> "_PrivilegedSession":
        with cls._class_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def _ensure_started(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        self._authed = False
        ensure_polkit_agent()
        if not polkit_agent_running():
            # Sin agente, pkexec puede NO fallar rápido: puede quedarse colgado esperando indefinidamente (o intentando…
            raise RuntimeError(
                _explain_pkexec_failure("no authentication agent found", None))
        helper = _pkexec_helper()
        base = ["pkexec", helper, "sh", "-s"] if helper else ["pkexec", "sh", "-s"]
        try:
            proc = subprocess.Popen(
                base, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, bufsize=1)
        except FileNotFoundError:
            self._proc = None
            raise RuntimeError("pkexec no encontrado. Instale policykit-1.")
        self._proc = proc
        # Si pkexec falla por configuración (sin agente, sin polkitd, sin setuid...) termina casi al instante.
        try:
            rc = proc.wait(timeout=self._FAST_FAIL_WAIT)
        except subprocess.TimeoutExpired:
            return
        detail = self._drain_dead_output(proc)
        self._proc = None
        msg = _explain_pkexec_failure(detail, rc)
        if _is_auth_rejected(detail, rc):
            raise AuthRejected(msg)
        raise RuntimeError(msg)

    @staticmethod
    def _drain_dead_output(proc) -> str:
        """Lee lo que haya quedado en stdout/stderr (ya combinados) de un proceso que acaba de morir, para no perder el…"""
        leftover = ""
        try:
            if proc is not None and proc.stdout is not None:
                leftover = proc.stdout.read() or ""
        except Exception:
            pass
        return leftover.strip()

    def _handle_dead(self, script: str, allow_retry: bool, output: str) -> str:
        """La sesión root murió."""
        proc, self._proc = self._proc, None
        rc = None
        try:
            if proc is not None:
                rc = proc.wait(timeout=2)
        except Exception:
            pass
        detail = (output + "\n" + self._drain_dead_output(proc)).strip()
        if allow_retry and self._authed:
            return self._run_once(script, allow_retry=False)
        msg = _explain_pkexec_failure(detail, rc)
        if _is_auth_rejected(detail, rc):
            raise AuthRejected(msg)
        raise RuntimeError(msg)

    def run(self, script: str) -> str:
        with self._call_lock:
            return self._run_once(script, allow_retry=True)

    def _run_once(self, script: str, allow_retry: bool) -> str:
        self._ensure_started()
        marker = f"__KONTROL_END_{uuid.uuid4().hex}__"
        try:
            self._proc.stdin.write(script)
            if not script.endswith("\n"):
                self._proc.stdin.write("\n")
            self._proc.stdin.write(f'echo "{marker}$?"\n')
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError):
            return self._handle_dead(script, allow_retry, "")

        out_lines: list[str] = []
        rc = None
        while True:
            line = self._proc.stdout.readline()
            if line == "":
                # el proceso murió sin llegar a devolver el marcador
                return self._handle_dead(script, allow_retry,
                                         "".join(out_lines))
            if line.startswith(marker):
                rc_str = line[len(marker):].strip()
                rc = int(rc_str) if rc_str.isdigit() else 1
                self._authed = True
                break
            out_lines.append(line)

        output = "".join(out_lines)
        if rc != 0:
            raise RuntimeError(output.strip() or "Error desconocido")
        return output

    def close(self):
        with self._call_lock:
            if self._proc is not None:
                try:
                    self._proc.stdin.write("exit\n")
                    self._proc.stdin.flush()
                except Exception:
                    pass
                try:
                    self._proc.terminate()
                except Exception:
                    pass
                self._proc = None


atexit.register(lambda: _PrivilegedSession.instance().close())


def unlock() -> None:
    """Fuerza un (re)intento de autenticación de la sesión administrativa compartida."""
    _PrivilegedSession.instance().run("true")


def privileged_session_active() -> bool:
    """True si la sesión administrativa ya está autenticada y viva (así se puede usar sin volver a pedir contraseña)."""
    inst = _PrivilegedSession._instance
    return bool(inst and inst._authed and inst._proc is not None and inst._proc.poll() is None)


def run_privileged(cmd: list[str]) -> str:
    """Ejecuta `cmd` como root reutilizando la sesión administrativa de la app (ver _PrivilegedSession): solo pide…"""
    return _PrivilegedSession.instance().run(shlex.join(cmd) + " </dev/null")


def run_privileged_stdin(cmd: list[str], text: str) -> str:
    """Como run_privileged(), pero alimentando `text` por stdin del comando (p."""
    script = f"printf '%s\\n' {shlex.quote(text)} | {shlex.join(cmd)}"
    return _PrivilegedSession.instance().run(script)


def run_privileged_shell(script: str) -> str:
    """Ejecuta una 'receta' de shell (varios comandos encadenados con `&&`, `;`, etc.) reutilizando la misma sesión…"""
    return _PrivilegedSession.instance().run(script)


# Detección de entorno de escritorio (DE)
_DE_ALIASES = {
    "kde":           "KDE",
    "plasma":        "KDE",
    "gnome":         "GNOME",
    "gnome-classic": "GNOME",
    "unity":         "GNOME",
    "xfce":          "XFCE",
    "lxqt":          "LXQt",
    "lxde":          "LXDE",
    "mate":          "MATE",
    "cinnamon":      "Cinnamon",
    "sway":          "Sway",
    "hyprland":      "Hyprland",
    "budgie":        "Budgie",
    "deepin":        "Deepin",
    "enlightenment": "Enlightenment",
}

@lru_cache(maxsize=1)
def detect_desktop_environment() -> str:
    """Devuelve un nombre normalizado del entorno de escritorio actual (KDE, GNOME, XFCE, LXQt, MATE, Cinnamon, ...)…"""
    raw = (os.environ.get("XDG_CURRENT_DESKTOP", "")
           or os.environ.get("XDG_SESSION_DESKTOP", "")
           or os.environ.get("DESKTOP_SESSION", ""))
    for token in raw.replace(":", ";").split(";"):
        norm = _DE_ALIASES.get(token.strip().lower())
        if norm:
            return norm
    return "Desconocido"


def is_sway() -> bool:
    """True si la sesión actual es Sway (secciones exclusivas de Sway)."""
    return detect_desktop_environment() == "Sway" or bool(os.environ.get("SWAYSOCK"))


def is_lxqt() -> bool:
    return detect_desktop_environment() == "LXQt"


def wallpaper_backend() -> str:
    """\"sway\" (cwal), \"lxqt\" (pcmanfm-qt) o \"\" si el fondo no se gestiona en esta sesión."""
    if is_sway():
        return "sway"
    return "lxqt" if is_lxqt() else ""


def section_available(key: str) -> bool:
    """False para las secciones que solo existen en ciertas sesiones y no aplican a la actual."""
    from core.catalog import SESSION_ONLY
    if key == "DISPLAYS":
        from core import displays
        return bool(displays.backend()) or is_sway()
    return key not in SESSION_ONLY or bool(wallpaper_backend())


# ══════════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class Dep:
    key:        str
    label:      str                 # cómo se le muestra al usuario
    kind:       str                 # "bin" | "py" | "custom"
    probes:     tuple = ()          # binarios / módulo Python / clave custom
    mode:       str = "any"         # "any": basta uno · "all": hacen falta todos
    pkg_void:   str = ""            # paquete de XBPS que lo trae ("" = ninguno)
    purpose:    str = ""            # para qué sirve (clave de traducción)


@dataclass(frozen=True)
class Rule:
    dep:        str                 # clave de Dep
    required:   bool = True
    impact:     str = ""            # qué deja de funcionar (solo opcionales)


@dataclass
class Missing:
    dep:    Dep
    rule:   Rule
    detail: str = ""                # p. ej. qué binarios concretos faltan

    @property
    def installable(self) -> bool:
        return bool(self.dep.pkg_void)


@dataclass
class PanelDeps:
    panel:            str
    missing_required: list[Missing] = field(default_factory=list)
    missing_optional: list[Missing] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        """True si falta algo obligatorio: la sección no puede funcionar."""
        return bool(self.missing_required)

    @property
    def degraded(self) -> bool:
        return not self.blocked and bool(self.missing_optional)

    @property
    def ok(self) -> bool:
        return not self.missing_required and not self.missing_optional

    @property
    def all_missing(self) -> list[Missing]:
        return self.missing_required + self.missing_optional


# Catálogo de dependencias
DEPS: dict[str, Dep] = {d.key: d for d in (
    # Privilegios
    Dep("pkexec", "pkexec", "bin", ("pkexec",), pkg_void="polkit",
        purpose="Runs administrative actions after asking for your password."),
    Dep("polkit_agent", "polkit agent", "custom", ("polkit_agent",),
        pkg_void="polkit-gnome",
        purpose="Shows the password prompt for administrative actions."),
    # Sistema base
    Dep("runit", "runit (init)", "custom", ("runit",),
        purpose="Service management only works on systems that use runit."),
    Dep("sv", "sv", "bin", ("sv",), pkg_void="runit",
        purpose="Starts, stops and enables runit services."),
    Dep("void", "Void Linux (XBPS)", "custom", ("void",),
        purpose="Repositories are managed with XBPS, the Void Linux package manager."),
    Dep("xbps", "xbps-install, xbps-query, xbps-uhelper", "bin",
        ("xbps-install", "xbps-query", "xbps-uhelper"), mode="all",
        pkg_void="xbps", purpose="Reads and changes the package repositories."),
    Dep("xmirror", "xmirror", "bin", ("xmirror",), pkg_void="xmirror",
        purpose="Official tool to switch Void mirrors."),
    Dep("shadow", "useradd, usermod, userdel, chpasswd", "bin",
        ("useradd", "usermod", "userdel", "chpasswd"), mode="all",
        pkg_void="shadow", purpose="Creates and edits user accounts."),
    Dep("chfn", "chfn", "bin", ("chfn",), pkg_void="shadow",
        purpose="Edits the full name of a user."),
    # runit primero: en CuerdOS el idioma/teclado se aplican con locale-gen + /etc/locale.conf + /etc/rc.conf (ver…
    Dep("locale_apply", "locale-gen / localectl", "bin",
        ("locale-gen", "xbps-reconfigure", "localectl"), mode="any",
        pkg_void="glibc-locales",
        purpose="Applies the system language (locale-gen on Void, localectl elsewhere)."),
    Dep("keymap_apply", "setxkbmap / localectl", "bin",
        ("setxkbmap", "localectl"), mode="any", pkg_void="setxkbmap",
        purpose="Applies the keyboard layout for the current X11 session."),
    Dep("hwclock", "hwclock", "bin", ("hwclock",), pkg_void="util-linux",
        purpose="Writes the time to the hardware clock."),
    Dep("ntp_daemon", "chrony / openntpd / ntpd", "bin",
        ("chronyd", "openntpd", "ntpd"), pkg_void="chrony",
        purpose="Keeps the clock synchronised over the network."),
    Dep("ufw", "ufw", "bin", ("ufw",), pkg_void="ufw",
        purpose="The firewall this panel controls."),
    Dep("smartctl", "smartctl", "bin", ("smartctl",), pkg_void="smartmontools",
        purpose="Reads the S.M.A.R.T. health data of your drives."),
    Dep("fpm", "fpm", "bin", ("fpm",), pkg_void="fpm",
        purpose="Installs, updates and removes AppImage applications."),
    # Escritorio
    Dep("update_desktop_db", "update-desktop-database", "bin",
        ("update-desktop-database",), pkg_void="desktop-file-utils",
        purpose="Refreshes the list of installed applications."),
    Dep("xdg_portal", "xdg-desktop-portal", "custom", ("portal_frontend",),
        pkg_void="xdg-desktop-portal",
        purpose="The portal service that applications talk to."),
    # Python / información del sistema
    Dep("psutil", "python psutil", "py", ("psutil",), pkg_void="python3-psutil",
        purpose="Reads CPU, memory, disk and network usage."),
    Dep("lspci", "lspci", "bin", ("lspci",), pkg_void="pciutils",
        purpose="Lists graphics cards and PCI devices."),
    Dep("cwal", "cwal", "bin", ("cwal",),
        purpose="Generates the colour palette from the chosen wallpaper."),
    Dep("pcmanfm_qt", "pcmanfm-qt", "bin", ("pcmanfm-qt",), pkg_void="pcmanfm-qt",
        purpose="Sets the LXQt desktop wallpaper."),
    Dep("wlr_randr", "wlr-randr", "bin", ("wlr-randr",), pkg_void="wlr-randr",
        purpose="Reads and changes the monitors in Wayland sessions."),
    Dep("kanshi", "kanshi", "bin", ("kanshi",), pkg_void="kanshi",
        purpose="Restores the monitor layout at login and when monitors are plugged in."),
    Dep("swaymsg", "swaymsg", "bin", ("swaymsg",), pkg_void="sway",
        purpose="Reads and changes the monitors in Sway."),
    Dep("randr", "xrandr / wlr-randr", "bin", ("xrandr", "wlr-randr"),
        pkg_void="xrandr", purpose="Detects the screen resolution."),
    Dep("pactl", "pactl", "bin", ("pactl",), pkg_void="pulseaudio-utils",
        purpose="Lists audio outputs and inputs."),
    Dep("aplay", "aplay", "bin", ("aplay",), pkg_void="alsa-utils",
        purpose="Lists sound cards."),
)}

_REQ = True
_OPT = False

# Reglas por sección (claves = SIDEBAR_SECTIONS de core/theme.py)
PANEL_RULES: dict[str, tuple[Rule, ...]] = {
    "MIME": (
        Rule("update_desktop_db", _OPT,
             "Changes to default applications can take a while to show up in menus."),
    ),
    "QT_GTK": (),
    "PORTALES": (
        Rule("xdg_portal", _OPT,
             "Settings will be saved, but no application will use them."),
    ),
    "INICIO": (),
    "APPIMAGES": (
        Rule("fpm"),
        Rule("update_desktop_db", _OPT,
             "New AppImages can take a while to show up in menus."),
    ),
    "SERVICIOS": (
        Rule("runit"), Rule("sv"), Rule("pkexec"), Rule("polkit_agent"),
    ),
    "USUARIOS": (
        Rule("shadow"), Rule("pkexec"), Rule("polkit_agent"),
        Rule("chfn", _OPT, "The full name of a user cannot be edited."),
    ),
    "USUARIO": (
        Rule("pkexec", _OPT, "Name, password and shell changes need administrator rights."),
        Rule("polkit_agent", _OPT, "Name, password and shell changes need administrator rights."),
        Rule("chfn", _OPT, "The full name of a user cannot be edited."),
    ),
    "LOCALE": (
        Rule("locale_apply", _OPT,
             "System-wide language changes will not apply; "
             "only the per-user language works."),
        Rule("keymap_apply", _OPT,
             "The keyboard layout cannot be applied to this session."),
        Rule("pkexec", _OPT, "System-wide changes need administrator rights."),
    ),
    "DATETIME": (
        Rule("pkexec"), Rule("polkit_agent"),
        Rule("hwclock", _OPT,
             "The hardware clock will not be updated after changing the time."),
        Rule("ntp_daemon", _OPT,
             "Automatic time synchronisation (NTP) will not be available."),
    ),
    "SYSINFO": (
        Rule("psutil"),
        Rule("lspci",      _OPT, "Graphics cards and PCI devices will be missing."),
        Rule("randr",      _OPT, "The screen resolution will not be detected."),
    ),
    "REPOS": (
        Rule("void"), Rule("xbps"), Rule("pkexec"), Rule("polkit_agent"),
        Rule("xmirror", _OPT,
             "Mirrors will be applied with a manual method instead of xmirror."),
    ),
    "LIMINE": (
        Rule("pkexec", _OPT,
             "Saving Limine configuration changes requires administrator authentication."),
        Rule("polkit_agent", _OPT,
             "A graphical polkit agent is needed to authorize Limine configuration changes."),
    ),
    "KERNELS": (
        Rule("fpm"), Rule("pkexec"), Rule("polkit_agent"),
    ),
    "ACTIVIDADES": (
        Rule("void"), Rule("xbps"), Rule("pkexec"), Rule("polkit_agent"),
    ),
    "DRIVERS": (
        Rule("void"), Rule("xbps"), Rule("pkexec"), Rule("polkit_agent"),
        Rule("lspci",      _OPT, "Device names will be shown as raw IDs."),
    ),
    "STORAGE": (),
    "NETWORK": (),
    "LOGS": (),
    "WALLPAPER": (
        Rule("cwal"),
    ),
    "DISPLAYS": (),          # swaymsg o wlr-randr según la sesión: ver check_panel()
    "DISKS": (
        # smartctl no bloquea la sección: el propio panel avisa de que falta smartmontools y ofrece instalarlo con xbps-install.
        Rule("pkexec"), Rule("polkit_agent"),
    ),
    "FIREWALL": (
        # ufw no bloquea la sección: en Void el propio panel ya ofrece instalarlo con un botón (ver…
        Rule("ufw", _OPT,
             "No dependency found for the firewall: ufw isn't installed. "
             "This panel can offer to install it."),
        Rule("pkexec"), Rule("polkit_agent"),
    ),
}


# Comprobaciones

def _portal_frontend_present() -> bool:
    paths = (
        "/usr/libexec/xdg-desktop-portal", "/usr/lib/xdg-desktop-portal",
        "/usr/lib64/xdg-desktop-portal",
        "/usr/lib/x86_64-linux-gnu/xdg-desktop-portal",
        "/usr/share/dbus-1/services/org.freedesktop.portal.Desktop.service",
    )
    return any(os.path.exists(p) for p in paths)


def _polkit_agent_available() -> bool:
    """Hay un agente corriendo, o hay uno instalado que Kontrol pueda lanzar (ver ensure_polkit_agent)."""
    if polkit_agent_running():
        return True
    return any(os.path.isfile(p) and os.access(p, os.X_OK)
               for p in _agent_candidates())


_CUSTOM_CHECKS = {
    "runit":           lambda: detect_init_system() == "runit",
    "void":            lambda: is_void_linux(),
    "polkit_agent":    _polkit_agent_available,
    "portal_frontend": _portal_frontend_present,
}


def _check_dep(dep: Dep) -> tuple[bool, str]:
    """(ok, detalle). El detalle lista lo que falta cuando es informativo."""
    if dep.kind == "bin":
        found   = [p for p in dep.probes if which_tool(p)]
        missing = [p for p in dep.probes if p not in found]
        if dep.mode == "all":
            return (not missing), ", ".join(missing)
        return bool(found), ""
    if dep.kind == "py":
        import importlib.util
        try:
            return importlib.util.find_spec(dep.probes[0]) is not None, ""
        except (ImportError, ValueError):
            return False, ""
    if dep.kind == "custom":
        fn = _CUSTOM_CHECKS.get(dep.probes[0])
        try:
            return bool(fn and fn()), ""
        except Exception:
            return False, ""
    return True, ""


def check_panel(panel_key: str) -> PanelDeps:
    """Aplica las reglas de la sección `panel_key` y devuelve qué falta."""
    result = PanelDeps(panel_key)
    rules = PANEL_RULES.get(panel_key, ())
    if panel_key == "WALLPAPER" and wallpaper_backend() == "lxqt":
        rules = (Rule("pcmanfm_qt"),)
    if panel_key == "DISPLAYS":
        rules = (Rule("swaymsg"),) if is_sway() else (Rule("wlr_randr"),)
    for rule in rules:
        dep = DEPS[rule.dep]
        ok, detail = _check_dep(dep)
        if ok:
            continue
        m = Missing(dep, rule, detail)
        (result.missing_required if rule.required
         else result.missing_optional).append(m)
    return result


def active_panel_keys() -> list[str]:
    """Secciones que aplican a esta sesión (las exclusivas de ciertas sesiones se omiten en las demás para no informar de…"""
    return [k for k in PANEL_RULES if section_available(k)]


def check_all() -> dict[str, PanelDeps]:
    return {key: check_panel(key) for key in active_panel_keys()}


def missing_packages(missing: list[Missing]) -> list[str]:
    """Paquetes XBPS (sin repetir, en orden) que resolverían `missing`."""
    pkgs: list[str] = []
    for m in missing:
        if m.dep.pkg_void and m.dep.pkg_void not in pkgs:
            pkgs.append(m.dep.pkg_void)
    return pkgs


def install_command(missing: list[Missing]) -> str:
    """Comando (para root) que instala lo que falta en Void; "" si no procede."""
    pkgs = missing_packages(missing)
    if not pkgs or not which_tool("xbps-install"):
        return ""
    return "xbps-install -S " + " ".join(shlex.quote(p) for p in pkgs)


def can_install_from_app(missing: list[Missing]) -> bool:
    """¿Puede Kontrol instalarlo por sí mismo? Hace falta XBPS y una vía de privilegios que funcione (si lo que…"""
    if not install_command(missing):
        return False
    return bool(which_tool("pkexec")) and _polkit_agent_available()


can_install = can_install_from_app      # alias que usa kontrol.py (módulo `engine`)


def install_missing(missing: list[Missing]) -> str:
    """Instala con xbps a través de la sesión privilegiada del motor."""
    pkgs = missing_packages(missing)
    if not pkgs:
        raise RuntimeError("Nothing to install")
    return run_privileged(["xbps-install", "-Sy", *pkgs])


# ══════════════════════════════════════════════════════════════════════════════

def run(cmd: list[str], timeout: float = 10.0) -> tuple[int, str]:
    """Ejecuta `cmd` como el usuario actual. Devuelve (código, salida)."""
    exe = which_tool(cmd[0]) or cmd[0]
    try:
        r = subprocess.run([exe, *cmd[1:]], capture_output=True, text=True,
                           timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return r.returncode, (r.stdout or r.stderr or "").strip()


def _can_write(path: str) -> bool:
    if os.path.lexists(path):
        return os.access(path, os.W_OK)
    d = os.path.dirname(os.path.abspath(path))
    while d and not os.path.isdir(d):
        d = os.path.dirname(d)
    return bool(d) and os.access(d, os.W_OK)


def write_file(path: str, content: str, mode: int = 0o644,
               privileged: bool | None = None) -> None:
    """Escribe `content` en `path`."""
    need_root = (not _can_write(path)) if privileged is None else privileged
    if not need_root:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix=f"{ENGINE_NAME}-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        run_privileged(["install", f"-Dm{mode:o}", tmp, path])
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def set_values(path: str, updates: dict[str, str | None],
               privileged: bool | None = None) -> None:
    """Modifica valores CLAVE=VALOR de un archivo de configuración (p."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = []
    pending = dict(updates)
    out: list[str] = []
    for line in lines:
        m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_.\-]*)\s*=", line)
        if m and m.group(1) in pending:
            val = pending.pop(m.group(1))
            if val is not None:
                out.append(f"{m.group(1)}={val}")
            continue
        out.append(line)
    for key, val in pending.items():
        if val is not None:
            out.append(f"{key}={val}")
    write_file(path, "\n".join(out) + "\n", privileged=privileged)


# ══════════════════════════════════════════════════════════════════════════════


# ══════════════════════════════════════════════════════════════════════════════

def has_localectl() -> bool:
    return bool(which_tool("localectl"))


def set_system_language(lang: str) -> None:
    """Fija el idioma del sistema."""
    if has_localectl():
        run_privileged(["localectl", "set-locale", f"LANG={lang}"])
        return
    base = lang.split(".")[0]
    charmap = lang.split(".", 1)[1] if "." in lang else "UTF-8"
    script = (
        rf"grep -qE '^{re.escape(base)}(\.| )' /etc/locale.gen 2>/dev/null || "
        f"echo '{base}.{charmap} {charmap}' >> /etc/locale.gen; "
        rf"sed -i -E 's/^#\s*({re.escape(base)}(\.|\s))/\1/' /etc/locale.gen; "
        f"(command -v xbps-reconfigure >/dev/null 2>&1 "
        f"&& xbps-reconfigure -f glibc-locales) || locale-gen"
    )
    run_privileged_shell(script)
    set_values("/etc/locale.conf", {"LANG": lang})


def set_system_keymap(layout: str, variant: str = "") -> None:
    """Fija el teclado."""
    if has_localectl():
        run_privileged_shell(
            f"localectl set-keymap {shlex.quote(layout)} && "
            f"localectl set-x11-keymap {shlex.quote(layout)} '' {shlex.quote(variant)}")
        return
    set_values("/etc/rc.conf", {"KEYMAP": f'"{layout}"'})
    if which_tool("setxkbmap"):
        cmd = ["setxkbmap", layout]
        if variant:
            cmd += ["-variant", variant]
        run(cmd)


def check_runtime() -> list[str]:
    """Requisitos sin los que la interfaz ni siquiera puede abrirse."""
    problems: list[str] = []
    if sys.version_info < (3, 10):
        problems.append(f"Python 3.10 o superior (hay {sys.version.split()[0]})")
    import importlib.util
    if importlib.util.find_spec("PySide6") is None:
        hint = "  ·  Void: xbps-install -S python3-PySide6" if is_void_linux() \
               else "  ·  pip install PySide6"
        problems.append("PySide6 (Qt 6)" + hint)
    return problems


def format_report(only: str | None = None) -> str:
    lines = [f"{ENGINE_NAME} {ENGINE_VERSION} — comprobación de dependencias",
             "─" * 60]
    info = get_os_release()
    lines += [f"Sistema : {info.get('PRETTY_NAME') or info.get('NAME', '?')}"
              f"  (Void/XBPS: {is_void_linux()}, init: {detect_init_system()})", ""]
    for p in check_runtime():
        lines.append(f"[FALTA] {p}")
    keys = [only] if only else active_panel_keys()
    for key in keys:
        if key not in PANEL_RULES:
            lines.append(f"Sección desconocida: {key}")
            continue
        st = check_panel(key)
        tag = "BLOQUEADA" if st.blocked else ("LIMITADA" if st.degraded else "OK")
        lines.append(f"{key:<10} {tag}")
        for m in st.missing_required:
            pkg = f"  → paquete: {m.dep.pkg_void}" if m.dep.pkg_void else ""
            det = f" ({m.detail})" if m.detail else ""
            lines.append(f"   [FALTA]    {m.dep.label}{det}{pkg}")
        for m in st.missing_optional:
            pkg = f"  → paquete: {m.dep.pkg_void}" if m.dep.pkg_void else ""
            lines.append(f"   [opcional] {m.dep.label}{pkg}")
    return "\n".join(lines)


def diagnose_system() -> str:
    """Informe completo (`kontrol.py --check-system`): sistema + dependencias."""
    return format_report() + "\n\nPATH: " + os.environ.get("PATH", "")


# ══════════════════════════════════════════════════════════════════════════════

class YurKontrol:
    """Punto de entrada único al motor."""
    name    = ENGINE_NAME
    version = ENGINE_VERSION

    # sistema
    which             = staticmethod(which_tool)
    os_release        = staticmethod(get_os_release)
    is_void           = staticmethod(is_void_linux)
    init_system       = staticmethod(detect_init_system)
    # comunicación
    run               = staticmethod(run)
    run_privileged    = staticmethod(run_privileged)
    run_privileged_stdin = staticmethod(run_privileged_stdin)
    run_privileged_shell = staticmethod(run_privileged_shell)
    write_file        = staticmethod(write_file)
    set_values        = staticmethod(set_values)
    # dependencias
    check_panel       = staticmethod(check_panel)
    check_all         = staticmethod(check_all)
    install_command   = staticmethod(install_command)
    can_install       = staticmethod(can_install_from_app)
    install_missing   = staticmethod(install_missing)
    report            = staticmethod(format_report)


engine = YurKontrol()


def main(argv: list[str] | None = None) -> int:
    """`python -m core.engine [--panel CLAVE]` → informe; código de salida 1 si alguna sección queda bloqueada."""
    argv = list(sys.argv[1:] if argv is None else argv)
    only = argv[argv.index("--panel") + 1] if "--panel" in argv else None
    print(format_report(only))
    bad = check_runtime() or any(
        check_panel(k).blocked for k in ([only] if only else active_panel_keys())
        if k in PANEL_RULES)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
