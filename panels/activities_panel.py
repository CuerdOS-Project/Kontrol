"""panels/activities_panel.py — Área de Recursos para CuerdOS Tareas y recursos que se instalan justo después de…"""
import glob
import hashlib
import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

from PySide6.QtCore import QLocale, QProcess, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QProgressBar,
                               QPushButton, QRadioButton, QSpinBox, QVBoxLayout,
                               QWidget, QGridLayout, QToolButton)

from core import engine, hardware
from core.app_info import APP_ID
from core.icons import icon_pixmap
from core.paths import data_file
from core.dialogs import BusyDialog, MsgBox, StyledDialog
from core.translations import tr
from core.widgets import (AuthUnlockBar, Badge, BigRowCard, RowList,
                          dim_label, report_privileged_error, svg_pixmap)

_ICON_SIZE = 40

# Recurso a mostrar al abrir el panel (lo fija `kontrol --resources <clave>`)
FOCUS_KEY = ""

# Estados de detección
OK, PARTIAL, MISSING, UNAVAILABLE = "ok", "partial", "missing", "unavailable"
ALWAYS_VISIBLE_KEYS = frozenset({"timeshift", "lo_lang", "nvidia"})

NVIDIA_PKGS = ("nvidia", "nvidia580", "nvidia470", "nvidia390")
_NVIDIA_BY_FAMILY = dict(zip(("open", "580", "470", "390"), NVIDIA_PKGS))

TS_CONF = "/etc/timeshift/timeshift.json"
# frecuencia → (texto, conservar por defecto)
TS_FREQS = (("boot", "When the computer starts", 5), ("hourly", "Every hour", 6),
            ("daily", "Every day", 5), ("weekly", "Every week", 3),
            ("monthly", "Every month", 2))

_CODEC_PKGS = (
    "x264", "x265", "openh264", "libvpx", "dav1d", "libaom", "opus", "flac",
    "lame", "libvorbis", "libtheora", "faad2", "libmad",
)
_GSTREAMER_PKGS = (
    "gstreamer1", "gst-plugins-base1", "gst-plugins-good1",
    "gst-plugins-bad1", "gst-plugins-ugly1", "gst-libav",
)
_FONT_PKGS = (
    # clásicas
    "dejavu-fonts-ttf", "liberation-fonts-ttf", "noto-fonts-ttf", "noto-fonts-emoji",
    "noto-fonts-cjk",
    # Fira (TTF u OTF, según lo que ofrezcan los repositorios) y Fira Code
    "font-fira-ttf", "font-fira-otf", "font-firacode",
)


@dataclass(frozen=True)
class Activity:
    key: str
    title: str                  # claves de traducción (inglés)
    description: str
    icon: str                   # SVG de data/ (usa currentColor: se adapta al tema)
    button: str
    packages: tuple = ()        # paquetes obligatorios
    optional: tuple = ()        # solo se instalan si existen en el repo
    alternatives: tuple = ()    # grupos de equivalentes: basta uno instalado
    recommended: bool = False
    wayland_only: bool = False
    service: str = ""           # servicio runit que debe quedar activo
    post: str = ""              # script root tras instalar (idempotente)
    group: str = "resources"    # panel donde se muestra: "resources" o "drivers"
    needs: str = ""             # hardware requerido («gpu:nvidia»); si no está, no se muestra
    reboot: bool = False        # pide reiniciar tras instalar
    nonfree: bool = False       # vive en void-repo-nonfree: se activa antes si falta


