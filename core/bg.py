"""core/bg.py — Tareas lentas (subprocesos, lecturas de disco) fuera del hilo de la GUI."""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

_alive: set = set()


class _Job(QRunnable, QObject):
    """Vive en el hilo de la GUI (se crea ahí); `run` corre en el pool y emite `done`, que llega encolado al hilo de…"""

    done = Signal(object)

    def __init__(self, fn: Callable[[], Any], callback: Callable[[Any], None]):
        QRunnable.__init__(self)
        QObject.__init__(self)
        self.setAutoDelete(False)
        self._fn = fn
        self._callback = callback
        self.done.connect(self._finish)

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception:
            result = None
        self.done.emit(result)

    def _finish(self, result) -> None:
        _alive.discard(self)
        self._callback(result)


def run_async(fn: Callable[[], Any], callback: Callable[[Any], None]) -> None:
    job = _Job(fn, callback)
    _alive.add(job)
    QThreadPool.globalInstance().start(job)
