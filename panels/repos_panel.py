"""panels/repos_panel.py — Repositorios XBPS (Void Linux)…"""
import glob
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QCheckBox,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QMessageBox, QTabWidget, QStackedWidget, 
    QLineEdit, QTreeWidget, QTreeWidgetItem, QProgressBar, QPlainTextEdit,
    QFormLayout, QMenu,
)
from PySide6.QtCore import Qt, QTimer, QThread, QEventLoop, Signal

from core.engine import is_void_linux, run_privileged, which_tool
from core.translations import tr, language_signals
from core.dialogs  import StyledDialog, MsgBox, _btn
from core.widgets      import AuthUnlockBar, report_privileged_error
from PySide6.QtGui import QColor, QFont, QPalette
from core.palette import STATUS_OK
from core.theme import GroupBox, set_text_color

# Rutas y constantes XBPS
_XBPS_CONF_DIRS   = ["/etc/xbps.d", "/usr/share/xbps.d"]
_MAIN_CONF        = "/etc/xbps.d/00-repository-main.conf"
_BACKUP_CONF      = "/etc/xbps.d/01-repository-backup.conf"
_MIRRORS_LST      = "/usr/share/xmirror/mirrors.lst"
_DEFAULT_MIRROR   = "https://repo-default.voidlinux.org"

# key interno → nombre del paquete que provee ese repo opcional
_REPO_PACKAGES = {
    "multilib": "void-repo-multilib",
    "nonfree":  "void-repo-nonfree",
}
_REPO_COMBO_PACKAGE = "void-repo-multilib-nonfree"  # solo si ambos activos

# Catálogo de mirrors oficiales
_TIER1 = [
    ("Tier 1", "Europe",       "Helsinki, Finlandia",         "https://repo-fi.voidlinux.org/"),
    ("Tier 1", "Europe",       "Fráncfort, Alemania",         "https://repo-de.voidlinux.org/"),
    ("Tier 1", "Global",       "Fastly Global CDN",           "https://repo-fastly.voidlinux.org/"),
    ("Tier 1", "Norteamérica", "Chicago, EE. UU.",            "https://mirrors.summithq.com/voidlinux/"),
]
_TIER2 = [
    ("Tier 2", "Global",       "Cloudflare Global CDN",       "https://mirrors.cicku.me/voidlinux"),
    ("Tier 2", "Asia",         "China",                       "https://mirror.nju.edu.cn/voidlinux/"),
    ("Tier 2", "Asia",         "Beijing, China",               "https://mirrors.bfsu.edu.cn/voidlinux/"),
    ("Tier 2", "Asia",         "Beijing, China",               "https://mirrors.tuna.tsinghua.edu.cn/voidlinux/"),
    ("Tier 2", "Asia",         "Teherán, Irán",                "https://mirror.mmdbalkhi.ir/void/"),
    ("Tier 2", "Asia",         "Teherán, Irán",                "https://mirrors.kubarcloud.net/voidlinux/"),
    ("Tier 2", "Asia",         "Tokio, Japón",                 "https://repo.jing.rocks/voidlinux/"),
    ("Tier 2", "Asia",         "Singapur",                     "https://mirror.freedif.org/voidlinux/"),
    ("Tier 2", "Asia",         "Corea del Sur",                "https://mirror.heigou.pe.kr/voidlinux/"),
    ("Tier 2", "Asia",         "Hanói, Vietnam",                "https://mirror.meowsmp.net/voidlinux/"),
    ("Tier 2", "Europe",       "Dinamarca",                     "http://ftp.dk.xemacs.org/voidlinux/"),
    ("Tier 2", "Europe",       "Dinamarca",                     "https://mirrors.dotsrc.org/voidlinux/"),
    ("Tier 2", "Europe",       "Grecia",                        "https://ftp.cc.uoc.gr/mirrors/linux/voidlinux/"),
    ("Tier 2", "Europe",       "Italia",                        "https://voidlinux.mirror.garr.it/"),
    ("Tier 2", "Europe",       "Varsovia, Polonia",              "https://void.sakamoto.pl/"),
    ("Tier 2", "Europe",       "Rusia",                          "http://ftp.debian.ru/mirrors/voidlinux/"),
    ("Tier 2", "Europe",       "Rusia",                          "https://mirror.yandex.ru/mirrors/voidlinux/"),
    ("Tier 2", "Europe",       "Suecia",                         "https://ftp.lysator.liu.se/pub/voidlinux/"),
    ("Tier 2", "Europe",       "Suecia",                         "https://mirror.accum.se/mirror/voidlinux/"),
    ("Tier 2", "Europe",       "Berna, Suiza",                   "https://mirror.puzzle.ch/voidlinux/"),
    ("Tier 2", "Norteamérica", "Virginia, EE. UU.",              "https://mirror.vofr.net/voidlinux/"),
    ("Tier 2", "Norteamérica", "Michigan, EE. UU.",              "https://mirrors.lug.mtu.edu/voidlinux/"),
    ("Tier 2", "Oceania",      "Canberra, Australia",            "https://mirror.aarnet.edu.au/pub/voidlinux/"),
    ("Tier 2", "Sudamérica",   "Paranapanema, Brasil",           "https://void.voidbr.org/voidlinux/"),
    ("Tier 2", "Sudamérica",   "Cacoal, Brasil",                 "https://void.voidlinux.com.br/voidlinux/"),
    ("Tier 2", "Sudamérica",   "Quito, Ecuador",                 "https://mirror.linux.ec/voidlinux/"),
]
_TOR = [
    ("Tor", "Europe", "Onion (Lysator), Suecia",   "http://lysator7eknrfl47rlyxvgeamrv7ucefgrrlhk7rouv3sna25asetwid.onion/pub/voidlinux/"),
    ("Tor", "Europe", "Onion (dotsrc), Dinamarca", "http://dotsrccccbidkzg7oc7oj4ugxrlfbt64qebyunxbrgqhxiwj3nl6vcad.onion/"),
]

_BUILTIN_MIRRORS = (
    [(t, c, l, u, False) for (t, c, l, u) in _TIER1] +
    [(t, c, l, u, False) for (t, c, l, u) in _TIER2] +
    [(t, c, l, u, True)  for (t, c, l, u) in _TOR]
)

# Traducción de continentes y países (claves en inglés, ver locales/*.json)
_CONTINENT_EN = {
    "Europe":       "Europe",
    "Asia":         "Asia",
    "Norteamérica": "North America",
    "Sudamérica":   "South America",
    "Oceania":      "Oceania",
    "Global":       "Global network",
}
_CONTINENT_ORDER = ["Europe", "Asia", "Norteamérica", "Sudamérica", "Oceania", "Global"]

_COUNTRY_EN = {
    "Finlandia":      "Finland",
    "Alemania":       "Germany",
    "EE. UU.":        "United States",
    "China":          "China",
    "Irán":           "Iran",
    "Japón":          "Japan",
    "Singapur":       "Singapore",
    "Corea del Sur":  "South Korea",
    "Vietnam":        "Vietnam",
    "Dinamarca":      "Denmark",
    "Grecia":         "Greece",
    "Italia":         "Italy",
    "Polonia":        "Poland",
    "Rusia":          "Russia",
    "Suecia":         "Sweden",
    "Suiza":          "Switzerland",
    "Australia":      "Australia",
    "Brasil":         "Brazil",
    "Ecuador":        "Ecuador",
}
# Códigos ISO 3166-1 alfa-2, usados como distintivo visual del país en la pestaña (más fiable que un emoji de…
_COUNTRY_ISO = {
    "Finland":       "FI",
    "Germany":       "DE",
    "United States": "US",
    "China":         "CN",
    "Iran":          "IR",
    "Japan":         "JP",
    "Singapore":     "SG",
    "South Korea":   "KR",
    "Vietnam":       "VN",
    "Denmark":       "DK",
    "Greece":        "GR",
    "Italy":         "IT",
    "Poland":        "PL",
    "Russia":        "RU",
    "Sweden":        "SE",
    "Switzerland":   "CH",
    "Australia":     "AU",
    "Brazil":        "BR",
    "Ecuador":       "EC",
}
_GLOBAL_BADGE = "CDN"


