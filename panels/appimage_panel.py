"""panels/appimage_panel.py — Gestor de AppImages (usa `fpm aimg` como motor) La lista se lee por el protocolo…"""
import glob
import os
import re
import subprocess
import urllib.request
from pathlib import Path

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QLineEdit,
    QMessageBox, QFileDialog, QDialog, QDialogButtonBox, QPlainTextEdit,
    QProgressBar,
)
from PySide6.QtCore import (Qt, QSize, QStandardPaths, QProcess, QProcessEnvironment,
                            QThread, QTimer, Signal)
from PySide6.QtGui import QIcon

from core.common import _read_desktop_file
from core.translations import ftr, tr
from panels.appimage_wizard import AppImageInstallWizard
from core.widgets      import RowCard, RowList, Badge, row_text, icon_button
from core import engine, pluto

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# Backend (CLI de FPM)

def fpm_path() -> str | None:
    return engine.which_tool("fpm")


def _fpm(args: list[str], timeout: float = 600.0) -> tuple[int, str, str]:
    """Ejecuta `fpm aimg <args>` sin terminal ni preguntas. → (rc, out, err)."""
    exe = fpm_path()
    if not exe:
        raise RuntimeError(tr("fpm not found"))
    env = dict(os.environ, NO_COLOR="1", TERM="dumb")
    try:
        r = subprocess.run([exe, "aimg", *args], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=timeout,
                           env=env)
    except subprocess.TimeoutExpired:
        raise RuntimeError(tr("fpm timed out"))
    return (r.returncode,
            _ANSI.sub("", r.stdout).strip(),
            _ANSI.sub("", r.stderr).strip())


def _list_via_pluto() -> list[dict]:
    if "appimages" not in pluto.capabilities():
        raise RuntimeError("PLUTO: appimages capability missing")
    rows, _ = pluto.query(2, "appimages")
    return [{
        "name":     str(p.get("name", "")),
        "size":     p.get("size") if isinstance(p.get("size"), int) else -1,
        "path":     str(p.get("path", "")),
        "desktop":  str(p.get("desktop", "")),
        "category": str(p.get("category", "")),
        "slug":     str(p.get("slug", "")),
    } for p in rows]


_AM_REPOSITORY = "am-FUSION"


def _am_display(name: str) -> str:
    return name[:-len("-appimage")] if name.casefold().endswith("-appimage") else name


def _list_via_cli(only_am: bool = False) -> list[dict]:
    """`fpm aimg list --plain`."""
    rc, out, err = _fpm(["list", "--plain"], timeout=30)
    if rc != 0:
        raise RuntimeError(err or out or tr("fpm failed"))
    apps = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 4 and parts[3].strip() == _AM_REPOSITORY:
            raw = parts[0].strip()
            try:
                size = int(parts[4]) if len(parts) > 4 else -1
            except ValueError:
                size = -1
            apps.append({
                "name": _am_display(raw), "size": size, "path": "", "desktop": "",
                "category": "", "slug": raw, "repo": _AM_REPOSITORY,
                "version": parts[1].strip(),
            })
            continue
        if only_am or len(parts) < 4:
            continue
        try:
            size = int(parts[1])
        except ValueError:
            size = -1
        apps.append({
            "name":     parts[0],
            "size":     size,
            "path":     parts[2],
            "desktop":  parts[3],
            "category": parts[4] if len(parts) > 4 else "",
            # FPM identifica cada app por el nombre del .desktop sin extensión
            "slug":     os.path.basename(parts[3]).removesuffix(".desktop"),
            "repo":     "",
            "version":  "",
        })
    return apps


def list_apps() -> list[dict]:
    """Locales (PLUTO, con respaldo al CLI) + las instaladas desde am-FUSION."""
    try:
        apps = _list_via_pluto()
        for app in apps:
            app.setdefault("repo", "")
            app.setdefault("version", "")
        try:
            apps += _list_via_cli(only_am=True)
        except Exception:
            pass
        return apps
    except Exception:
        return _list_via_cli()


def _fmt_size(n: int) -> str:
    if n < 0:
        return "—"
    x = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if x < 1024 or unit == "GB":
            return f"{x:.0f} {unit}" if unit == "B" else f"{x:.1f} {unit}"
        x /= 1024
    return "—"


def _failure(rc: int, out: str, err: str) -> str | None:
    """FPM imprime los errores con '✗' (stderr) y puede salir con código 0: se trata como fallo si el código es ≠ 0…"""
    if rc != 0 or "✗" in err:
        return (err or out or tr("fpm failed")).replace("✗", "").strip()
    return None


# Ejecución con progreso en vivo (como la tienda Yel Software)

