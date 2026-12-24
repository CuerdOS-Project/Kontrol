"""panels/mime_panel.py — Panel MIME + Programas Predeterminados Todos los diálogos usan StyledDialog/MsgBox de…"""
import os
import configparser
from collections import defaultdict

from PySide6.QtCore    import Qt, QSize, QSortFilterProxyModel, QTimer, Signal, QStandardPaths
from PySide6.QtGui     import QStandardItemModel, QStandardItem, QIcon
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QTreeView, QLineEdit,
    QToolButton, QLabel, QFormLayout, QFileDialog, QPushButton,
    QStyle, QApplication, QComboBox, QListWidget,
    QListWidgetItem, QScrollArea, QFrame, QTabWidget,
)
from PySide6.QtCore import QMimeDatabase

from core.common import (
    all_visible_apps, applications_dirs, cached_icon, cat_display, COMMON_MIMES,
    get_desktop_caches, invalidate_desktop_cache, MimeAppsIO, refresh_mime_caches,
)
from core.engine import detect_desktop_environment
from core.dialogs  import StyledDialog, MsgBox
from core.translations import tr, ftr
from core.widgets      import RowCard
from core.theme import Frame


# Terminales conocidas — fallback cuando no hay .desktop
_TERMINAL_FALLBACK = [
    (tr("Alacritty"),         "alacritty"),
    (tr("Kitty"),             "kitty"),
    (tr("Foot"),              "foot"),
    (tr("WezTerm"),           "wezterm"),
    (tr("Ghostty"),           "ghostty"),
    (tr("Ptyxis"),            "ptyxis"),
    (tr("Black Box"),         "blackbox-terminal"),
    (tr("GNOME Terminal"),    "gnome-terminal"),
    (tr("Konsole"),           "konsole"),
    (tr("XFCE Terminal"),     "xfce4-terminal"),
    (tr("LXTerminal"),        "lxterminal"),
    (tr("Tilix"),             "tilix"),
    (tr("Terminator"),        "terminator"),
    ("Rio",               "rio"),
    ("st (suckless)",     "st"),
    (tr("URxvt"),             "urxvt"),
    (tr("XTerm"),             "xterm"),
]


def _populate_app_combo(combo: QComboBox, primary: list[str], ad: dict,
                        select: str | None = None, with_all: bool = True) -> None:
    """Rellena `combo` con las apps `primary` (las que declaran soportar el tipo) y, tras un separador, TODAS las…"""
    def add(app: str):
        name, _, icon_name, _ = MimeAppsIO.desktop_info(ad.get(app, ''))
        ic = cached_icon(icon_name) if icon_name else QIcon()
        if not ic.isNull():
            combo.addItem(ic, name, app)
        else:
            combo.addItem(name, app)
        if select and app == select:
            combo.setCurrentIndex(combo.count() - 1)

    for a in primary:
        if a in ad:
            add(a)
    if with_all:
        seen = set(primary)
        rest = [a for a in all_visible_apps() if a not in seen]
        if rest:
            if any(a in ad for a in primary):
                combo.insertSeparator(combo.count())
            for a in rest:
                add(a)


def _detect_terminals() -> list[tuple[str, str]]:
    """Devuelve lista de (nombre_legible, comando) de terminales instaladas."""
    import glob, configparser, shutil as _sh

    desktop_dirs = applications_dirs()
    found: dict[str, str] = {}   # cmd -> nombre legible

    # Método 1: XDG Categories=TerminalEmulator
    for d in desktop_dirs:
        for f in sorted(glob.glob(os.path.join(d, "*.desktop"))):
            try:
                cfg = configparser.ConfigParser(interpolation=None, strict=False)
                cfg.read(f, encoding='utf-8')
                sec = "Desktop Entry"
                if not cfg.has_section(sec):
                    continue
                cats  = cfg.get(sec, "Categories", fallback="")
                if "TerminalEmulator" not in cats:
                    continue
                nodis = cfg.get(sec, "NoDisplay", fallback="false").lower()
                if nodis == "true":
                    continue
                name  = cfg.get(sec, "Name", fallback="").strip()
                exec_ = cfg.get(sec, "Exec", fallback="").split()[0].strip()
                if name and exec_ and exec_ not in found:
                    # verificar que el binario existe
                    if _sh.which(exec_) or os.path.isfile(exec_):
                        found[exec_] = name
            except Exception:
                pass

    # Método 2: fallback por PATH
    for label, cmd in _TERMINAL_FALLBACK:
        if cmd not in found and _sh.which(cmd):
            found[cmd] = label

    # Ordenar alfabéticamente por nombre
    return sorted(found.items(), key=lambda kv: kv[1].lower())


