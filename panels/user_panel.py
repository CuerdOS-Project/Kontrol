"""panels/user_panel.py — Ajustes de la cuenta del usuario actual."""
import math
import os
import pwd

from PySide6.QtCore import QLocale, QPointF, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QDesktopServices, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from core import cuerdcare, engine
from core.bg import run_async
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


class _Seal(QWidget):
    """Sello de certificación (borde festoneado) con marca de verificación o, si no hay certificación, un guion.

    Dibujado a mano: nítido a cualquier escala y sin depender del tema de iconos.
    """

    def __init__(self, size: int = 64, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._certified = True

    def set_certified(self, certified: bool) -> None:
        self._certified = certified
        self.update()

    def paintEvent(self, _event) -> None:
        w, h = self.width(), self.height()
        cx, cy, radius = w / 2, h / 2, min(w, h) * 0.46
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        lobes, steps = 12, 180
        path = QPainterPath()
        for i in range(steps + 1):
            ang = 2 * math.pi * i / steps
            r = radius * (0.93 + 0.07 * math.cos(lobes * ang))
            pt = QPointF(cx + r * math.sin(ang), cy - r * math.cos(ang))
            path.moveTo(pt) if i == 0 else path.lineTo(pt)
        path.closeSubpath()
        grad = QLinearGradient(0, 0, 0, h)
        grad.setColorAt(0, QColor("#ffffff" if self._certified else "#e3e6ea"))
        grad.setColorAt(1, QColor("#b8f2e6" if self._certified else "#aeb4bc"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawPath(path)
        ink = QColor("#0b4f49" if self._certified else "#3a3f47")
        p.setPen(QPen(ink, 1.6))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), radius * 0.66, radius * 0.66)
        pen = QPen(ink, max(3.0, w * 0.075))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        mark = QPainterPath()
        if self._certified:
            mark.moveTo(w * 0.34, h * 0.51)
            mark.lineTo(w * 0.46, h * 0.63)
            mark.lineTo(w * 0.67, h * 0.38)
        else:
            mark.moveTo(w * 0.36, h * 0.5)
            mark.lineTo(w * 0.64, h * 0.5)
        p.drawPath(mark)


class CuerdCareCard(QFrame):
    """Tarjeta «Certificado por CuerdCare+» (instalación genuina de CuerdOS) o «Nada certificado»."""

    verify_requested = Signal()

    _STYLE = (
        "#cuerdcareCard {{ border-radius: 16px;"
        " background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {c0}, stop:1 {c1}); }}"
        "#cuerdcareCard QLabel {{ color: #ffffff; background: transparent; }}"
        "#cuerdcareCard QPushButton {{ color: #ffffff; background: rgba(255,255,255,0.18);"
        " border: 1px solid rgba(255,255,255,0.7); border-radius: 8px; padding: 6px 14px; }}"
        "#cuerdcareCard QPushButton:hover, #cuerdcareCard QPushButton:focus {{"
        " background: rgba(255,255,255,0.32); border: 2px solid #ffffff; }}"
        "#cuerdcareCard QPushButton:disabled {{ color: rgba(255,255,255,0.6); }}")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("cuerdcareCard")
        row = QHBoxLayout(self)
        row.setContentsMargins(20, 18, 20, 18)
        row.setSpacing(16)
        self.seal = _Seal(64)
        row.addWidget(self.seal, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(4)
        self.title = QLabel()
        f = self.title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.35)
        self.title.setFont(f)
        self.sub = QLabel()
        self.sub.setWordWrap(True)
        self.about = QLabel(tr("CuerdCare+ is a unique per-computer certificate where CuerdOS is 100% genuine."))
        self.about.setWordWrap(True)
        col.addWidget(self.title)
        col.addWidget(self.sub)
        col.addWidget(self.about)
        self.verify_btn = QPushButton(tr("Verify with os-prober"))
        self.verify_btn.setToolTip(tr("Scans the disks with os-prober (needs administrator permissions)."))
        self.verify_btn.clicked.connect(self.verify_requested)
        col.addWidget(self.verify_btn, 0, Qt.AlignmentFlag.AlignLeft)
        row.addLayout(col, 1)
        self.set_checking()

    def _paint(self, c0: str, c1: str) -> None:
        # Texto blanco sobre fondos oscuros: contraste > 7:1 en ambos estados.
        self.setStyleSheet(self._STYLE.format(c0=c0, c1=c1))

    def set_checking(self) -> None:
        self._paint("#3a3f47", "#565c66")
        self.seal.set_certified(False)
        self.title.setText(tr("Checking certification…"))
        self.sub.setText("")
        self.verify_btn.hide()

    def set_verdict(self, genuine: bool, can_verify: bool) -> None:
        self.seal.set_certified(genuine)
        self.verify_btn.setEnabled(True)
        if genuine:
            self._paint("#0b4f49", "#137a6e")
            self.title.setText(tr("Certified by CuerdCare+"))
            self.sub.setText(tr("This computer is covered by CuerdCare+. "
                                "It is a genuine CuerdOS installation."))
        else:
            self._paint("#3a3f47", "#565c66")
            self.title.setText(tr("Nothing certified"))
            self.sub.setText(tr("Nothing was certified because this is not a CuerdOS installation."))
        self.verify_btn.setVisible(can_verify and not genuine)
        self.setAccessibleName(self.title.text())
        self.setAccessibleDescription(f"{self.sub.text()} {self.about.text()}")


class UserPanel(QWidget):
    navigate = Signal(str)
    account_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._user = current_username()
        self._verdict = None
        self._cc_busy = False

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
        self.cuerdcare_card.verify_requested.connect(lambda: self._check_certification(True))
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
            if not engine.section_available(key):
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
        if self._verdict is not None:
            self._show_verdict(self._verdict)
        else:
            self._check_certification(False)

    def _check_certification(self, allow_auth: bool) -> None:
        """Detecta si es CuerdOS genuino sin bloquear la interfaz. Solo pide contraseña si la persona lo pide."""
        if self._cc_busy:
            return
        self._cc_busy = True
        self.cuerdcare_card.set_checking()
        run_async(lambda: cuerdcare.detect(allow_auth), self._certification_done)

    def _certification_done(self, verdict) -> None:
        self._cc_busy = False
        if verdict is None:           # fallo inesperado: se decide solo con /etc/os-release
            verdict = cuerdcare.Verdict(cuerdcare.os_release_says_cuerdos(), "os-release", False)
        self._verdict = verdict
        self._show_verdict(verdict)

    def _show_verdict(self, verdict) -> None:
        can_verify = cuerdcare.prober_available() and not verdict.prober_ran
        self.cuerdcare_card.set_verdict(verdict.genuine, can_verify)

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