ACTIVITIES: tuple[Activity, ...] = (
    Activity(
        "timeshift", "Backups (Timeshift)",
        "Saves a copy of your system so you can go back if something goes wrong. "
        "Make one now or choose when it should be made by itself.",
        "res-timeshift.svg", "Back up now",
        packages=("timeshift",), recommended=True),
    Activity(
        "lo_lang", "LibreOffice languages",
        "Choose the languages LibreOffice (the office programs) can use. "
        "Tick to add one, untick to remove it.",
        "res-libreoffice.svg",
        "Choose languages…"),
    Activity(
        "mesa", "3D graphics (OpenGL)",
        "Helps the desktop, games and many apps draw graphics properly. "
        "Install it if apps look broken or run very slowly.",
        "res-mesa.svg", "Install",
        packages=("mesa", "mesa-dri"), optional=("libglvnd", "mesa-demos"),
        group="drivers"),
    Activity(
        "vulkan", "Games and modern graphics (Vulkan)",
        "Lets modern games and graphics apps run well on your graphics card. "
        "Kontrol picks the right one for you.",
        "res-vulkan.svg", "Install",
        packages=("vulkan-loader",), optional=("Vulkan-Tools",), group="drivers"),
    Activity(
        "videoaccel", "Smoother videos",
        "Lets your graphics card help play videos, so they run smoothly and "
        "use less battery.",
        "res-videoaccel.svg", "Install",
        optional=("libva-utils", "vdpauinfo", "mesa-vaapi", "mesa-vdpau")),
    Activity(
        "firmware", "Hardware helpers (firmware)",
        "Small programs that make Wi-Fi, sound, graphics and the processor work "
        "properly. Install them if something does not work or is unstable.",
        "res-firmware.svg", "Install",
        optional=("linux-firmware-network", "sof-firmware"), group="drivers"),
    Activity(
        "nvidia", "NVIDIA graphics driver",
        "Choose between the open-source driver (nouveau) and the official NVIDIA driver.",
        "res-mesa.svg", "Change driver…", group="drivers", needs="gpu:nvidia"),
    Activity(
        "printerdrivers", "Printer drivers",
        "Drivers for the printer you have connected, chosen by its brand.",
        "res-printing.svg", "Install",
        packages=("cups", "cups-filters"), optional=("gutenprint", "foomatic-db"),
        service="cupsd", group="drivers", needs="printer"),
    Activity(
        "broadcom", "Broadcom Wi-Fi driver",
        "Makes Broadcom Wi-Fi cards work when they are not detected. "
        "It needs the nonfree repository.",
        "res-firmware.svg", "Install",
        packages=("broadcom-wl-dkms",), group="drivers", needs="wifi:broadcom",
        reboot=True, nonfree=True),
    Activity(
        "codecs", "Play any audio and video",
        "Lets you open and play almost any music or video file (MP3, MP4, MKV…) "
        "in any app.",
        "res-codecs.svg", "Install",
        optional=_CODEC_PKGS),
    Activity(
        "gstreamer", "Media engine (GStreamer)",
        "Many apps use this to play sound and video. Install it if an app "
        "cannot play media.",
        "res-gstreamer.svg", "Install",
        packages=_GSTREAMER_PKGS[:3], optional=_GSTREAMER_PKGS[3:]),
    Activity(
        "ffmpeg", "Video and audio tool (ffmpeg)",
        "Many programs use it to convert, record and edit videos and music.",
        "res-ffmpeg.svg", "Install",
        packages=("ffmpeg",)),
    Activity(
        "fonts", "Fonts",
        "Adds the most common fonts (DejaVu, Liberation, Noto, Fira and Fira Code) "
        "so documents and websites look the way they should.",
        "res-fonts.svg", "Install",
        packages=("dejavu-fonts-ttf",), optional=_FONT_PKGS[1:-3] + _FONT_PKGS[-1:],
        alternatives=(_FONT_PKGS[-3:-1],)),
    Activity(
        "flatpak", "Extra app store (Flatpak)",
        "Lets you install more apps from Flathub, a big store of apps.",
        "res-flatpak.svg", "Install",
        packages=("flatpak",),
        post="flatpak remote-add --if-not-exists flathub "
             "https://dl.flathub.org/repo/flathub.flatpakrepo"),
    Activity(
        "bluetooth", "Bluetooth",
        "Lets you connect headphones, speakers, mice and phones without cables. "
        "Kontrol also turns it on.",
        "res-bluetooth.svg", "Install",
        packages=("bluez",), service="bluetoothd"),
    Activity(
        "printing", "Printers",
        "Lets you connect and use printers. Kontrol also turns it on.",
        "res-printing.svg", "Install",
        packages=("cups",), optional=("cups-filters", "gutenprint"),
        service="cupsd"),
    Activity(
        "xwayland", "Older apps (XWayland)",
        "Lets older apps that do not support Wayland open on your desktop.",
        "res-xwayland.svg", "Install",
        packages=("xwayland-satellite",), wayland_only=True),
    Activity(
        "adb", "Android phone connection (ADB)",
        "For advanced users and developers: lets the computer talk to an Android "
        "phone by cable. You do not need it for normal use.",
        "res-adb.svg", "Turn on",
        packages=("android-tools",), optional=("android-udev-rules",)),
)

_BY_KEY = {a.key: a for a in ACTIVITIES}


# Detección
_PKG_RE = re.compile(r"^\S{2}\s+(\S+)-[^-\s]+_\d+\s")
_XBPS_DB = "/var/db/xbps"
_PCI_BASE = "/sys/bus/pci/devices"
_PCI_VENDORS = {"0x8086": "intel", "0x1002": "amd", "0x1022": "amd", "0x10de": "nvidia"}
_SERVICE_DIRS = ("/var/service", "/run/runit/service", "/etc/runit/runsvdir/current")
_CACHE_LOCK = threading.Lock()


def installed_packages() -> set[str]:
    """Paquetes instalados según xbps. Si xbps falla lanza error, para no mostrar «no instalado» por un fallo puntual."""
    rc, out = engine.run(["xbps-query", "-l"], timeout=30)
    names = {m.group(1) for m in map(_PKG_RE.match, out.splitlines()) if m} if rc == 0 else set()
    if not names:
        raise RuntimeError("xbps-query -l returned no packages")
    return names


def repo_has(pkg: str) -> bool | None:
    """True/False según el repositorio; None si no se pudo consultar (tiempo agotado, xbps ocupado)."""
    rc, _ = engine.run(["xbps-query", "-R", "-p", "pkgver", pkg], timeout=15)
    if rc == 0:
        return True
    return None if rc == 127 else False


def repo_signature() -> str:
    """Huella de los índices de repositorio locales: cambia con `xbps-install -S`. Vacía si no hay ninguno."""
    stats = []
    try:
        for entry in sorted(os.listdir(_XBPS_DB)):
            folder = os.path.join(_XBPS_DB, entry)
            if not os.path.isdir(folder):
                continue
            for name in sorted(os.listdir(folder)):
                if name.endswith("repodata"):
                    st = os.stat(os.path.join(folder, name))
                    stats.append(f"{entry}/{name}:{st.st_mtime_ns}:{st.st_size}")
    except OSError:
        return ""
    return hashlib.sha1("\n".join(stats).encode()).hexdigest() if stats else ""


def _cache_file() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, APP_ID, "resources.json")


