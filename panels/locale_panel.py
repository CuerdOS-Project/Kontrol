"""panels/locale_panel.py — Región e Idioma"""
import os
import subprocess

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QFrame,
    QPushButton, QComboBox, QLineEdit, QMessageBox, QListWidget,
    QListWidgetItem, QScrollArea,
)
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QKeySequence, QPalette, QShortcut

from core.bg import run_async
from core.engine import (
    has_localectl, set_system_keymap, set_system_language, which_tool,
)
from core.primary_button import PrimaryButton
from core.worldmap import WorldMap
from core.segmented import Segmented
from core.toast import show_toast
from core.translations import tr
from core.widgets      import AuthUnlockBar, report_privileged_error
from core.theme import Frame, GroupBox

LOCALES_BY_CONTINENT = {
    tr("Central America and Caribbean"): [
        ("es_HN.UTF-8", "Español — Honduras"),
        ("es_GT.UTF-8", "Español — Guatemala"),
        ("es_SV.UTF-8", "Español — El Salvador"),
        ("es_NI.UTF-8", "Español — Nicaragua"),
        ("es_CR.UTF-8", "Español — Costa Rica"),
        ("es_PA.UTF-8", "Español — Panamá"),
        ("es_DO.UTF-8", "Español — Rep. Dominicana"),
        ("es_CU.UTF-8", "Español — Cuba"),
    ],
    tr("North America"): [
        ("en_US.UTF-8", "English — United States"),
        ("en_CA.UTF-8", "English — Canada"),
        ("fr_CA.UTF-8", "Français — Canada"),
        ("es_MX.UTF-8", "Español — México"),
    ],
    tr("South America"): [
        ("es_CO.UTF-8", "Español — Colombia"),
        ("es_VE.UTF-8", "Español — Venezuela"),
        ("es_PE.UTF-8", "Español — Perú"),
        ("es_EC.UTF-8", "Español — Ecuador"),
        ("es_CL.UTF-8", "Español — Chile"),
        ("es_AR.UTF-8", "Español — Argentina"),
        ("es_BO.UTF-8", "Español — Bolivia"),
        ("es_UY.UTF-8", "Español — Uruguay"),
        ("pt_BR.UTF-8", "Português — Brasil"),
    ],
    tr("Europe"): [
        ("es_ES.UTF-8", "Español — España"),
        ("pt_PT.UTF-8", "Português — Portugal"),
        ("fr_FR.UTF-8", "Français — France"),
        ("de_DE.UTF-8", "Deutsch — Deutschland"),
        ("it_IT.UTF-8", "Italiano — Italia"),
        ("en_GB.UTF-8", "English — United Kingdom"),
        ("nl_NL.UTF-8", "Nederlands — Nederland"),
        ("pl_PL.UTF-8", "Polski — Polska"),
        ("ru_RU.UTF-8", "Русский — Россия"),
        ("sv_SE.UTF-8", "Svenska — Sverige"),
        ("nb_NO.UTF-8", "Norsk — Norge"),
        ("da_DK.UTF-8", "Dansk — Danmark"),
        ("fi_FI.UTF-8", "Suomi — Suomi"),
        ("cs_CZ.UTF-8", "Čeština — Česká republika"),
        ("hu_HU.UTF-8", "Magyar — Magyarország"),
        ("ro_RO.UTF-8", "Română — România"),
        ("uk_UA.UTF-8", "Українська — Україна"),
        ("tr_TR.UTF-8", "Türkçe — Türkiye"),
    ],
    tr("Asia and Oceania"): [
        ("zh_CN.UTF-8", "中文 — 简体 (China)"),
        ("zh_TW.UTF-8", "中文 — 繁體 (Taiwan)"),
        ("ja_JP.UTF-8", "日本語 — 日本"),
        ("ko_KR.UTF-8", "한국어 — 한국"),
        ("hi_IN.UTF-8", "हिन्दी — भारत"),
        ("th_TH.UTF-8", "ภาษาไทย — ไทย"),
        ("vi_VN.UTF-8", "Tiếng Việt — Việt Nam"),
        ("id_ID.UTF-8", "Bahasa Indonesia"),
        ("ms_MY.UTF-8", "Bahasa Melayu — Malaysia"),
        ("en_AU.UTF-8", "English — Australia"),
        ("en_NZ.UTF-8", "English — New Zealand"),
    ],
    tr("Middle East and Africa"): [
        ("ar_SA.UTF-8", "العربية — السعودية"),
        ("ar_EG.UTF-8", "العربية — مصر"),
        ("fa_IR.UTF-8", "فارسی — ایران"),
        ("he_IL.UTF-8", "עברית — ישראל"),
        ("af_ZA.UTF-8", "Afrikaans — Suid-Afrika"),
        ("sw_KE.UTF-8", "Kiswahili — Kenya"),
    ],
}