# Modelo árbol MIME
class MimeTreeModel(QStandardItemModel):
    def __init__(self):
        super().__init__()
        self.setHorizontalHeaderLabels([tr("MIME type")])
        self.db = QMimeDatabase()
        self._build()

    def _build(self):
        self.removeRows(0, self.rowCount())
        cats = defaultdict(list)
        for mime in self.db.allMimeTypes():
            if '/' in mime.name():
                cats[mime.name().split('/')[0]].append(mime)

        for cat, mimes in sorted(cats.items()):
            name, icon_name = cat_display(cat)
            cat_item = QStandardItem(name)
            cat_item.setEditable(False)
            cat_item.setData(cat, Qt.ItemDataRole.UserRole + 1)
            ic = cached_icon(icon_name)
            if not ic.isNull():
                cat_item.setIcon(ic)

            common   = sorted([m for m in mimes if m.name() in COMMON_MIMES],    key=lambda x: x.name())
            uncommon = sorted([m for m in mimes if m.name() not in COMMON_MIMES], key=lambda x: x.name())

            for label, subset, fic in [
                (tr("Common formats"),      common,   "folder-documents"),
                (tr("Uncommon formats"), uncommon, "folder"),
            ]:
                sub = QStandardItem(label)
                sub.setEditable(False)
                sub.setData(label, Qt.ItemDataRole.UserRole + 3)
                fi = cached_icon(fic)
                if not fi.isNull():
                    sub.setIcon(fi)
                cat_item.appendRow(sub)
                for m in subset:
                    item = QStandardItem(f"{m.name()}  —  {m.comment() or m.name()}")
                    item.setData(m.name(),    Qt.ItemDataRole.UserRole)
                    item.setData(m.comment(), Qt.ItemDataRole.UserRole + 2)
                    item.setEditable(False)
                    sub.appendRow(item)
            self.appendRow(cat_item)


# ══════════════════════════════════════════════════════════════════════════════

