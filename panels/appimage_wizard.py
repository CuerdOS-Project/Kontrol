"""panels/appimage_wizard.py — Asistente de instalación de AppImages."""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import Qt, QSize, QThread, Signal
from PySide6.QtGui import QIcon, QPalette, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QToolButton,
    QVBoxLayout, QWidget, QWizard, QWizardPage,
)

from core.theme import scaled_font
from core.translations import ftr, tr

CATEGORIES = [
    "AudioVideo", "Audio", "Video", "Development", "Education", "Game",
    "Graphics", "Network", "Office", "Science", "Settings", "System", "Utility",
]
DEFAULT_ICON = "application-x-executable"

_ICON_CONTEXTS = ("apps", "categories")
_ICON_EXTS = (".png", ".svg", ".xpm")
_GALLERY_RENDER_LIMIT = 240
_FALLBACK_ICONS = [
    "application-x-executable", "package-x-generic", "applications-games",
    "applications-graphics", "applications-internet", "applications-multimedia",
    "applications-office", "applications-development", "applications-science",
    "applications-system", "applications-utilities", "applications-education",
    "applications-accessories", "audio-x-generic", "video-x-generic",
    "image-x-generic", "text-x-generic", "preferences-system",
    "system-software-install", "utilities-terminal", "web-browser",
    "accessories-text-editor", "multimedia-player", "input-gaming",
]


def _muted(label: QLabel) -> QLabel:
    label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    label.setFont(scaled_font(label.font(), 0.9))
    return label


# Escaneo del tema de íconos del sistema

def _icon_theme_search_dirs() -> list[Path]:
    dirs: list[Path] = []
    for p in list(QIcon.themeSearchPaths()) + [
            "/usr/share/icons", "/usr/local/share/icons",
            str(Path.home() / ".local/share/icons"), str(Path.home() / ".icons")]:
        path = Path(p)
        if path not in dirs:
            dirs.append(path)
    return [d for d in dirs if d.is_dir()]


def _theme_inherit_chain(theme: str, dirs: list[Path], seen: set | None = None) -> list[str]:
    seen = set() if seen is None else seen
    if not theme or theme in seen:
        return []
    seen.add(theme)
    chain = [theme]
    for d in dirs:
        idx = d / theme / "index.theme"
        if not idx.is_file():
            continue
        try:
            text = idx.read_text(errors="ignore")
        except OSError:
            continue
        m = re.search(r"^Inherits=(.+)$", text, re.MULTILINE)
        if m:
            for parent in m.group(1).split(","):
                chain += _theme_inherit_chain(parent.strip(), dirs, seen)
        break
    return chain


@lru_cache(maxsize=1)
def _scan_system_icon_names() -> tuple[str, ...]:
    dirs = _icon_theme_search_dirs()
    chain = _theme_inherit_chain(QIcon.themeName() or "", dirs)
    if "hicolor" not in chain:
        chain.append("hicolor")
    names: set[str] = set()

    def collect(folder: Path) -> None:
        try:
            for f in folder.iterdir():
                if f.suffix.lower() in _ICON_EXTS:
                    names.add(f.stem)
        except OSError:
            pass

    for theme in chain:
        for base in dirs:
            theme_dir = base / theme
            if not theme_dir.is_dir():
                continue
            for context in _ICON_CONTEXTS:
                for entry in theme_dir.glob(f"*/{context}"):
                    collect(entry)
                for entry in theme_dir.glob(context):
                    collect(entry)
    pixmaps = Path("/usr/share/pixmaps")
    if pixmaps.is_dir():
        collect(pixmaps)
    return tuple(sorted(names, key=str.lower))


class _IconScanThread(QThread):
    done = Signal(tuple)

    def run(self):
        try:
            names = _scan_system_icon_names()
        except Exception:
            names = ()
        self.done.emit(names)


class _IconExtractThread(QThread):
    done = Signal(str)

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self._path = path

    def run(self):
        try:
            from core.appimage_icon import extract_icon
            icon = extract_icon(self._path) or ""
        except Exception:
            icon = ""
        self.done.emit(icon)


def _format_size(n: int) -> str:
    if n <= 0:
        return "—"
    x = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if x < 1024 or unit == "GB":
            return f"{x:.1f} {unit}" if unit != "B" else f"{int(x)} B"
        x /= 1024
    return "—"


def _guess_name(path: str) -> str:
    base = os.path.splitext(os.path.basename(path))[0]
    # quita versión / arquitectura del final: Foo_Bar-1.2.3-x86_64 → Foo Bar
    base = re.sub(r"[-_ .]+(v?\d[\w.]*|x86[-_]64|amd64|aarch64|arm64)(?=$|[-_ .]).*$",
                  "", base, flags=re.IGNORECASE) or base
    return re.sub(r"[_\-.]+", " ", base).strip().title()


