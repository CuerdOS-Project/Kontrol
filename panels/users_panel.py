"""panels/users_panel.py — Gestión de usuarios para Kontrol"""
import os
import re
import pwd
import grp
import shutil

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QScrollArea, QLabel,
    QPushButton, QFrame, QDialog, QFormLayout, QLineEdit,
    QComboBox, QCheckBox, QProgressBar, QGridLayout,
    QTabWidget, QFileDialog,
)
from PySide6.QtCore import Qt, QSize, Signal, QThread, QObject, QTimer
from PySide6.QtGui  import QPixmap

# Caché de avatares
_avatar_cache: dict[tuple[str, int], QPixmap] = {}
_active_threads: list = []   # mantiene vivos los hilos hasta que terminen


def invalidate_avatar(username: str):
    """Borra del caché todas las entradas de un usuario (tras cambiar foto)."""
    for key in [k for k in _avatar_cache if k[0] == username]:
        del _avatar_cache[key]


class _AvatarWorker(QObject):
    done = Signal(str, int, object)   # username, size, QPixmap

    def __init__(self, username: str, size: int):
        super().__init__()
        self._username = username
        self._size     = size

    def run(self):
        pm = make_avatar(self._username, self._size)
        self.done.emit(self._username, self._size, pm)


def make_avatar_async(username: str, size: int, callback) -> None:
    """Devuelve el avatar desde caché inmediatamente si existe, si no lo genera en un QThread y llama…"""
    key = (username, size)
    if key in _avatar_cache:
        callback(username, size, _avatar_cache[key])
        return

    thread = QThread()
    worker = _AvatarWorker(username, size)
    worker.moveToThread(thread)

    # Guardar referencias para evitar que el GC destruya el hilo antes de terminar
    _active_threads.append((thread, worker))

    def _on_done(u, s, pm):
        _avatar_cache[(u, s)] = pm
        callback(u, s, pm)

    def _cleanup():
        for pair in _active_threads[:]:
            if pair[0] is thread:
                _active_threads.remove(pair)
                break

    worker.done.connect(_on_done)
    thread.started.connect(worker.run)
    worker.done.connect(lambda *_: thread.quit())
    thread.finished.connect(_cleanup)
    thread.finished.connect(thread.deleteLater)
    thread.start()
from PySide6.QtGui  import QColor, QPainter, QFont, QPixmap, QBrush, QPen, QPalette, QIcon

from core.common import (
    get_available_shells, get_user_groups, is_admin, is_real_user, password_strength,
)
from core.engine import run_privileged, run_privileged_stdin
from core.dialogs  import StyledDialog, MsgBox
from core.widgets      import AuthUnlockBar, report_privileged_error
from core.translations import tr, ftr
from core.theme import Frame

BASE_GROUPS = ["audio","video","input","plugdev","cdrom","dialout","users"]

PERMISSION_CATEGORIES: list[tuple[str, str, list[tuple[str, str]]]] = [
    (tr("Hardware"), "hardware", [
        ("lp",tr("Printers (CUPS)")),("scanner",tr("Scanners")),("bluetooth",tr("Bluetooth")),
        ("i2c",tr("I²C Bus")),("gpio",tr("GPIO")),("spi",tr("SPI Bus")),("kvm","KVM"),
    ]),
    (tr("Network & System"), "network-wired", [
        ("netdev",tr("Network management")),("network",tr("Network config (alt)")),
        ("systemd-journal",tr("System logs")),("systemd-resolve","systemd DNS"),
    ]),
    (tr("Development"), "applications-development", [
        ("docker",tr("Docker")),("podman",tr("Podman")),("vboxusers",tr("VirtualBox")),
        ("libvirt",tr("Libvirt / QEMU-KVM")),("wireshark",tr("Wireshark")),
        ("adb","ADB"),("uucp",tr("UUCP serial")),
    ]),
    (tr("Privileges"), "security-high", [
        ("sudo","sudo — run as root"),("wheel","wheel — system admin"),
        ("adm","adm — read system logs"),("polkitd",tr("Polkit")),
    ]),
    (tr("Multimedia"), "applications-multimedia", [
        ("render",tr("GPU render (Vulkan/OpenCL)")),("gamemode",tr("GameMode")),
        ("optical",tr("Optical drives (alt)")),
    ]),
]


