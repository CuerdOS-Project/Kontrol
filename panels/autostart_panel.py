"""panels/autostart_panel.py — Aplicaciones de inicio automático (XDG autostart)"""
import os
import shutil

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTabBar,
    QMessageBox, QFileDialog, QDialog, QFormLayout, QLineEdit,
    QDialogButtonBox,
)
from PySide6.QtCore import QStandardPaths

from core.common import _read_desktop_file
from core.translations import tr
from core.widgets      import (
    AuthUnlockBar, report_privileged_error, ToggleSwitch, RowCard, RowList,
    row_text, icon_button,
)


def _autostart_dirs():
    user = os.path.join(
        QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ConfigLocation),
        'autostart')
    system = [
        os.path.join(d, 'autostart')
        for d in QStandardPaths.standardLocations(
            QStandardPaths.StandardLocation.GenericConfigLocation)
        if os.path.isdir(os.path.join(d, 'autostart'))
    ]
    return user, system


def _set_key(path: str, key: str, value: str) -> None:
    """Cambia una clave de [Desktop Entry] sin reescribir el resto del archivo."""
    with open(path, encoding='utf-8', errors='replace') as f:
        lines = f.read().splitlines()
    out, in_entry, done = [], False, False
    for line in lines:
        s = line.strip()
        if s.startswith('['):
            if in_entry and not done:
                out.append(f"{key}={value}")
                done = True
            in_entry = s == '[Desktop Entry]'
        elif in_entry and not done and '=' in s and s.split('=', 1)[0].strip() == key:
            out.append(f"{key}={value}")
            done = True
            continue
        out.append(line)
    if in_entry and not done:
        out.append(f"{key}={value}")
    with open(path, 'w', encoding='utf-8') as f:
        f.write("\n".join(out) + "\n")


class _EditDialog(QDialog):
    def __init__(self, name: str, command: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Edit entry"))
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.f_name = QLineEdit(name)
        self.f_cmd  = QLineEdit(command)
        form.addRow(tr("Name"), self.f_name)
        form.addRow(tr("Command"), self.f_cmd)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                              QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _ok(self):
        if not self.f_name.text().strip() or not self.f_cmd.text().strip():
            QMessageBox.warning(self, tr("Error"), tr("Name required"))
            return
        self.accept()


class AutostartPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.setContentsMargins(12, 12, 12, 12)

        self._auth_bar = AuthUnlockBar(self)
        lay.addWidget(self._auth_bar)
        self._auth_bar.unlocked.connect(self.load)

        top = QHBoxLayout()
        self.tabs = QTabBar()
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        self.tabs.addTab("")
        self.tabs.addTab("")
        self.tabs.currentChanged.connect(self._fill)
        top.addWidget(self.tabs)
        top.addStretch()
        add = QPushButton(tr("Add service"))
        add.clicked.connect(self._add)
        top.addWidget(add)
        lay.addLayout(top)

        self.list = RowList()
        lay.addWidget(self.list, 1)

        bottom = QHBoxLayout()
        self.status = QLabel()
        bottom.addWidget(self.status, 1)
        refresh = QPushButton(tr("Refresh autostart"))
        refresh.setObjectName("SecBtn")
        refresh.clicked.connect(self.load)
        bottom.addWidget(refresh)
        lay.addLayout(bottom)

        self._entries: list[dict] = []
        self.load()

    def load(self):
        user_dir, sys_dirs = _autostart_dirs()
        self._entries = []

        def scan(directory, is_user):
            if not os.path.isdir(directory):
                return
            for fname in sorted(os.listdir(directory)):
                if not fname.endswith('.desktop'):
                    continue
                path = os.path.join(directory, fname)
                try:
                    cfg = _read_desktop_file(path)
                    if 'Desktop Entry' not in cfg:
                        continue
                    e = cfg['Desktop Entry']
                    self._entries.append({
                        'name':   e.get('Name', fname),
                        'exec':   e.get('Exec', ''),
                        'hidden': e.get('Hidden', 'false').lower() == 'true',
                        'de':     e.get('OnlyShowIn', '') or e.get('NotShowIn', ''),
                        'path':   path,
                        'user':   is_user,
                    })
                except Exception:
                    pass

        scan(user_dir, True)
        for d in sys_dirs:
            scan(d, False)

        n_user = sum(1 for e in self._entries if e['user'])
        self.tabs.setTabText(0, f"{tr('User applications')} ({n_user})")
        self.tabs.setTabText(1, f"{tr('System services')} ({len(self._entries) - n_user})")
        self._fill()

    def _fill(self, *_):
        want_user = self.tabs.currentIndex() == 0
        self.list.clear()
        shown = [e for e in self._entries if e['user'] == want_user]
        for e in shown:
            self.list.add(self._row(e))
        self.status.setText(tr("{count} startup entries").format(count=len(shown)))

    def _row(self, e: dict) -> RowCard:
        card = RowCard()
        lay = card.layout()

        sw = ToggleSwitch()
        sw.setChecked(not e['hidden'])
        sw.toggled.connect(lambda on, e=e, sw=sw: self._toggle(e, sw, on))
        lay.addWidget(sw)

        sub = e['exec']
        if e['de']:
            sub = f"{tr('Only in DE')}: {e['de']}  ·  {sub}"
        lay.addLayout(row_text(e['name'], sub), 1)

        if e['user']:
            edit = icon_button("document-edit", tr("Edit"), tr("Edit"))
            edit.clicked.connect(lambda _=False, e=e: self._edit(e))
            rm = icon_button("edit-delete", tr("Delete"), tr("Delete"))
            rm.clicked.connect(lambda _=False, e=e: self._remove(e))
            lay.addWidget(edit)
            lay.addWidget(rm)
        return card

    def _toggle(self, e, sw, on):
        if not e['user'] and not on:
            if QMessageBox.warning(self, tr("Warning title"),
                    tr("System entry warning"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                sw.set_checked_silent(True)
                return
        try:
            _set_key(e['path'], 'Hidden', 'false' if on else 'true')
            e['hidden'] = not on
        except Exception as err:
            report_privileged_error(self, err)
            sw.set_checked_silent(not on)

    def _edit(self, e):
        dlg = _EditDialog(e['name'], e['exec'], self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            _set_key(e['path'], 'Name', dlg.f_name.text().strip())
            _set_key(e['path'], 'Exec', dlg.f_cmd.text().strip())
            self.load()
        except Exception as err:
            report_privileged_error(self, err)

    def _add(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Select .desktop"),
            QStandardPaths.writableLocation(QStandardPaths.StandardLocation.ApplicationsLocation),
            tr("Desktop (*.desktop);;*"))
        if not path:
            return
        user_dir, _ = _autostart_dirs()
        os.makedirs(user_dir, exist_ok=True)
        dest = os.path.join(user_dir, os.path.basename(path))
        if os.path.exists(dest):
            QMessageBox.information(self, tr("Already exists"), tr("App already in startup"))
            return
        try:
            shutil.copy2(path, dest)
            self.tabs.setCurrentIndex(0)
            self.load()
        except Exception as err:
            report_privileged_error(self, err)

    def _remove(self, e):
        if not os.path.exists(e['path']):
            QMessageBox.warning(self, tr("Error"), tr("Cannot remove entry"))
            return
        if QMessageBox.question(self, tr("Confirm"),
                tr("Confirm delete entry").format(name=e['name']),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            os.remove(e['path'])
            self.load()
        except Exception as err:
            report_privileged_error(self, err)
