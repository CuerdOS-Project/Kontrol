"""core/runittools.py — Integración opcional con runitctl (runit-tools)."""
import os
import shlex
import subprocess

from core import engine

_ACTIONS = {"up": "start", "down": "stop", "restart": "restart"}


def path() -> str | None:
    return engine.which_tool("runitctl")


def available() -> bool:
    return path() is not None


def list_services(timeout: float = 10.0) -> dict[str, bool] | None:
    exe = path()
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "list-all"], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "NO_COLOR": "1"})
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    services = {}
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in ("●", "○"):
            services[parts[1]] = parts[0] == "●"
    return services or None


def service_action(action: str, name: str) -> str:
    return engine.run_privileged([path(), _ACTIONS.get(action, action), name])


def enable(name: str) -> str:
    return engine.run_privileged([path(), "enable", name])


def disable(name: str) -> str:
    exe = shlex.quote(path())
    n = shlex.quote(name)
    return engine.run_privileged_shell(f"{exe} stop {n}; {exe} disable {n}")


def logs_command(name: str, lines: int) -> tuple[str, list[str]]:
    return path(), ["logs", name, "-n", str(lines)]