def _split_location(continent: str, location: str) -> tuple[str | None, str, str]:
    """→ (país_es_o_None, código_de_distintivo, ciudad_o_vacío) Si el continente es 'Global' la entrada es una red…"""
    if continent == "Global":
        return None, _GLOBAL_BADGE, ""
    parts = [p.strip() for p in location.split(",")]
    if len(parts) > 1:
        city, country = parts[0], parts[-1]
    else:
        city, country = "", parts[0]
    badge = _COUNTRY_ISO.get(_COUNTRY_EN.get(country, ""), "•")
    return country, badge, city


def _build_mirror_catalog(rows) -> dict:
    """Agrupa las filas de mirrors por continente → grupo (país o red CDN)."""
    catalog: dict[str, dict] = {}
    for tier, continent, location, url, is_tor in rows:
        country, badge, city = _split_location(continent, location)
        group_key = country if country is not None else location
        group_label = tr(_COUNTRY_EN[country]) if country else location

        cont_bucket = catalog.setdefault(continent, {})
        grp = cont_bucket.setdefault(group_key, {"label": group_label, "badge": badge, "entries": []})
        grp["entries"].append({"tier": tier, "city": city, "url": url, "is_tor": is_tor})
    return catalog


def _repo_line_re():
    return re.compile(r"^\s*repository\s*=\s*(\S+)\s*$")


def _list_repo_files() -> list[tuple[str, str]]:
    """[(ruta_absoluta, url_repositorio), ...] leyendo /etc y /usr/share/xbps.d."""
    seen_names: dict[str, str] = {}
    rx = _repo_line_re()
    for d in _XBPS_CONF_DIRS:
        if not os.path.isdir(d):
            continue
        for path in sorted(glob.glob(os.path.join(d, "*.conf"))):
            name = os.path.basename(path)
            if name in seen_names:
                continue
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        m = rx.match(line)
                        if m:
                            seen_names[name] = (path, m.group(1))
                            break
            except OSError:
                continue
    return list(seen_names.values())


def _xbps_arch() -> str:
    """Arquitectura xbps (p. ej. 'x86_64', 'x86_64-musl', 'aarch64')."""
    exe = which_tool("xbps-uhelper")
    if exe:
        try:
            r = subprocess.run([exe, "arch"], capture_output=True, text=True, timeout=5)
            out = r.stdout.strip()
            if out:
                return out
        except Exception:
            pass
    import platform
    return platform.machine()


def _multilib_supported() -> bool:
    # multilib solo existe para x86_64 con glibc (no musl)
    return _xbps_arch() == "x86_64"


def _repo_enabled(kind: str) -> bool:
    """True si el repositorio oficial `multilib` / `nonfree` está habilitado: por el paquete void-repo-* instalado o…"""
    pkgs = [_REPO_PACKAGES[kind]]
    if _pkg_installed(_REPO_COMBO_PACKAGE):
        return True
    if any(_pkg_installed(pkg) for pkg in pkgs):
        return True
    for _path, url in _list_repo_files():
        parts = [seg for seg in url.lower().replace("\\", "/").split("/") if seg]
        if kind in parts:
            return True
    return False


def _pkg_installed(pkg: str) -> bool:
    exe = which_tool("xbps-query")
    if not exe:
        return False
    try:
        r = subprocess.run([exe, "-p", "pkgver", pkg],
                            capture_output=True, text=True, timeout=5)
        return r.returncode == 0
    except Exception:
        return False


