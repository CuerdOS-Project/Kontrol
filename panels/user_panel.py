"""panels/user_panel.py — Ajustes de la cuenta del usuario actual."""
import os
import pwd

from PySide6.QtCore import QLocale, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QDesktopServices, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from core import engine
from core.catalog import SIDEBAR_SECTIONS
from core.common import get_available_shells, get_user_groups, is_admin
from core.dialogs import MsgBox
from core.engine import run_privileged, run_privileged_stdin
from core.settings_list import PageHero, SettingsGroup, SettingsRow
from core.theme import muted_label
from core.translations import tr
from core.widgets import report_privileged_error
from panels.users_panel import (
    _GECOSDlg, _PasswordDlg, _ShellDlg, _find_tool, _save_profile_photo,
    invalidate_avatar, make_avatar_async,
)

PERSONAL_SECTIONS = ("QT_GTK", "WALLPAPER", "MIME", "INICIO", "LOCALE")
_HERO_AVATAR = 96


def current_username() -> str:
    return pwd.getpwuid(os.getuid()).pw_name


def display_name(username: str) -> str:
    try:
        full = pwd.getpwnam(username).pw_gecos.split(",")[0].strip()
    except KeyError:
        full = ""
    return full or username


def account_kind(username: str) -> str:
    return tr("Administrator") if is_admin(username) else tr("Local account")


def current_lang_code() -> str:
    """LANG efectivo del usuario (sin lanzar procesos): ~/.config/locale.conf, /etc/locale.conf o el entorno."""
    for path in (os.path.expanduser("~/.config/locale.conf"), "/etc/locale.conf"):
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line.startswith("LANG="):
                        return line.split("=", 1)[1].strip().strip('"')
        except OSError:
            continue
    return os.environ.get("LANG", "")


def language_and_country(code: str) -> tuple[str, str]:
    """('Español', 'Honduras') a partir de es_HN.UTF-8; cadenas vacías si no se reconoce."""
    base = code.split(".", 1)[0].split("@", 1)[0]
    if not base or base in ("C", "POSIX"):
        return "", ""
    loc = QLocale(base)
    if loc.language() == QLocale.Language.C:
        return "", ""
    lang = loc.nativeLanguageName()
    country = loc.nativeTerritoryName() if "_" in base else ""
    return lang[:1].upper() + lang[1:], country


