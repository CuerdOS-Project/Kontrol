#!/usr/bin/env python3
"""kontrol.py — Kontrol  (punto de entrada) Ejecutar:  python kontrol.py python kontrol.py --infocenter   (abre…"""
import argparse
import os
import socket
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QListWidget, QListWidgetItem,
    QStackedWidget, QSplitter, QToolBar, QToolButton, QMenu, QStyle,
    QDialog, QVBoxLayout, QHBoxLayout, QFrame, QComboBox, QLabel,
    QDialogButtonBox, QWidget, QMessageBox, QLineEdit, QPushButton,
)
from PySide6.QtCore import Qt, QSize, QTimer, QEvent, QThread
from PySide6.QtGui  import QAction, QIcon, QKeySequence, QPixmap, QPainter, QColor, QPalette

from core.catalog        import (
    SIDEBAR_SECTIONS, SIDEBAR_GROUPS, SIDEBAR_DESCRIPTIONS, SIDEBAR_TOOLBOX,
    SESSION_ONLY,
)
from core.common import get_desktop_caches
from core.dialogs  import BusyDialog
from core.translations import (
    tr, ftr, get_language, save_language,
    get_display_language, SUPPORTED_LANGS, AUTO,
    language_signals,
)
from core import engine

from panels.mime_panel      import MimePanel
from panels.qt_gtk_panel    import QtGtkPanel
from panels.portals_panel   import PortalsPanel
from panels.autostart_panel import AutostartPanel
from panels.services_panel  import ServicesPanel
from panels.users_panel     import UsersPanel
from panels.locale_panel    import LocalePanel
from panels.datetime_panel  import DateTimePanel
from panels.sysinfo_panel   import SysInfoPanel
from panels.repos_panel     import ReposPanel
from panels.limine_panel    import LiminePanel
from panels.kernels_panel   import KernelsPanel
from panels.firewall_panel  import FirewallPanel
from panels.appimage_panel  import AppImagePanel
from panels.storage_panel   import StoragePanel
from panels.network_panel   import NetworkPanel
from panels.logs_panel      import LogsPanel
from panels.wallpaper_panel import WallpaperPanel
from core import displays
from panels.displays_panel  import DisplaysPanel
from panels.disks_panel     import DisksPanel
from panels.activities_panel import ActivitiesPanel
from panels.drivers_panel import DriversPanel
from panels.user_panel      import UserPanel, account_kind, current_username, display_name
from panels.users_panel     import make_avatar_async
from core.icons             import themed_icon
from core.sidebar           import AccountHeader, NavDelegate, ROLE_ICON
from core.about             import AboutDialog
from core.app_info          import APP_ID, APP_NAME, APP_ORGANIZATION, APP_VERSION
from core.paths             import data_file
from core.theme             import scaled_font, muted_label
from core.widgets           import ElidedLabel
from core.theme import Frame


# Roles de datos del sidebar
_ROLE_IDX  = Qt.ItemDataRole.UserRole       # índice de panel (int)
_ROLE_KEY  = Qt.ItemDataRole.UserRole + 1   # clave de panel (str)
_ROLE_LKEY = Qt.ItemDataRole.UserRole + 2   # clave de traducción (str)
_ROLE_HDR  = Qt.ItemDataRole.UserRole + 3   # es cabecera (bool)
_ROLE_GKEY = Qt.ItemDataRole.UserRole + 4   # clave de grupo (str, solo separadores)

# Nombres de método que una sección puede exponer para agrupar varios cambios detrás del botón "Aplicar" global…
_APPLY_METHODS = ("save_changes", "save", "_apply_all_changes")


# Diálogo de selección de idioma