def _load_cache(sig: str) -> dict:
    try:
        with open(_cache_file(), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("sig") == sig:
            return data
    except (OSError, ValueError):
        pass
    return {"sig": sig}


def _save_cache(data: dict) -> None:
    path = _cache_file()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError:
        pass


def _repo_batch(pkgs: list[str]) -> set[str] | None:
    """Disponibilidad de todos los paquetes con UNA sola consulta; None si el resultado no es fiable."""
    names = "|".join(re.sub(r"([.+*?\[\](){}|^$\\])", r"\\\1", p) for p in pkgs)
    rc, out = engine.run(
        ["xbps-query", "-R", "--regex", "-s", f"^({names})(-[^-]+_[0-9]+)?$"], timeout=60)
    if rc != 0:
        return None
    found = set()
    for line in out.splitlines():
        m = re.match(r"^\[.\]\s+(\S+)-[^-\s]+_\d+\s", line)
        if m and m.group(1) in pkgs:
            found.add(m.group(1))
    return found or None


def _repo_each(pkgs: list[str]) -> dict[str, bool | None]:
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(zip(pkgs, pool.map(repo_has, pkgs)))


def repo_availability(pkgs: list[str]) -> dict[str, bool]:
    """{paquete: ¿está en el repositorio?}. Una consulta en bloque, con caché ligada al índice local."""
    pkgs = list(dict.fromkeys(pkgs))
    if not pkgs:
        return {}
    sig = repo_signature()
    if not sig:
        return {p: True for p in pkgs}     # sin índice local no se sabe: `xbps-install -S` lo traerá
    with _CACHE_LOCK:
        cache = _load_cache(sig)
    known: dict = cache.setdefault("avail", {})
    todo = [p for p in pkgs if p not in known]
    if todo:
        found = _repo_batch(todo)
        if found is not None:
            fresh: dict[str, bool | None] = {p: p in found for p in todo}
        else:
            fresh = _repo_each(todo)
        for p, value in fresh.items():
            if value is not None:
                known[p] = value
        with _CACHE_LOCK:
            _save_cache(cache)
        known.update({p: v for p, v in fresh.items() if v is None})
    return {p: known.get(p) is not False for p in pkgs}


def is_wayland_session() -> bool:
    return (os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
            or bool(os.environ.get("WAYLAND_DISPLAY")))


def gpu_vendors() -> set[str]:
    """{'intel','amd','nvidia'}: lee sysfs (sin procesos, sin depender de pciutils) y recurre a lspci si hace falta."""
    vendors: set[str] = set()
    try:
        devices = os.listdir(_PCI_BASE)
    except OSError:
        devices = []
    for dev in devices:
        try:
            with open(f"{_PCI_BASE}/{dev}/class", encoding="ascii") as f:
                if not f.read().startswith("0x03"):
                    continue
            with open(f"{_PCI_BASE}/{dev}/vendor", encoding="ascii") as f:
                vendor = _PCI_VENDORS.get(f.read().strip().lower())
        except OSError:
            continue
        if vendor:
            vendors.add(vendor)
    if devices:
        return vendors
    rc, out = engine.run(["lspci", "-nn"], timeout=10)
    for line in (out.splitlines() if rc == 0 else ()):
        low = line.lower()
        if not any(t in low for t in ("vga compatible", "3d controller", "display controller")):
            continue
        if "nvidia" in low:
            vendors.add("nvidia")
        elif "intel" in low:
            vendors.add("intel")
        elif "amd" in low or "ati" in low or "advanced micro" in low:
            vendors.add("amd")
    return vendors


def cpu_vendor() -> str:
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("vendor_id"):
                    v = line.split(":", 1)[1].strip()
                    return "intel" if "Intel" in v else "amd" if "AMD" in v else ""
    except OSError:
        pass
    return ""


_PRINTER_PKGS = {"hp": ("hplip",), "epson": ("epson-inkjet-printer-escpr",),
                 "brother": ("brother-brlaser",), "samsung": ("splix",)}


def dynamic_optional(act: Activity, gpus: set[str], cpu: str,
                     devices: list[hardware.Device] = ()) -> tuple:
    """Paquetes opcionales que dependen del hardware detectado."""
    extra: list[str] = []
    if act.key == "vulkan":
        if "intel" in gpus:
            extra.append("mesa-vulkan-intel")
        if "amd" in gpus:
            extra.append("mesa-vulkan-radeon")
        if "nvidia" in gpus:
            extra.append("mesa-vulkan-nouveau")
    elif act.key == "videoaccel":
        if "intel" in gpus:
            extra += ["intel-media-driver", "libva-intel-driver"]
    elif act.key == "firmware":
        if "amd" in gpus or cpu == "amd":
            extra.append("linux-firmware-amd")
        if "intel" in gpus or cpu == "intel":
            extra.append("linux-firmware-intel")
        if "nvidia" in gpus:
            extra.append("linux-firmware-nvidia")
        if cpu == "intel":
            extra.append("intel-ucode")
        if hardware.has(list(devices), "wifi:broadcom"):
            extra.append("linux-firmware-broadcom")
    elif act.key == "printerdrivers":
        for d in devices:
            if d.kind == hardware.PRINTER:
                extra += _PRINTER_PKGS.get(d.vendor, ())
    return tuple(dict.fromkeys(extra))


def libreoffice_languages() -> dict[str, str]:
    """{código: paquete} de los libreoffice-i18n-* de los repositorios (en caché mientras no cambie el índice)."""
    sig = repo_signature()
    if sig:
        with _CACHE_LOCK:
            cached = _load_cache(sig).get("lo")
        if cached:
            return dict(cached)
    rc, out = engine.run(["xbps-query", "-Rs", "libreoffice-i18n-"], timeout=30)
    langs: dict[str, str] = {}
    for line in (out.splitlines() if rc == 0 else ()):
        m = re.search(r"(libreoffice-i18n-(.+?))-\d", line)
        if m:
            langs[m.group(2)] = m.group(1)
    if sig and langs:
        with _CACHE_LOCK:
            cache = _load_cache(sig)
            cache["lo"] = langs
            _save_cache(cache)
    return langs


def language_label(code: str) -> str:
    native = QLocale(code.replace("-", "_")).nativeLanguageName()
    return f"{native[:1].upper() + native[1:]} ({code})" if native else code


def read_schedule() -> dict:
    """Programación actual de Timeshift: {freq: (activo, conservar)}."""
    try:
        with open(TS_CONF, encoding="utf-8") as f:
            conf = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for freq, _, default in TS_FREQS:
        try:
            count = int(conf.get(f"count_{freq}", default))
        except (TypeError, ValueError):
            count = default
        out[freq] = (str(conf.get(f"schedule_{freq}", "false")).lower() == "true", count)
    return out


def schedule_summary(sched: dict) -> str:
    names = {k: label for k, label, _ in TS_FREQS}
    on = [tr("{name}, keeps {n}").format(name=tr(names[k]), n=n) for k, (en, n) in sched.items() if en]
    if not on:
        return tr("No automatic backups yet")
    return tr("Automatic backups: {list}").format(list=", ".join(on))


@dataclass
class Status:
    state: str
    detail: str = ""
    to_install: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)


