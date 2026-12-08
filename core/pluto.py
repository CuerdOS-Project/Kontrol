"""core/pluto.py — Cliente de PLUTO, el protocolo de solo lectura de FPM."""
import json
import subprocess

from core import engine

PROTOCOL = "PLUTO"

# (subcomando de fpm, nombre del protocolo en cada registro), por orden de preferencia.
_TRANSPORTS = (("pluto", "PLUTO"), ("nissa", "NISSA"))
_STREAM_ERRORS = {"invalid_stream", "empty_stream"}
_preferred = 0


class PlutoError(RuntimeError):
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


def fpm_path() -> str | None:
    return engine.which_tool("fpm")


def _run(exe: str, command: str, protocol: str, version: int,
         args: list[str], timeout: float) -> list[dict]:
    try:
        r = subprocess.run([exe, command, f"v{version}", *args],
                           stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise PlutoError("fpm timed out", "timeout")
    except OSError as e:
        raise PlutoError(str(e), "fpm_missing")
    records = []
    for line in r.stdout.splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            raise PlutoError("invalid PLUTO stream", "invalid_stream")
        if (not isinstance(rec, dict) or rec.get("protocol") != protocol
                or rec.get("version") != version):
            raise PlutoError("unexpected PLUTO protocol", "invalid_stream")
        records.append(rec)
    if not records:
        raise PlutoError("empty PLUTO stream", "empty_stream")
    last = records[-1]
    if (last.get("ok") is not True or r.returncode != 0
            or str(last.get("signal", "")).endswith(".error")):
        raise PlutoError("PLUTO call failed", str(last.get("error") or "failed"))
    return records


def call(version: int, args: list[str], timeout: float = 30.0) -> list[dict]:
    global _preferred
    exe = fpm_path()
    if not exe:
        raise PlutoError("fpm not found", "fpm_missing")
    order = [_preferred] + [i for i in range(len(_TRANSPORTS)) if i != _preferred]
    error: PlutoError | None = None
    for index in order:
        command, protocol = _TRANSPORTS[index]
        try:
            records = _run(exe, command, protocol, version, args, timeout)
        except PlutoError as e:
            error = e
            # Un flujo vacío o que no es JSON es lo que produce un fpm que no conoce este subcomando; cualquier otro fallo es real.
            if e.code in _STREAM_ERRORS:
                continue
            raise
        _preferred = index
        return records
    raise error


def capabilities(version: int = 2) -> set[str]:
    hello = call(version, ["hello"])[-1]
    caps = (hello.get("payload") or {}).get("capabilities")
    return {c for c in caps if isinstance(c, str)} if isinstance(caps, list) else set()


def query(version: int, operation: str, args: tuple = (),
          timeout: float = 30.0) -> tuple[list[dict], dict]:
    """Ejecuta una consulta y devuelve (payloads de `<operación>.result`, payload de `<operación>.done`)."""
    records = call(version, [operation, *args], timeout)
    done = records[-1]
    if done.get("signal") != f"{operation}.done":
        raise PlutoError("incomplete PLUTO stream", "incomplete_stream")
    rows = [r.get("payload") or {} for r in records[:-1]
            if r.get("signal") == f"{operation}.result"]
    count = (done.get("payload") or {}).get("count")
    if isinstance(count, int) and count != len(rows):
        raise PlutoError("incomplete PLUTO stream", "incomplete_stream")
    return rows, done.get("payload") or {}