class _LangDialog(QDialog):
    """Selector de idioma. Al aceptar, guarda y reinicia el programa."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Select language"))
        self.setModal(True)
        self.setMinimumWidth(300)

        lay = QVBoxLayout(self)
        lay.setSpacing(12)
        lay.setContentsMargins(20, 20, 20, 20)

        lay.addWidget(QLabel(tr("Interface language:")))

        self._combo = QComboBox()
        self._combo.addItem(get_display_language(AUTO), AUTO)
        for code, name in SUPPORTED_LANGS.items():
            self._combo.addItem(name, code)

        current = get_language()
        idx = self._combo.findData(current)
        if idx < 0:
            idx = 0
        self._combo.setCurrentIndex(idx)
        self._prev = self._combo.currentData()

        lay.addWidget(self._combo)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok |
            QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._apply)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _apply(self):
        lang = self._combo.currentData()
        save_language(lang)
        if lang != self._prev:
            # Mostrar mensaje antes de reiniciar
            from PySide6.QtWidgets import QMessageBox
            lang_name = SUPPORTED_LANGS.get(lang, lang) if lang != AUTO \
                        else get_display_language(AUTO)
            msg = QMessageBox(self)
            msg.setWindowTitle(tr("Language..."))
            msg.setIcon(QMessageBox.Icon.Information)
            msg.setText(
                f"<b>{tr('Language applied')}</b><br><br>"
                f"{lang_name}<br><br>"
                f"{tr('The program will restart now.')}"
            )
            msg.setStandardButtons(QMessageBox.StandardButton.Ok)
            msg.exec()
            self.accept()
            QApplication.quit()
            os.execv(sys.executable, [sys.executable] + sys.argv)
        else:
            self.accept()


def _load_app_icon() -> QIcon:
    """Icono de la app con una carga robusta para que aparezca en TODOS los WM/DE, no solo en los que traen un tema…"""
    icon = QIcon.fromTheme(APP_ID)
    if not icon.isNull():
        return icon
    svg_path = data_file("kontrol.svg")
    return QIcon(svg_path) if svg_path else icon


# Notas de dependencias (yur-kontrol)

def _quit_shortcut() -> QKeySequence:
    # Algunos temas de plataforma no definen StandardKey.Quit.
    seq = QKeySequence(QKeySequence.StandardKey.Quit)
    return seq if not seq.isEmpty() else QKeySequence("Ctrl+Q")


def _apply_tooltip() -> str:
    hint = QKeySequence(QKeySequence.StandardKey.Save).toString(
        QKeySequence.SequenceFormat.NativeText)
    return f"{tr('Apply')} ({hint})"


def _missing_row(m: "engine.Missing") -> QWidget:
    row = QFrame()
    v = QVBoxLayout(row)
    v.setContentsMargins(0, 2, 0, 2)
    v.setSpacing(0)

    head = QFrame()
    lay = QHBoxLayout(head)
    lay.setContentsMargins(0, 0, 0, 0)
    tag = "!" if m.rule.required else "·"
    text = m.dep.label
    if m.detail:
        text += f"  ({m.detail})"
    lbl = QLabel(f"{tag}  {text}")
    lbl.setWordWrap(True)
    lay.addWidget(lbl, 1)
    if m.dep.pkg_void:
        lay.addWidget(muted_label(m.dep.pkg_void))
    v.addWidget(head)

    # Qué función concreta se pierde (para las opcionales) o para qué sirve la dependencia (para las obligatorias)…
    note = m.rule.impact if not m.rule.required else m.dep.purpose
    if note:
        note_lbl = muted_label(tr(note))
        note_lbl.setIndent(note_lbl.fontMetrics().horizontalAdvance("    "))
        v.addWidget(note_lbl)
    return row


def _blocked_panel_widget(window: "MainWindow", status: "engine.PanelDeps") -> QWidget:
    """Sección bloqueada: nada de lo suyo puede funcionar sin esto."""
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(24, 24, 24, 24)
    lay.setSpacing(10)

    icon_lbl = QLabel()
    warn = QIcon.fromTheme(
        "dialog-warning",
        window.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning))
    icon_lbl.setPixmap(warn.pixmap(QSize(48, 48), window.devicePixelRatioF()))
    lay.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignLeft)

    title = QLabel(tr("Section blocked"))
    title.setFont(scaled_font(title.font(), bold=True))
    title.setWordWrap(True)
    lay.addWidget(title)

    sub = QLabel(tr("Missing dependencies") + ":")
    lay.addWidget(sub)
    for m in status.missing_required:
        lay.addWidget(_missing_row(m))

    all_missing = status.missing_required
    cmd = engine.install_command(all_missing)
    if cmd and engine.can_install(all_missing):
        btn = QPushButton(tr("Install now"))
        btn.clicked.connect(lambda: window._install_missing(all_missing))
        lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignLeft)
    elif cmd:
        note = QLabel(tr("Cannot auto-install") + f"\n\n  {cmd}")
        note.setWordWrap(True)
        note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(note)

    lay.addStretch()
    return w


def _degraded_banner(status: "engine.PanelDeps") -> QWidget:
    """Sección utilizable, pero con una nota de qué función concreta no funcionará hasta instalar la dependencia que falta."""
    banner = Frame()
    banner.setFrameShape(QFrame.Shape.StyledPanel)
    lay = QVBoxLayout(banner)
    lay.setContentsMargins(10, 6, 10, 6)
    lay.setSpacing(2)
    head = QLabel(tr("Section degraded"))
    head.setFont(scaled_font(head.font(), bold=True))
    lay.addWidget(head)
    for m in status.missing_optional:
        lay.addWidget(_missing_row(m))
    return banner


class _Toast(QLabel):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setContentsMargins(18, 8, 18, 8)
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self.hide)
        parent.installEventFilter(self)
        self.hide()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal.color(QPalette.ColorRole.WindowText))
        p.drawRoundedRect(self.rect(), self.height() / 2, self.height() / 2)
        p.setPen(pal.color(QPalette.ColorRole.Window))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())
        p.end()

    def showMessage(self, text: str, timeout: int = 3500) -> None:
        if not text:
            return
        self.setText(text)
        self.setMaximumWidth(max(200, self.parentWidget().width() - 48))
        self.adjustSize()
        self._place()
        self.show()
        self.raise_()
        self._timer.start(timeout)

    def clearMessage(self) -> None:
        self.hide()

    def _place(self) -> None:
        p = self.parentWidget()
        self.move((p.width() - self.width()) // 2, p.height() - self.height() - 24)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize and self.isVisible():
            self._place()
        return False


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self._themed_ready = False
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(_load_app_icon())
        self.resize(1100, 720)
        self.setMinimumSize(720, 480)

        get_desktop_caches()

        self._quit_act  = QAction(tr("Quit app"), self,
                                shortcut=_quit_shortcut())
        self._quit_act.triggered.connect(self.close)
        self._lang_act  = QAction(tr("Language..."), self)
        self._lang_act.triggered.connect(self._change_language)
        self._about_act = QAction(tr("About\u2026 menu"), self)
        self._about_act.triggered.connect(self._about)
        self.addAction(self._quit_act)

        self._menu = QMenu(self)
        self._menu.addAction(self._lang_act)
        self._menu.addAction(self._about_act)
        self._menu.addSeparator()
        self._menu.addAction(self._quit_act)

        # Barras de acciones por sección (viven en la cabecera)
        sp = QStyle.StandardPixmap
        style = self.style()
        self.mime_bar = QToolBar()
        self.mime_bar.setMovable(False)
        self.mime_bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.mime_bar.setVisible(False)

        self._act_setdef = QAction(
            style.standardIcon(sp.SP_DialogApplyButton),
            tr("Set as default"), self)
        self._act_setdef.setEnabled(False)
        self.mime_bar.addAction(self._act_setdef)

        self.users_bar = QToolBar()
        self.users_bar.setMovable(False)
        self.users_bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.users_bar.setVisible(False)

        self._act_add_user = QAction(QIcon.fromTheme("list-add"), tr("Add user"), self)
        self._act_root_perms = QAction(
            QIcon.fromTheme("security-high"), tr("Root / primary permissions\u2026"), self)
        self._act_change_photo = QAction(
            QIcon.fromTheme("image-x-generic"), tr("Change profile photo"), self)
        self.users_bar.addAction(self._act_add_user)
        self.users_bar.addAction(self._act_root_perms)
        self.users_bar.addAction(self._act_change_photo)

        # Barra lateral
        sidebar_pane = QWidget()
        sidebar_pane.setObjectName("NavigationPane")
        sidebar_pane.setBackgroundRole(QPalette.ColorRole.Base)
        sidebar_pane.setAutoFillBackground(True)
        sidebar_pane.setMinimumWidth(230)
        sidebar_pane.setMaximumWidth(330)
        sb_lay = QVBoxLayout(sidebar_pane)
        sb_lay.setContentsMargins(0, 0, 0, 8)
        sb_lay.setSpacing(8)

        self.search_bar = QLineEdit()
        self.search_bar.setObjectName("SettingsSearch")
        self.search_bar.setPlaceholderText(tr("Search settings"))
        self.search_bar.setClearButtonEnabled(True)
        self.menu_btn = QToolButton()
        self.menu_btn.setAutoRaise(True)
        self.menu_btn.setIconSize(QSize(20, 20))
        self.menu_btn.setToolTip(tr("Menu"))
        self.menu_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_btn.setMenu(self._menu)
        self._refresh_menu_icon()
        top = QHBoxLayout()
        top.setContentsMargins(12, 10, 10, 0)
        top.setSpacing(6)
        top.addWidget(self.search_bar, 1)
        top.addWidget(self.menu_btn)
        sb_lay.addLayout(top)

        self.account = AccountHeader()
        self.account.clicked.connect(lambda: self._navigate_to_key("USUARIO"))
        sb_lay.addWidget(self.account)
        self._refresh_account()

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("SettingsNav")
        self.sidebar.setIconSize(QSize(28, 28))
        self.sidebar.setFrameShape(QListWidget.Shape.NoFrame)
        self.sidebar.setBackgroundRole(QPalette.ColorRole.Base)
        self.sidebar.setItemDelegate(NavDelegate(self.sidebar))
        self.sidebar.setMouseTracking(True)
        sb_lay.addWidget(self.sidebar, 1)

        self._key_to_idx = {key: idx for idx, (key, _) in enumerate(SIDEBAR_SECTIONS)}
        self._key_to_list_row: dict[str, int] = {}
        self._header_children: dict[int, list[int]] = {}
        self._current_key = ""

        for group_label_key, keys in SIDEBAR_GROUPS:
            hdr = QListWidgetItem("")
            hdr.setData(_ROLE_HDR,  True)
            hdr.setData(_ROLE_GKEY, group_label_key)
            hdr.setFlags(Qt.ItemFlag.NoItemFlags)
            self.sidebar.addItem(hdr)
            hdr_row = self.sidebar.count() - 1
            self._header_children[hdr_row] = []

            for key in keys:
                if key in SESSION_ONLY and not engine.section_available(key):
                    continue        # sección de otra sesión (Sway / LXQt)
                idx = self._key_to_idx[key]
                label_key = SIDEBAR_SECTIONS[idx][1]
                item = QListWidgetItem(tr(label_key))
                item.setData(_ROLE_IDX,  idx)
                item.setData(_ROLE_KEY,  key)
                item.setData(_ROLE_LKEY, label_key)
                item.setData(_ROLE_HDR,  False)
                item.setData(ROLE_ICON, key)
                self.sidebar.addItem(item)
                panel_row = self.sidebar.count() - 1
                self._key_to_list_row[key] = panel_row
                self._header_children[hdr_row].append(panel_row)

        # Inicio y paneles (carga diferida)
        self.stack = QStackedWidget()

        _panel_classes = [
            MimePanel, QtGtkPanel, PortalsPanel, AutostartPanel,
            ServicesPanel, UsersPanel, LocalePanel, DateTimePanel, SysInfoPanel,
            ReposPanel, LiminePanel, KernelsPanel, FirewallPanel, AppImagePanel,
            StoragePanel, NetworkPanel, LogsPanel, WallpaperPanel, DisplaysPanel, DisksPanel,
            ActivitiesPanel, DriversPanel, UserPanel,
        ]
        self._panel_classes  = _panel_classes
        self._panel_cache:   dict[int, QWidget] = {}
        self._real_panel:    dict[int, QWidget | None] = {}
        self._panel_status:  dict[int, "engine.PanelDeps"] = {}

        for _ in _panel_classes:
            self.stack.addWidget(QWidget())

        # Panel de contenido: cabecera + página
        content = QWidget()
        content.setObjectName("ContentPane")
        c_lay = QVBoxLayout(content)
        c_lay.setContentsMargins(0, 0, 0, 0)
        c_lay.setSpacing(0)

        header = QWidget()
        header.setObjectName("PageHeader")
        header.setFixedHeight(64)
        h_lay = QHBoxLayout(header)
        h_lay.setContentsMargins(20, 0, 16, 0)
        h_lay.setSpacing(8)

        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addStretch()
        self.page_title = QLabel(tr("Select a section"))
        pf = self.page_title.font()
        pf.setBold(True)
        pf.setPointSizeF(pf.pointSizeF() + 2)
        self.page_title.setFont(pf)
        self.desc_label = ElidedLabel("")
        self.desc_label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        sf = self.desc_label.font()
        sf.setPointSizeF(max(7.0, sf.pointSizeF() - 1))
        self.desc_label.setFont(sf)
        titles.addWidget(self.page_title)
        titles.addWidget(self.desc_label)
        titles.addStretch()
        h_lay.addLayout(titles, 1)
        h_lay.addWidget(self.mime_bar)
        h_lay.addWidget(self.users_bar)

        # Acciones que cada panel aporta vía header_actions(), solo icono.
        self.panel_bar = QToolBar()
        self.panel_bar.setMovable(False)
        self.panel_bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.panel_bar.setVisible(False)
        h_lay.addWidget(self.panel_bar)

        self.apply_btn = QToolButton()
        self.apply_btn.setIcon(QIcon.fromTheme(
            "document-save", style.standardIcon(sp.SP_DialogSaveButton)))
        self.apply_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.apply_btn.setAutoRaise(True)
        self.apply_btn.setToolTip(_apply_tooltip())
        self.apply_btn.setShortcut(QKeySequence.StandardKey.Save)
        self.apply_btn.clicked.connect(self._apply_current)
        h_lay.addWidget(self.apply_btn)
        c_lay.addWidget(header)

        line = Frame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        c_lay.addWidget(line)
        c_lay.addWidget(self.stack, 1)

        self._toast = _Toast(content)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(sidebar_pane)
        self.splitter.addWidget(content)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([280, 820])
        self.splitter.setHandleWidth(1)
        self.splitter.setChildrenCollapsible(False)
        self.setCentralWidget(self.splitter)

        # Conexiones
        self.sidebar.currentRowChanged.connect(self._on_section)
        self.search_bar.textChanged.connect(self._filter_sidebar)

        self._ensure_panel(0)
        mime = self._real_panel[0]
        mime.tab_changed.connect(lambda _i: self._sync_mime_bar())
        self._act_setdef.triggered.connect(mime.set_default)
        mime.tree.selectionModel().currentChanged.connect(
            lambda c, _: self._act_setdef.setEnabled(
                mime.current_mime() is not None))
        mime.save_state_changed.connect(
            lambda dirty: self.apply_btn.setEnabled(dirty)
            if self.stack.currentIndex() == self._panel_stack_index(0) else None)

        self._act_add_user.triggered.connect(
            lambda: self._real_panel.get(5) and self._real_panel[5]._create_user())
        self._act_root_perms.triggered.connect(
            lambda: self._real_panel.get(5) and self._real_panel[5]._root_perms())
        self._act_change_photo.triggered.connect(
            lambda: self._real_panel.get(5) and self._real_panel[5].change_selected_photo())

        language_signals.language_changed.connect(self.retranslate_ui)

        self._themed_ready = True
        self._navigate_to_key(SIDEBAR_GROUPS[0][1][0])

    def changeEvent(self, event):
        if (event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange)
                and self._themed_ready):
            self._refresh_themed_assets()
        super().changeEvent(event)

    def _refresh_themed_assets(self) -> None:
        self._refresh_menu_icon()

    def _refresh_menu_icon(self) -> None:
        color = self.palette().color(QPalette.ColorRole.WindowText)
        self.menu_btn.setIcon(themed_icon("MENU", color, 20))

    @staticmethod
    def _panel_stack_index(idx: int) -> int:
        return idx

    def _refresh_account(self) -> None:
        user = current_username()
        self.account.set_account(display_name(user), account_kind(user))
        make_avatar_async(user, 40, lambda _u, _s, pm: self.account.set_avatar(pm))

    def _navigate_to_key(self, key: str) -> None:
        self.search_bar.clear()
        self._filter_sidebar("")
        if key == "USUARIO":
            self._open_panel(key)
            return
        row = self._key_to_list_row.get(key)
        if row is not None:
            self.sidebar.setCurrentRow(row)

    def closeEvent(self, event) -> None:
        """Espera a los hilos de fondo antes de cerrar: destruir un QThread en marcha ('Destroyed while thread is still…"""
        for thread in self.findChildren(QThread):
            if thread.isRunning():
                thread.requestInterruption()
                thread.quit()
                thread.wait(1500)
        super().closeEvent(event)

    def statusBar(self):
        return self._toast

    def _ensure_panel(self, idx: int) -> QWidget:
        """Crea el panel idx si no existe aún, lo inserta en el stack y lo retorna."""
        if idx in self._panel_cache:
            return self._panel_cache[idx]

        key = SIDEBAR_SECTIONS[idx][0]
        status = engine.check_panel(key)
        self._panel_status[idx] = status

        if status.blocked:
            panel = _blocked_panel_widget(self, status)
            self._real_panel[idx] = None
        else:
            try:
                real = self._panel_classes[idx]()
            except Exception as e:
                import traceback
                traceback.print_exc()
                real = QWidget()
                pl = QVBoxLayout(real)
                err = QLabel(
                    f"{tr('Error')}\n\n{e}\n\n"
                    f"{tr('Check the terminal output for details.')}")
                err.setWordWrap(True)
                pl.addWidget(err)
                pl.addStretch()
            self._real_panel[idx] = real
            if isinstance(real, UserPanel):
                real.navigate.connect(self._navigate_to_key)
                real.account_changed.connect(self._refresh_account)
            if status.degraded:
                panel = QWidget()
                wl = QVBoxLayout(panel)
                wl.setContentsMargins(0, 0, 0, 0)
                wl.setSpacing(0)
                wl.addWidget(_degraded_banner(status))
                wl.addWidget(real, 1)
            else:
                panel = real

        self._panel_cache[idx] = panel
        stack_idx = self._panel_stack_index(idx)
        old = self.stack.widget(stack_idx)
        self.stack.insertWidget(stack_idx, panel)
        self.stack.removeWidget(old)
        old.deleteLater()
        return panel

    def _install_missing(self, missing) -> None:
        """Instala lo que falte (vía el motor) y, si funciona, reconstruye la sección para que aparezca ya utilizable."""
        self.statusBar().showMessage(tr("Applying changes…"))
        busy = BusyDialog(tr("Installing dependencies…"), self)
        busy.show_and_pump()
        try:
            engine.install_missing(missing)
        except Exception as e:
            QMessageBox.critical(self, tr("Error"), str(e))
            return
        finally:
            busy.close()
        row = self.sidebar.currentRow()
        item = self.sidebar.item(row)
        if item is None:
            return
        idx = item.data(_ROLE_IDX)
        old = self._panel_cache.pop(idx, None)
        self._real_panel.pop(idx, None)
        self._panel_status.pop(idx, None)
        if old is not None:
            self.stack.insertWidget(self._panel_stack_index(idx), QWidget())
            self.stack.removeWidget(old)
            old.deleteLater()
        self._ensure_panel(idx)
        self.stack.setCurrentIndex(self._panel_stack_index(idx))
        self._sync_panel_bar(idx)
        self._sync_apply_button(idx)

    def _on_section(self, row: int):
        item = self.sidebar.item(row)
        if item is None or item.data(_ROLE_HDR):
            return
        self._open_panel(item.data(_ROLE_KEY))

    def _open_panel(self, key: str) -> None:
        """Muestra la sección `key`, tenga o no fila propia en la barra lateral."""
        self.account.set_selected(key == "USUARIO")
        if key not in self._key_to_list_row:
            self.sidebar.blockSignals(True)
            self.sidebar.setCurrentRow(-1)
            self.sidebar.blockSignals(False)
        panel_idx = self._key_to_idx[key]
        label_key = SIDEBAR_SECTIONS[panel_idx][1]
        self._ensure_panel(panel_idx)
        self.stack.setCurrentIndex(self._panel_stack_index(panel_idx))
        show_toolbox = key in SIDEBAR_TOOLBOX and not self._panel_status[panel_idx].blocked
        self.users_bar.setVisible(key == "USUARIOS" and show_toolbox)
        self.page_title.setText(tr(label_key))
        self.desc_label.setText(tr(SIDEBAR_DESCRIPTIONS.get(key, "")))
        self._sync_panel_bar(panel_idx)
        self._sync_apply_button(panel_idx)
        self._current_key = key
        self._sync_mime_bar()

    def _sync_mime_bar(self) -> None:
        mime = self._real_panel.get(0)
        self.mime_bar.setVisible(
            self._current_key == "MIME" and mime is not None and mime.is_general_tab())

    def _sync_panel_bar(self, panel_idx: int | None) -> None:
        self.panel_bar.clear()
        real = self._real_panel.get(panel_idx) if panel_idx is not None else None
        fn = getattr(real, "header_actions", None)
        actions = fn() if callable(fn) else []
        for act in actions:
            self.panel_bar.addAction(act)
        self.panel_bar.setVisible(bool(actions))

    def _sync_apply_button(self, panel_idx: int) -> None:
        """El botón "Aplicar" global solo tiene sentido en secciones que agrupan varios cambios detrás de un…"""
        status = self._panel_status.get(panel_idx)
        real = self._real_panel.get(panel_idx)
        fn = None
        if real is not None and not (status is not None and status.blocked):
            for name in _APPLY_METHODS:
                cand = getattr(real, name, None)
                if callable(cand):
                    fn = cand
                    break
        self.apply_btn.setVisible(fn is not None)
        if fn is not None:
            pending = getattr(real, "has_pending_changes", None)
            self.apply_btn.setEnabled(pending() if callable(pending) else True)

    def _apply_current(self) -> None:
        """Botón "Aplicar" global del boceto: solo está visible cuando la sección actual sí agrupa cambios detrás de un…"""
        idx = self.stack.currentIndex()
        status = self._panel_status.get(idx)
        if status is not None and status.blocked:
            return
        real = self._real_panel.get(idx)
        if real is None:
            return
        for name in _APPLY_METHODS:
            fn = getattr(real, name, None)
            if callable(fn):
                fn()
                return

    def _filter_sidebar(self, text: str):
        query = text.strip().lower()
        for spacer_row, child_rows in self._header_children.items():
            any_match = False
            for child_row in child_rows:
                item = self.sidebar.item(child_row)
                key = item.data(_ROLE_KEY) or ""
                description = tr(SIDEBAR_DESCRIPTIONS.get(key, "")).lower()
                match = not query or query in item.text().lower() or query in description or query in key.lower()
                item.setHidden(not match)
                any_match = any_match or match
            self.sidebar.item(spacer_row).setHidden(not any_match)

    def retranslate_ui(self, _lang: str = ""):
        self._quit_act.setText(tr("Quit app"))
        self._lang_act.setText(tr("Language..."))
        self._about_act.setText(tr("About\u2026 menu"))

        self._act_setdef.setText(tr("Set as default"))
        self._act_add_user.setText(tr("Add user"))
        self._act_root_perms.setText(tr("Root / primary permissions\u2026"))
        self._act_change_photo.setText(tr("Change profile photo"))

        self.apply_btn.setToolTip(_apply_tooltip())
        if self._current_key:
            self.page_title.setText(tr(SIDEBAR_SECTIONS[self._key_to_idx[self._current_key]][1]))
            self.desc_label.setText(tr(SIDEBAR_DESCRIPTIONS.get(self._current_key, "")))
        self._refresh_account()

        for i in range(self.sidebar.count()):
            item = self.sidebar.item(i)
            if item and not item.data(_ROLE_HDR):
                item.setText(tr(item.data(_ROLE_LKEY)))
        self.search_bar.setPlaceholderText(tr("Search settings"))

    def _change_language(self):
        _LangDialog(self).exec()

    def _about(self):
        AboutDialog(self).exec()


def main() -> None:
    """Punto de entrada: diagnósticos CLI, instancia única y ventana principal."""

    # Estado del Área de Recursos para K-Hello: imprime "yes" o "no", sin GUI ni lock
    if "--resources-status" in sys.argv[1:]:
        from panels import activities_panel
        try:
            attention = activities_panel.needs_attention(activities_panel.scan())
        except Exception:
            attention = False
        print("yes" if attention else "no")
        sys.exit(0)

    # Diagnóstico de autenticación (no abre la GUI ni usa el lock)
    if ("--check-auth" in sys.argv[1:] or "--check-system" in sys.argv[1:]
            or "--check-deps" in sys.argv[1:]):
        from core.engine import diagnose_polkit, diagnose_system
        if "--check-deps" in sys.argv[1:]:
            print(engine.format_report())
            sys.exit(0)
        if "--check-system" in sys.argv[1:]:
            print(diagnose_system() + "\n")
        print(diagnose_polkit())
        sys.exit(0)

    # Instancia única
    _lock_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        _lock_sock.bind(f"\0{APP_ID}-{os.getuid()}")  # socket abstracto
    except OSError:
        # Ya hay una instancia corriendo — mostrar mensaje y salir
        _app_tmp = QApplication(sys.argv)
        _app_tmp.setWindowIcon(_load_app_icon())
        QMessageBox.information(
            None,
            APP_NAME,
            ftr("{name} is already running.", name=APP_NAME),
        )
        sys.exit(0)

    # Argumentos de línea de comandos
    parser = argparse.ArgumentParser(
        prog="kontrol",
        description=f"{APP_NAME} — {tr('App description')}",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{APP_NAME} {APP_VERSION}",
    )
    parser.add_argument(
        "--infocenter",
        action="store_true",
        help="Open directly on the System Info section",
    )
    parser.add_argument(
        "--activities", "--resources",
        dest="activities",
        nargs="?",
        const="",
        metavar="RESOURCE",
        help="Open the Resources Area for CuerdOS, optionally on one resource (e.g. printing)",
    )
    parser.add_argument(
        "--datetime",
        action="store_true",
        help="Open directly on the Date & Time section",
    )
    parser.add_argument(
        "--resources-status",
        action="store_true",
        help="Print 'yes' if the Resources Area needs attention, otherwise 'no'",
    )
    parser.add_argument(
        "--check-auth",
        action="store_true",
        help="Diagnose why the password dialog does not appear (polkit)",
    )
    parser.add_argument(
        "--check-system",
        action="store_true",
        help="Diagnose distro/init detection and the tools each panel needs",
    )
    parser.add_argument(
        "--check-deps",
        action="store_true",
        help="Engine report: which sections are blocked or limited, and why",
    )
    parser.add_argument(
        "--debug-hang",
        action="store_true",
        help="Dump the Python traceback every 6 s to locate UI freezes",
    )
    args, qt_args = parser.parse_known_args()
    if args.debug_hang:
        import faulthandler
        faulthandler.dump_traceback_later(6, repeat=True)

    app = QApplication([sys.argv[0]] + qt_args)
    # Sin hoja de estilo ni paleta propias: Qt hereda la apariencia activa del escritorio (por ejemplo, Breeze o qt6ct).
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName(APP_ID)
    app.setOrganizationName(APP_ORGANIZATION)
    app.setApplicationVersion(APP_VERSION)
    app.setWindowIcon(_load_app_icon())

    displays.clean_legacy()
    window = MainWindow()

    # Si se pasó --infocenter, saltar directo a esa sección
    if args.infocenter:
        sysinfo_row = window._key_to_list_row.get("SYSINFO")
        if sysinfo_row is not None:
            window.sidebar.setCurrentRow(sysinfo_row)

    # Si se pasó --activities, saltar directo al Área de Recursos para CuerdOS
    if args.activities is not None:
        from panels import activities_panel
        activities_panel.FOCUS_KEY = args.activities
        target = next((a.group for a in activities_panel.ACTIVITIES if a.key == args.activities), "")
        act_row = window._key_to_list_row.get("DRIVERS" if target == "drivers" else "ACTIVIDADES")
        if act_row is not None:
            window.sidebar.setCurrentRow(act_row)

    if args.datetime:
        dt_row = window._key_to_list_row.get("DATETIME")
        if dt_row is not None:
            window.sidebar.setCurrentRow(dt_row)

    window.show()
    ret = app.exec()

    # Liberar el lock al salir
    try:
        _lock_sock.close()
    except Exception:
        pass

    sys.exit(ret)


if __name__ == "__main__":
    main()