KB_LAYOUTS = [
    ("latam",   tr("Latin America")),
    ("es",      tr("Español (España)")),
    ("us",      tr("English (US)")),
    ("gb",      tr("English (UK)")),
    ("de",      tr("Deutsch")),
    ("fr",      tr("Français")),
    ("br",      tr("Português (Brasil)")),
    ("ru",      "Русский"),
    ("it",      tr("Italiano")),
    ("tr",      tr("Türkçe")),
    ("jp",      "日本語"),
    ("ar",      "العربية"),
    ("dvorak",  tr("Dvorak")),
    ("colemak", tr("Colemak")),
]

KB_VARIANTS = {
    "latam": [("", tr("Standard")), ("deadtilde", tr("Dead tilde"))],
    "es":    [("", tr("Standard")), ("deadtilde", tr("Dead tilde")), ("cat", tr("Catalan"))],
    "us":    [("", tr("Standard")), ("intl", tr("International")), ("mac", "Mac")],
    "gb":    [("", tr("Standard")), ("mac", "Mac")],
    "de":    [("", tr("Standard")), ("nodeadkeys", tr("No dead keys"))],
    "fr":    [("", tr("Standard")), ("bepo", tr("Bépo"))],
    "ru":    [("", tr("Standard")), ("phonetic", tr("Phonetic"))],
}

LOCALE_USER = os.path.expanduser("~/.config/locale.conf")


def _current_lang() -> str:
    """Idioma actual."""
    if has_localectl():
        try:
            r = subprocess.run(['localectl', 'status'], capture_output=True, text=True, timeout=4)
            for line in r.stdout.splitlines():
                if tr('LANG=') in line or tr('System Locale') in line:
                    return line.split('=', 1)[-1].strip()
        except Exception:
            pass
    for path in ('/etc/locale.conf', '/etc/rc.conf'):
        try:
            with open(path) as f:
                for line in f:
                    line = line.strip()
                    if line.startswith('LANG='):
                        return line.split('=', 1)[1].strip().strip('"')
        except FileNotFoundError:
            continue
    return os.environ.get('LANG', '')


def _current_keyboard() -> tuple[str, str]:
    """Teclado actual."""
    if has_localectl():
        try:
            r = subprocess.run(['localectl', 'status'], capture_output=True, text=True, timeout=4)
            layout = ''; variant = ''
            for line in r.stdout.splitlines():
                if tr('X11 Layout') in line or tr('VC Keymap') in line:
                    layout = line.split(':', 1)[-1].strip()
                if tr('X11 Variant') in line:
                    variant = line.split(':', 1)[-1].strip()
            if layout:
                return layout, variant
        except Exception:
            pass
    layout = variant = ''
    if which_tool('setxkbmap'):
        try:
            r = subprocess.run(['setxkbmap', '-query'], capture_output=True, text=True, timeout=4)
            for line in r.stdout.splitlines():
                if line.startswith('layout:'):
                    layout = line.split(':', 1)[1].strip().split(',')[0]
                elif line.startswith('variant:'):
                    variant = line.split(':', 1)[1].strip().split(',')[0]
        except Exception:
            pass
    if not layout:
        try:
            with open('/etc/rc.conf') as f:
                for line in f:
                    line = line.strip()
                    if line.startswith('KEYMAP='):
                        layout = line.split('=', 1)[1].strip().strip('"')
                        break
        except FileNotFoundError:
            pass
    return layout, variant


class LocalePanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._applied_lang: str | None = None      # None = aún leyendo el estado
        self._applied_kb: tuple[str, str] | None = None
        self._selected_lang = ""
        self._kb_tested = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll, 1)
        page = QWidget()
        scroll.setWidget(page)
        root = QVBoxLayout(page)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(18)

        self._auth_bar = AuthUnlockBar(self)
        root.addWidget(self._auth_bar)

        # Búsqueda arriba y a todo el ancho: se busca antes de filtrar
        self._search = QLineEdit()
        self._search.setPlaceholderText(tr("Search language"))
        self._search.setClearButtonEnabled(True)
        self._search.setMinimumHeight(36)
        root.addWidget(self._search)

        # Idioma: regiones a la izquierda, lista de idiomas a la derecha
        lang_grp = GroupBox(tr("System language group"))
        lang_lay = QVBoxLayout(lang_grp)
        lang_lay.setSpacing(12)

        cols = QHBoxLayout()
        cols.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(6)
        reg_lbl = QLabel(tr("Region:"))
        reg_lbl.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        left.addWidget(reg_lbl)
        # La lista de regiones sigue siendo el estado (oculta); el mapa la maneja.
        self._continent = QListWidget(self)
        self._continent.hide()
        all_item = QListWidgetItem(tr("All regions"))
        all_item.setData(Qt.ItemDataRole.UserRole, "ALL")
        self._continent.addItem(all_item)
        for cont in LOCALES_BY_CONTINENT:
            it = QListWidgetItem(cont)
            it.setData(Qt.ItemDataRole.UserRole, cont)
            self._continent.addItem(it)
        self._continent.setCurrentRow(0)

        self._map = WorldMap(list(LOCALES_BY_CONTINENT),
                             [len(v) for v in LOCALES_BY_CONTINENT.values()])
        self._map.regionPicked.connect(lambda i: self._continent.setCurrentRow(i + 1))
        left.addWidget(self._map, 1)
        self._all_btn = QPushButton(tr("All regions"))
        self._all_btn.setFlat(True)
        self._all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._all_btn.clicked.connect(lambda: self._continent.setCurrentRow(0))
        left.addWidget(self._all_btn, 0, Qt.AlignmentFlag.AlignLeft)
        cols.addLayout(left, 5)

        right = QVBoxLayout()
        right.setSpacing(6)
        self._count_lbl = QLabel("")
        self._count_lbl.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        right.addWidget(self._count_lbl)
        self._lang_list = QListWidget()
        self._lang_list.setMinimumHeight(260)
        right.addWidget(self._lang_list, 1)
        cols.addLayout(right, 4)
        lang_lay.addLayout(cols)

        # Alcance explícito, antes de aplicar
        scope_row = QHBoxLayout()
        scope_row.setSpacing(12)
        scope_row.addWidget(QLabel(tr("Apply for:")))
        self._scope = Segmented([tr("My user only"), tr("Whole system")])
        self._scope.changed.connect(self._scope_changed)
        scope_row.addWidget(self._scope)
        self._scope_hint = QLabel("")
        self._scope_hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        scope_row.addWidget(self._scope_hint, 1)
        lang_lay.addLayout(scope_row)
        root.addWidget(lang_grp, 1)

        # Teclado: opciones a la izquierda, campo de prueba a la derecha
        kb_grp = GroupBox(tr("Keyboard layout group"))
        kb_lay = QHBoxLayout(kb_grp)
        kb_lay.setSpacing(24)

        kb_form = QFormLayout()
        kb_form.setHorizontalSpacing(16)
        kb_form.setVerticalSpacing(12)
        self._kb_combo = QComboBox()
        for code, label in KB_LAYOUTS:
            self._kb_combo.addItem(label, code)
        self._kb_combo.currentIndexChanged.connect(self._update_variants)
        self._var_combo = QComboBox()
        self._var_combo.currentIndexChanged.connect(self._update_apply_state)
        for c in (self._kb_combo, self._var_combo):
            c.setMinimumWidth(220)
        kb_form.addRow(tr("Layout:"),  self._kb_combo)
        kb_form.addRow(tr("Variant:"), self._var_combo)
        kb_lay.addLayout(kb_form)

        test = QVBoxLayout()
        test.setSpacing(8)
        test_lbl = QLabel(tr("Layout test"))
        test_lbl.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        self._kb_test = QLineEdit()
        self._kb_test.setPlaceholderText(tr("Type here to test your keyboard (ñ, á, ü, ¿…)"))
        self._kb_test.setClearButtonEnabled(True)
        self._kb_test.setMinimumHeight(32)
        test.addWidget(test_lbl)
        test.addWidget(self._kb_test)
        self._try_btn = QPushButton(tr("Try layout"))
        self._try_btn.setFlat(True)
        self._try_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._try_btn.clicked.connect(self._try_layout)
        # setxkbmap solo afecta a sesiones X11; en Wayland no tendría efecto visible.
        self._try_btn.setVisible(bool(which_tool("setxkbmap"))
                                 and QGuiApplication.platformName() == "xcb")
        test.addWidget(self._try_btn, 0, Qt.AlignmentFlag.AlignLeft)
        test.addStretch(1)
        kb_lay.addLayout(test, 1)
        root.addWidget(kb_grp)

        # Barra de acción única
        footer = QWidget()
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(24, 12, 24, 14)
        fl.setSpacing(10)
        self._pending_lbl = QLabel("")
        self._pending_lbl.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        fl.addWidget(self._pending_lbl, 1)
        self._discard_btn = QPushButton(tr("Discard"))
        self._discard_btn.setFlat(True)
        self._discard_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._discard_btn.clicked.connect(self._discard)
        self._apply_btn = PrimaryButton(tr("Apply changes"))
        self._apply_btn.setMinimumWidth(150)
        self._apply_btn.clicked.connect(self.apply_changes)
        fl.addWidget(self._discard_btn)
        fl.addWidget(self._apply_btn)
        sep = Frame(); sep.setFrameShape(QFrame.Shape.HLine)
        outer.addWidget(sep)
        outer.addWidget(footer)
        QShortcut(QKeySequence.StandardKey.Save, self, activated=self.apply_changes)

        self._continent.currentRowChanged.connect(self._rebuild)
        self._search.textChanged.connect(self._rebuild)
        self._lang_list.currentItemChanged.connect(self._lang_picked)
        self._auth_bar.unlocked.connect(self._load_current)

        self._rebuild()
        self._update_variants()
        self._scope_changed()
        self._update_apply_state()
        # El estado actual (localectl / setxkbmap / archivos) se lee en segundo plano: antes se hacía aquí y la sección…
        self._load_current()

    # lista de idiomas

    def _rebuild(self, *_):
        row = self._continent.currentRow()
        cont = self._continent.item(row).data(Qt.ItemDataRole.UserRole) if row >= 0 else "ALL"
        query = self._search.text().strip().lower()
        self._lang_list.setUpdatesEnabled(False)
        self._lang_list.blockSignals(True)
        self._lang_list.clear()
        shown = 0
        for c, entries in LOCALES_BY_CONTINENT.items():
            if cont != "ALL" and c != cont:
                continue
            for code, label in entries:
                if query and query not in label.lower() and query not in code.lower():
                    continue
                current = code == self._applied_lang
                it = QListWidgetItem(label + (f"   ✓ {tr('Current')}" if current else ""))
                it.setData(Qt.ItemDataRole.UserRole, code)
                it.setToolTip(code)
                if current:
                    f = it.font(); f.setBold(True); it.setFont(f)
                self._lang_list.addItem(it)
                if code == self._selected_lang:
                    self._lang_list.setCurrentItem(it)
                shown += 1
        self._lang_list.blockSignals(False)
        self._lang_list.setUpdatesEnabled(True)
        self._count_lbl.setText(f"{shown}")
        self._map.set_region(row - 1 if row > 0 else -1)
        self._map.set_markers(self._selected_lang, self._applied_lang or "")

    def _lang_picked(self, item, _prev=None):
        if item is not None:
            self._selected_lang = item.data(Qt.ItemDataRole.UserRole) or ""
            self._map.set_markers(self._selected_lang, self._applied_lang or "")
            self._update_apply_state()

    def _scope_changed(self, *_):
        system = self._scope.index() == 1
        self._scope_hint.setText(tr("Requires administrator permissions") if system else "")

    # teclado

    def _update_variants(self, *_):
        code = self._kb_combo.currentData() or ''
        variants = KB_VARIANTS.get(code, [("", tr("Standard"))])
        self._var_combo.blockSignals(True)
        self._var_combo.clear()
        for vc, vlabel in variants:
            self._var_combo.addItem(vlabel, vc)
        self._var_combo.blockSignals(False)
        self._update_apply_state()

    def _kb_state(self) -> tuple[str, str]:
        return (self._kb_combo.currentData() or '', self._var_combo.currentData() or '')

    def _try_layout(self):
        """Activa el teclado elegido solo en esta sesión X11 para probarlo."""
        layout, variant = self._kb_state()
        self._run_setxkbmap(layout, variant)
        self._kb_tested = True
        self._kb_test.setFocus()

    @staticmethod
    def _run_setxkbmap(layout: str, variant: str):
        cmd = ["setxkbmap", layout] + (["-variant", variant] if variant else [])
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    # estado actual (en segundo plano)

    def _load_current(self):
        run_async(lambda: (_current_lang(), *_current_keyboard()), self._current_loaded)

    def _current_loaded(self, result):
        if not result:
            return
        lang, layout, variant = result
        self._applied_lang = lang
        if not self._selected_lang:
            self._selected_lang = lang
        self._rebuild()
        self._kb_combo.blockSignals(True)
        idx = self._kb_combo.findData(layout) if layout else -1
        if idx >= 0:
            self._kb_combo.setCurrentIndex(idx)
        self._kb_combo.blockSignals(False)
        self._update_variants()
        if variant:
            idx = self._var_combo.findData(variant)
            if idx >= 0:
                self._var_combo.setCurrentIndex(idx)
        self._applied_kb = self._kb_state()
        self._update_apply_state()

    # cambios pendientes

    def _pending(self) -> list[str]:
        parts = []
        if (self._applied_lang is not None and self._selected_lang
                and self._selected_lang != self._applied_lang):
            parts.append(tr("System language group"))
        if self._applied_kb is not None and self._kb_state() != self._applied_kb:
            parts.append(tr("Keyboard layout group"))
        return parts

    def _update_apply_state(self, *_):
        if not hasattr(self, "_apply_btn"):
            return
        parts = self._pending()
        self._apply_btn.setEnabled(bool(parts))
        self._discard_btn.setEnabled(bool(parts))
        self._pending_lbl.setText(tr("Unapplied changes") + ": " + ", ".join(parts)
                                  if parts else "")

    def _discard(self):
        self._selected_lang = self._applied_lang or ""
        self._rebuild()
        if self._applied_kb is not None:
            layout, variant = self._applied_kb
            self._kb_combo.blockSignals(True)
            idx = self._kb_combo.findData(layout)
            if idx >= 0:
                self._kb_combo.setCurrentIndex(idx)
            self._kb_combo.blockSignals(False)
            self._update_variants()
            idx = self._var_combo.findData(variant)
            if idx >= 0:
                self._var_combo.setCurrentIndex(idx)
            if self._kb_tested and layout:
                self._run_setxkbmap(layout, variant)
                self._kb_tested = False
        self._update_apply_state()

    # acciones

    def apply_changes(self):
        """Acción principal única: aplica idioma y/o teclado pendientes."""
        if (self._applied_lang is not None and self._selected_lang
                and self._selected_lang != self._applied_lang):
            if not self._save_lang():
                return
        if self._applied_kb is not None and self._kb_state() != self._applied_kb:
            self._save_keyboard()
        self._update_apply_state()

    def _save_lang(self) -> bool:
        lang = self._selected_lang
        if not lang:
            QMessageBox.warning(self, tr("No selection"), tr("Select language first"))
            return False
        if self._scope.index() == 0:
            try:
                os.makedirs(os.path.dirname(LOCALE_USER), exist_ok=True)
                with open(LOCALE_USER, 'w') as f:
                    f.write(f'LANG={lang}\n')
            except Exception as e:
                report_privileged_error(self, e)
                return False
            msg = tr("Language saved msg").format(lang=lang)
        else:
            try:
                set_system_language(lang)
            except RuntimeError as e:
                report_privileged_error(self, e)
                return False
            msg = tr("System language msg").format(lang=lang)
        self._applied_lang = lang
        self._rebuild()
        show_toast(self, tr("Language applied"), msg)
        return True

    def _save_keyboard(self) -> bool:
        layout, variant = self._kb_state()
        layout = layout or 'us'
        try:
            set_system_keymap(layout, variant)
        except RuntimeError as e:
            report_privileged_error(self, e)
            return False
        self._applied_kb = self._kb_state()
        self._kb_tested = False
        show_toast(self, tr("Keyboard applied"),
                   tr("Keyboard applied msg").format(layout=self._kb_combo.currentText()))
        return True