def _existing_groups() -> set:
    try:
        return {g.gr_name for g in grp.getgrall()}
    except Exception:
        return set()


def _find_tool(name: str) -> str:
    path = shutil.which(name)
    if path: return path
    for prefix in ('/usr/sbin','/sbin','/usr/bin','/bin'):
        c = os.path.join(prefix, name)
        if os.path.isfile(c): return c
    raise FileNotFoundError(f"Tool not found: '{name}'")


def _apply_groups(username: str, groups: list[str]) -> list[str]:
    existing = _existing_groups()
    usermod  = _find_tool('usermod')
    applied  = []
    for g in groups:
        if g in existing:
            try:
                run_privileged([usermod, '-aG', g, username])
                applied.append(g)
            except RuntimeError:
                pass
    return applied


def _load_profile_photo(username: str, size: int) -> QPixmap | None:
    try:
        home = pwd.getpwnam(username).pw_dir
    except KeyError:
        home = os.path.expanduser("~")
    for path in [os.path.join(home,".face"),
                 f"/var/lib/AccountsService/icons/{username}",
                 os.path.join(home,".face.icon")]:
        if os.path.isfile(path):
            pm = QPixmap(path)
            if not pm.isNull():
                return pm.scaled(size, size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)
    return None


def make_avatar(username: str, size: int = 56) -> tr("QPixmap"):
    """Genera avatar (síncrono). Usar make_avatar_async para no bloquear la UI."""
    key = (username, size)
    if key in _avatar_cache:
        return _avatar_cache[key]
    real = _load_profile_photo(username, size)
    if real is not None:
        result = QPixmap(size, size)
        result.fill(Qt.GlobalColor.transparent)
        p = QPainter(result)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setClipRegion(__import__('PySide6.QtGui', fromlist=['QRegion']).QRegion(
            0,0,size,size,
            __import__('PySide6.QtGui', fromlist=['QRegion']).QRegion.RegionType.Ellipse))
        p.drawPixmap(0, 0, real)
        p.end()
        _avatar_cache[key] = result
        return result
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    hue  = (sum(ord(c) for c in username)*37) % 360
    base = QColor.fromHsv(hue, 140, 100)
    p.setBrush(QBrush(base)); p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(0, 0, size, size)
    p.setPen(QPen(QColor("#ffffff")))
    font = QFont(); font.setPointSize(size//3); font.setBold(True)
    p.setFont(font)
    p.drawText(0,0,size,size, Qt.AlignmentFlag.AlignCenter, username[0].upper())
    p.end()
    _avatar_cache[key] = pm
    return pm


def _save_profile_photo(username: str, src_path: str) -> tuple[bool, str]:
    try:
        home = pwd.getpwnam(username).pw_dir
    except KeyError:
        return False, ftr("User {username} not found.", username=username)
    face_path = os.path.join(home, ".face")
    as_path   = f"/var/lib/AccountsService/icons/{username}"
    pm = QPixmap(src_path)
    if pm.isNull():
        return False, tr("Selected file is not a valid image.")
    try:
        shutil.copy2(src_path, face_path)
        os.chmod(face_path, 0o644)
    except OSError as e:
        return False, ftr("Could not copy to ~/.face:\n{e}", e=e)
    as_dir = "/var/lib/AccountsService/icons"
    if os.path.isdir(as_dir):
        try:
            run_privileged(["cp", src_path, as_path])
            run_privileged(["chmod", "644", as_path])
        except (RuntimeError, FileNotFoundError):
            pass
    return True, tr("Photo updated")


class UserCard(QWidget):
    clicked = Signal(str)
    CARD_W  = 170
    CARD_H  = 120

    def __init__(self, username: str, uid: int, admin: bool, parent=None):
        super().__init__(parent)
        self.username  = username
        self._selected = False
        self.setFixedSize(QSize(self.CARD_W, self.CARD_H))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 8)
        lay.setSpacing(3)
        lay.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

        self._av = QLabel()
        self._av.setFixedSize(44, 44)
        self._av.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._av.setScaledContents(False)
        # Centrar el QLabel dentro del layout con un HBox wrapper
        av_row = QHBoxLayout()
        av_row.setContentsMargins(0, 0, 0, 0)
        av_row.addStretch()
        av_row.addWidget(self._av)
        av_row.addStretch()
        lay.addLayout(av_row)

        # Cargar avatar desde caché o en hilo secundario
        make_avatar_async(username, 44, self._set_avatar)

        name_l = QLabel(username)
        name_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
        f = name_l.font(); f.setBold(True); f.setPointSize(10); name_l.setFont(f)
        name_l.setWordWrap(True); lay.addWidget(name_l)
        type_l = QLabel(tr("Administrator") if admin else tr("Local account"))
        type_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ft = type_l.font(); ft.setPointSize(8); type_l.setFont(ft)
        lay.addWidget(type_l)

    def _set_avatar(self, username: str, size: int, pm: tr("QPixmap")):
        if username == self.username:
            self._av.setPixmap(pm)

    def paintEvent(self, ev):
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(2,2,-2,-2)
        if self._selected:
            pal = self.palette()
            accent = pal.color(QPalette.ColorRole.Highlight)
            p.setBrush(QBrush(pal.color(QPalette.ColorRole.Base))); p.setPen(QPen(accent, 2))
            p.drawRoundedRect(rect, 10, 10)
            bar = self.rect().adjusted(2,2,-2,2); bar.setHeight(4)
            p.setBrush(QBrush(accent)); p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(bar, 3, 3)
        else:
            pal = self.palette()
            p.setBrush(QBrush(pal.color(QPalette.ColorRole.Base)))
            p.setPen(QPen(pal.color(QPalette.ColorRole.Mid), 1))
            p.drawRoundedRect(rect, 10, 10)
        p.end(); super().paintEvent(ev)

    def mousePressEvent(self, ev):
        self.clicked.emit(self.username); super().mousePressEvent(ev)

    def set_selected(self, sel: bool):
        self._selected = sel; self.update()