# Galería de íconos

class IconGalleryDialog(QDialog):
    """Selector con TODOS los íconos del tema activo (apps + categorías)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Gallery…").rstrip("…"))
        self.resize(480, 440)
        self.selected_icon = ""
        self._all_names: list[str] = []

        lay = QVBoxLayout(self)
        self._filter = QLineEdit()
        self._filter.setClearButtonEnabled(True)
        self._filter.setEnabled(False)
        self._filter.textChanged.connect(self._apply_filter)
        lay.addWidget(self._filter)

        self._status = _muted(QLabel(tr("Loading system icons…")))
        lay.addWidget(self._status)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._container = QWidget()
        self._grid = QGridLayout(self._container)
        scroll.setWidget(self._container)
        lay.addWidget(scroll, 1)

        self._scan = _IconScanThread(self)
        self._scan.done.connect(self._on_scanned)
        self._scan.start()

    def _on_scanned(self, names: tuple):
        self._all_names = list(names) or list(_FALLBACK_ICONS)
        self._filter.setEnabled(True)
        self._filter.setFocus()
        self._render(self._all_names)

    def _apply_filter(self, text: str):
        text = text.strip().lower()
        self._render([n for n in self._all_names if text in n.lower()]
                     if text else self._all_names)

    def _render(self, names: list[str]):
        while self._grid.count():
            w = self._grid.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        drawn = row = col = 0
        for name in names[:_GALLERY_RENDER_LIMIT]:
            icon = QIcon.fromTheme(name)
            if icon.isNull():
                continue
            btn = QToolButton()
            btn.setAutoRaise(True)
            btn.setIcon(icon)
            btn.setIconSize(QSize(40, 40))
            btn.setToolTip(name)
            btn.clicked.connect(lambda _=False, n=name: self._pick(n))
            self._grid.addWidget(btn, row, col)
            drawn += 1
            col += 1
            if col >= 7:
                col, row = 0, row + 1
        if not names:
            self._status.setText(tr("No icons available in the system theme."))
        elif len(names) > drawn:
            self._status.setText(ftr("Showing {shown} of {total} — keep typing to narrow it down",
                                     shown=drawn, total=len(names)))
        else:
            self._status.setText(ftr("{total} icons available", total=len(names)))

    def _pick(self, name: str):
        self.selected_icon = name
        self.accept()

    def done(self, result: int):
        if self._scan.isRunning():
            self._scan.wait(100)
        super().done(result)


# Páginas

class _FilePage(QWizardPage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTitle(tr("Select file"))
        self.setSubTitle(tr("Choose the .AppImage file you want to install."))
        self.path = ""
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self._path_lbl = QLabel(tr("No file selected"))
        self._path_lbl.setWordWrap(True)
        row.addWidget(self._path_lbl, 1)
        browse = QPushButton(tr("Browse…"))
        browse.clicked.connect(self._browse)
        row.addWidget(browse)
        lay.addLayout(row)
        self._size_lbl = _muted(QLabel(""))
        lay.addWidget(self._size_lbl)
        lay.addStretch()

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Browse…"), "", tr("AppImage (*.AppImage *.appimage);;*"))
        if path:
            self.set_path(path)

    def set_path(self, path: str):
        self.path = path
        self._path_lbl.setText(path)
        try:
            self._size_lbl.setText(ftr("Detected size: {size}",
                                       size=_format_size(os.path.getsize(path))))
        except OSError:
            self._size_lbl.setText("")
        self.completeChanged.emit()

    def isComplete(self) -> bool:
        return bool(self.path) and os.path.isfile(self.path)

    def validatePage(self) -> bool:
        wiz = self.wizard()
        wiz.data["path"] = self.path
        if not wiz.data.get("name"):
            wiz.data["name"] = _guess_name(self.path)
        return True


class _DetailsPage(QWizardPage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTitle(tr("App details"))
        self.setSubTitle(tr("Name and description shown in the launcher."))
        form = QFormLayout(self)
        self._name = QLineEdit()
        self._name.textChanged.connect(self.completeChanged)
        form.addRow(tr("Name"), self._name)
        self._desc = QLineEdit()
        self._desc.setPlaceholderText(tr("Optional"))
        form.addRow(tr("Description"), self._desc)

    def initializePage(self):
        if not self._name.text():
            self._name.setText(self.wizard().data.get("name", ""))

    def isComplete(self) -> bool:
        return bool(self._name.text().strip())

    def validatePage(self) -> bool:
        wiz = self.wizard()
        wiz.data["name"] = self._name.text().strip()
        wiz.data["description"] = self._desc.text().strip()
        return True


class _CategoryIconPage(QWizardPage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTitle(tr("Category & icon"))
        self.setSubTitle(tr("Pick a category and optionally a custom icon."))
        self._auto_tried = False
        self._thread: _IconExtractThread | None = None

        form = QFormLayout(self)
        self._category = QComboBox()
        self._category.addItems(CATEGORIES)
        self._category.setCurrentText("Utility")
        form.addRow(tr("Category"), self._category)

        row = QHBoxLayout()
        self._icon = QLineEdit(DEFAULT_ICON)
        self._icon.textChanged.connect(lambda t: self._update_preview(t.strip()))
        row.addWidget(self._icon, 1)
        browse = QPushButton(tr("Browse…"))
        browse.clicked.connect(self._browse_icon)
        row.addWidget(browse)
        gallery = QPushButton(tr("Gallery…"))
        gallery.clicked.connect(self._open_gallery)
        row.addWidget(gallery)
        form.addRow(tr("Icon"), row)

        self._auto = _muted(QLabel(""))
        self._auto.setVisible(False)
        form.addRow("", self._auto)
        self._preview = QLabel()
        self._preview.setFixedSize(48, 48)
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        form.addRow("", self._preview)

    def initializePage(self):
        path = self.wizard().data.get("path", "")
        self._update_preview(self._icon.text().strip() or DEFAULT_ICON)
        if path and not self._auto_tried and self._icon.text().strip() in ("", DEFAULT_ICON):
            self._auto_tried = True
            self._auto.setText(tr("Looking for an icon inside the AppImage…"))
            self._auto.setVisible(True)
            self._thread = _IconExtractThread(path, self)
            self._thread.done.connect(self._on_detected)
            self._thread.start()

    def _on_detected(self, icon_path: str):
        if icon_path:
            self._auto.setVisible(False)
            self._icon.setText(icon_path)
        else:
            self._auto.setText(tr("No embedded icon was found."))

    def _browse_icon(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Select icon"), "", tr("Images (*.png *.svg *.xpm *.ico);;*"))
        if path:
            self._icon.setText(path)

    def _open_gallery(self):
        dlg = IconGalleryDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_icon:
            self._icon.setText(dlg.selected_icon)

    def _update_preview(self, value: str):
        pix = QPixmap(value) if value else QPixmap()
        if pix.isNull() and value:
            icon = QIcon.fromTheme(value)
            if not icon.isNull():
                pix = icon.pixmap(48, 48)
        if pix.isNull():
            self._preview.clear()
        else:
            self._preview.setPixmap(pix.scaled(
                48, 48, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))

    def validatePage(self) -> bool:
        wiz = self.wizard()
        wiz.data["category"] = self._category.currentText()
        wiz.data["icon"] = self._icon.text().strip() or DEFAULT_ICON
        return True


class _SummaryPage(QWizardPage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTitle(tr("Confirm installation"))
        self.setSubTitle(tr("Review the details before installing."))
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self._rows: dict[str, QLabel] = {}
        for key in ("Name", "Description", "Category", "File"):
            lbl = QLabel()
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._rows[key] = lbl
            form.addRow(tr(key), lbl)
        lay.addLayout(form)
        lay.addStretch()

    def initializePage(self):
        d = self.wizard().data
        self._rows["Name"].setText(d.get("name", ""))
        self._rows["Description"].setText(d.get("description", "") or "—")
        self._rows["Category"].setText(d.get("category", ""))
        self._rows["File"].setText(d.get("path", ""))


class AppImageInstallWizard(QWizard):
    """Asistente de 4 pasos para instalar un AppImage vía `fpm aimg`."""

    def __init__(self, parent=None, initial_path: str = ""):
        super().__init__(parent)
        self.setWindowTitle(tr("Install AppImage"))
        self.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
        self.resize(520, 380)
        self.data: dict = {"path": "", "name": "", "description": "",
                           "category": "Utility", "icon": DEFAULT_ICON}
        self._file_page = _FilePage(self)
        self.addPage(self._file_page)
        self.addPage(_DetailsPage(self))
        self.addPage(_CategoryIconPage(self))
        self.addPage(_SummaryPage(self))
        self.setButtonText(QWizard.WizardButton.FinishButton, tr("Install"))
        if initial_path:
            self._file_page.set_path(initial_path)

    def fpm_args(self) -> list[str]:
        """Argumentos de `fpm aimg install`, como los arma Yel Software."""
        d = self.data
        return ["install", "--name", d["name"],
                "--desc", d.get("description", ""),
                "--category", d.get("category") or "Utility",
                "--icon", d.get("icon") or DEFAULT_ICON,
                d["path"]]