def _local_mirrors_lst() -> list[tuple[str, str, str, str, bool]]:
    """Mirrors adicionales presentes en /usr/share/xmirror/mirrors.lst (por si el paquete `xmirror` local trae…"""
    out = []
    if not os.path.isfile(_MIRRORS_LST):
        return out
    known_urls = {u for (_, _, _, u, _) in _BUILTIN_MIRRORS}
    try:
        with open(_MIRRORS_LST, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.rstrip("\n")
                if not line or line.startswith("#"):
                    continue
                cols = line.split("\t")
                if len(cols) < 2:
                    continue
                region = cols[0].strip()
                url    = cols[1].strip()
                if url in known_urls:
                    continue
                location = cols[2].strip() if len(cols) > 2 else region
                tier     = cols[3].strip() if len(cols) > 3 else "xmirror"
                continent = region if region in _CONTINENT_EN else "Global"
                out.append((tier or "xmirror", continent, location or region, url, ".onion" in url))
    except OSError:
        pass
    return out


# Distintivo de país/red para la sección
def _flag_emoji(iso_code: str) -> str:
    """Convierte un código ISO 3166-1 alfa-2 ('DE', 'FI', ...) en el emoji de bandera correspondiente, combinando…"""
    code = (iso_code or "").strip().upper()
    if len(code) != 2 or not code.isalpha():
        return "🌐"
    return "".join(chr(0x1F1E6 + ord(ch) - ord('A')) for ch in code)


# Edición manual de archivos .conf de /etc/xbps.d (repositorios activos)
def _slugify(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9_-]+", "-", name.strip()).strip("-").lower()
    return base or "custom"


def _blocking(parent, message: str, fn):
    """Ejecuta `fn` en un hilo mostrando un aviso de espera, sin congelar la ventana; relanza en el hilo principal…"""
    from core.dialogs import BusyDialog
    box: dict = {}

    class _Worker(QThread):
        def run(self):
            try:
                box["result"] = fn()
            except Exception as e:
                box["error"] = e

    busy = BusyDialog(message, parent)
    busy.show_and_pump()
    worker = _Worker()
    loop = QEventLoop()
    worker.finished.connect(loop.quit)
    worker.start()
    loop.exec()
    worker.wait()
    busy.close()
    if "error" in box:
        raise box["error"]
    return box.get("result")


def _write_conf_file(path: str, url: str) -> None:
    """Escribe (crea o sobrescribe) un archivo *.conf de xbps.d con una única línea `repository=<url>`, vía pkexec…"""
    content = f"repository={url.strip()}\n"
    with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as tmp:
        tmp.write(content)
        tmp_path = tmp.name
    try:
        run_privileged(["install", "-Dm644", tmp_path, path])
        run_privileged(["xbps-install", "-Sy"])
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _remove_conf_file(path: str) -> None:
    run_privileged(["rm", "-f", path])
    run_privileged(["xbps-install", "-S"])


def _write_conf_files(items: list[tuple[str, str]]) -> None:
    """Escribe varios .conf (ruta, url) y sincroniza una sola vez al final."""
    for path, url in items:
        with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as tmp:
            tmp.write(f"repository={url.strip()}\n")
            tmp_path = tmp.name
        try:
            run_privileged(["install", "-Dm644", tmp_path, path])
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    run_privileged(["xbps-install", "-Sy"])


def _is_locked_repo(path: str, url: str) -> bool:
    """Los repositorios propios de CuerdOS están bloqueados: se muestran pero no se pueden reemplazar, editar ni…"""
    return "cuerdos" in (path + " " + url).lower()


def _override_path(path: str) -> str:
    """Un .conf de /usr/share/xbps.d se sobrescribe con otro del mismo nombre en /etc/xbps.d (xbps da prioridad a…"""
    if path.startswith("/etc/xbps.d/"):
        return path
    return os.path.join("/etc/xbps.d", os.path.basename(path))


def _swap_plan(repos: list[tuple[str, str]], chosen_path: str,
               new_base: str) -> list[tuple[str, str]]:
    """[(ruta_destino, url_nueva)] al reemplazar el repositorio elegido por `new_base`."""
    new_base = new_base.rstrip("/")
    chosen = next((u for p, u in repos if p == chosen_path), "").rstrip("/")
    idx = chosen.find("/current")
    suffix = chosen[idx + len("/current"):] if idx >= 0 else ""
    plan = [(_override_path(chosen_path), f"{new_base}/current{suffix}")]
    if idx >= 0 and not suffix:          # es el principal: arrastra sus parejas
        for path, url in repos:
            u = url.rstrip("/")
            if (path != chosen_path and u.startswith(chosen + "/")
                    and not _is_locked_repo(path, url)):
                plan.append((_override_path(path),
                             new_base + "/current" + u[len(chosen):]))
    return plan


# ══════════════════════════════════════════════════════════════════════════════
class RepoEditDialog(StyledDialog):

    def __init__(self, parent, initial_name: str = "", initial_url: str = "",
                 edit_mode: bool = False):
        title = tr("Edit repository") if edit_mode else tr("Add repository")
        super().__init__(title, parent, min_width=460)
        self.edit_mode = edit_mode
        self.result_name = ""
        self.result_url = ""

        form = QFormLayout()
        self.name_edit = QLineEdit(initial_name)
        self.name_edit.setPlaceholderText(tr("Repo file name placeholder"))
        if edit_mode:
            self.name_edit.setEnabled(False)
        form.addRow(tr("Repo file name"), self.name_edit)

        self.url_edit = QLineEdit(initial_url)
        self.url_edit.setPlaceholderText("https://repo.example.org/current")
        form.addRow(tr("Repo URL"), self.url_edit)
        self.add_body_layout(form)

        hint = QLabel(tr("Add repo hint"))
        hint.setObjectName("InfoLabel")
        hint.setWordWrap(True)
        self.add_body_widget(hint)

        self.add_footer_buttons(
            ok=True, cancel=True,
            ok_label=tr("Save"), cancel_label=tr("Cancel"),
            ok_slot=self._on_save)

    def _on_save(self):
        name = self.name_edit.text().strip()
        url = self.url_edit.text().strip()
        if not name or not url:
            MsgBox.warn(self, tr("Error"), tr("Repo fields required"))
            return
        self.result_name = name
        self.result_url = url
        self.accept()


class RepoSwapDialog(StyledDialog):
    """Lista los repositorios activos para elegir cuál se reemplaza."""

    def __init__(self, parent, new_base: str, repos: list[tuple[str, str]]):
        super().__init__(tr("Change repository"), parent, min_width=760)
        self.new_base = new_base
        self.repos = repos
        self.result_path = ""
        intro = QLabel(tr("Change repository body").format(url=f"{new_base.rstrip('/')}/current"))
        intro.setObjectName("InfoLabel")
        intro.setWordWrap(True)
        self.add_body_widget(intro)

        self.table = QTableWidget(len(repos), 2)
        self.table.setHorizontalHeaderLabels([tr("Repository URL"), tr("Config file")])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        first_free = -1
        for r, (path, url) in enumerate(repos):
            locked = _is_locked_repo(path, url)
            for c, text in enumerate((("🔒 " if locked else "") + url, path)):
                it = QTableWidgetItem(text)
                it.setToolTip(tr("Repository locked tooltip") if locked else url)
                if locked:
                    it.setFlags(it.flags() & ~(Qt.ItemFlag.ItemIsSelectable
                                               | Qt.ItemFlag.ItemIsEnabled))
                self.table.setItem(r, c, it)
            if not locked and first_free < 0:
                first_free = r
        self.add_body_widget(self.table)

        self.plan_lbl = QLabel()
        self.plan_lbl.setObjectName("InfoLabel")
        self.plan_lbl.setWordWrap(True)
        self.add_body_widget(self.plan_lbl)

        self.add_footer_buttons(
            ok=True, cancel=True,
            ok_label=tr("Change repository"), cancel_label=tr("Cancel"),
            ok_slot=self._on_ok)
        self.table.itemSelectionChanged.connect(self._update_plan)
        if first_free >= 0:
            self.table.selectRow(first_free)
        self._update_plan()

    def _chosen_path(self) -> str:
        r = self.table.currentRow()
        item = self.table.item(r, 1) if r >= 0 else None
        if item is None or not (item.flags() & Qt.ItemFlag.ItemIsSelectable):
            return ""
        return item.text()

    def plan(self) -> list[tuple[str, str]]:
        path = self._chosen_path()
        return _swap_plan(self.repos, path, self.new_base) if path else []

    def _update_plan(self) -> None:
        plan = self.plan()
        extra = [os.path.basename(p) for p, _u in plan[1:]]
        self.plan_lbl.setText(
            tr("Swap also updates: {names}").format(names=", ".join(extra)) if extra
            else tr("Swap updates only this repository"))

    def _on_ok(self):
        path = self._chosen_path()
        if not path:
            return
        self.result_path = path
        self.accept()


class BackupPickerDialog(StyledDialog):
    """Setup para elegir del catálogo el mirror que será endpoint de respaldo."""

    def __init__(self, parent, exclude_base: str = "", current: str = ""):
        super().__init__(tr("Backup endpoint setup title"), parent, min_width=640)
        self.result_url = ""
        intro = QLabel(tr("Backup endpoint setup body"))
        intro.setObjectName("InfoLabel")
        intro.setWordWrap(True)
        self.add_body_widget(intro)

        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText(tr("Search mirrors"))
        self.add_body_widget(self.search)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr("Wizard column location"), "Tier", "URL"])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tree.setMinimumHeight(260)
        rows = [r for r in (list(_BUILTIN_MIRRORS) + _local_mirrors_lst())
                if not r[4] and r[3].rstrip("/") != exclude_base.rstrip("/")]
        _populate_mirror_tree(self.tree, rows)
        self.search.textChanged.connect(lambda t: _filter_mirror_tree(self.tree, t))
        self.tree.itemSelectionChanged.connect(self._on_sel)
        self.tree.itemDoubleClicked.connect(lambda *_: self._on_ok())
        self.add_body_widget(self.tree)

        self.hint = QLabel(tr("Backup endpoint none selected"))
        self.hint.setObjectName("InfoLabel")
        self.add_body_widget(self.hint)

        cancel = _btn(tr("Cancel"), "secondary")
        cancel.clicked.connect(self.reject)
        self.ok_btn = _btn(tr("Use as backup endpoint"), "primary")
        self.ok_btn.clicked.connect(self._on_ok)
        self.ok_btn.setEnabled(False)
        self.add_footer_widget(cancel)
        self.add_footer_widget(self.ok_btn)

    def _selected(self) -> dict | None:
        items = self.tree.selectedItems()
        return items[0].data(0, Qt.ItemDataRole.UserRole) if items else None

    def _on_sel(self):
        d = self._selected()
        self.ok_btn.setEnabled(d is not None)
        self.hint.setText(d["url"] if d else tr("Backup endpoint none selected"))

    def _on_ok(self):
        d = self._selected()
        if d:
            self.result_url = d["url"]
            self.accept()