_PERCENT_RE = re.compile(r"(?<!\d)(\d{1,3})(?:\.\d+)?\s*%")
_EVENT_PREFIX = "FPM_AIMG_EVENT\t"


class _RunDialog(QDialog):
    """Lanza `fpm aimg ...` sin bloquear la interfaz: muestra la salida real, el tiempo en ejecución y un progreso…"""

    def __init__(self, title: str, args: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(480)
        self._args = args
        self._lines: list[str] = []
        self._seconds = 0
        self._cancelled = False
        self.ok = False

        lay = QVBoxLayout(self)
        self._status = QLabel(tr("Starting FPM/AM…"))
        self._status.setWordWrap(True)
        lay.addWidget(self._status)
        self._bar = QProgressBar()
        self._bar.setRange(0, 0)
        lay.addWidget(self._bar)
        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setMaximumBlockCount(2000)
        self._log.setMinimumHeight(140)
        lay.addWidget(self._log, 1)
        self._buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self._buttons.rejected.connect(self._cancel)
        lay.addWidget(self._buttons)

        self._proc = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("NO_COLOR", "1")
        env.insert("TERM", "dumb")
        self._proc.setProcessEnvironment(env)
        self._proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._proc.readyReadStandardOutput.connect(self._read)
        self._proc.finished.connect(self._finished)
        self._proc.errorOccurred.connect(self._errored)

        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._heartbeat)

    def run(self) -> bool:
        exe = fpm_path()
        if not exe:
            QMessageBox.critical(self, tr("Error"), tr("fpm not found"))
            return False
        self._proc.start(exe, ["aimg", *self._args])
        self._proc.closeWriteChannel()
        self._tick.start()
        self.exec()
        return self.ok

    def _heartbeat(self) -> None:
        self._seconds += 1
        if self._bar.maximum() == 0 and not self._lines:
            self._status.setText(ftr("Running · {seconds} s", seconds=self._seconds))

    def _read(self) -> None:
        text = bytes(self._proc.readAllStandardOutput()).decode("utf-8", "replace")
        for raw in text.replace("\r", "\n").splitlines():
            line = _ANSI.sub("", raw).strip()
            if not line or line.startswith(_EVENT_PREFIX):
                continue
            self._lines.append(line)
            self._log.appendPlainText(line)
            self._status.setText(line)
            m = _PERCENT_RE.search(line)
            if m:
                self._bar.setRange(0, 100)
                self._bar.setValue(min(99, int(m.group(1))))

    def _cancel(self) -> None:
        if self._proc.state() == QProcess.ProcessState.NotRunning:
            self.reject()
            return
        self._cancelled = True
        self._status.setText(tr("Cancelling FPM/AM…"))
        self._proc.terminate()
        QTimer.singleShot(3000, self._proc.kill)

    def _finish_ui(self) -> None:
        self._tick.stop()
        self._buttons.setStandardButtons(QDialogButtonBox.StandardButton.Close)

    def _finished(self, code: int, _status) -> None:
        self._read()
        self._finish_ui()
        output = "\n".join(self._lines)
        if self._cancelled:
            self._status.setText(tr("Operation cancelled."))
            self._bar.setRange(0, 1)
            return
        problem = _failure(code, "", output)
        self._bar.setRange(0, 100)
        if problem:
            self._status.setText(problem.splitlines()[-1] if problem.strip()
                                 else ftr("Failed (exit code {code})", code=code))
            self._bar.setValue(0)
            return
        self._bar.setValue(100)
        self._status.setText(tr("Operation completed."))
        self.ok = True
        QTimer.singleShot(400, self.accept)

    def _errored(self, error) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._finish_ui()
            self._status.setText(tr("fpm not found"))


# Íconos de apps instaladas desde am-FUSION

_ICON_CACHE = Path.home() / ".cache" / "kontrol" / "appimage-icons"
_AM_ICON_URL = ("https://raw.githubusercontent.com/Portable-Linux-Apps/"
                "Portable-Linux-Apps.github.io/main/icons/{slug}.png")


def _am_slug(app: dict) -> str:
    slug = app["name"].strip().casefold()
    return slug if re.fullmatch(r"[a-z0-9._+-]+", slug) else ""


def _cached_icon_path(slug: str) -> str:
    path = _ICON_CACHE / f"am-{slug}.png"
    return str(path) if path.is_file() and path.stat().st_size > 0 else ""


