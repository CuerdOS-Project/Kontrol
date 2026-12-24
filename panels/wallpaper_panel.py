"""panels/wallpaper_panel.py — Fondo de pantalla: Sway (cwal + favnyr…) y LXQt (pcmanfm-qt)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from glob import glob

from PySide6.QtCore import (
    QMimeData, QObject, QRunnable, QSize, QThreadPool, Qt, Signal,
)
from PySide6.QtGui import (
    QColor, QFont, QIcon, QImage, QPainter, QPalette, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog, QGraphicsRectItem,
    QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QListView,
    QListWidget, QListWidgetItem, QPushButton, QStackedWidget, QStyle,
    QTabBar, QVBoxLayout, QWidget,
)

from core import cwal, engine, lxqt_wall
from core.paths import CONFIG_FILE
from core.toast import show_toast
from core.translations import ftr, language_signals, tr
from core.widgets import dim_label

THUMB_W, THUMB_H = 160, 120
THUMB_CACHE_DIR = os.path.expanduser("~/.cache/kontrol/wallpaper-thumbs")
LEGACY_CONFIG = os.path.expanduser("~/.config/kwall/config.json")


IMAGE_EXTS = ("*.png", "*.jpg", "*.jpeg", "*.bmp", "*.webp")

# Carpetas del sistema con fondos. Se detectan UNA sola vez al arrancar (al importar el módulo);
# no se vuelven a buscar ni se mezclan con las carpetas del usuario: salen en "Disponibles".
SYSTEM_WALL_DIRS: tuple[str, ...] = tuple(
    d for d in ("/usr/share/backgrounds/Crusader",) if os.path.isdir(d))


# Configuración

def _read_all() -> dict:
    try:
        with open(CONFIG_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_config() -> tuple[list[str], dict[str, str]]:
    section = _read_all().get("wallpaper")
    if not isinstance(section, dict):
        section = _import_legacy()
    dirs = [d for d in section.get("directories", []) if isinstance(d, str)]
    walls = section.get("wallpapers", {})
    return dirs, ({k: v for k, v in walls.items() if isinstance(v, str)}
                  if isinstance(walls, dict) else {})


def _import_legacy() -> dict:
    """Importa la configuración de KWall (formatos actual y antiguos)."""
    try:
        with open(LEGACY_CONFIG, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    old = data.get("directory")
    dirs = [old] if isinstance(old, str) else data.get("directories", [])
    walls = dict(data.get("wallpapers", {}))
    if not walls:
        for name, cfg in data.get("monitors", {}).items():
            if isinstance(cfg, dict) and cfg.get("image"):
                walls[name] = cfg["image"]
    return {"directories": dirs, "wallpapers": walls}


def save_config(dirs: list[str], walls: dict[str, str]) -> None:
    """Escribe solo la clave "wallpaper" y conserva el resto (idioma, etc.)."""
    data = _read_all()
    data["wallpaper"] = {"directories": dirs, "wallpapers": walls}
    try:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass


# Miniaturas (hilo de fondo)

class _ThumbSignals(QObject):
    ready = Signal(int, str, QImage)      # generación, ruta, miniatura


class _ThumbLoader(QRunnable):
    def __init__(self, gen: int, path: str, sig: _ThumbSignals):
        super().__init__()
        self.gen, self.path, self.sig = gen, path, sig

    def _cache_path(self) -> str:
        try:
            key = hashlib.sha1(
                f"{self.path}:{os.path.getmtime(self.path):.3f}".encode()).hexdigest()
            return os.path.join(THUMB_CACHE_DIR, f"{key}.jpg")
        except OSError:
            return ""

    def run(self):
        cache = self._cache_path()
        if cache and os.path.exists(cache):
            img = QImage(cache)
            if not img.isNull():
                self.sig.ready.emit(self.gen, self.path, img)
                return
        img = QImage(self.path)
        if img.isNull():
            self.sig.ready.emit(self.gen, self.path, QImage())
            return
        img = img.scaled(THUMB_W, THUMB_H, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
        if cache:
            os.makedirs(THUMB_CACHE_DIR, exist_ok=True)
            img.save(cache, "JPEG", 85)
        self.sig.ready.emit(self.gen, self.path, img)


# Aplicar (flujo de walbg-selector.py, en core/cwal.py)

class _ApplySignals(QObject):
    done = Signal(str, str, str, str)     # ruta, destino, error ("" = ok), avisos


class _ApplyWorker(QRunnable):
    def __init__(self, path: str, target: str, backend: str, mode: str, sig: _ApplySignals):
        super().__init__()
        self.path, self.target, self.backend, self.mode, self.sig = path, target, backend, mode, sig

    def run(self):
        try:
            if self.backend == "lxqt":
                lxqt_wall.apply(self.path, self.mode)
                warnings: list[str] = []
            else:
                warnings = cwal.apply_palette(self.path)
        except RuntimeError as e:
            what = "Could not set the wallpaper" if self.backend == "lxqt" else "Could not apply the palette"
            self.sig.done.emit(self.path, self.target, f"{tr(what)} ({e})", "")
            return
        self.sig.done.emit(self.path, self.target, "", "; ".join(warnings))


# Widgets

class _WallList(QListWidget):
    def __init__(self):
        super().__init__()
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setIconSize(QSize(THUMB_W, THUMB_H))
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setSpacing(6)
        self.setUniformItemSizes(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)

    def mimeData(self, items):
        mime = QMimeData()
        if items:
            mime.setText(items[0].data(Qt.ItemDataRole.UserRole))
        return mime


class _MonitorRect(QGraphicsRectItem):
    def __init__(self, screen, scale: float, on_drop):
        g = screen.geometry()
        super().__init__(g.x() * scale, g.y() * scale,
                         g.width() * scale, g.height() * scale)
        self.screen_name = screen.name()
        self.resolution = f"{g.width()}×{g.height()}"
        self.on_drop = on_drop
        self.preview: QPixmap | None = None
        self.setFlag(QGraphicsRectItem.GraphicsItemFlag.ItemIsSelectable)
        self.setAcceptDrops(True)

    def set_preview(self, path: str):
        pix = QPixmap(path) if path and os.path.exists(path) else QPixmap()
        self.preview = None if pix.isNull() else pix.scaled(
            self.rect().size().toSize(),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation)
        self.update()

    def dragEnterEvent(self, e):
        if e.mimeData().hasText():
            e.acceptProposedAction()

    def dropEvent(self, e):
        path = e.mimeData().text()
        if os.path.isfile(path):
            self.on_drop(self.screen_name, path)

    def paint(self, painter: QPainter, _option, widget=None):
        pal = QApplication.palette()
        r = self.rect()
        if self.preview:
            painter.setClipRect(r)
            painter.drawPixmap(r.topLeft(), self.preview)
            painter.setClipping(False)
            painter.fillRect(r, QColor(0, 0, 0, 80))
        else:
            painter.fillRect(r, pal.color(QPalette.ColorRole.Mid))
        sel = self.isSelected()
        painter.setPen(QPen(pal.color(QPalette.ColorRole.Highlight if sel
                                      else QPalette.ColorRole.Dark), 3 if sel else 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(r)
        painter.setPen(QPen(Qt.GlobalColor.white))
        painter.setFont(QFont("Monospace", 7, QFont.Weight.Bold))
        painter.drawText(r, Qt.AlignmentFlag.AlignCenter,
                         f"{self.screen_name}\n{self.resolution}")


# Panel

class WallpaperPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.directories, self.wallpapers = load_config()
        self.backend = engine.wallpaper_backend()
        self._lxqt_path, self._lxqt_mode = lxqt_wall.current() if self.backend == "lxqt" else ("", "")
        self.selected_monitor: str | None = None
        self._items: dict[str, list[QListWidgetItem]] = {}
        self._monitors: list[_MonitorRect] = []
        self._pending = 0
        self._gen = 0
        self._last_status = ("", {})

        self._thumb_pool = QThreadPool(self)
        self._thumb_pool.setMaxThreadCount(min(4, os.cpu_count() or 2))
        self._thumb_sig = _ThumbSignals()
        self._thumb_sig.ready.connect(self._on_thumb)
        self._apply_pool = QThreadPool(self)
        self._apply_pool.setMaxThreadCount(1)
        self._apply_sig = _ApplySignals()
        self._apply_sig.done.connect(self._on_applied)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        self.tabs = QTabBar()
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        self.tabs.addTab("")
        self.tabs.addTab("")
        lay.addWidget(self.tabs)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_wallpapers_page())
        self.pages.addWidget(self._build_folders_page())
        self.tabs.currentChanged.connect(self.pages.setCurrentIndex)
        lay.addWidget(self.pages, 1)

        self.status = QLabel()
        lay.addWidget(self.status)

        self._retranslate()
        language_signals.language_changed.connect(self._retranslate)
        self._load_screens()
        self._load_files()

    # Construcción

    def _build_wallpapers_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.scene = QGraphicsScene()
        self.scene.selectionChanged.connect(self._on_monitor_selected)
        self.view = QGraphicsView(self.scene)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.view.setMinimumHeight(200)
        lay.addWidget(self.view, 2)

        if self.backend == "lxqt":
            lay.addLayout(self._build_lxqt_options())

        self.lbl_target = dim_label("", small=False)
        self.lbl_target.setVisible(self.backend != "lxqt")
        lay.addWidget(self.lbl_target)

        # Dos secciones: "Disponibles" (carpeta del sistema detectada al arrancar) y "De ti" (tus carpetas).
        self.sub_tabs = QTabBar()
        self.sub_tabs.setDrawBase(False)
        self.sub_tabs.setExpanding(False)
        self.sub_tabs.addTab("")
        self.sub_tabs.addTab("")
        self.sub_tabs.setVisible(bool(SYSTEM_WALL_DIRS))
        lay.addWidget(self.sub_tabs)

        self.list_system = _WallList()
        self.list_images = _WallList()          # "De ti": carpetas del usuario
        self.sub_pages = QStackedWidget()
        for lst in (self.list_system, self.list_images):
            lst.itemDoubleClicked.connect(self._on_file_activated)
            lst.setMinimumHeight(200)
            self.sub_pages.addWidget(lst)
        self.sub_tabs.currentChanged.connect(self.sub_pages.setCurrentIndex)
        # Si el sistema trae fondos, esa sección va primero y es la de por defecto.
        start = 0 if SYSTEM_WALL_DIRS else 1
        self.sub_tabs.setCurrentIndex(start)
        self.sub_pages.setCurrentIndex(start)
        lay.addWidget(self.sub_pages, 2)
        return page

    def _build_lxqt_options(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.lbl_mode = QLabel()
        self.combo_mode = QComboBox()
        for value, _label in lxqt_wall.MODES:
            self.combo_mode.addItem("", value)
        idx = self.combo_mode.findData(self._lxqt_mode)
        self.combo_mode.setCurrentIndex(max(idx, 0))
        self.combo_mode.currentIndexChanged.connect(self._on_mode_changed)
        self.btn_prefs = QPushButton()
        self.btn_prefs.clicked.connect(self._open_lxqt_prefs)
        row.addWidget(self.lbl_mode)
        row.addWidget(self.combo_mode)
        row.addStretch()
        row.addWidget(self.btn_prefs)
        return row

    def _build_folders_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(8)

        self.lbl_folders = QLabel()
        lay.addWidget(self.lbl_folders)

        self.dir_list = QListWidget()
        self.dir_list.addItems(self.directories)
        lay.addWidget(self.dir_list, 1)

        row = QHBoxLayout()
        self.btn_add = QPushButton()
        self.btn_add.clicked.connect(self._add_dir)
        self.btn_del = QPushButton()
        self.btn_del.clicked.connect(self._del_dir)
        row.addWidget(self.btn_add)
        row.addWidget(self.btn_del)
        row.addStretch()
        lay.addLayout(row)

        self.lbl_count = dim_label("")
        lay.addWidget(self.lbl_count)

        self.lbl_cache = QLabel()
        f = self.lbl_cache.font()
        f.setBold(True)
        self.lbl_cache.setFont(f)
        lay.addSpacing(8)
        lay.addWidget(self.lbl_cache)

        crow = QHBoxLayout()
        crow.addWidget(dim_label(THUMB_CACHE_DIR), 1)
        self.btn_clear = QPushButton()
        self.btn_clear.clicked.connect(self._clear_cache)
        crow.addWidget(self.btn_clear)
        lay.addLayout(crow)
        return page

    def _retranslate(self, *_):
        self.tabs.setTabText(0, tr("Wallpapers"))
        self.tabs.setTabText(1, tr("Folders"))
        self.sub_tabs.setTabText(0, tr("Available wallpapers"))
        self.sub_tabs.setTabText(1, tr("Yours"))
        self.lbl_folders.setText(tr("Folders where wallpapers are searched:"))
        self.btn_add.setText(tr("Add folder"))
        self.btn_del.setText(tr("Remove selected folder"))
        self.lbl_cache.setText(tr("Thumbnail cache"))
        self.btn_clear.setText(tr("Clear cache"))
        if self.backend == "lxqt":
            self.lbl_mode.setText(tr("Display mode"))
            for i, (_value, label) in enumerate(lxqt_wall.MODES):
                self.combo_mode.setItemText(i, tr(label))
            self.btn_prefs.setText(tr("Desktop preferences…"))
            self.btn_prefs.setToolTip(tr("Opens the PCManFM-Qt desktop preferences (background colour, slideshow…)."))
        self._update_count()
        self._update_target_label()
        self._show_status(*self._last_status)

    def _show_status(self, key: str, args: dict) -> None:
        self._last_status = (key, args)
        self.status.setText(ftr(key, **args) if key else "")

    # Monitores

    def _load_screens(self):
        self.scene.clear()
        self._monitors.clear()
        for screen in QApplication.screens():
            rect = _MonitorRect(screen, 0.1, self._on_dropped)
            self.scene.addItem(rect)
            self._monitors.append(rect)
        bbox = self.scene.itemsBoundingRect()
        self.view.setSceneRect(bbox)
        self.view.fitInView(bbox, Qt.AspectRatioMode.KeepAspectRatio)
        self._update_previews()

    def _update_previews(self):
        for rect in self._monitors:
            rect.set_preview(self._lxqt_path if self.backend == "lxqt"
                             else self.wallpapers.get(rect.screen_name, ""))

    def _on_monitor_selected(self):
        sel = self.scene.selectedItems()
        self.selected_monitor = (sel[0].screen_name
                                 if sel and isinstance(sel[0], _MonitorRect) else None)
        self._update_target_label()

    def _update_target_label(self):
        self.lbl_target.setText(ftr(
            "Target: {target}",
            target=self.selected_monitor or tr("all screens")))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.scene.items():
            self.view.fitInView(self.scene.itemsBoundingRect(),
                                Qt.AspectRatioMode.KeepAspectRatio)

    # Imágenes

    def _load_files(self):
        self._gen += 1
        self._thumb_pool.clear()
        self._pending = 0
        self.list_images.clear()
        self.list_system.clear()
        self._items.clear()

        def scan(dirs) -> list[str]:
            found: list[str] = []
            for d in dirs:
                for ext in IMAGE_EXTS:
                    found += glob(os.path.join(d, ext)) + glob(os.path.join(d, ext.upper()))
            return sorted(set(found))

        placeholder = self.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon)
        for lst, paths in ((self.list_system, scan(SYSTEM_WALL_DIRS)), (self.list_images, scan(self.directories))):
            for path in paths:
                item = QListWidgetItem(placeholder, os.path.splitext(os.path.basename(path))[0])
                item.setData(Qt.ItemDataRole.UserRole, path)
                item.setToolTip(path)
                lst.addItem(item)
                self._items.setdefault(path, []).append(item)
        files = list(self._items)

        if not files:
            self._show_status("No images – add a folder in Folders", {})
            return
        self._show_status("{count} images – loading thumbnails…", {"count": len(files)})
        self._pending = len(files)
        for path in files:
            self._thumb_pool.start(_ThumbLoader(self._gen, path, self._thumb_sig))

    def _on_thumb(self, gen: int, path: str, image: QImage):
        if gen != self._gen:
            return
        if not image.isNull():
            for item in self._items.get(path, []):
                item.setIcon(QIcon(QPixmap.fromImage(image)))
        self._pending -= 1
        if self._pending <= 0:
            self._show_status("{count} images ready", {"count": len(self._items)})

    # Aplicar

    def _on_file_activated(self, item: QListWidgetItem):
        self._apply(item.data(Qt.ItemDataRole.UserRole), self.selected_monitor or "")

    def _on_mode_changed(self, _index: int):
        if self._lxqt_path and os.path.isfile(self._lxqt_path):
            self._apply(self._lxqt_path, "")

    def _on_dropped(self, monitor: str, path: str):
        self._apply(path, monitor)

    def _apply(self, path: str, target: str):
        if not path or not os.path.isfile(path):
            return
        self._show_status("Applying wallpaper…", {})
        lxqt = self.backend == "lxqt"
        mode = self.combo_mode.currentData() if lxqt else ""
        self._apply_pool.start(_ApplyWorker(path, "" if lxqt else target, self.backend, mode,
                                            self._apply_sig))

    def _on_applied(self, path: str, target: str, error: str, warnings: str = ""):
        if error:
            self._show_status("Could not apply: {error}", {"error": error})
            show_toast(self, self._toast_title(), error, kind="error")
            return
        if self.backend == "lxqt":
            self._lxqt_path = path
        for rect in self._monitors:
            if not target or rect.screen_name == target:
                self.wallpapers[rect.screen_name] = path
        self._update_previews()
        save_config(self.directories, self.wallpapers)
        name = os.path.basename(path)
        self._show_status("Wallpaper applied: {name}", {"name": name})
        show_toast(self, ftr("Wallpaper applied: {name}", name=name))
        if warnings:
            self._show_status("Applied with warnings: {warnings}", {"warnings": warnings})

    def _toast_title(self) -> str:
        return tr("Wallpaper (LXQt)" if self.backend == "lxqt" else "Wallpaper (Sway)")

    def _open_lxqt_prefs(self):
        if not lxqt_wall.open_preferences():
            show_toast(self, self._toast_title(), tr("Could not set the wallpaper"), kind="error")

    # Carpetas y caché

    def _add_dir(self):
        start = (self.dir_list.item(self.dir_list.count() - 1).text()
                 if self.dir_list.count() else os.path.expanduser("~"))
        d = QFileDialog.getExistingDirectory(self, tr("Add folder"), start)
        if d and d not in self.directories:
            self.directories.append(d)
            self.dir_list.addItem(d)
            self._dirs_changed()

    def _del_dir(self):
        r = self.dir_list.currentRow()
        if r >= 0:
            self.directories.pop(r)
            self.dir_list.takeItem(r)
            self._dirs_changed()

    def _dirs_changed(self):
        save_config(self.directories, self.wallpapers)
        self._update_count()
        self._load_files()

    def _update_count(self):
        n = len(self.directories)
        self.lbl_count.setText(ftr(
            "{count} folder configured" if n == 1 else "{count} folders configured",
            count=n))

    def _clear_cache(self):
        shutil.rmtree(THUMB_CACHE_DIR, ignore_errors=True)
        os.makedirs(THUMB_CACHE_DIR, exist_ok=True)
        show_toast(self, tr("Thumbnail cache cleared."))

    def closeEvent(self, event):
        self._thumb_pool.clear()
        self._thumb_pool.waitForDone(800)
        self._apply_pool.waitForDone(2000)
        super().closeEvent(event)