# Repositorio actualmente configurado (para el paso "Comparar")
def _current_repo_line(conf: str = _MAIN_CONF) -> str | None:
    if not os.path.isfile(conf):
        return None
    rx = _repo_line_re()
    try:
        with open(conf, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = rx.match(line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return None


# Test de velocidad real contra el mirror (mismo principio que usa el
def _speed_test_mirror(url: str, arch: str, is_tor: bool,
                        sample_bytes: int = 800_000, timeout: float = 8.0) -> dict:
    if is_tor:
        raise RuntimeError(tr("Wizard test tor unsupported"))
    target = url.rstrip("/") + f"/current/{arch}-repodata"
    req = urllib.request.Request(target, headers={"User-Agent": "Kontrol/1.0"})
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        latency = time.monotonic() - t0
        data = resp.read(sample_bytes)
    total = time.monotonic() - t0
    size_kb = len(data) / 1024
    speed_kbs = size_kb / total if total > 0 else 0.0
    return {"latency_ms": latency * 1000, "size_kb": size_kb,
            "time_s": total, "speed_kbs": speed_kbs}


def _probe_mirror(url: str, arch: str, is_tor: bool, timeout: float = 8.0) -> dict:
    """Comprueba que el mirror responde y sirve un repodata utilizable."""
    if is_tor:
        raise RuntimeError(tr("Wizard test tor unsupported"))
    target = url.rstrip("/") + f"/current/{arch}-repodata"
    req = urllib.request.Request(target, headers={"User-Agent": "Kontrol/1.0"})
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        latency = time.monotonic() - t0
        head = resp.read(4096)
        if not head:
            raise RuntimeError(tr("Repository test empty"))
        return {"code": resp.status, "latency_ms": latency * 1000,
                "length": int(resp.headers.get("Content-Length") or 0),
                "modified": resp.headers.get("Last-Modified", "")}


class _ProbeThread(QThread):
    done  = Signal(dict)
    error = Signal(str)

    def __init__(self, url: str, arch: str, is_tor: bool, parent=None):
        super().__init__(parent)
        self._url, self._arch, self._is_tor = url, arch, is_tor

    def run(self):
        try:
            self.done.emit(_probe_mirror(self._url, self._arch, self._is_tor))
        except Exception as e:
            self.error.emit(str(e))


class _SpeedTestThread(QThread):
    done  = Signal(dict)
    error = Signal(str)

    def __init__(self, url: str, arch: str, is_tor: bool, parent=None):
        super().__init__(parent)
        self._url, self._arch, self._is_tor = url, arch, is_tor

    def run(self):
        try:
            self.done.emit(_speed_test_mirror(self._url, self._arch, self._is_tor))
        except Exception as e:
            self.error.emit(str(e))


class _InstallThread(QThread):
    done  = Signal()
    error = Signal(str)

    def __init__(self, use_xmirror: bool, url: str, write_conf_fn, parent=None):
        super().__init__(parent)
        self._use_xmirror = use_xmirror
        self._url = url
        self._write_conf_fn = write_conf_fn

    def run(self):
        try:
            if self._use_xmirror:
                run_privileged(["xmirror", "-s", self._url])
            else:
                self._write_conf_fn(self._url)
            self.done.emit()
        except Exception as e:
            self.error.emit(str(e))


# Árbol de selección de mirrors, reutilizado por el asistente de instalación
def _populate_mirror_tree(tree: QTreeWidget, rows) -> None:
    catalog = _build_mirror_catalog(rows)
    continents = [c for c in _CONTINENT_ORDER if c in catalog]
    continents += [c for c in catalog if c not in continents]

    for continent in continents:
        groups = catalog[continent]
        cont_item = QTreeWidgetItem([tr(_CONTINENT_EN.get(continent, continent)), "", ""])
        cont_item.setFlags(cont_item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        f = cont_item.font(0)
        f.setBold(True)
        cont_item.setFont(0, f)
        tree.addTopLevelItem(cont_item)

        for group_key in sorted(groups, key=lambda k: groups[k]["label"]):
            grp = groups[group_key]
            entries = sorted(grp["entries"], key=lambda e: (e["tier"], e["city"]))
            for entry in entries:
                loc = f"{entry['city']}, {grp['label']}" if entry["city"] else grp["label"]
                tier_txt = entry["tier"] + ("  ·  Tor/.onion" if entry["is_tor"] else "")
                child = QTreeWidgetItem([loc, tier_txt, entry["url"]])
                child.setData(0, Qt.ItemDataRole.UserRole, {
                    "url": entry["url"], "is_tor": entry["is_tor"],
                    "tier": entry["tier"], "location": loc,
                })
                cont_item.addChild(child)
    tree.expandAll()


def _filter_mirror_tree(tree: QTreeWidget, text: str) -> None:
    text = text.strip().lower()
    for i in range(tree.topLevelItemCount()):
        cont_item = tree.topLevelItem(i)
        any_visible = False
        for j in range(cont_item.childCount()):
            child = cont_item.child(j)
            match = (not text) or any(
                text in child.text(c).lower() for c in range(3))
            child.setHidden(not match)
            any_visible = any_visible or match
        cont_item.setHidden(not any_visible)


# ══════════════════════════════════════════════════════════════════════════════
class MirrorWizardDialog(StyledDialog):

    _STEP_KEYS = [
        "Wizard step select", "Wizard step compare", "Wizard step speedtest",
        "Wizard step install", "Wizard step done",
    ]

    def __init__(self, panel: "ReposPanel", initial_url: str | None, parent=None):
        super().__init__(tr("Install repository wizard title"), parent, min_width=620)
        self.panel = panel
        self._arch = _xbps_arch()
        self._selected: dict | None = None
        self._speed_done = False
        self._speed_result: dict | None = None
        self._install_done = False
        self._speed_thread: _SpeedTestThread | None = None
        self._install_thread: _InstallThread | None = None
        self._step = 0

        self.step_lbl = QLabel()
        f = self.step_lbl.font()
        f.setBold(True)
        self.step_lbl.setFont(f)
        self.add_body_widget(self.step_lbl)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_page_select())
        self.stack.addWidget(self._build_page_compare())
        self.stack.addWidget(self._build_page_speed())
        self.stack.addWidget(self._build_page_install())
        self.stack.addWidget(self._build_page_done())
        self.add_body_widget(self.stack)

        self.cancel_btn = _btn(tr("Cancel"), "secondary")
        self.cancel_btn.clicked.connect(self.reject)
        self.back_btn = _btn(tr("Back"), "secondary")
        self.back_btn.clicked.connect(self._on_back)
        self.next_btn = _btn(tr("Next"), "primary")
        self.next_btn.clicked.connect(self._on_next)
        self.add_footer_widget(self.cancel_btn)
        self.add_footer_widget(self.back_btn)
        self.add_footer_widget(self.next_btn)

        self._select_initial(initial_url)
        self._goto(0)

    # paso 1: seleccionar repositorio
    def _build_page_select(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(tr("Wizard search placeholder"))
        self.search_edit.textChanged.connect(
            lambda t: _filter_mirror_tree(self.select_tree, t))
        lay.addWidget(self.search_edit)

        self.select_tree = QTreeWidget()
        self.select_tree.setHeaderLabels(
            [tr("Wizard column location"), "Tier", "URL"])
        self.select_tree.setRootIsDecorated(True)
        self.select_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.select_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.select_tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.select_tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        rows = list(_BUILTIN_MIRRORS) + _local_mirrors_lst()
        _populate_mirror_tree(self.select_tree, rows)
        self.select_tree.itemSelectionChanged.connect(self._on_tree_selection_changed)
        lay.addWidget(self.select_tree, 1)

        self.select_hint = QLabel(tr("Wizard select none"))
        self.select_hint.setObjectName("InfoLabel")
        lay.addWidget(self.select_hint)
        return page

    def _select_initial(self, initial_url: str | None):
        if not initial_url:
            return
        from PySide6.QtWidgets import QTreeWidgetItemIterator
        iterator = QTreeWidgetItemIterator(self.select_tree)
        while iterator.value():
            item = iterator.value()
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data["url"] == initial_url:
                self.select_tree.setCurrentItem(item)
                break
            iterator += 1

    def _on_tree_selection_changed(self):
        items = self.select_tree.selectedItems()
        data = items[0].data(0, Qt.ItemDataRole.UserRole) if items else None
        self._selected = data
        self.select_hint.setText("" if data else tr("Wizard select none"))
        self._update_nav()

    # paso 2: comparar actual vs nuevo
    def _build_page_compare(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        cur_grp = GroupBox(tr("Wizard current mirror"))
        cur_lay = QVBoxLayout(cur_grp)
        self.compare_current_lbl = QLabel()
        self.compare_current_lbl.setWordWrap(True)
        self.compare_current_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        cur_lay.addWidget(self.compare_current_lbl)
        lay.addWidget(cur_grp)

        new_grp = GroupBox(tr("Wizard new mirror"))
        new_lay = QVBoxLayout(new_grp)
        self.compare_new_lbl = QLabel()
        self.compare_new_lbl.setWordWrap(True)
        self.compare_new_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        new_lay.addWidget(self.compare_new_lbl)
        lay.addWidget(new_grp)

        lay.addStretch()
        return page

    def _fill_compare_page(self):
        current = _current_repo_line()
        self.compare_current_lbl.setText(
            current if current else tr("Wizard no current mirror"))
        if self._selected:
            d = self._selected
            self.compare_new_lbl.setText(f"{d['location']}  ·  {d['tier']}\n{d['url']}")

    # paso 3: test de velocidad
    def _build_page_speed(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        intro = QLabel(tr("Wizard speedtest intro"))
        intro.setObjectName("InfoLabel")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        self.speed_progress = QProgressBar()
        self.speed_progress.setRange(0, 0)
        self.speed_progress.setVisible(False)
        lay.addWidget(self.speed_progress)

        self.speed_result_lbl = QLabel()
        self.speed_result_lbl.setWordWrap(True)
        lay.addWidget(self.speed_result_lbl)

        btn_row = QHBoxLayout()
        self.speed_start_btn = _btn(tr("Wizard start test"), "secondary")
        self.speed_start_btn.clicked.connect(self._start_speed_test)
        btn_row.addWidget(self.speed_start_btn)
        btn_row.addStretch()
        lay.addLayout(btn_row)

        lay.addStretch()
        return page

    def _reset_speed_page(self):
        self._speed_done = False
        self._speed_result = None
        self.speed_progress.setVisible(False)
        self.speed_result_lbl.setText("")
        self.speed_start_btn.setText(tr("Wizard start test"))
        self.speed_start_btn.setEnabled(True)
        self._start_speed_test()

    def _start_speed_test(self):
        if not self._selected:
            return
        self.speed_start_btn.setEnabled(False)
        self.speed_progress.setVisible(True)
        self.speed_result_lbl.setText(tr("Wizard testing"))
        self._speed_thread = _SpeedTestThread(
            self._selected["url"], self._arch, self._selected["is_tor"], self)
        self._speed_thread.done.connect(self._on_speed_done)
        self._speed_thread.error.connect(self._on_speed_error)
        self._speed_thread.start()

    def _on_speed_done(self, result: dict):
        self._speed_result = result
        self._speed_done = True
        self.speed_progress.setVisible(False)
        self.speed_start_btn.setText(tr("Wizard retry test"))
        self.speed_start_btn.setEnabled(True)
        self.speed_result_lbl.setText(
            f"{tr('Wizard test latency')}: {result['latency_ms']:.0f} ms   ·   "
            f"{tr('Wizard test speed')}: {result['speed_kbs']:.0f} KB/s   ·   "
            f"{tr('Wizard test sample')}: {result['size_kb']:.0f} KB")
        self._update_nav()

    def _on_speed_error(self, error: str):
        self._speed_done = True
        self._speed_result = None
        self.speed_progress.setVisible(False)
        self.speed_start_btn.setText(tr("Wizard retry test"))
        self.speed_start_btn.setEnabled(True)
        self.speed_result_lbl.setText(tr("Wizard test failed").format(error=error))
        self._update_nav()

    # paso 4: instalación
    def _build_page_install(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        self.install_summary_lbl = QLabel()
        self.install_summary_lbl.setObjectName("InfoLabel")
        self.install_summary_lbl.setWordWrap(True)
        lay.addWidget(self.install_summary_lbl)

        self.install_progress = QProgressBar()
        self.install_progress.setRange(0, 0)
        self.install_progress.setVisible(False)
        lay.addWidget(self.install_progress)

        self.install_log = QPlainTextEdit()
        self.install_log.setReadOnly(True)
        self.install_log.setMaximumHeight(90)
        lay.addWidget(self.install_log)

        btn_row = QHBoxLayout()
        self.install_start_btn = _btn(tr("Wizard start install"), "primary")
        self.install_start_btn.clicked.connect(self._start_install)
        btn_row.addWidget(self.install_start_btn)
        btn_row.addStretch()
        lay.addLayout(btn_row)

        lay.addStretch()
        return page

    def _reset_install_page(self):
        self._install_done = False
        d = self._selected
        if self.panel._has_xmirror:
            self.install_summary_lbl.setText(
                tr("Wizard install summary") + "\n" +
                tr("Wizard install action xmirror").format(url=d["url"]))
        else:
            self.install_summary_lbl.setText(
                tr("Wizard install summary") + "\n" +
                tr("Wizard install action manual").format(
                    url=d["url"].rstrip("/"), conf=_MAIN_CONF))
        self.install_log.clear()
        self.install_progress.setVisible(False)
        self.install_start_btn.setText(tr("Wizard start install"))
        self.install_start_btn.setEnabled(True)

    def _start_install(self):
        if not self._selected:
            return
        self.install_start_btn.setEnabled(False)
        self.install_progress.setVisible(True)
        self.install_log.appendPlainText(tr("Wizard installing"))
        self._install_thread = _InstallThread(
            self.panel._has_xmirror, self._selected["url"],
            self.panel._write_main_conf, self)
        self._install_thread.done.connect(self._on_install_done)
        self._install_thread.error.connect(self._on_install_error)
        self._install_thread.start()

    def _on_install_done(self):
        self._install_done = True
        self.install_progress.setVisible(False)
        self.install_log.appendPlainText(tr("Wizard install ok"))
        self.install_start_btn.setEnabled(False)
        self._update_nav()

    def _on_install_error(self, error: str):
        self._install_done = False
        self.install_progress.setVisible(False)
        self.install_log.appendPlainText(tr("Wizard install failed").format(error=error))
        self.install_start_btn.setText(tr("Wizard start install"))
        self.install_start_btn.setEnabled(True)
        self._update_nav()

    # paso 5: listo
    def _build_page_done(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.done_title_lbl = QLabel()
        f = self.done_title_lbl.font()
        f.setPointSize(f.pointSize() + 2)
        f.setBold(True)
        self.done_title_lbl.setFont(f)
        self.done_title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.done_title_lbl)
        self.done_body_lbl = QLabel()
        self.done_body_lbl.setWordWrap(True)
        self.done_body_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.done_body_lbl)
        lay.addStretch()
        return page

    def _fill_done_page(self):
        self.done_title_lbl.setText(tr("Wizard done title"))
        url = self._selected["url"] if self._selected else ""
        self.done_body_lbl.setText(tr("Wizard done body").format(url=url))

    # navegación
    def _can_advance(self) -> bool:
        if self._step == 0:
            return self._selected is not None
        if self._step == 2:
            return self._speed_done
        if self._step == 3:
            return self._install_done
        return True

    def _update_nav(self):
        self.next_btn.setEnabled(self._can_advance())

    def _goto(self, step: int):
        self._step = step
        self.stack.setCurrentIndex(step)
        title = tr(self._STEP_KEYS[step])
        self.step_lbl.setText(
            tr("Wizard step label").format(n=step + 1, total=5, title=title))

        if step == 1:
            self._fill_compare_page()
        elif step == 2:
            self._reset_speed_page()
        elif step == 3:
            self._reset_install_page()
        elif step == 4:
            self._fill_done_page()

        self.back_btn.setVisible(step not in (0, 4))
        self.cancel_btn.setVisible(step != 4)
        self.next_btn.setText(tr("Wizard finish") if step == 4 else tr("Next"))
        self._update_nav()

    def _on_back(self):
        if self._step > 0:
            self._goto(self._step - 1)

    def _on_next(self):
        if self._step == 4:
            self.accept()
            return
        if not self._can_advance():
            return
        self._goto(self._step + 1)


class ReposPanel(QWidget):

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.setContentsMargins(12, 12, 12, 12)

        self._auth_bar = AuthUnlockBar(self)
        lay.addWidget(self._auth_bar)
        self._auth_bar.unlocked.connect(self.load)

        self._void = is_void_linux()
        self._has_xmirror = bool(which_tool("xmirror"))

        info = QLabel(tr("Void repos info") if self._void else tr("Void repos not detected"))
        info.setObjectName("InfoLabel")
        info.setWordWrap(True)
        lay.addWidget(info)

        # Secciones como pestañas de nivel superior
        self.sections = QTabWidget()
        self.sections.setDocumentMode(True)
        lay.addWidget(self.sections, 1)

        self._continent_items: list[tuple[QTreeWidgetItem, str]] = []
        self._mirror_job: QThread | None = None
        self._has_backup = False

        self.sections.addTab(self._build_mirror_section(), tr("Main repository mirror"))
        self.sections.addTab(self._build_extra_section(), tr("Additional repositories"))
        self.sections.addTab(self._build_active_section(), tr("Active repositories"))

        language_signals.language_changed.connect(self._retranslate_tabs)

        if not self._void:
            for w in (self.mirror_tree, self.mirror_search, self.install_mirror_btn,
                      self.reset_mirror_btn, self.change_repo_btn,
                      self.multilib_chk, self.nonfree_chk, self.backup_chk,
                      self.change_backup_btn,
                      self.apply_extra_btn, self.refresh_btn, self.sync_btn,
                      self.add_repo_btn, self.edit_repo_btn, self.delete_repo_btn):
                w.setEnabled(False)

        self.load()

    # pestaña: mirror del repositorio principal
    def _build_mirror_section(self) -> QWidget:
        page = QWidget()
        mlay = QVBoxLayout(page)
        mlay.setContentsMargins(10, 10, 10, 10)
        mlay.setSpacing(8)

        top = QHBoxLayout()
        self.mirror_search = QLineEdit()
        self.mirror_search.setClearButtonEnabled(True)
        self.mirror_search.setPlaceholderText(tr("Search mirrors"))
        self.mirror_search.textChanged.connect(self._filter_mirrors)
        top.addWidget(self.mirror_search, 1)
        self.install_mirror_btn = QPushButton(tr("Install repository"))
        self.install_mirror_btn.clicked.connect(self._open_install_wizard)
        self.change_repo_btn = QPushButton(tr("Change repository"))
        self.change_repo_btn.setObjectName("SecBtn")
        self.change_repo_btn.clicked.connect(self._change_repository)
        self.reset_mirror_btn = QPushButton(tr("Reset to default"))
        self.reset_mirror_btn.setObjectName("SecBtn")
        self.reset_mirror_btn.clicked.connect(self._reset_mirror)
        for b in (self.install_mirror_btn, self.change_repo_btn,
                  self.reset_mirror_btn):
            top.addWidget(b)
        mlay.addLayout(top)

        self.mirror_tree = QTreeWidget()
        self.mirror_tree.setHeaderHidden(True)
        self.mirror_tree.setColumnCount(2)
        self.mirror_tree.setUniformRowHeights(True)
        self.mirror_tree.setAlternatingRowColors(True)
        self.mirror_tree.setIndentation(18)
        self.mirror_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.mirror_tree.header().setStretchLastSection(False)
        self.mirror_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.mirror_tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._build_mirror_tree()
        mlay.addWidget(self.mirror_tree, 1)

        self.mirror_result_lbl = QLabel()
        self.mirror_result_lbl.setWordWrap(True)
        self.mirror_result_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        mlay.addWidget(self.mirror_result_lbl)

        self.backup_lbl = QLabel()
        self.backup_lbl.setObjectName("InfoLabel")
        self.backup_lbl.setWordWrap(True)
        self.backup_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        mlay.addWidget(self.backup_lbl)

        self.mirror_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.mirror_tree.customContextMenuRequested.connect(self._mirror_menu)

        if not self._has_xmirror:
            note = QLabel(tr("xmirror not installed"))
            note.setObjectName("InfoLabel")
            note.setWordWrap(True)
            mlay.addWidget(note)

        tor_note = QLabel(tr("Tor mirrors note"))
        tor_note.setObjectName("InfoLabel")
        tor_note.setWordWrap(True)
        mlay.addWidget(tor_note)

        return page

    # pestaña: repositorios adicionales (multilib / nonfree)
    def _build_extra_section(self) -> QWidget:
        page = QWidget()
        elay = QVBoxLayout(page)
        elay.setContentsMargins(10, 10, 10, 10)
        elay.setSpacing(8)

        self.multilib_chk = QCheckBox(tr("Multilib (32-bit packages, x86_64)"))
        self.nonfree_chk  = QCheckBox(tr("Non-free (restrictive licenses)"))
        self.multilib_status = QLabel()
        self.nonfree_status = QLabel()
        for chk, status in ((self.multilib_chk, self.multilib_status),
                            (self.nonfree_chk, self.nonfree_status)):
            row = QHBoxLayout()
            row.addWidget(chk)
            row.addStretch()
            row.addWidget(status)
            elay.addLayout(row)

        if not _multilib_supported():
            self.multilib_chk.setEnabled(False)
            self.multilib_chk.setToolTip(tr("Multilib unavailable arch"))

        self.nonfree_note = QLabel(tr("Nonfree disclaimer"))
        self.nonfree_note.setObjectName("InfoLabel")
        self.nonfree_note.setWordWrap(True)
        elay.addWidget(self.nonfree_note)

        self.nonfree_chk.toggled.connect(self._on_nonfree_toggled)

        # Endpoint de respaldo (repositorio alterno si el principal cae)
        self.backup_chk = QCheckBox(tr("Enable backup endpoint"))
        self.backup_status = QLabel()
        self.backup_status.setWordWrap(True)
        brow = QHBoxLayout()
        brow.addWidget(self.backup_chk)
        brow.addStretch()
        brow.addWidget(self.backup_status)
        elay.addLayout(brow)
        self.backup_note = QLabel(tr("Backup endpoint note"))
        self.backup_note.setObjectName("InfoLabel")
        self.backup_note.setWordWrap(True)
        elay.addWidget(self.backup_note)
        self.change_backup_btn = QPushButton(tr("Change backup endpoint"))
        self.change_backup_btn.setObjectName("SecBtn")
        self.change_backup_btn.clicked.connect(self._change_backup)
        crow = QHBoxLayout()
        crow.addWidget(self.change_backup_btn)
        crow.addStretch()
        elay.addLayout(crow)

        extra_btns = QHBoxLayout()
        self.apply_extra_btn = QPushButton(tr("Apply"))
        self.apply_extra_btn.clicked.connect(self._apply_extra_repos)
        extra_btns.addWidget(self.apply_extra_btn)
        extra_btns.addStretch()
        elay.addLayout(extra_btns)
        elay.addStretch()

        return page

    # pestaña: repositorios activos
    def _build_active_section(self) -> QWidget:
        page = QWidget()
        alay = QVBoxLayout(page)
        alay.setContentsMargins(10, 10, 10, 10)
        alay.setSpacing(8)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([tr("Repository URL"), tr("Config file")])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.itemSelectionChanged.connect(self._update_active_repo_buttons)
        alay.addWidget(self.table, 1)

        table_btns = QHBoxLayout()
        self.add_repo_btn = QPushButton(tr("Add repository"))
        self.add_repo_btn.clicked.connect(self._add_repo)
        self.edit_repo_btn = QPushButton(tr("Edit repository"))
        self.edit_repo_btn.setObjectName("SecBtn")
        self.edit_repo_btn.clicked.connect(self._edit_selected_repo)
        self.delete_repo_btn = QPushButton(tr("Delete repository"))
        self.delete_repo_btn.setObjectName("SecBtn")
        self.delete_repo_btn.clicked.connect(self._delete_selected_repo)
        self.refresh_btn = QPushButton(tr("Refresh"))
        self.refresh_btn.setObjectName("SecBtn")
        self.refresh_btn.clicked.connect(self.load)
        self.sync_btn = QPushButton(tr("Sync repositories"))
        self.sync_btn.setObjectName("SecBtn")
        self.sync_btn.clicked.connect(self._sync_repos)
        table_btns.addWidget(self.add_repo_btn)
        table_btns.addWidget(self.edit_repo_btn)
        table_btns.addWidget(self.delete_repo_btn)
        table_btns.addStretch()
        table_btns.addWidget(self.refresh_btn)
        table_btns.addWidget(self.sync_btn)
        alay.addLayout(table_btns)

        self._update_active_repo_buttons()
        return page

    # asistente de instalación
    def _open_install_wizard(self):
        wiz = MirrorWizardDialog(self, self._selected_mirror_url(), self)
        if wiz.exec() == wiz.DialogCode.Accepted and wiz._install_done:
            sb = self._status_bar()
            if sb:
                sb.showMessage(tr("Mirror applied").format(url=wiz._selected["url"]))
        self.load()

    # retraducción de pestañas al cambiar de idioma
    def _retranslate_tabs(self, _lang: str = "") -> None:
        self.sections.setTabText(0, tr("Main repository mirror"))
        self.sections.setTabText(1, tr("Additional repositories"))
        self.sections.setTabText(2, tr("Active repositories"))
        for item, continent in self._continent_items:
            item.setText(0, tr(_CONTINENT_EN.get(continent, continent)))
        self.install_mirror_btn.setText(tr("Install repository"))
        self.backup_chk.setText(tr("Enable backup endpoint"))
        self.backup_note.setText(tr("Backup endpoint note"))
        self.change_backup_btn.setText(tr("Change backup endpoint"))
        self.change_repo_btn.setText(tr("Change repository"))
        self.reset_mirror_btn.setText(tr("Reset to default"))
        self.mirror_search.setPlaceholderText(tr("Search mirrors"))
        self._update_backup_label()

    # árbol de mirrors
    def _build_mirror_tree(self):
        """Continente → país (o red CDN, con bandera y recuento) → mirror."""
        rows = list(_BUILTIN_MIRRORS) + _local_mirrors_lst()
        catalog = _build_mirror_catalog(rows)
        continents = [c for c in _CONTINENT_ORDER if c in catalog]
        continents += [c for c in catalog if c not in continents]

        bold = QFont(self.mirror_tree.font())
        bold.setBold(True)
        muted = self.palette().color(QPalette.ColorRole.PlaceholderText)
        not_selectable = ~Qt.ItemFlag.ItemIsSelectable

        for continent in continents:
            groups = catalog[continent]
            cont_item = QTreeWidgetItem(
                [tr(_CONTINENT_EN.get(continent, continent)), ""])
            cont_item.setFont(0, bold)
            cont_item.setFlags(cont_item.flags() & not_selectable)
            self.mirror_tree.addTopLevelItem(cont_item)
            self._continent_items.append((cont_item, continent))

            for group_key in sorted(groups, key=lambda k: groups[k]["label"]):
                grp = groups[group_key]
                entries = sorted(grp["entries"], key=lambda e: (e["tier"], e["city"]))
                group_item = QTreeWidgetItem(
                    [f"{_flag_emoji(grp['badge'])}  {grp['label']}  ({len(entries)})", ""])
                group_item.setFont(0, bold)
                group_item.setFlags(group_item.flags() & not_selectable)
                cont_item.addChild(group_item)
                for entry in entries:
                    label = entry["city"] or entry["tier"]
                    text = f"{label}  ·  {entry['tier']}"
                    if entry["is_tor"]:
                        text += "  ·  Tor/.onion"
                    leaf = QTreeWidgetItem([text, entry["url"]])
                    leaf.setForeground(1, muted)
                    leaf.setToolTip(0, entry["url"])
                    leaf.setData(0, Qt.ItemDataRole.UserRole,
                                 (entry["url"], entry["is_tor"]))
                    group_item.addChild(leaf)
        # Todo colapsado: solo se ven los continentes hasta que se abre uno.

    def _filter_mirrors(self, text: str) -> None:
        text = text.strip().lower()
        tree = self.mirror_tree
        for i in range(tree.topLevelItemCount()):
            cont = tree.topLevelItem(i)
            cont_visible = False
            for j in range(cont.childCount()):
                grp = cont.child(j)
                grp_visible = False
                for k in range(grp.childCount()):
                    leaf = grp.child(k)
                    match = (not text) or text in (
                        leaf.text(0) + " " + leaf.text(1) + " " + grp.text(0)).lower()
                    leaf.setHidden(not match)
                    grp_visible = grp_visible or match
                grp.setHidden(not grp_visible)
                if text:
                    grp.setExpanded(grp_visible)
                cont_visible = cont_visible or grp_visible
            cont.setHidden(not cont_visible)
            if text:
                cont.setExpanded(cont_visible)

    def load(self):
        if not self._void:
            return
        self.multilib_chk.blockSignals(True)
        self.nonfree_chk.blockSignals(True)
        ml_on = _multilib_supported() and _repo_enabled("multilib")
        nf_on = _repo_enabled("nonfree")
        self.multilib_chk.setChecked(ml_on)
        self.nonfree_chk.setChecked(nf_on)
        for status, on in ((self.multilib_status, ml_on), (self.nonfree_status, nf_on)):
            status.setText(("● " + tr("Repository enabled")) if on
                           else ("○ " + tr("Repository not enabled")))
            set_text_color(status, QColor(STATUS_OK) if on
                           else self.palette().color(QPalette.ColorRole.PlaceholderText))
        self.multilib_chk.blockSignals(False)
        self.nonfree_chk.blockSignals(False)

        self.table.setRowCount(0)
        for path, url in _list_repo_files():
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, 0, QTableWidgetItem(url))
            self.table.setItem(r, 1, QTableWidgetItem(path))
        self._update_active_repo_buttons()
        self._update_backup_label()

    def _status_bar(self):
        w = self.window()
        if hasattr(w, 'statusBar'):
            return w.statusBar()
        return None

    # acciones sobre el servidor seleccionado
    def _selected_mirror(self) -> tuple[str, bool] | None:
        item = self.mirror_tree.currentItem()
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        return (data[0], data[1]) if data else None

    def _update_backup_label(self) -> None:
        backup = _current_repo_line(_BACKUP_CONF) if self._void else None
        self.backup_lbl.setText(
            tr("Backup endpoint: {url}").format(url=backup) if backup
            else tr("No backup endpoint"))
        self._has_backup = bool(backup)
        if hasattr(self, "backup_chk"):
            self.backup_chk.blockSignals(True)
            self.backup_chk.setChecked(bool(backup))
            self.backup_chk.blockSignals(False)
            self.change_backup_btn.setEnabled(self._void and bool(backup))
            self.backup_status.setText(
                ("● " + tr("Repository enabled")) if backup
                else ("○ " + tr("Repository not enabled")))
            set_text_color(self.backup_status, QColor(STATUS_OK) if backup
                           else self.palette().color(QPalette.ColorRole.PlaceholderText))

    def _mirror_menu(self, pos) -> None:
        item = self.mirror_tree.itemAt(pos)
        if item is None or item.data(0, Qt.ItemDataRole.UserRole) is None:
            return
        self.mirror_tree.setCurrentItem(item)
        if not self._void:
            return
        busy = self._mirror_job is not None
        menu = QMenu(self)
        for label, slot in ((tr("Test repository"), self._probe_selected),
                            (tr("Speed test"), self._speed_selected),
                            (tr("Use as backup endpoint"), self._set_backup_selected)):
            menu.addAction(label, slot).setEnabled(not busy)
        if self._has_backup:
            menu.addSeparator()
            menu.addAction(tr("Remove backup endpoint"),
                           self._remove_backup).setEnabled(not busy)
        menu.exec(self.mirror_tree.viewport().mapToGlobal(pos))

    def _start_mirror_job(self, thread: QThread, on_done, on_error) -> None:
        self._mirror_job = thread
        thread.done.connect(on_done)
        thread.error.connect(on_error)
        thread.finished.connect(self._mirror_job_finished)
        thread.start()

    def _mirror_job_finished(self) -> None:
        job, self._mirror_job = self._mirror_job, None
        if job is not None:
            job.deleteLater()

    def _probe_selected(self) -> None:
        sel = self._selected_mirror()
        if not sel or self._mirror_job:
            return
        self.mirror_result_lbl.setText(tr("Testing repository…"))
        self._start_mirror_job(
            _ProbeThread(sel[0], _xbps_arch(), sel[1], self),
            self._on_probe_done, self._on_mirror_error)

    def _on_probe_done(self, r: dict) -> None:
        text = (f"✔ {tr('Repository OK')}  ·  HTTP {r['code']}  ·  "
                f"{tr('Wizard test latency')}: {r['latency_ms']:.0f} ms")
        if r["modified"]:
            text += f"  ·  {tr('Last modified')}: {r['modified']}"
        self.mirror_result_lbl.setText(text)

    def _on_mirror_error(self, error: str) -> None:
        self.mirror_result_lbl.setText(
            "✘ " + tr("Wizard test failed").format(error=error))

    def _speed_selected(self) -> None:
        sel = self._selected_mirror()
        if not sel or self._mirror_job:
            return
        self.mirror_result_lbl.setText(tr("Wizard testing"))
        self._start_mirror_job(
            _SpeedTestThread(sel[0], _xbps_arch(), sel[1], self),
            self._on_speed_selected_done, self._on_mirror_error)

    def _on_speed_selected_done(self, r: dict) -> None:
        self.mirror_result_lbl.setText(
            f"{tr('Wizard test latency')}: {r['latency_ms']:.0f} ms   ·   "
            f"{tr('Wizard test speed')}: {r['speed_kbs']:.0f} KB/s   ·   "
            f"{tr('Wizard test sample')}: {r['size_kb']:.0f} KB")

    def _set_backup_selected(self) -> None:
        sel = self._selected_mirror()
        if not sel or self._mirror_job:
            return
        url, is_tor = sel
        if is_tor:
            MsgBox.warn(self, tr("Error"), tr("Backup tor unsupported"))
            return
        self._install_backup(url.rstrip("/"), confirm=True)

    def _main_base(self) -> str:
        main = (_current_repo_line() or "").rstrip("/")
        return main[:-len("/current")] if main.endswith("/current") else main

    def _install_backup(self, base: str, confirm: bool) -> bool:
        """Prueba el mirror y lo escribe como endpoint de respaldo (reemplaza al anterior, si lo hubiera)."""
        if base == self._main_base():
            MsgBox.warn(self, tr("Error"), tr("Backup same as main"))
            return False
        # Se prueba antes de escribirlo: un respaldo caído no sirve de nada.
        try:
            _blocking(self, tr("Testing repository…"),
                      lambda: _probe_mirror(base, _xbps_arch(), False))
        except Exception as e:
            if not MsgBox.confirm(
                    self, tr("Backup test failed title"),
                    tr("Backup test failed body").format(error=e)):
                return False
        if confirm and not MsgBox.confirm(
                self, tr("Backup confirm title"),
                tr("Backup confirm body").format(url=base)):
            return False
        ok = False
        try:
            _blocking(self, tr("Applying changes…"),
                      lambda: _write_conf_file(_BACKUP_CONF, f"{base}/current"))
            ok = True
            sb = self._status_bar()
            if sb:
                sb.showMessage(tr("Backup endpoint set: {url}").format(url=base))
        except Exception as e:
            report_privileged_error(self, e)
        QTimer.singleShot(400, self.load)
        return ok

    def _pick_backup(self) -> bool:
        """Abre el setup del catálogo; True si se eligió y se aplicó uno."""
        dlg = BackupPickerDialog(self, exclude_base=self._main_base())
        if dlg.exec() != dlg.DialogCode.Accepted or not dlg.result_url:
            return False
        return self._install_backup(dlg.result_url.rstrip("/"), confirm=False)

    def _change_backup(self) -> None:
        self._pick_backup()

    def _change_repository(self) -> None:
        sel = self._selected_mirror()
        if not sel:
            MsgBox.warn(self, tr("Error"), tr("Select a mirror first"))
            return
        repos = _list_repo_files()
        if not repos:
            MsgBox.warn(self, tr("Error"), tr("No active repositories"))
            return
        base = sel[0].rstrip("/")
        dlg = RepoSwapDialog(self, base, repos)
        if dlg.exec() != dlg.DialogCode.Accepted or not dlg.result_path:
            return
        plan = dlg.plan()
        try:
            _blocking(self, tr("Applying changes…"),
                      lambda: _write_conf_files(plan))
            sb = self._status_bar()
            if sb:
                sb.showMessage(tr("Mirror applied").format(url=base))
        except Exception as e:
            report_privileged_error(self, e)
        QTimer.singleShot(400, self.load)

    def _remove_backup(self) -> None:
        if self._mirror_job or not _current_repo_line(_BACKUP_CONF):
            return
        if not MsgBox.confirm(self, tr("Remove backup endpoint"),
                              tr("Backup remove body")):
            return
        try:
            _blocking(self, tr("Applying changes…"),
                      lambda: _remove_conf_file(_BACKUP_CONF))
            sb = self._status_bar()
            if sb:
                sb.showMessage(tr("Backup endpoint removed"))
        except Exception as e:
            report_privileged_error(self, e)
        QTimer.singleShot(400, self.load)

    # mirror
    def _selected_mirror_url(self) -> str | None:
        item = self.mirror_tree.currentItem()
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        return data[0] if data else None

    def _reset_mirror(self):
        try:
            if self._has_xmirror:
                run_privileged(["xmirror", "-d"])
            else:
                self._write_main_conf(_DEFAULT_MIRROR)
        except Exception as e:
            report_privileged_error(self, e)
        finally:
            QTimer.singleShot(400, self.load)

    def _write_main_conf(self, base_url: str):
        """Fallback sin xmirror: escribe /etc/xbps.d/00-repository-main.conf."""
        content = f"repository={base_url.rstrip('/')}/current\n"
        with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as tmp:
            tmp.write(content)
            tmp_path = tmp.name
        try:
            run_privileged(["install", "-Dm644", tmp_path, _MAIN_CONF])
            run_privileged(["xbps-install", "-Sy"])
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    # multilib / nonfree
    def _on_nonfree_toggled(self, checked: bool):
        """Al marcar 'Non-free' se exige una confirmación explícita: el equipo de CuerdOS no se hace responsable de…"""
        if not checked:
            return
        accepted = MsgBox.confirm(
            self, tr("Nonfree confirm title"), tr("Nonfree confirm body"))
        if not accepted:
            self.nonfree_chk.blockSignals(True)
            self.nonfree_chk.setChecked(False)
            self.nonfree_chk.blockSignals(False)

    def _apply_extra_repos(self):
        want_multilib = self.multilib_chk.isChecked() and self.multilib_chk.isEnabled()
        want_nonfree  = self.nonfree_chk.isChecked()

        actions = []
        actions.append(self._toggle_pkg_cmd(_REPO_PACKAGES["multilib"], want_multilib))
        actions.append(self._toggle_pkg_cmd(_REPO_PACKAGES["nonfree"],  want_nonfree))

        # el repo combinado multilib+nonfree solo tiene sentido si ambos están activos
        want_combo = want_multilib and want_nonfree
        actions.append(self._toggle_pkg_cmd(_REPO_COMBO_PACKAGE, want_combo,
                                             ignore_errors=True))

        # Endpoint de respaldo: al activar se abre el setup del catálogo; si no se elige ninguno, no se activa (la…
        want_backup = self.backup_chk.isChecked()
        have_backup = bool(_current_repo_line(_BACKUP_CONF))
        if want_backup and not have_backup:
            self._pick_backup()
        elif not want_backup and have_backup:
            try:
                _blocking(self, tr("Applying changes…"),
                          lambda: _remove_conf_file(_BACKUP_CONF))
                sb = self._status_bar()
                if sb:
                    sb.showMessage(tr("Backup endpoint removed"))
            except Exception as e:
                report_privileged_error(self, e)
            QTimer.singleShot(400, self.load)
        self._update_backup_label()

        errors = []
        for cmd, ignore_errors in actions:
            if cmd is None:
                continue
            try:
                run_privileged(cmd)
            except Exception as e:
                if not ignore_errors:
                    errors.append(str(e))

        if errors:
            QMessageBox.critical(self, tr("Error"), "\n".join(errors))
        else:
            sb = self._status_bar()
            if sb:
                sb.showMessage(tr("Repositories updated"))
        QTimer.singleShot(400, self.load)

    @staticmethod
    def _toggle_pkg_cmd(pkg: str, want_installed: bool, ignore_errors: bool = False):
        installed = _pkg_installed(pkg)
        if want_installed and not installed:
            return (["xbps-install", "-Sy", pkg], ignore_errors)
        if not want_installed and installed:
            return (["xbps-remove", "-y", pkg], ignore_errors)
        return (None, ignore_errors)

    def _sync_repos(self):
        try:
            _blocking(self, tr("Applying changes…"),
                      lambda: run_privileged(["xbps-install", "-Sy"]))
            sb = self._status_bar()
            if sb:
                sb.showMessage(tr("Repositories synced"))
        except Exception as e:
            report_privileged_error(self, e)
        finally:
            QTimer.singleShot(400, self.load)

    # edición de repositorios activos
    def _update_active_repo_buttons(self):
        row = self._selected_repo_row()
        ok = self._void and row is not None and not _is_locked_repo(row[1], row[0])
        self.edit_repo_btn.setEnabled(ok)
        self.delete_repo_btn.setEnabled(ok)

    def _selected_repo_row(self) -> tuple[str, str] | None:
        r = self.table.currentRow()
        if r < 0:
            return None
        url_item, path_item = self.table.item(r, 0), self.table.item(r, 1)
        if not url_item or not path_item:
            return None
        return url_item.text(), path_item.text()

    def _add_repo(self):
        dlg = RepoEditDialog(self, edit_mode=False)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        path = os.path.join("/etc/xbps.d", f"10-repository-{_slugify(dlg.result_name)}.conf")
        try:
            _blocking(self, tr("Applying changes…"),
                      lambda: _write_conf_file(path, dlg.result_url))
            sb = self._status_bar()
            if sb:
                sb.showMessage(tr("Repositories updated"))
        except Exception as e:
            report_privileged_error(self, e)
        QTimer.singleShot(400, self.load)

    def _edit_selected_repo(self):
        sel = self._selected_repo_row()
        if not sel:
            return
        url, path = sel
        if _is_locked_repo(path, url):
            MsgBox.warn(self, tr("Error"), tr("Repository locked body"))
            return
        if path.startswith("/usr/share/xbps.d"):
            if not MsgBox.confirm(self, tr("System repo warning title"),
                                   tr("System repo warning body")):
                return
        dlg = RepoEditDialog(self, initial_name=os.path.basename(path),
                              initial_url=url, edit_mode=True)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        try:
            _blocking(self, tr("Applying changes…"),
                      lambda: _write_conf_file(path, dlg.result_url))
            sb = self._status_bar()
            if sb:
                sb.showMessage(tr("Repositories updated"))
        except Exception as e:
            report_privileged_error(self, e)
        QTimer.singleShot(400, self.load)

    def _delete_selected_repo(self):
        sel = self._selected_repo_row()
        if not sel:
            return
        url, path = sel
        if _is_locked_repo(path, url):
            MsgBox.warn(self, tr("Error"), tr("Repository locked body"))
            return
        if not MsgBox.confirm(self, tr("Delete repo title"),
                               tr("Delete repo body").format(path=path)):
            return
        try:
            _blocking(self, tr("Applying changes…"), lambda: _remove_conf_file(path))
            sb = self._status_bar()
            if sb:
                sb.showMessage(tr("Repositories updated"))
        except Exception as e:
            report_privileged_error(self, e)
        QTimer.singleShot(400, self.load)