class _UserDetailPanel(QWidget):
    request_reload = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._username: str | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12,12,12,12); lay.setSpacing(10)

        self._av_lbl = QLabel()
        self._av_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._av_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self._av_lbl.setToolTip(tr("Change profile photo"))

        self._name_lbl = QLabel()
        self._name_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        f = self._name_lbl.font(); f.setPointSize(13); f.setBold(True)
        self._name_lbl.setFont(f)
        self._type_lbl  = QLabel(); self._type_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._uid_lbl   = QLabel()
        self._home_lbl  = QLabel(); self._home_lbl.setWordWrap(True)
        self._shell_lbl = QLabel()
        self._grp_lbl   = QLabel(); self._grp_lbl.setWordWrap(True)

        sep  = Frame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep2 = Frame(); sep2.setFrameShape(QFrame.Shape.HLine)

        for w in [self._av_lbl, self._name_lbl, self._type_lbl,
                  self._uid_lbl, self._home_lbl, self._shell_lbl,
                  self._grp_lbl, sep]:
            lay.addWidget(w)

        self._btn_perms = QPushButton(tr("Permissions and groups"))
        self._btn_pw    = QPushButton(tr("Change password"))
        self._btn_name  = QPushButton(tr("Change full name"))
        self._btn_sh    = QPushButton(tr("Change shell"))
        self._btn_photo = QPushButton(tr("Change profile photo btn"))
        self._btn_photo.setIcon(QIcon.fromTheme("image-x-generic"))
        self._btn_del   = QPushButton(tr("Delete user"))

        lay.addWidget(sep2)
        for b in [self._btn_perms, self._btn_pw, self._btn_name,
                  self._btn_sh, self._btn_photo, self._btn_del]:
            lay.addWidget(b)

        self._btn_perms.clicked.connect(self._manage_perms)
        self._btn_pw.clicked.connect(self._change_password)
        self._btn_name.clicked.connect(self._change_gecos)
        self._btn_sh.clicked.connect(self._change_shell)
        self._btn_photo.clicked.connect(self._change_photo)
        self._btn_del.clicked.connect(self._delete_user)

        lay.addStretch()
        self._placeholder = QLabel(tr("Select user prompt"))
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setWordWrap(True)
        lay.addWidget(self._placeholder)

        self._info_widgets = [self._av_lbl, self._name_lbl, self._type_lbl,
                               self._uid_lbl, self._home_lbl, self._shell_lbl,
                               self._grp_lbl, sep, sep2]
        self._action_btns  = [self._btn_perms, self._btn_pw, self._btn_name,
                               self._btn_sh, self._btn_photo, self._btn_del]
        self._set_enabled(False)

    def _set_enabled(self, on: bool):
        for w in self._info_widgets + self._action_btns:
            w.setVisible(on)
            if isinstance(w, QPushButton): w.setEnabled(on)
        self._placeholder.setVisible(not on)

    def load_user(self, username: str | None):
        self._username = username
        if not username:
            self._set_enabled(False); return
        try:
            u = pwd.getpwnam(username)
        except KeyError:
            self._set_enabled(False); return
        make_avatar_async(username, 72,
            lambda u, s, pm: self._av_lbl.setPixmap(pm) if u == self._username else None)
        self._name_lbl.setText(username)
        admin = is_admin(username)
        self._type_lbl.setText(tr("Administrator") if admin else tr("Local account"))
        self._uid_lbl.setText(tr("UID GID").format(uid=u.pw_uid, gid=u.pw_gid))
        self._home_lbl.setText(tr("Home: label").format(path=u.pw_dir))
        self._shell_lbl.setText(tr("Shell: value").format(shell=u.pw_shell))
        groups = get_user_groups(username)
        self._grp_lbl.setText(tr("Groups: label").format(
            groups=", ".join(groups[:6]) + ("…" if len(groups) > 6 else "")))
        self._set_enabled(True)

    def _manage_perms(self):
        if not self._username: return
        dlg = _PermsDlg(self._username, self); dlg.exec()
        self.load_user(self._username)

    def _change_password(self):
        if not self._username: return
        dlg = _PasswordDlg(self._username, self)
        if dlg.exec() != QDialog.DialogCode.Accepted: return
        try:
            run_privileged_stdin(['chpasswd'],
                                 f"{self._username}:{dlg.password}")
            MsgBox.info(self, tr("Success"),
                tr("Password updated").format(user=self._username))
        except RuntimeError as e:
            report_privileged_error(self, e)

    def _change_gecos(self):
        if not self._username: return
        try:
            u = pwd.getpwnam(self._username)
        except KeyError:
            return
        dlg = _GECOSDlg(self._username, u.pw_gecos, self)
        if dlg.exec() != QDialog.DialogCode.Accepted: return
        try:
            run_privileged([_find_tool('chfn'), '-f', dlg.new_name, self._username])
            MsgBox.info(self, tr("Success"), tr("Full name updated"))
            self.load_user(self._username)
        except (FileNotFoundError, RuntimeError) as e:
            MsgBox.error(self, tr("Error"), str(e))

    def _change_shell(self):
        if not self._username: return
        shells = get_available_shells()
        try:
            u = pwd.getpwnam(self._username); current = u.pw_shell
        except KeyError:
            current = '/bin/bash'
        dlg = _ShellDlg(self._username, shells, current, self)
        if dlg.exec() != QDialog.DialogCode.Accepted: return
        if dlg.new_shell == current:
            MsgBox.info(self, tr("Shell title"), tr("Shell unchanged"))
            return
        if not MsgBox.confirm(self, tr("Shell title"),
                tr("Shell confirm").format(user=self._username,
                                           old=current, new=dlg.new_shell)):
            return
        try:
            run_privileged([_find_tool('usermod'), '-s', dlg.new_shell, self._username])
            MsgBox.info(self, tr("Success"),
                tr("Shell changed").format(shell=dlg.new_shell))
            self.load_user(self._username)
        except (FileNotFoundError, RuntimeError) as e:
            MsgBox.error(self, tr("Error"), str(e))

    def _change_photo(self):
        if not self._username: return
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Select profile photo"), "",
            tr("Images (*.png *.jpg *.jpeg *.webp *.bmp *.gif)"))
        if not path: return
        ok, msg = _save_profile_photo(self._username, path)
        if ok:
            invalidate_avatar(self._username)
            MsgBox.info(self, tr("Photo updated"), msg)
            self.load_user(self._username)
        else:
            MsgBox.error(self, tr("Error"), msg)

    def _delete_user(self):
        if not self._username: return
        if not MsgBox.confirm(self, tr("Delete user title"),
                tr("Delete user confirm").format(user=self._username)):
            return
        try:
            run_privileged([_find_tool('userdel'), '-r', self._username])
            MsgBox.info(self, tr("Deleted"),
                tr("User deleted msg").format(user=self._username))
            self._username = None
            self._set_enabled(False)
            self.request_reload.emit()
        except (FileNotFoundError, RuntimeError) as e:
            MsgBox.error(self, tr("Error"), str(e))


class UsersPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._selected: str | None = None
        self._cards:    dict = {}
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(150)
        self._resize_timer.timeout.connect(self._do_load)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._auth_bar = AuthUnlockBar(self)
        outer.addWidget(self._auth_bar)
        self._auth_bar.unlocked.connect(self.load)

        body = QWidget()
        outer.addWidget(body, 1)

        root = QHBoxLayout(body)
        root.setContentsMargins(0,0,0,0); root.setSpacing(0)

        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(12,12,6,12); left_lay.setSpacing(10)

        info = QLabel(tr("Users info"))
        info.setWordWrap(True); left_lay.addWidget(info)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.cards_widget = QWidget()
        self.grid = QGridLayout(self.cards_widget)
        self.grid.setSpacing(12); self.grid.setContentsMargins(4,4,4,4)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        scroll.setWidget(self.cards_widget)
        left_lay.addWidget(scroll, 1)

        vline = Frame()
        vline.setFrameShape(QFrame.Shape.VLine)
        vline.setFrameShadow(QFrame.Shadow.Sunken)

        self._detail = _UserDetailPanel()
        self._detail.setMinimumWidth(240); self._detail.setMaximumWidth(300)
        self._detail.request_reload.connect(self.load)

        root.addWidget(left, 1)
        root.addWidget(vline)
        root.addWidget(self._detail)

        self.load()

    def load(self):
        users = [u for u in sorted(pwd.getpwall(), key=lambda u: u.pw_uid)
                 if is_real_user(u)]
        usernames = [u.pw_name for u in users]

        # Evitar reconstruir todo el grid si la lista de usuarios no cambió
        if set(usernames) == set(self._cards.keys()):
            # Solo refresca el panel de detalle si hacía falta
            if self._selected and self._selected in self._cards:
                self._detail.load_user(self._selected)
            return

        for i in reversed(range(self.grid.count())):
            w = self.grid.itemAt(i).widget()
            if w: w.deleteLater()
        self._cards.clear()
        prev = self._selected; self._selected = None

        col_count = max(1, (self.width()-270)//(UserCard.CARD_W+12))
        for idx, user in enumerate(users):
            admin = is_admin(user.pw_name)
            card  = UserCard(user.pw_name, user.pw_uid, admin)
            card.clicked.connect(self._select_user)
            self._cards[user.pw_name] = card
            self.grid.addWidget(card, idx//col_count, idx%col_count)

        if prev and prev in self._cards:
            self._select_user(prev)
        else:
            self._detail.load_user(None)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._resize_timer.start()   # throttle: reconstruye solo 150ms tras el último resize

    def _do_load(self):
        self.load()

    def _select_user(self, username: str):
        if self._selected and self._selected in self._cards:
            self._cards[self._selected].set_selected(False)
        self._selected = username
        self._cards[username].set_selected(True)
        self._detail.load_user(username)

    def change_selected_photo(self):
        self._detail._change_photo()

    def _root_perms(self):
        candidates = sorted([u for u in pwd.getpwall() if is_real_user(u)],
                             key=lambda u: u.pw_uid)
        if not candidates:
            MsgBox.warn(self, tr("No users"), tr("No regular users")); return
        primary = candidates[0].pw_name
        dlg = _PermsDlg(primary, self,
                         title=tr("Primary user perms title").format(user=primary),
                         subtitle=tr("Primary user perms subtitle"))
        dlg.exec()
        self.load()
        if self._selected == primary:
            self._detail.load_user(primary)

    def _create_user(self):
        dlg = _CreateUserDlg(self)
        if dlg.exec() != QDialog.DialogCode.Accepted: return
        d = dlg.result_data
        try:
            pwd.getpwnam(d['username'])
            MsgBox.warn(self, tr("User exists"),
                tr("User exists msg").format(user=d['username']))
            return
        except KeyError:
            pass
        try:
            useradd = _find_tool('useradd')
        except FileNotFoundError as e:
            MsgBox.error(self, tr("Error"), str(e)); return
        cmd = [useradd, '-m', '-s', d['shell']]
        if d['fullname']: cmd += ['-c', d['fullname']]
        cmd.append(d['username'])
        try:
            run_privileged(cmd)
        except RuntimeError as e:
            MsgBox.error(self, tr("Error"), str(e)); return
        try:
            run_privileged_stdin(['chpasswd'],
                                 f"{d['username']}:{d['password']}")
        except RuntimeError as e:
            # El usuario ya se creó; avisar en vez de ignorar en silencio
            MsgBox.error(self, tr("Error"), str(e))
        base_applied = _apply_groups(d['username'], BASE_GROUPS)
        if d['sudo']:
            for g in ('sudo','wheel'):
                try:
                    grp.getgrnam(g); _apply_groups(d['username'],[g]); break
                except KeyError:
                    continue
        extra_applied = _apply_groups(d['username'], d['extra_groups'])
        all_applied   = base_applied + extra_applied
        groups_str    = ", ".join(all_applied) if all_applied else tr("None")
        MsgBox.info(self, tr("User created"),
            tr("User created msg").format(user=d['username'], groups=groups_str))
        self.load(); self._select_user(d['username'])


class _PermsDlg(StyledDialog):
    def __init__(self, username: str, parent=None, title: str="", subtitle: str=""):
        _title    = title    or tr("Permissions title").format(user=username)
        _subtitle = subtitle or tr("Permissions subtitle").format(user=username)
        super().__init__(_title, parent, min_width=520, scrollable=False)
        self._username = username
        existing_sys   = _existing_groups()
        current        = set(get_user_groups(username))
        self._checks: dict[str, QCheckBox] = {}

        if _subtitle:
            sub_lbl = QLabel(_subtitle)
            sub_lbl.setWordWrap(True)
            self.add_body_widget(sub_lbl)

        note = QLabel(tr("Perms note"))
        note.setWordWrap(True)
        note.setEnabled(False)
        self.add_body_widget(note)

        tabs = QTabWidget()
        for cat_label, cat_icon, perm_list in PERMISSION_CATEGORIES:
            available = [(g,desc) for g,desc in perm_list if g in existing_sys]
            if not available: continue
            tab_w   = QWidget(); tab_lay = QVBoxLayout(tab_w)
            tab_lay.setContentsMargins(10,10,10,10); tab_lay.setSpacing(6)
            for g, desc in available:
                cb = QCheckBox(f"{g}  —  {desc}"); cb.setChecked(g in current)
                tab_lay.addWidget(cb); self._checks[g] = cb
            tab_lay.addStretch()
            tabs.addTab(tab_w, QIcon.fromTheme(cat_icon), cat_label)

        if tabs.count() == 0:
            empty = QLabel(tr("No perm groups"))
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.add_body_widget(empty)
        else:
            self.add_body_widget(tabs)
        self.add_footer_buttons(ok=True, cancel=True,
                                ok_label=tr("Apply permissions"), ok_slot=self._apply)

    def _apply(self):
        current   = set(get_user_groups(self._username))
        to_add    = [g for g,cb in self._checks.items() if cb.isChecked() and g not in current]
        to_remove = [g for g,cb in self._checks.items() if not cb.isChecked() and g in current]
        changed = len(to_add) + len(to_remove)
        if not changed:
            self.accept()
            return
        try:
            usermod = _find_tool('usermod')
        except FileNotFoundError as e:
            MsgBox.error(self, tr("Error"), str(e)); return
        # Se calcula de una vez el conjunto final de grupos (actuales + altas bajas) y se aplica con una sola llamada a…
        final_groups = sorted((current | set(to_add)) - set(to_remove))
        try:
            run_privileged([usermod, '-G', ','.join(final_groups), self._username])
        except RuntimeError as e:
            MsgBox.warn(self, tr("Some changes failed"), str(e))
        else:
            MsgBox.info(self, tr("Permissions updated"),
                tr("N changes applied").format(n=changed))
        self.accept()


class _CreateUserDlg(StyledDialog):
    def __init__(self, parent=None):
        super().__init__(tr("Add new user"), parent,
                         subtitle=tr("Basic data and permissions"), min_width=500)
        self.result_data = {}
        existing_sys = _existing_groups()
        tabs = QTabWidget()

        basic_w = QWidget()
        form    = QFormLayout(basic_w)
        form.setSpacing(10); form.setContentsMargins(8,12,8,8)

        self.username   = QLineEdit(); self.username.setPlaceholderText(tr("eg user01"))
        self.fullname   = QLineEdit(); self.fullname.setPlaceholderText(tr("Full name optional"))
        self.home_prev  = QLabel("/home/…")
        self.shell_combo = QComboBox()
        for s in get_available_shells():
            self.shell_combo.addItem(os.path.basename(s)+f"  ({s})", s)
        bash_idx = next((i for i,s in enumerate(get_available_shells()) if 'bash' in s), 0)
        self.shell_combo.setCurrentIndex(bash_idx)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText(tr("Min 6 chars"))
        self.confirm  = QLineEdit()
        self.confirm.setEchoMode(QLineEdit.EchoMode.Password)
        self.strength_bar = QProgressBar()
        self.strength_bar.setRange(0,4); self.strength_bar.setValue(0)
        self.strength_bar.setTextVisible(False); self.strength_bar.setMaximumHeight(8)
        self.sudo_chk = QCheckBox(tr("Add to sudo/wheel"))
        self.username.textChanged.connect(
            lambda t: self.home_prev.setText(f"/home/{t}" if t else "/home/…"))
        self.password.textChanged.connect(
            lambda t: self.strength_bar.setValue(password_strength(t)[0]))

        form.addRow(tr("User:"),         self.username)
        form.addRow(tr("Home:"),         self.home_prev)
        form.addRow(tr("Full name: label"), self.fullname)
        form.addRow(tr("Shell:"),        self.shell_combo)
        form.addRow(tr("Password:"),     self.password)
        form.addRow(tr("Strength:"),     self.strength_bar)
        form.addRow(tr("Confirm:"),      self.confirm)
        form.addRow(self.sudo_chk)

        base_present = [g for g in BASE_GROUPS if g in existing_sys]
        base_info = QLabel(
            tr("Base groups auto").format(groups=",  ".join(base_present)) if base_present
            else tr("No base groups"))
        base_info.setWordWrap(True)
        base_info.setEnabled(False)
        form.addRow(base_info)
        tabs.addTab(basic_w, QIcon.fromTheme("system-users"), tr("User data tab"))

        self._extra_checks: dict[str, QCheckBox] = {}
        perms_outer   = QWidget()
        perms_out_lay = QVBoxLayout(perms_outer)
        perms_out_lay.setContentsMargins(4,8,4,4)
        note = QLabel(tr("Extra perms note"))
        note.setWordWrap(True)
        note.setEnabled(False)
        perms_out_lay.addWidget(note)

        inner_tabs = QTabWidget(); any_tab = False
        for cat_label, cat_icon, perm_list in PERMISSION_CATEGORIES:
            available = [(g,desc) for g,desc in perm_list if g in existing_sys]
            if not available: continue
            any_tab = True
            tab_w = QWidget(); tab_lay = QVBoxLayout(tab_w)
            tab_lay.setContentsMargins(10,10,10,10); tab_lay.setSpacing(6)
            for g, desc in available:
                cb = QCheckBox(f"{g}  —  {desc}")
                tab_lay.addWidget(cb); self._extra_checks[g] = cb
            tab_lay.addStretch()
            inner_tabs.addTab(tab_w, QIcon.fromTheme(cat_icon), cat_label)

        if any_tab:
            perms_out_lay.addWidget(inner_tabs)
        else:
            perms_out_lay.addWidget(QLabel(tr("No extra perm groups")))
        perms_out_lay.addStretch()
        tabs.addTab(perms_outer, QIcon.fromTheme("security-high"), tr("Extra permissions tab"))

        self.add_body_widget(tabs)
        self.add_footer_buttons(ok=True, cancel=True,
                                ok_label=tr("Create user btn"), ok_slot=self._validate)

    def _validate(self):
        user = self.username.text().strip()
        pw   = self.password.text()
        conf = self.confirm.text()
        if not user:
            MsgBox.warn(self, tr("Empty field"), tr("Enter username")); return
        if not re.match(r'^[a-z_][a-z0-9_.-]{0,31}$', user):
            MsgBox.warn(self, tr("Invalid name"), tr("Invalid name msg")); return
        if len(pw) < 6:
            MsgBox.warn(self, tr("Short password"), tr("Min 6 chars msg")); return
        if pw != conf:
            MsgBox.warn(self, tr("Passwords don't match"), tr("Passwords don't match msg")); return
        self.result_data = {
            'username':     user,
            'fullname':     self.fullname.text().strip(),
            'shell':        self.shell_combo.currentData(),
            'password':     pw,
            'sudo':         self.sudo_chk.isChecked(),
            'extra_groups': [g for g,cb in self._extra_checks.items() if cb.isChecked()],
        }
        self.accept()


class _PasswordDlg(StyledDialog):
    def __init__(self, username: str, parent=None):
        super().__init__(tr("Change password title"), parent,
                         subtitle=tr("User: label").format(user=username), min_width=380)
        self.password = ""
        form = QFormLayout(); form.setSpacing(10)
        self.pw  = QLineEdit(); self.pw.setEchoMode(QLineEdit.EchoMode.Password)
        self.cnf = QLineEdit(); self.cnf.setEchoMode(QLineEdit.EchoMode.Password)
        bar = QProgressBar(); bar.setRange(0,4); bar.setValue(0)
        bar.setTextVisible(False); bar.setMaximumHeight(8)
        self.pw.textChanged.connect(lambda t: bar.setValue(password_strength(t)[0]))
        form.addRow(tr("New password:"), self.pw)
        form.addRow(tr("Strength:"),     bar)
        form.addRow(tr("Confirm:"),      self.cnf)
        self.add_body_layout(form)
        self.add_footer_buttons(ok=True, cancel=True,
                                ok_label=tr("Change btn"), ok_slot=self._validate)

    def _validate(self):
        pw = self.pw.text(); cnf = self.cnf.text()
        if len(pw) < 6:
            MsgBox.warn(self, tr("Short password"), tr("Min 6 chars msg")); return
        if pw != cnf:
            MsgBox.warn(self, tr("Passwords don't match"), tr("Passwords don't match msg")); return
        self.password = pw; self.accept()


class _GECOSDlg(StyledDialog):
    def __init__(self, username: str, current: str, parent=None):
        super().__init__(tr("Full name title"), parent,
                         subtitle=tr("User: label").format(user=username), min_width=380)
        self.new_name = ""
        form = QFormLayout()
        self._edit = QLineEdit(current)
        self._edit.setPlaceholderText(tr("Full name placeholder"))
        form.addRow(tr("Full name: label"), self._edit)
        self.add_body_layout(form)
        self.add_footer_buttons(ok=True, cancel=True,
                                ok_label=tr("Save btn"), ok_slot=self._collect)

    def _collect(self):
        self.new_name = self._edit.text().strip(); self.accept()


class _ShellDlg(StyledDialog):
    def __init__(self, username: str, shells: list, current: str, parent=None):
        super().__init__(tr("Shell title"), parent,
                         subtitle=tr("User: label").format(user=username), min_width=380)
        self.new_shell = current
        form = QFormLayout()
        self._combo = QComboBox()
        for s in shells:
            self._combo.addItem(os.path.basename(s)+f"  ({s})", s)
        idx = self._combo.findData(current)
        if idx >= 0: self._combo.setCurrentIndex(idx)
        form.addRow(tr("Shell: label"), self._combo)
        self.add_body_layout(form)
        warn = QLabel(tr("Shell warning"))
        warn.setWordWrap(True)
        self.add_body_widget(warn)
        self.add_footer_buttons(ok=True, cancel=True,
                                ok_label=tr("Apply btn"), ok_slot=self._collect)

    def _collect(self):
        self.new_shell = self._combo.currentData(); self.accept()