class _Shield(QWidget):
    """Escudo con marca de verificación, dibujado a mano (nítido a cualquier escala)."""

    def __init__(self, size: int = 64, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setAccessibleName(tr("Protected by CuerdCare+"))

    def paintEvent(self, _event) -> None:
        w, h = self.width(), self.height()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.moveTo(w * 0.5, h * 0.06)
        path.cubicTo(w * 0.68, h * 0.18, w * 0.82, h * 0.2, w * 0.9, h * 0.2)
        path.cubicTo(w * 0.9, h * 0.62, w * 0.74, h * 0.84, w * 0.5, h * 0.95)
        path.cubicTo(w * 0.26, h * 0.84, w * 0.1, h * 0.62, w * 0.1, h * 0.2)
        path.cubicTo(w * 0.18, h * 0.2, w * 0.32, h * 0.18, w * 0.5, h * 0.06)
        grad = QLinearGradient(0, 0, 0, h)
        grad.setColorAt(0, QColor("#ffffff"))
        grad.setColorAt(1, QColor("#b8f2e6"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawPath(path)
        pen = QPen(QColor("#0b4f49"), max(3.0, w * 0.075))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        tick = QPainterPath()
        tick.moveTo(w * 0.31, h * 0.5)
        tick.lineTo(w * 0.45, h * 0.64)
        tick.lineTo(w * 0.7, h * 0.36)
        p.drawPath(tick)


class CuerdCareCard(QFrame):
    """Tarjeta «Protegido por CuerdCare+»."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("cuerdcareCard")
        # Texto blanco sobre verde azulado oscuro: contraste > 7:1.
        self.setStyleSheet(
            "#cuerdcareCard { border-radius: 16px;"
            " background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0b4f49, stop:1 #137a6e); }"
            "#cuerdcareCard QLabel { color: #ffffff; background: transparent; }"
            "#cuerdcareCard #cc_chip { background: rgba(255,255,255,0.16); border-radius: 8px;"
            " padding: 4px 10px; font-family: monospace; }"
            "#cuerdcareCard QPushButton { color: #ffffff; background: rgba(255,255,255,0.18);"
            " border: 1px solid rgba(255,255,255,0.7); border-radius: 8px; padding: 6px 14px; }"
            "#cuerdcareCard QPushButton:hover, #cuerdcareCard QPushButton:focus {"
            " background: rgba(255,255,255,0.32); border: 2px solid #ffffff; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(20, 18, 20, 18)
        row.setSpacing(16)
        row.addWidget(_Shield(64), 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(4)
        title = QLabel(tr("Protected by CuerdCare+"))
        f = title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.35)
        title.setFont(f)
        title.setAccessibleName(tr("Protected by CuerdCare+"))
        sub = QLabel(tr("This computer is covered by CuerdCare+."))
        sub.setWordWrap(True)
        col.addWidget(title)
        col.addWidget(sub)
        row.addLayout(col, 1)


class UserPanel(QWidget):
    navigate = Signal(str)
    account_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._user = current_username()

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        page = QWidget()
        scroll.setWidget(page)
        centered = QHBoxLayout(page)
        centered.setContentsMargins(24, 20, 24, 24)
        column = QWidget()
        column.setMaximumWidth(680)
        body = QVBoxLayout(column)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)
        centered.addStretch(1)
        centered.addWidget(column, 100)
        centered.addStretch(1)

        self.hero = PageHero()
        self.hero.image.setFixedSize(_HERO_AVATAR, _HERO_AVATAR)
        self.hero.image.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hero.image.setToolTip(tr("Change profile photo"))
        self.hero.image.mouseReleaseEvent = lambda _e: self._change_photo()
        body.addWidget(self.hero, 0, Qt.AlignmentFlag.AlignHCenter)

        body.addWidget(self._heading(tr("Account")))
        group = SettingsGroup()
        self.row_name = group.add_row(SettingsRow(tr("Full name"), clickable=True))
        self.row_user = group.add_row(SettingsRow(tr("Username")))
        self.row_pass = group.add_row(SettingsRow(tr("Password"), value="••••••••", clickable=True))
        self.row_photo = group.add_row(SettingsRow(tr("Profile photo"), clickable=True))
        body.addWidget(group)

        body.addWidget(self._heading(tr("Session")))
        group = SettingsGroup()
        self.row_shell = group.add_row(SettingsRow(tr("Shell"), clickable=True))
        self.row_home = group.add_row(SettingsRow(tr("Home folder"), clickable=True))
        self.row_home.setToolTip(tr("Open your personal folder in the file manager."))
        self.row_groups = group.add_row(SettingsRow(tr("Groups")))
        body.addWidget(group)

        body.addWidget(self._heading("CuerdCare+"))
        self.cuerdcare_card = CuerdCareCard()
        body.addWidget(self.cuerdcare_card)

        body.addWidget(self._heading(tr("Language and region")))
        group = SettingsGroup()
        self.row_language = group.add_row(SettingsRow(tr("Language"), clickable=True))
        self.row_country = group.add_row(SettingsRow(tr("Country or region"), clickable=True))
        body.addWidget(group)
        self.row_language.clicked.connect(lambda: self.navigate.emit("LOCALE"))
        self.row_country.clicked.connect(lambda: self.navigate.emit("LOCALE"))

        body.addWidget(self._heading(tr("Personalization")))
        group = SettingsGroup()
        labels = dict(SIDEBAR_SECTIONS)
        for key in PERSONAL_SECTIONS:
            if key == "WALLPAPER" and not engine.is_sway():
                continue
            row = group.add_row(SettingsRow(tr(labels[key]), icon=key, clickable=True))
            row.clicked.connect(lambda k=key: self.navigate.emit(k))
        body.addWidget(group)
        body.addStretch(1)

        self.row_home.clicked.connect(self._open_home)
        self.row_name.clicked.connect(self._change_name)
        self.row_pass.clicked.connect(self._change_password)
        self.row_photo.clicked.connect(self._change_photo)
        self.row_shell.clicked.connect(self._change_shell)
        self.reload()

    @staticmethod
    def _heading(text: str) -> QLabel:
        label = muted_label(text)
        label.setContentsMargins(6, 10, 0, 0)
        return label

    def reload(self) -> None:
        try:
            info = pwd.getpwnam(self._user)
        except KeyError:
            return
        groups = get_user_groups(self._user)
        self.hero.title.setText(display_name(self._user))
        self.hero.caption.setText(f"{self._user} · {account_kind(self._user)}")
        self.row_name.set_value(display_name(self._user))
        self.row_user.set_value(self._user)
        self.row_shell.set_value(info.pw_shell)
        self.row_home.set_value(info.pw_dir)
        self.row_groups.set_value(", ".join(groups[:5]) + ("…" if len(groups) > 5 else ""))
        make_avatar_async(self._user, _HERO_AVATAR, self._set_avatar)
        self._reload_cuerdcare()

    def _reload_cuerdcare(self) -> None:
        lang, country = language_and_country(current_lang_code())
        self.row_language.set_value(lang or tr("Not set"))
        self.row_country.set_value(country or tr("Not set"))

    def _open_home(self) -> None:
        try:
            home = pwd.getpwnam(self._user).pw_dir
        except KeyError:
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(home)):
            MsgBox.error(self, tr("Error"), tr("Could not open the home folder."))

    def _set_avatar(self, username: str, _size: int, pixmap) -> None:
        if username == self._user:
            self.hero.image.setPixmap(pixmap)

    def _change_name(self) -> None:
        dlg = _GECOSDlg(self._user, pwd.getpwnam(self._user).pw_gecos, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            run_privileged([_find_tool("chfn"), "-f", dlg.new_name, self._user])
        except (FileNotFoundError, RuntimeError) as e:
            MsgBox.error(self, tr("Error"), str(e))
            return
        self.reload()
        self.account_changed.emit()

    def _change_password(self) -> None:
        dlg = _PasswordDlg(self._user, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            run_privileged_stdin(["chpasswd"], f"{self._user}:{dlg.password}")
            MsgBox.info(self, tr("Success"), tr("Password updated").format(user=self._user))
        except RuntimeError as e:
            report_privileged_error(self, e)

    def _change_shell(self) -> None:
        current = pwd.getpwnam(self._user).pw_shell
        dlg = _ShellDlg(self._user, get_available_shells(), current, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            run_privileged([_find_tool("usermod"), "-s", dlg.new_shell, self._user])
        except (FileNotFoundError, RuntimeError) as e:
            MsgBox.error(self, tr("Error"), str(e))
            return
        self.reload()

    def _change_photo(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Select profile photo"), "",
            tr("Images (*.png *.jpg *.jpeg *.webp *.bmp *.gif)"))
        if not path:
            return
        ok, msg = _save_profile_photo(self._user, path)
        if not ok:
            MsgBox.error(self, tr("Error"), msg)
            return
        invalidate_avatar(self._user)
        self.reload()
        self.account_changed.emit()