def _local_am_icon(app: dict) -> str:
    """Ícono ya presente en disco: .desktop del lanzador de AM, carpeta ~/Applications/<app>/icons o caché de…"""
    slug = _am_slug(app)
    if not slug:
        return ""
    home = Path.home()
    for pattern in (f"{home}/.local/share/applications/**/{slug}*.desktop",
                    f"{home}/.local/share/applications/**/*{slug}*.desktop"):
        for desktop in glob.glob(pattern, recursive=True):
            try:
                text = Path(desktop).read_text(errors="ignore")
            except OSError:
                continue
            m = re.search(r"^Icon=(.+)$", text, re.MULTILINE)
            if m and m.group(1).strip():
                return m.group(1).strip()
    for pattern in (f"{home}/Applications/{slug}/icons/*",
                    f"{home}/.local/share/AM/{slug}/icons/*"):
        for icon in sorted(glob.glob(pattern)):
            if os.path.isfile(icon):
                return icon
    return _cached_icon_path(slug)


class _ListThread(QThread):
    """Lee la lista de FPM fuera del hilo de la interfaz (puede tardar o colgarse)."""
    loaded = Signal(list, str)

    def run(self):
        try:
            self.loaded.emit(list_apps(), "")
        except Exception as e:
            self.loaded.emit([], str(e))


class _IconFetchThread(QThread):
    """Descarga (una sola vez) los íconos del catálogo Portable-Linux-Apps."""
    fetched = Signal(str, str)   # slug, ruta

    def __init__(self, slugs: list[str], parent=None):
        super().__init__(parent)
        self._slugs = slugs

    def run(self):
        try:
            _ICON_CACHE.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        for slug in self._slugs:
            if self.isInterruptionRequested():
                return
            dest = _ICON_CACHE / f"am-{slug}.png"
            try:
                with urllib.request.urlopen(_AM_ICON_URL.format(slug=slug), timeout=6) as r:
                    data = r.read(2_000_000)
                if data[:4] != b"\x89PNG":
                    continue
                dest.write_bytes(data)
            except Exception:
                continue
            self.fetched.emit(slug, str(dest))


# Panel

def _icon_from_name(name: str) -> QIcon:
    if not name:
        return QIcon()
    return QIcon(name) if os.path.isabs(name) else QIcon.fromTheme(name)


def _app_icon(app: dict) -> QIcon:
    if app.get("repo") == _AM_REPOSITORY:
        icon = _icon_from_name(_local_am_icon(app))
        if icon.isNull():
            icon = QIcon.fromTheme(_am_slug(app))
        return icon if not icon.isNull() else QIcon.fromTheme("application-x-executable")
    name = ""
    try:
        name = _read_desktop_file(app["desktop"]).get(
            "Desktop Entry", "Icon", fallback="")
    except Exception:
        pass
    if name:
        icon = QIcon(name) if os.path.isabs(name) else QIcon.fromTheme(name)
        if not icon.isNull():
            return icon
    return QIcon.fromTheme("application-x-executable")


class AppImagePanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.setContentsMargins(12, 12, 12, 12)

        info = QLabel(tr("AppImage manager info"))
        info.setObjectName("InfoLabel"); info.setWordWrap(True)
        lay.addWidget(info)

        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search AppImages…"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._fill)
        top.addWidget(self.search, 1)
        self.b_install = QPushButton(tr("Install AppImage…"))
        self.b_install.clicked.connect(lambda: self._install())
        top.addWidget(self.b_install)
        lay.addLayout(top)

        self.list = RowList()
        lay.addWidget(self.list, 1)

        bottom = QHBoxLayout()
        self.status = QLabel("")
        self.status.setWordWrap(True)
        bottom.addWidget(self.status, 1)
        self.b_refresh = QPushButton(tr("Refresh"))
        self.b_refresh.setObjectName("SecBtn")
        self.b_refresh.clicked.connect(self.load)
        bottom.addWidget(self.b_refresh)
        lay.addLayout(bottom)

        self.setAcceptDrops(True)
        self._icon_labels: dict[str, QLabel] = {}
        self._lister = None
        self._fetcher = None
        self._apps: list[dict] = []
        self._error = ""
        self.load()

    # Arrastrar y soltar un .AppImage abre el asistente
    @staticmethod
    def _dropped_appimage(event) -> str:
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path.lower().endswith(".appimage") and os.path.isfile(path):
                return path
        return ""

    def dragEnterEvent(self, event):
        if self._dropped_appimage(event):
            event.acceptProposedAction()

    def dropEvent(self, event):
        path = self._dropped_appimage(event)
        if path:
            event.acceptProposedAction()
            self._install(path)

    # Datos
    def load(self):
        """Carga en segundo plano: nunca bloquea la interfaz."""
        if getattr(self, "_lister", None) is not None and self._lister.isRunning():
            return
        self.b_refresh.setEnabled(False)
        self.status.setText(tr("Loading…"))
        self._lister = _ListThread(self)
        self._lister.loaded.connect(self._on_loaded)
        self._lister.start()

    def _on_loaded(self, apps: list, error: str):
        self.b_refresh.setEnabled(True)
        self._apps, self._error = apps, error
        self._fill()
        pending = []
        for a in apps:
            if a.get("repo") == _AM_REPOSITORY and _am_slug(a) and not _local_am_icon(a):
                if QIcon.fromTheme(_am_slug(a)).isNull():
                    pending.append(_am_slug(a))
        if pending:
            if getattr(self, "_fetcher", None) is not None and self._fetcher.isRunning():
                return
            self._fetcher = _IconFetchThread(pending, self)
            self._fetcher.fetched.connect(self._on_icon_fetched)
            self._fetcher.start()

    def _on_icon_fetched(self, slug: str, path: str):
        label = self._icon_labels.get(slug)
        if label is not None:
            label.setPixmap(QIcon(path).pixmap(QSize(32, 32)))

    def closeEvent(self, event):
        for t in (getattr(self, "_lister", None), getattr(self, "_fetcher", None)):
            if t is not None and t.isRunning():
                t.requestInterruption()
                t.wait(1500)
        super().closeEvent(event)

    def _fill(self, *_):
        q = self.search.text().strip().lower()
        self.list.clear()
        self._icon_labels = {}
        for app in self._apps:
            if q and q not in app["name"].lower() and q not in app["slug"].lower():
                continue
            self.list.add(self._row(app))
        if self._error:
            self.status.setText(self._error)
        elif not self._apps:
            self.status.setText(tr("No AppImages installed"))
        else:
            self.status.setText(tr("{count} AppImages installed").format(count=len(self._apps)))

    def _row(self, app: dict) -> RowCard:
        is_am = app.get("repo") == _AM_REPOSITORY
        card = RowCard()
        card.setToolTip(app["path"] or _AM_REPOSITORY)
        lay = card.layout()

        icon = QLabel()
        icon.setFixedSize(32, 32)
        icon.setPixmap(_app_icon(app).pixmap(QSize(32, 32)))
        if is_am and _am_slug(app):
            self._icon_labels[_am_slug(app)] = icon
        lay.addWidget(icon)

        subtitle = f"AppImage · {_AM_REPOSITORY}" if is_am else app["path"]
        lay.addLayout(row_text(app["name"], subtitle), 1)

        badge_text = app["version"] if is_am else app["category"].split(";")[0]
        if badge_text:
            lay.addWidget(Badge(badge_text))

        size = QLabel(_fmt_size(app["size"]))
        size.setMinimumWidth(64)
        size.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(size)

        upd = icon_button("view-refresh",
                          tr("Update") if is_am else tr("Update from file…"), tr("Update"))
        upd.clicked.connect(lambda _=False, a=app: self._update(a))
        rm = icon_button("edit-delete", tr("Remove AppImage"), tr("Delete"))
        rm.clicked.connect(lambda _=False, a=app: self._remove(a))
        lay.addWidget(upd)
        lay.addWidget(rm)
        return card

    # Acciones
    def _run(self, title: str, args: list[str]) -> bool:
        return _RunDialog(title, args, self).run()

    def _pick_appimage(self, title: str) -> str:
        start = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DownloadLocation)
        path, _ = QFileDialog.getOpenFileName(
            self, title, start, tr("AppImage (*.AppImage *.appimage);;*"))
        return path

    def _install(self, path: str = ""):
        if not fpm_path():
            QMessageBox.warning(self, tr("Install AppImage"), tr("fpm not found"))
            return
        wizard = AppImageInstallWizard(self, initial_path=path)
        if wizard.exec() != QDialog.DialogCode.Accepted or not wizard.data.get("path"):
            return
        if self._run(tr("Installing AppImage…"), wizard.fpm_args()):
            self.load()

    def _update(self, app: dict):
        if app.get("repo") == _AM_REPOSITORY:
            if self._run(tr("Updating AppImage…"),
                         ["update", "--repo", _AM_REPOSITORY, "--assume-yes", app["slug"]]):
                self.load()
            return
        path = self._pick_appimage(tr("Select new AppImage"))
        if not path:
            return
        if self._run(tr("Updating AppImage…"),
                     ["update", "--name", app["slug"], path]):
            self.load()

    def _remove(self, app: dict):
        if QMessageBox.question(
                self, tr("Confirm"),
                tr("Confirm remove AppImage").format(name=app["name"]),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        args = (["remove", "--repo", _AM_REPOSITORY, "--assume-yes", app["slug"]]
                if app.get("repo") == _AM_REPOSITORY else ["remove", "--name", app["slug"]])
        if self._run(tr("Removing AppImage…"), args):
            self.load()