class AddExistingAppDlg(StyledDialog):
    """Lista de TODAS las aplicaciones instaladas (no solo las de ~/.local/share)."""
    def __init__(self, parent=None):
        super().__init__(tr("Add item"), parent,
                         subtitle=tr("Select an installed application"),
                         min_width=460)
        self.selected = None
        self._ad, _ = get_desktop_caches()
        self._search = QLineEdit()
        self._search.setPlaceholderText(tr("Search application…"))
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._filter)
        self._list = QListWidget()
        self._list.setIconSize(QSize(24, 24))
        self._list.setMinimumHeight(200)
        self._list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for app in all_visible_apps():
            name, _, icon_name, _ = MimeAppsIO.desktop_info(self._ad.get(app, ''))
            it = QListWidgetItem(name)
            ic = cached_icon(icon_name) if icon_name else QIcon()
            if not ic.isNull():
                it.setIcon(ic)
            it.setData(Qt.ItemDataRole.UserRole, app)
            it.setToolTip(app)
            self._list.addItem(it)
        self._list.itemDoubleClicked.connect(lambda _i: self._accept())
        file_btn = QPushButton(tr("Browse…"))
        file_btn.setObjectName("SecBtn")
        file_btn.clicked.connect(self._browse)
        lay = QVBoxLayout()
        lay.addWidget(self._search)
        lay.addWidget(self._list, 1)
        lay.addWidget(file_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.add_body_layout(lay)
        self.add_footer_buttons(ok=True, cancel=True, ok_label=tr("Add"),
                                ok_slot=self._accept)

    def _filter(self, text: str):
        t = text.strip().lower()
        for i in range(self._list.count()):
            it = self._list.item(i)
            it.setHidden(bool(t) and t not in it.text().lower()
                         and t not in it.data(Qt.ItemDataRole.UserRole).lower())

    def _accept(self):
        it = self._list.currentItem()
        if it is None and self.selected is None:
            return
        if it is not None and self.selected is None:
            self.selected = it.data(Qt.ItemDataRole.UserRole)
        self.accept()

    def _browse(self):
        p, _ = QFileDialog.getOpenFileName(
            self, tr("Select .desktop"), "/usr/share/applications",
            tr("Desktop files (*.desktop)"))
        if p:
            self.selected = os.path.basename(p)
            self.accept()


class CreateAppDlg(StyledDialog):
    def __init__(self, parent=None):
        super().__init__(tr("Create new application"), parent,
                         subtitle=tr("A .desktop file will be created in your profile"),
                         min_width=440)
        form = QFormLayout(); form.setSpacing(10)
        self.name = QLineEdit(); self.name.setPlaceholderText(tr("My Application"))
        self.cmd  = QLineEdit(); self.cmd.setPlaceholderText("/usr/bin/app %f")
        self.icon = QLineEdit(); self.icon.setPlaceholderText("application-x-executable")
        form.addRow(tr("Name:"),  self.name)
        form.addRow(tr("Command:"), self.cmd)
        form.addRow(tr("Icon:"),   self.icon)
        self.add_body_layout(form)
        self.add_footer_buttons(ok=True, cancel=True, ok_label=tr("Create"))

    def data(self):
        return {'name': self.name.text().strip(),
                'exec': self.cmd.text().strip(),
                'icon': self.icon.text().strip()}


_SVG_MIMES = ["image/svg+xml", "image/svg+xml-compressed"]
_DOC_MIMES = ["application/pdf", "application/epub+zip", "image/vnd.djvu",
              "image/vnd.djvu+multipage", "application/postscript",
              "image/x-eps", "application/x-cbz", "application/x-cbr",
              "application/vnd.comicbook+zip", "application/vnd.comicbook-rar",
              "application/oxps", "application/vnd.ms-xpsdocument"]
_FOLLOW_VIEWER = "@image-viewer"   # sentinela: SVG abre con el visor de imágenes


class GeneralProgramsTab(QWidget):
    """Programas principales por categoría: navegador, correo, reproductores, terminal…"""
    changed = Signal()

    CATEGORIES = {
        tr("Web browser"):            ["text/html", "x-scheme-handler/http",
                                     "x-scheme-handler/https"],
        tr("Email client"):        ["x-scheme-handler/mailto", "message/rfc822"],
        tr("File manager"):["inode/directory"],
        tr("Text editor"):          ["text/plain"],
    }

    def __init__(self, edited_defaults: dict, parent=None):
        super().__init__(parent)
        self.edited_defaults = edited_defaults
        self.CATEGORIES = dict(GeneralProgramsTab.CATEGORIES)
        ad, dc = get_desktop_caches()
        db = QMimeDatabase()

        for cat in ['video', 'audio', 'image']:
            key = {"video": tr("Video player"),
                   "audio": tr("Music player"),
                   "image": tr("Image viewer")}[cat]
            # SVG y los formatos de documento tienen su propia sección.
            self.CATEGORIES[key] = [
                m.name() for m in db.allMimeTypes()
                if m.name().startswith(f"{cat}/")
                and m.name() not in _SVG_MIMES and m.name() not in _DOC_MIMES]

        self.combos: dict = {}
        form = QFormLayout(); form.setSpacing(12)

        # Filas de categoría
        for i, (cat, mimes) in enumerate(self.CATEGORIES.items()):
            # Apps que declaran soportar alguno de los tipos de la categoría (más las asociaciones añadidas en mimeapps.list).
            candidates: list[str] = []
            for m in mimes:
                for a in MimeAppsIO.apps_for(m, include_inherited=False):
                    if a not in candidates:
                        candidates.append(a)
            candidates.sort(key=lambda a: MimeAppsIO.desktop_info(ad.get(a, ''))[0].lower())
            current_default = next(
                (self.edited_defaults.get(m) or MimeAppsIO.get_default(m)
                 for m in mimes
                 if self.edited_defaults.get(m) or MimeAppsIO.get_default(m)),
                None)
            if current_default:
                current_default = current_default.split(';')[0].strip()
            combo = QComboBox()
            combo.setMaxVisibleItems(18)
            combo.addItem(tr("(no change)"), None)
            _populate_app_combo(combo, candidates, ad, select=current_default,
                                with_all=False)

            lbl = QLabel(f"<b>{cat}:</b>")
            form.addRow(lbl, combo)
            self.combos[cat] = (combo, mimes)
            combo.activated.connect(lambda _i, c=cat: self._on_category(c))

            if cat == tr("Image viewer"):
                self._viewer_combo = combo
                self._viewer_mimes = mimes
                self._add_svg_row(form, ad)

        self._add_doc_row(form, ad)

        # Terminal predeterminada
        self._term_combo = QComboBox()
        self._term_combo.addItem(tr("(no change)"), None)

        # Detectar terminales instaladas (XDG .desktop + PATH fallback)
        current_term = self._read_current_terminal()
        terminals = _detect_terminals()
        for cmd, name in terminals:
            self._term_combo.addItem(f"{name}  ({cmd})", cmd)
            if cmd == current_term or os.path.basename(current_term) == cmd:
                self._term_combo.setCurrentIndex(self._term_combo.count() - 1)

        if self._term_combo.count() == 1:
            # ninguna detectada — mostrar aviso
            no_term = QLabel(tr("No terminal emulators detected installed."))
            f = no_term.font(); f.setPointSize(f.pointSize() - 1); no_term.setFont(f)
            no_term.setEnabled(False)
            form.addRow(no_term)

        term_lbl = QLabel(f"<b>{tr('Default terminal')}:</b>")
        form.addRow(term_lbl, self._term_combo)

        self._term_combo.activated.connect(self._on_terminal)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        page = QWidget()
        scroll.setWidget(page)
        column = QWidget()
        column.setMaximumWidth(640)
        column.setLayout(form)
        centered = QHBoxLayout(page)
        centered.setContentsMargins(24, 20, 24, 24)
        centered.addStretch(1)
        centered.addWidget(column, 100, Qt.AlignmentFlag.AlignTop)
        centered.addStretch(1)

    def _on_category(self, cat: str):
        combo, mimes = self.combos[cat]
        app = combo.currentData()
        if not app:
            return
        for m in mimes:
            self.edited_defaults[m] = app
        if combo is self._viewer_combo and self._svg_combo.currentData() == _FOLLOW_VIEWER:
            for m in _SVG_MIMES:
                self.edited_defaults[m] = app
        self.changed.emit()

    def _on_terminal(self, _i: int):
        term = self._term_combo.currentData()
        if term:
            self._save_terminal(term)

    # Secciones de aplicación automática
    def _current_default(self, mimes: list[str]) -> str | None:
        for m in mimes:
            d = self.edited_defaults.get(m) or MimeAppsIO.get_default(m)
            if d:
                return d.split(';')[0].strip()
        return None

    def _viewer_app(self) -> str | None:
        """App elegida (o actual) del visor de imágenes."""
        return self._viewer_combo.currentData() or self._current_default(
            self._viewer_mimes[:1] or ["image/png"])

    def _add_svg_row(self, form: QFormLayout, ad: dict):
        """Rama «Imágenes SVG» bajo el visor de imágenes."""
        candidates = sorted(
            {a for m in _SVG_MIMES
             for a in MimeAppsIO.apps_for(m, include_inherited=False)},
            key=lambda a: MimeAppsIO.desktop_info(ad.get(a, ''))[0].lower())
        current = self._current_default(_SVG_MIMES)
        viewer = self._current_default(self._viewer_mimes[:1] or ["image/png"])
        self._svg_combo = QComboBox()
        self._svg_combo.setMaxVisibleItems(18)
        self._svg_combo.addItem(tr("(use image viewer)"), _FOLLOW_VIEWER)
        _populate_app_combo(self._svg_combo, candidates, ad, select=current,
                            with_all=True)
        if not current or current == viewer:
            self._svg_combo.setCurrentIndex(0)
        lbl = QLabel(f"&nbsp;&nbsp;&nbsp;└ <b>{tr('SVG images')}:</b>")
        form.addRow(lbl, self._svg_combo)
        self._svg_combo.activated.connect(self._on_svg_activated)

    def _add_doc_row(self, form: QFormLayout, ad: dict):
        candidates = sorted(
            {a for m in _DOC_MIMES
             for a in MimeAppsIO.apps_for(m, include_inherited=False)},
            key=lambda a: MimeAppsIO.desktop_info(ad.get(a, ''))[0].lower())
        self._doc_combo = QComboBox()
        self._doc_combo.setMaxVisibleItems(18)
        self._doc_combo.addItem(tr("(no change)"), None)
        _populate_app_combo(self._doc_combo, candidates, ad,
                            select=self._current_default(_DOC_MIMES),
                            with_all=False)
        form.addRow(QLabel(f"<b>{tr('Document viewer')}:</b>"), self._doc_combo)
        self._doc_combo.activated.connect(self._on_doc_activated)

    def _on_svg_activated(self, _i: int):
        app = self._svg_combo.currentData()
        if app == _FOLLOW_VIEWER:
            app = self._viewer_app()
        if app:
            self._apply_now(_SVG_MIMES, app)

    def _on_doc_activated(self, _i: int):
        app = self._doc_combo.currentData()
        if app:
            self._apply_now(_DOC_MIMES, app)

    def _apply_now(self, mimes: list[str], app: str) -> bool:
        """Escribe el predeterminado en mimeapps.list de inmediato."""
        path = MimeAppsIO.user_path()
        cur = MimeAppsIO.read(path)
        cur = {k: (dict(v) if isinstance(v, dict) else v) for k, v in cur.items()}
        new = {m: app for m in mimes}
        cur['defaults'].update(new)
        try:
            MimeAppsIO.write(path, cur['defaults'], cur['added'])
            MimeAppsIO.sync_overrides(new)
            refresh_mime_caches()
        except Exception as e:
            MsgBox.error(self, tr("Error saving"), str(e))
            return False
        for m in mimes:
            self.edited_defaults.pop(m, None)
        return True

    @staticmethod
    def _read_current_terminal() -> str:
        """Lee la terminal configurada en ~/.config/xdg-terminal o xdg-open."""
        cfg = os.path.expanduser("~/.config/xdg-terminals.list")
        if os.path.isfile(cfg):
            with open(cfg) as f:
                first = f.readline().strip()
                if first:
                    return first.split()[0]
        env = os.environ.get("TERMINAL", "")
        return os.path.basename(env) if env else ""

    def _save_terminal(self, cmd: str):
        """Guarda la terminal en ~/.config/xdg-terminals.list y en la variable TERMINAL."""
        cfg = os.path.expanduser("~/.config/xdg-terminals.list")
        os.makedirs(os.path.dirname(cfg), exist_ok=True)
        try:
            with open(cfg, 'w') as f:
                f.write(cmd + "\n")
        except Exception:
            pass
        # También intenta escribir en ~/.profile para la variable TERMINAL
        profile = os.path.expanduser("~/.profile")
        marker = "# kontrol-terminal"
        lines = []
        if os.path.isfile(profile):
            with open(profile) as f:
                lines = [l for l in f.readlines()
                         if marker not in l and "export TERMINAL=" not in l]
        lines.append(f'export TERMINAL="{cmd}"  {marker}\n')
        try:
            with open(profile, 'w') as f:
                f.writelines(lines)
        except Exception:
            pass


# Panel principal MIME
class MimePanel(QWidget):
    save_state_changed = Signal(bool)
    tab_changed = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.edited_defaults: dict = {}
        self.edited_added:    dict = {}
        self._save_needed = False

        page = QWidget()
        root = QHBoxLayout(page)
        root.setContentsMargins(8, 8, 8, 8)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Árbol izquierdo
        left = QWidget()
        ll = QVBoxLayout(left); ll.setContentsMargins(0, 0, 0, 0)
        search_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search extension"))
        self.search.textChanged.connect(self._on_search)
        clr = QToolButton()
        clr.setIcon(QApplication.style().standardIcon(
            QStyle.StandardPixmap.SP_LineEditClearButton))
        clr.clicked.connect(self.search.clear)
        search_row.addWidget(self.search); search_row.addWidget(clr)
        ll.addLayout(search_row)

        self.tree = QTreeView()
        self.tree_model = MimeTreeModel()
        self.proxy = QSortFilterProxyModel()
        self.proxy.setSourceModel(self.tree_model)
        self.proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.tree.setModel(self.proxy)
        self.tree.setHeaderHidden(True)
        ll.addWidget(self.tree)

        # Panel derecho
        right = QWidget()
        rl = QVBoxLayout(right)
        self.mime_lbl = QLabel(tr("Select MIME type"))
        self.mime_lbl.setObjectName("SectionTitle")
        rl.addWidget(self.mime_lbl)

        de = detect_desktop_environment()
        self.de_lbl = QLabel(tr("Detected desktop").format(de=de))
        self.de_lbl.setObjectName("InfoLabel")
        self.de_lbl.setEnabled(False)
        rl.addWidget(self.de_lbl)

        self.card = RowCard(hover=False)
        card_lay = self.card.layout()
        card_lay.setSpacing(16)
        self.app_icon = QLabel()
        self.app_icon.setFixedSize(64, 64)
        card_lay.addWidget(self.app_icon, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        self.app_name = QLabel()
        f = self.app_name.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() + 2)
        self.app_name.setFont(f)
        self.app_sub = QLabel()
        self.app_sub.setWordWrap(True)
        self.app_sub.setEnabled(False)
        col.addWidget(self.app_name)
        col.addWidget(self.app_sub)

        open_row = QHBoxLayout()
        open_row.addWidget(QLabel(tr("Open with:")))
        self.apps_combo = QComboBox()
        self.apps_combo.setIconSize(QSize(20, 20))
        self.apps_combo.setMaxVisibleItems(18)
        self.apps_combo.activated.connect(self._on_combo_activated)
        open_row.addWidget(self.apps_combo, 1)
        col.addLayout(open_row)

        btn_row = QHBoxLayout()
        browse = QPushButton(tr("Browse other application…"))
        browse.setObjectName("SecBtn")
        browse.clicked.connect(self.add_existing)
        create = QPushButton(tr("Create new application…"))
        create.setObjectName("SecBtn")
        create.clicked.connect(self.create_new)
        btn_row.addWidget(browse)
        btn_row.addWidget(create)
        btn_row.addStretch()
        col.addLayout(btn_row)
        card_lay.addLayout(col, 1)

        self.card.setVisible(False)
        rl.addWidget(self.card)
        rl.addStretch(1)

        splitter.addWidget(left); splitter.addWidget(right)
        splitter.setStretchFactor(0, 1); splitter.setStretchFactor(1, 2)
        root.addWidget(splitter)

        self._search_timer = QTimer(singleShot=True)
        self._search_timer.timeout.connect(self._do_search)

        self.tree.selectionModel().currentChanged.connect(self._on_mime_sel)

        self.general_tab = GeneralProgramsTab(self.edited_defaults, self)
        self.general_tab.changed.connect(self._defaults_changed)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self.general_tab, tr("Default Programs"))
        self.tabs.addTab(page, tr("General"))
        self.tabs.currentChanged.connect(self.tab_changed)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.tabs)

    def is_general_tab(self) -> bool:
        return self.tabs.currentIndex() == 1

    def _defaults_changed(self):
        self._save_needed = True
        self.save_state_changed.emit(True)
        cur = self.tree.currentIndex()
        if cur.isValid():
            self._on_mime_sel(cur, None)

    # helpers
    def _status(self, msg):
        w = self.window()
        if hasattr(w, 'statusBar'):
            w.statusBar().showMessage(msg)

    def current_mime(self) -> str | None:
        idx = self.tree.currentIndex()
        if not idx.isValid(): return None
        src  = self.proxy.mapToSource(idx)
        item = self.tree_model.itemFromIndex(src)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _on_search(self, text):
        self._search_timer.stop()
        if text.strip(): self._search_timer.start(400)

    def _do_search(self):
        text = self.search.text().strip().lstrip('.')
        if not text: return
        db   = self.tree_model.db
        mime = db.mimeTypeForFile(f"x.{text}").name()
        if mime == "application/octet-stream":
            self._status(ftr("No MIME type for .{text}", text=text)); return
        for r in range(self.tree_model.rowCount()):
            cat = self.tree_model.item(r)
            for sr in range(cat.rowCount()):
                sub = cat.child(sr)
                for mr in range(sub.rowCount()):
                    m = sub.child(mr)
                    if m.data(Qt.ItemDataRole.UserRole) == mime:
                        pi = self.proxy.mapFromSource(
                            self.tree_model.indexFromItem(m))
                        self.tree.setCurrentIndex(pi)
                        self.tree.scrollTo(pi)
                        p = pi.parent()
                        while p.isValid():
                            self.tree.expand(p); p = p.parent()
                        self._status(f".{text} → {mime}"); return
        self._status(tr("MIME not found").format(mime=mime))

    def _on_mime_sel(self, cur, _prev):
        if not cur.isValid(): return
        src  = self.proxy.mapToSource(cur)
        item = self.tree_model.itemFromIndex(src)
        mime = item.data(Qt.ItemDataRole.UserRole)
        sub  = item.data(Qt.ItemDataRole.UserRole + 3)
        if sub is not None or mime is None:
            self.mime_lbl.setText(tr("Select specific MIME"))
            self.card.setVisible(False)
            return

        self.mime_lbl.setText(ftr("Applications for: {mime}", mime=mime))
        apps    = MimeAppsIO.apps_for(mime, self.edited_added)
        default = self.edited_defaults.get(mime) or MimeAppsIO.get_default(mime)
        if default:
            default = default.split(';')[0].strip()
        ad, _   = get_desktop_caches()

        self.apps_combo.blockSignals(True)
        self.apps_combo.clear()
        _populate_app_combo(self.apps_combo, apps, ad, with_all=False)
        self.apps_combo.setCurrentIndex(self.apps_combo.findData(default))
        self.apps_combo.setEnabled(self.apps_combo.count() > 0)
        self.apps_combo.blockSignals(False)

        self._refresh_card()
        self.card.setVisible(True)
        self.save_state_changed.emit(self._save_needed)

    def _refresh_card(self):
        app = self.apps_combo.currentData()
        if not app:
            self.app_icon.clear()
            self.app_name.setText(tr("No application associated"))
            self.app_sub.setText("")
            return
        ad, _ = get_desktop_caches()
        name, _, icon_name, info = MimeAppsIO.desktop_info(ad.get(app, ''))
        icon = cached_icon(icon_name) if icon_name else None
        if icon is None or icon.isNull():
            icon = QIcon.fromTheme("application-x-executable")
        self.app_icon.setPixmap(icon.pixmap(QSize(64, 64)))
        self.app_name.setText(name)
        self.app_sub.setText(info.get('Comment', '') or info.get('Exec', ''))

    def _on_combo_activated(self, index: int):
        self._choose(self.apps_combo.itemData(index))

    def _choose(self, app):
        mime = self.current_mime()
        if not mime or not app: return
        self.edited_defaults[mime] = app
        # Si la app elegida no declara este tipo (viene de "todas las apps"), se registra también como asociación para…
        if app not in MimeAppsIO.apps_for(mime, self.edited_added):
            lst = self.edited_added.setdefault(mime, [])
            if app not in lst:
                lst.append(app)
        self._save_needed = True
        self._refresh_card()
        self.save_state_changed.emit(True)

    # acciones públicas
    def set_default(self):
        if not self.current_mime(): return
        app = self.apps_combo.currentData()
        if not app:
            MsgBox.warn(self, tr("No MIME selected"), tr("Select MIME first"))
            return
        self._choose(app)

    def add_existing(self):
        mime = self.current_mime()
        if not mime:
            MsgBox.warn(self, tr("No MIME selected"), tr("Select MIME first"))
            return
        dlg = AddExistingAppDlg(self)
        if dlg.exec() == 1 and dlg.selected:
            self.edited_added.setdefault(mime, [])
            if dlg.selected not in self.edited_added[mime]:
                self.edited_added[mime].append(dlg.selected)
                self._save_needed = True
                self._on_mime_sel(self.tree.currentIndex(), None)
                self.save_state_changed.emit(True)

    def create_new(self):
        mime = self.current_mime()
        if not mime:
            MsgBox.warn(self, tr("No MIME selected"), tr("Select MIME first"))
            return
        dlg = CreateAppDlg(self)
        if dlg.exec() != 1: return
        d = dlg.data()
        if not d['name'] or not d['exec']:
            MsgBox.warn(self, tr("Empty fields"),
                tr("Name and command are required.")); return
        user_dir = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.ApplicationsLocation)
        os.makedirs(user_dir, exist_ok=True)
        base = d['name'].replace(' ', '_') + '.desktop'
        path = os.path.join(user_dir, base)
        if os.path.exists(path):
            MsgBox.warn(self, tr("Already exists"),
                ftr("The file <b>{base}</b> already exists.", base=base)); return
        cfg = configparser.ConfigParser(interpolation=None)
        cfg['Desktop Entry'] = {
            'Name': d['name'], 'Exec': d['exec'],
            'Type': 'Application', 'MimeType': mime,
            'Icon': d['icon'], 'Categories': 'Utility;'}
        try:
            with open(path, 'w') as f:
                cfg.write(f)
        except Exception as e:
            MsgBox.error(self, tr("Error"), str(e)); return
        invalidate_desktop_cache()
        refresh_mime_caches()
        get_desktop_caches()
        self.edited_added.setdefault(mime, []).append(base)
        self._save_needed = True
        self._on_mime_sel(self.tree.currentIndex(), None)
        self.save_state_changed.emit(True)

    def save_changes(self):
        if not self.edited_defaults and not self.edited_added:
            MsgBox.info(self, tr("No changes"), tr("No pending changes."))
            return
        path    = MimeAppsIO.user_path()
        current = MimeAppsIO.read(path)
        current = {k: (dict(v) if isinstance(v, dict) else v) for k, v in current.items()}
        current['defaults'].update(self.edited_defaults)
        for mime, apps in self.edited_added.items():
            existing = current['added'].get(mime, [])
            current['added'][mime] = existing + [
                a for a in apps if a not in existing]
        try:
            MimeAppsIO.write(path, current['defaults'], current['added'])
            # kde-mimeapps.list, gnome-mimeapps.list… tienen prioridad: si ya definen estos tipos, hay que actualizarlos o…
            MimeAppsIO.sync_overrides(self.edited_defaults)
            refreshed = refresh_mime_caches()
            self.edited_defaults.clear()
            self.edited_added.clear()
            self._save_needed = False
            self.save_state_changed.emit(False)
            cur = self.tree.currentIndex()
            if cur.isValid():
                self._on_mime_sel(cur, None)
            extra = (f"\n\n{tr('Caches refreshed')}: {', '.join(refreshed)}"
                     if refreshed else "")
            MsgBox.info(self, tr("Saved"),
                ftr("Changes saved in:\n<b>{path}</b>{extra}", path=path, extra=extra))
        except Exception as e:
            MsgBox.error(self, tr("Error saving"), str(e))