def _service_enabled(name: str) -> bool:
    if not engine.is_runit_system():
        return True                     # sin runit no se gestiona el servicio
    return any(os.path.lexists(f"{d}/{name}") for d in _SERVICE_DIRS)


def _flathub_configured() -> bool:
    for path in ("/var/lib/flatpak/repo/config",
                 os.path.expanduser("~/.local/share/flatpak/repo/config")):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                if re.search(r'^\[remote "flathub"\]', f.read(), re.M):
                    return True
        except OSError:
            pass
    rc, out = engine.run(["flatpak", "remotes"], timeout=15)
    return rc == 0 and "flathub" in out.lower()


def _is_musl() -> bool:
    return bool(glob.glob("/lib/ld-musl-*") or glob.glob("/usr/lib/ld-musl-*"))


def _applies(act: Activity, devices: list[hardware.Device]) -> bool:
    return not act.needs or hardware.has(devices, act.needs)


def _candidate_packages(gpus: set[str], cpu: str, devices: list[hardware.Device]) -> list[str]:
    """Todos los paquetes cuya presencia hay que comprobar, sin repetidos."""
    seen: dict[str, None] = {}
    for act in ACTIVITIES:
        if (act.key in ("lo_lang", "timeshift", "nvidia") or (act.wayland_only and not is_wayland_session())
                or not _applies(act, devices)):
            continue
        for p in (*act.packages, *act.optional, *dynamic_optional(act, gpus, cpu, devices),
                  *(p for group in act.alternatives for p in group)):
            seen.setdefault(p)
    return list(seen)


def _evaluate(act: Activity, installed: set[str], avail: dict[str, bool],
              gpus: set[str], cpu: str, flathub: bool,
              devices: list[hardware.Device]) -> Status:
    required = list(act.packages)
    optional = list(act.optional) + list(dynamic_optional(act, gpus, cpu, devices))
    req_missing = [p for p in required if p not in installed]
    if any(not avail.get(p, True) for p in req_missing):
        if act.nonfree and "void-repo-nonfree" not in installed:
            return Status(MISSING, tr("Needs the nonfree repository: it will be enabled first."),
                          ["void-repo-nonfree"])
        return Status(UNAVAILABLE, tr("Not available for your system right now."))
    opt_missing = [p for p in optional if p not in installed and avail.get(p, True)]
    any_have = any(p in installed for p in required + optional)
    for group in act.alternatives:          # basta uno del grupo; si no hay ninguno, se instala el primero disponible
        if any(p in installed for p in group):
            any_have = True
        else:
            first = next((p for p in group if avail.get(p, True)), None)
            if first:
                opt_missing.append(first)
    to_install = req_missing + opt_missing

    if not required and not to_install and not any_have:
        return Status(UNAVAILABLE, tr("Nothing to add for this computer"))

    detail = ""
    if to_install:
        state = PARTIAL if any_have else MISSING
        if state == PARTIAL:
            detail = tr("{count} parts missing").format(count=len(to_install))
    else:
        state = OK
        if act.service and not _service_enabled(act.service):
            state, detail = PARTIAL, tr("Installed but not turned on yet")
        elif act.key == "flatpak" and not flathub:
            state, detail = PARTIAL, tr("The store is not set up yet")
    return Status(state, detail, to_install)


def _nvidia_status(installed: set[str], devices: list[hardware.Device]) -> Status:
    have = [p for p in NVIDIA_PKGS if p in installed]
    family = next((d.family for d in devices if d.kind == hardware.GPU and d.vendor == "nvidia"), "")
    current = have[0] if have else ""
    detail = tr("Using: {driver}").format(
        driver=tr("NVIDIA proprietary ({package})").format(package=current) if current
        else tr("Nouveau (open source)"))
    return Status(OK, detail, extra={"installed": have, "current": current,
                                     "recommended": _NVIDIA_BY_FAMILY.get(family, "")})


def scan(devices: list[hardware.Device] | None = None) -> dict[str, Status]:
    installed = installed_packages()
    gpus, cpu = gpu_vendors(), cpu_vendor()
    if devices is None:
        devices = hardware.detect()
    candidates = [p for p in _candidate_packages(gpus, cpu, devices) if p not in installed]
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_avail = pool.submit(repo_availability, candidates)
        f_lo = pool.submit(libreoffice_languages) if "libreoffice" in installed else None
        f_flat = pool.submit(_flathub_configured) if "flatpak" in installed else None
        avail = f_avail.result()
        langs = f_lo.result() if f_lo else {}
        flathub = f_flat.result() if f_flat else False

    result: dict[str, Status] = {}
    for act in ACTIVITIES:
        if (act.wayland_only and not is_wayland_session()) or not _applies(act, devices):
            continue
        if act.key == "lo_lang":
            if "libreoffice" not in installed:
                result[act.key] = Status(UNAVAILABLE, tr("LibreOffice is not installed"))
                continue
            have = sorted(c for c, pkg in langs.items() if pkg in installed)
            shown = ", ".join(have[:6]) + (f" +{len(have) - 6}" if len(have) > 6 else "")
            result[act.key] = Status(
                OK if have else MISSING,
                tr("Languages you have: {langs}").format(langs=shown) if have else "",
                extra={"langs": langs, "installed": set(have)})
        elif act.key == "nvidia":
            result[act.key] = _nvidia_status(installed, devices)
        elif act.key == "timeshift":
            if "timeshift" not in installed:
                result[act.key] = Status(MISSING, tr("Timeshift (the backup tool) will be installed first."),
                                         ["timeshift"])
            else:
                result[act.key] = Status(OK, schedule_summary(read_schedule()))
        else:
            result[act.key] = _evaluate(act, installed, avail, gpus, cpu, flathub, devices)
    return result


def needs_attention(statuses: dict[str, Status]) -> bool:
    """True si algo recomendado falta o quedó a medias (lo opcional no cuenta)."""
    for key, st in statuses.items():
        if st.state == PARTIAL or (_BY_KEY[key].recommended and st.state == MISSING):
            return True
    return False


# Diálogos
class NvidiaDialog(StyledDialog):
    """Elegir entre nouveau y los paquetes propietarios de NVIDIA."""

    def __init__(self, choices: list[tuple[str, str]], current: str, parent=None):
        super().__init__(tr("NVIDIA graphics driver"), parent, min_width=440,
                         subtitle=tr("Choose which driver controls your NVIDIA graphics card."))
        self._buttons: list[tuple[QRadioButton, str]] = []
        glyph = self.palette().color(QPalette.ColorRole.Text)
        for pkg, label in choices:
            radio = QRadioButton(label)
            radio.setChecked(pkg == current)
            # Iconos genéricos: código abierto («</>») frente a controlador propietario (paquete)
            icon = QLabel()
            icon.setPixmap(icon_pixmap("DRV_PROPRIETARY" if pkg else "DRV_OPEN", glyph, 22, 2.0))
            row = QHBoxLayout()
            row.setSpacing(10)
            row.addWidget(icon)
            row.addWidget(radio, 1)
            self.add_body_layout(row)
            self._buttons.append((radio, pkg))
        self.add_footer_buttons(ok=True, cancel=True, ok_label=tr("Apply"))

    def selected(self) -> str:
        return next(pkg for radio, pkg in self._buttons if radio.isChecked())


class ScheduleDialog(StyledDialog):
    """Cada cuánto respaldar y cuántas instantáneas conservar."""

    def __init__(self, current: dict, parent=None):
        super().__init__(tr("Automatic backups"), parent, min_width=420,
                         subtitle=tr("Choose when a backup should be made by itself."))
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(10)
        grid.addWidget(dim_label(tr("Copies to keep")), 0, 1)
        self._rows: dict[str, tuple[QCheckBox, QSpinBox]] = {}
        for i, (freq, label, default) in enumerate(TS_FREQS, start=1):
            enabled, count = current.get(freq, (freq == "weekly", default))
            chk = QCheckBox(tr(label))
            chk.setChecked(enabled)
            spin = QSpinBox()
            spin.setRange(1, 99)
            spin.setValue(count)
            spin.setSuffix(" " + tr("copies"))
            spin.setEnabled(enabled)
            chk.toggled.connect(spin.setEnabled)
            grid.addWidget(chk, i, 0)
            grid.addWidget(spin, i, 1)
            self._rows[freq] = (chk, spin)
        grid.setColumnStretch(0, 1)
        self.add_body_layout(grid)
        self.add_footer_buttons(ok=True, cancel=True, ok_label=tr("Save"))

    def values(self) -> dict:
        return {f: (c.isChecked(), s.value()) for f, (c, s) in self._rows.items()}


class LanguagesDialog(StyledDialog):
    """Casillas de idioma: marcado = instalado."""

    def __init__(self, langs: dict, installed: set, parent=None):
        super().__init__(tr("LibreOffice languages"), parent, min_width=440,
                         subtitle=tr("Tick the languages you want to have."))
        self._installed = set(installed)
        self._langs = langs
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search language…"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.add_body_widget(self.search)

        self.list = QListWidget()
        self.list.setMinimumHeight(340)
        for code in sorted(langs, key=lambda c: language_label(c).lower()):
            it = QListWidgetItem(language_label(code))
            it.setData(Qt.ItemDataRole.UserRole, code)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if code in installed
                             else Qt.CheckState.Unchecked)
            self.list.addItem(it)
        self.list.itemChanged.connect(lambda _i: self._update_summary())
        self.add_body_widget(self.list)

        self.summary = dim_label("")
        self.add_body_widget(self.summary)
        self.add_footer_buttons(ok=True, cancel=True, ok_label=tr("Apply"))
        self._update_summary()

    def _filter(self, text: str):
        text = text.strip().lower()
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setHidden(bool(text) and text not in it.text().lower())

    def changes(self) -> tuple[list[str], list[str]]:
        """(códigos a instalar, códigos a quitar)."""
        add, rem = [], []
        for i in range(self.list.count()):
            it = self.list.item(i)
            code = it.data(Qt.ItemDataRole.UserRole)
            checked = it.checkState() == Qt.CheckState.Checked
            if checked and code not in self._installed:
                add.append(code)
            elif not checked and code in self._installed:
                rem.append(code)
        return add, rem

    def _update_summary(self):
        add, rem = self.changes()
        self.summary.setText(tr("To add: {add} · To remove: {rem}").format(
            add=len(add), rem=len(rem)))


# Hilos
class _ScanThread(QThread):
    done = Signal(object)

    def __init__(self, fn: Callable[[], dict], parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self):
        try:
            self.done.emit(self._fn())
        except Exception:
            self.done.emit({})


class _JobThread(QThread):
    done = Signal(object, str)

    def __init__(self, fn: Callable[[], str], parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self):
        try:
            self.done.emit(None, self._fn() or "")
        except Exception as e:
            self.done.emit(e, "")


# Panel
class ActivitiesPanel(QWidget):
    GROUP = "resources"

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.setContentsMargins(12, 12, 12, 12)

        self._auth_bar = AuthUnlockBar(self)
        lay.addWidget(self._auth_bar)

        info = QLabel(self._info_text())
        info.setObjectName("InfoLabel")
        info.setWordWrap(True)
        lay.addWidget(info)

        self.loading_bar = QProgressBar()
        self.loading_bar.setRange(0, 0)
        self.loading_bar.setTextVisible(False)
        self.loading_bar.setFixedHeight(10)
        self.loading_bar.hide()
        lay.addWidget(self.loading_bar)

        self.list = RowList()
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lay.addWidget(self.list, 1)

        bottom = QHBoxLayout()
        self.status = QLabel("")
        self.status.setWordWrap(True)
        bottom.addWidget(self.status, 1)
        self.b_refresh = QPushButton(tr("Refresh"))
        self.b_refresh.setObjectName("SecBtn")
        self.b_refresh.clicked.connect(self.load)
        bottom.addWidget(self.b_refresh)
        lay.addLayout(bottom)

        self._statuses: dict[str, Status] = {}
        self._shown: object = None
        self._pixmaps: dict[tuple, object] = {}
        self._scanner: _ScanThread | None = None
        self._job: _JobThread | None = None
        self._busy_dlg: BusyDialog | None = None
        self._pending_ok = ""
        self._after: Callable[[], None] | None = None
        self.load()

    # Detección
    @staticmethod
    def _info_text() -> str:
        return tr("Pick what you need. Kontrol shows what you already have.")

    @staticmethod
    def _count_text(count: int) -> str:
        return tr("{count} resources").format(count=count)

    def _scan_job(self) -> dict[str, Status]:
        return scan()

    def _view_state(self, statuses: dict) -> object:
        """Lo que determina el aspecto de la lista; si no cambia, no se reconstruye."""
        return statuses

    def _running(self) -> bool:
        return any(t is not None and t.isRunning() for t in (self._scanner, self._job))

    def load(self):
        if self._running():
            return
        self.b_refresh.setEnabled(False)
        self.list.setEnabled(False)
        self.loading_bar.show()
        self.status.setText(tr("Loading…"))
        self._scanner = _ScanThread(self._scan_job, self)
        self._scanner.done.connect(self._on_scanned)
        self._scanner.start()

    def _on_scanned(self, statuses: dict):
        state = self._view_state(statuses)
        unchanged = bool(statuses) and state == self._shown
        self._statuses = statuses
        self._shown = state
        self.loading_bar.hide()
        self.b_refresh.setEnabled(True)
        self.list.setEnabled(True)
        if unchanged:
            self.status.setText(self._count_text(sum(
                1 for a in ACTIVITIES if a.group == self.GROUP and a.key in statuses)))
            return
        self.list.clear()
        shown = self._populate(statuses)
        self.status.setText(self._count_text(shown) if shown
                            else tr("Could not detect the system state."))

    def _populate(self, statuses: dict) -> int:
        """Dibuja la lista y devuelve cuántos elementos muestra."""
        focus = None
        mine = [act for act in ACTIVITIES if act.group == self.GROUP]
        active = [act for act in mine
                  if act.key in statuses and
                  (act.key in ALWAYS_VISIBLE_KEYS or statuses[act.key].state != OK)]
        completed = [act for act in mine
                     if act.key in statuses and act.key not in ALWAYS_VISIBLE_KEYS
                     and statuses[act.key].state == OK]
        for act in active:
            card = self._card(act, statuses[act.key])
            self.list.add(card)
            if act.key == FOCUS_KEY:
                focus = card
        if completed:
            toggle = QToolButton()
            toggle.setText(tr("Tasks already completed ({count})").format(
                count=len(completed)))
            toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            toggle.setArrowType(Qt.ArrowType.RightArrow)
            toggle.setCheckable(True)
            toggle.setChecked(False)
            toggle.setAutoRaise(True)
            toggle.setCursor(Qt.CursorShape.PointingHandCursor)

            completed_list = QWidget()
            completed_layout = QVBoxLayout(completed_list)
            completed_layout.setContentsMargins(12, 0, 0, 0)
            completed_layout.setSpacing(6)
            completed_list.hide()
            focus_completed = False
            for act in completed:
                card = self._card(act, statuses[act.key])
                completed_layout.addWidget(card)
                if act.key == FOCUS_KEY:
                    focus = card
                    focus_completed = True

            def set_completed_expanded(expanded: bool) -> None:
                completed_list.setVisible(expanded)
                toggle.setArrowType(Qt.ArrowType.DownArrow if expanded
                                    else Qt.ArrowType.RightArrow)

            toggle.toggled.connect(set_completed_expanded)
            self.list.add(toggle)
            self.list.add(completed_list)
            if focus_completed:
                toggle.setChecked(True)
        if focus is not None:
            QTimer.singleShot(0, lambda: self.list.ensureWidgetVisible(focus))
        return len(active) + len(completed)

    def closeEvent(self, event):
        for t in (self._scanner, self._job):
            if t is not None and t.isRunning():
                t.wait(1500)
        super().closeEvent(event)

    # Tarjetas
    def _icon_label(self, act: Activity) -> QLabel:
        """SVG propio tintado con la paleta activa (acento si es recomendada)."""
        role = (QPalette.ColorRole.Highlight if act.recommended
                else QPalette.ColorRole.Text)
        color = self.palette().color(role)
        lbl = QLabel()
        lbl.setFixedSize(_ICON_SIZE, _ICON_SIZE)
        key = (act.icon, color.rgba())
        px = self._pixmaps.get(key)
        if px is None:
            px = self._pixmaps[key] = svg_pixmap(data_file(act.icon), color, _ICON_SIZE)
        if not px.isNull():
            lbl.setPixmap(px)
        return lbl

    def _card(self, act: Activity, st: Status) -> BigRowCard:
        """Tarjeta que se adapta al ancho: icono + texto arriba y, debajo, los botones alineados a la derecha (nada se…"""
        card = BigRowCard(accent=act.recommended, min_height=0)
        lay = card.layout()
        lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self._icon_label(act), 0, Qt.AlignmentFlag.AlignTop)

        body = QVBoxLayout()
        body.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel(tr(act.title))
        title.setWordWrap(True)
        f = title.font()
        f.setPointSizeF(f.pointSizeF() + 3)
        f.setBold(True)
        title.setFont(f)
        head.addWidget(title, 1)
        if act.recommended:
            b = Badge(tr("Recommended"))
            bf = b.font()
            bf.setBold(True)
            b.setFont(bf)
            head.addWidget(b)
        label = {OK: tr("Ready"), PARTIAL: tr("Incomplete"),
                 MISSING: tr("Not installed"), UNAVAILABLE: tr("Not available")}[st.state]
        head.addWidget(Badge(label))
        body.addLayout(head)

        desc = dim_label(tr(act.description))
        desc.setWordWrap(True)
        body.addWidget(desc)
        if st.detail:
            det = dim_label(st.detail)
            det.setWordWrap(True)
            body.addWidget(det)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch()

        def button(text: str, slot, enabled: bool = True) -> QPushButton:
            btn = QPushButton(text)
            btn.setEnabled(enabled)
            btn.clicked.connect(lambda _=False: slot())
            actions.addWidget(btn)
            return btn

        if act.key == "timeshift":
            button(tr("Back up now"), lambda: self._ts_backup(st))
            button(tr("Automatic…"), lambda: self._ts_schedule(st))
            button(tr("Open Timeshift"), lambda: self._ts_open(st))
        elif act.key == "lo_lang":
            button(tr(act.button), lambda: self._lo_manage(st),
                   st.state != UNAVAILABLE)
        elif act.key == "nvidia":
            button(tr(act.button), lambda: self._nvidia_switch(st))
        else:
            button(self._button_text(act, st), lambda: self._generic(act, st),
                   st.state not in (OK, UNAVAILABLE))
        body.addLayout(actions)
        lay.addLayout(body, 1)
        return card

    @staticmethod
    def _button_text(act: Activity, st: Status) -> str:
        if st.state == OK:
            return tr("Installed")
        if st.state == PARTIAL:
            return tr("Finish setup") if st.to_install else tr("Turn on")
        return tr(act.button)

    # Ejecución de trabajos
    def _run_job(self, *, install=(), remove=(), script="", busy: str = "",
                 done: str = "", after: Callable[[], None] | None = None):
        if self._running():
            return
        install, remove = list(install), list(remove)

        def work() -> str:
            out = ""
            if remove:
                out += engine.run_privileged(["xbps-remove", "-Ry", *remove])
            if install:
                out += engine.run_privileged(["xbps-install", "-Sy", *install])
            if script:
                out += "\n" + engine.run_privileged_shell(script)
            return out

        self._pending_ok = done or tr("Done")
        self._after = after
        self._busy_dlg = BusyDialog(busy or tr("Installing…"), self.window())
        self._busy_dlg.show_and_pump()
        self.b_refresh.setEnabled(False)
        self.list.setEnabled(False)
        self._job = _JobThread(work, self)
        self._job.done.connect(self._on_job_done)
        self._job.start()

    def _on_job_done(self, error, output: str):
        if self._busy_dlg is not None:
            self._busy_dlg.close()
            self._busy_dlg = None
        if self._job is not None:
            self._job.wait()            # run() ya terminó: load() no lo ve «ocupado»
        self.load()
        if error is not None:
            report_privileged_error(self, error)
            return
        MsgBox.info(self, tr("Done"), self._pending_ok)
        if self._after:
            self._after()
            self._after = None

    # Genérico
    def _generic(self, act: Activity, st: Status):
        if self._running():
            return
        parts = []
        if st.to_install:
            parts.append(tr("Kontrol will install {count} package(s) for «{name}». Continue?").format(
                count=len(st.to_install), name=tr(act.title)))
        else:
            parts.append(tr("Kontrol will finish setting up «{name}». Continue?").format(
                name=tr(act.title)))
        script = act.post
        if "void-repo-nonfree" in st.to_install:
            script = "xbps-install -Sy"      # sincroniza el repositorio recién activado
        elif act.service:
            script = (f"{script}\n" if script else "") + (
                f"[ -e /var/service/{act.service} ] || "
                f"ln -s /etc/sv/{act.service} /var/service/{act.service}")
        if act.key == "adb":
            script = ('U="${SUDO_USER:-${PKEXEC_UID:+$(id -nu "$PKEXEC_UID")}}"; '
                      'if getent group adbusers >/dev/null 2>&1 && [ -n "$U" ]; then '
                      'usermod -aG adbusers "$U"; fi; true')
            parts.append(tr("You may need to log out and back in for this to work."))
        if act.service:
            parts.append(tr("It will also be turned on."))
        if act.reboot:
            parts.append(tr("Restart your computer to finish."))
        if not MsgBox.confirm(self, tr("Confirm"), "\n\n".join(parts)):
            return
        self._run_job(install=st.to_install, script=script,
                      done=tr("All set: {name}").format(name=tr(act.title)))

    # Timeshift
    def _ts_backup(self, st: Status):
        msg = tr("Make a backup of your system now?")
        if st.to_install:
            msg += "\n\n" + tr("Timeshift (the backup tool) will be installed first.")
        if not MsgBox.confirm(self, tr("Confirm"), msg):
            return
        self._run_job(
            install=st.to_install,
            script="timeshift --create --scripted --comments 'Kontrol: manual backup' --tags O",
            busy=tr("Making your backup… this may take a few minutes."),
            done=tr("Your backup is ready."))

    def _ts_schedule(self, st: Status):
        dlg = ScheduleDialog(read_schedule(), self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        sched = dlg.values()
        if not os.path.exists(TS_CONF) and any(en for en, _ in sched.values()):
            if not MsgBox.confirm(self, tr("Confirm"), tr(
                    "Timeshift needs a first backup to get ready. It will be made "
                    "now, and then your automatic backups will be saved.")):
                return
        conf = {}
        for freq, (enabled, count) in sched.items():
            conf[f"schedule_{freq}"] = "true" if enabled else "false"
            conf[f"count_{freq}"] = str(count)
        any_on = any(en for en, _ in sched.values())
        boot_on, hourly_like = sched["boot"][0], any(
            sched[f][0] for f in ("hourly", "daily", "weekly", "monthly"))
        # Timeshift se programa con cron: un trabajo horario que revisa si toca respaldar (--check) y, para «al…
        script = f"""set -e
mkdir -p /etc/timeshift
if [ ! -f {TS_CONF} ]; then
  timeshift --create --scripted --comments 'Kontrol: initial backup' --tags O
fi
python3 - <<'PYEOF'
import json
p = {TS_CONF!r}
d = json.load(open(p))
d.update({json.dumps(conf)})
json.dump(d, open(p, "w"), indent=2)
PYEOF
mkdir -p /etc/cron.d
"""
        if hourly_like:
            script += ("printf '%s\\n' '0 * * * * root timeshift --check --scripted' "
                       "> /etc/cron.d/timeshift-hourly\n")
        else:
            script += "rm -f /etc/cron.d/timeshift-hourly\n"
        if boot_on:
            script += ("printf '%s\\n' '@reboot root sleep 10m && timeshift --create "
                       "--scripted --tags B' > /etc/cron.d/timeshift-boot\n")
        else:
            script += "rm -f /etc/cron.d/timeshift-boot\n"
        install = list(st.to_install)
        if any_on:
            if not engine.which_tool("crond"):
                install.append("cronie")
            script += ("[ -e /var/service/cronie ] || "
                       "ln -s /etc/sv/cronie /var/service/cronie\n")
        self._run_job(
            install=install, script=script,
            busy=tr("Saving…"),
            done=(tr("Automatic backups saved.") if any_on
                  else tr("Automatic backups are now off.")))

    def _ts_open(self, st: Status):
        def launch():
            for exe in ("timeshift-launcher", "timeshift-gtk"):
                path = engine.which_tool(exe)
                if path and QProcess.startDetached(path, []):
                    return
            MsgBox.error(self, tr("Error"), tr("Could not open Timeshift."))

        if not st.to_install:
            launch()
            return
        if MsgBox.confirm(self, tr("Confirm"),
                          tr("Timeshift is not installed. Install it and open it now?")):
            self._run_job(install=st.to_install, done=tr("Timeshift installed."),
                          after=launch)

    # NVIDIA
    def _nvidia_switch(self, st: Status):
        current: str = st.extra["current"]
        recommended: str = st.extra["recommended"]
        choices = [("", tr("Nouveau (open source)"))]
        if not _is_musl():                  # los binarios propietarios no funcionan con musl
            pkgs = list(dict.fromkeys([recommended, *st.extra["installed"]]))
            for pkg in filter(None, pkgs):
                label = tr("NVIDIA proprietary ({package})").format(package=pkg)
                if pkg == recommended:
                    label += " — " + tr("Recommended for your card")
                choices.append((pkg, label))
        dlg = NvidiaDialog(choices, current, self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        target = dlg.selected()
        if target == current:
            return
        name = dict(choices)[target]
        if not MsgBox.confirm(self, tr("Confirm"),
                              tr("Kontrol will switch the NVIDIA driver to {name}. Continue?").format(
                                  name=name) + "\n\n" + tr("Restart your computer to finish.")):
            return
        lines = ["set -e"]
        remove = [p for p in st.extra["installed"] if p != target]
        if remove:
            lines.append("xbps-remove -Ry " + " ".join(remove))
        if target:
            lines.append("xbps-query void-repo-nonfree >/dev/null 2>&1 || "
                         "xbps-install -Sy void-repo-nonfree")
            lines.append(f"xbps-install -Sy {target}")
        else:
            lines.append("xbps-install -Sy mesa-dri libglvnd mesa-vulkan-nouveau")
            lines.append("command -v dracut >/dev/null 2>&1 && dracut --regenerate-all --force || true")
        self._run_job(script="\n".join(lines), busy=tr("Applying changes…"),
                      done=tr("All set: {name}").format(name=tr("NVIDIA graphics driver")))

    # LibreOffice
    def _lo_manage(self, st: Status):
        langs: dict = st.extra.get("langs", {})
        if not langs:
            MsgBox.info(self, tr("Information"),
                        tr("No LibreOffice languages are available right now."))
            return
        dlg = LanguagesDialog(langs, st.extra.get("installed", set()), self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        add, rem = dlg.changes()
        if not add and not rem:
            return
        lines = []
        if add:
            lines.append(tr("Add: {packages}").format(
                packages=", ".join(language_label(c) for c in add)))
        if rem:
            lines.append(tr("Remove: {packages}").format(
                packages=", ".join(language_label(c) for c in rem)))
        if not MsgBox.confirm(self, tr("Confirm"), "\n".join(lines) + "\n\n" + tr("Continue?")):
            return
        self._run_job(install=[langs[c] for c in add], remove=[langs[c] for c in rem],
                      busy=tr("Applying changes…"),
                      done=tr("LibreOffice languages updated."))
