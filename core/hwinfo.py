import os
import platform
import subprocess
import psutil
import ctypes
import ctypes.util
import shutil
from pathlib import Path
from typing import Dict, List, Any, Tuple, Optional
import re 
import locale
import json

from core.translations import tr as _kontrol_tr

# Funciones de Utilidad

def t(key: str, lang: str | None = None) -> str:
    """Usa el idioma activo de Kontrol para los textos del recolector."""
    return _kontrol_tr(key)

def safe_read_file(path: str) -> Optional[str]:
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return f.read().strip()
    except Exception:
        return None

def safe_command(cmd: List[str]) -> Optional[str]:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, 
                              check=False, timeout=3, encoding='utf-8')
        return result.stdout.strip() if result.returncode == 0 else None
    except Exception:
        return None

def parse_resolution(text: str) -> str:
    # Busca el patrón WxH (ej: 1920x1080)
    match = re.search(r'(\d{3,5})x(\d{3,5})', text)
    if match:
        return f"{match.group(1)}x{match.group(2)}"
    return t("Unknown")

# Detección de Sistema

def get_os_info() -> Dict[str, str]:
    info = {}
    content = safe_read_file('/etc/os-release')
    if content:
        for line in content.split('\n'):
            if '=' in line:
                key, value = line.split('=', 1)
                info[key] = value.strip('"')
    else:
        info['NAME'] = platform.system()
        info['VERSION'] = platform.release()
    return info

def get_system_language() -> str:
    """Detecta el idioma del sistema y devuelve el código correspondiente - MEJORADO"""
    supported_langs = ['es', 'en', 'pt', 'ca', 'ko', 'it', 'de', 'fr', 'pl', 'ru', 'ja', 'tr']
    
    # Método 1: locale.getdefaultlocale() - el más confiable
    try:
        system_locale = locale.getdefaultlocale()[0]
        if system_locale:
            lang_code = system_locale.split('_')[0].lower()
            if lang_code in supported_langs:
                return lang_code
    except Exception:
        pass
    
    # Método 2: locale.getlocale() - alternativa
    try:
        current_locale = locale.getlocale()[0]
        if current_locale:
            lang_code = current_locale.split('_')[0].lower()
            if lang_code in supported_langs:
                return lang_code
    except Exception:
        pass
    
    # Método 3: Variables de entorno (LANG, LANGUAGE, LC_ALL, LC_MESSAGES)
    for env_var in ['LANG', 'LANGUAGE', 'LC_ALL', 'LC_MESSAGES']:
        lang_env = os.environ.get(env_var, '')
        if lang_env:
            # Extraer código de idioma (ej: "es_ES.UTF-8" -> "es")
            lang_code = lang_env.split('_')[0].split('.')[0].split(':')[0].lower()
            if lang_code in supported_langs:
                return lang_code
    
    # Método 4: Intentar con localectl (systemd)
    try:
        result = subprocess.run(
            ['localectl', 'status'],
            capture_output=True,
            text=True,
            timeout=2,
            encoding='utf-8'
        )
        if result.returncode == 0:
            for line in result.stdout.split('\n'):
                if 'LANG=' in line:
                    lang_value = line.split('LANG=')[1].strip()
                    lang_code = lang_value.split('_')[0].lower()
                    if lang_code in supported_langs:
                        return lang_code
    except Exception:
        pass
    
    return 'es'  # Default español

def get_device_type() -> str:
    chassis_type = safe_read_file('/sys/class/dmi/id/chassis_type')
    if chassis_type:
        portable_types = ['8', '9', '10', '11', '14', '30', '31', '32']
        return t("Laptop") if chassis_type in portable_types else t("Desktop PC")
    battery_path = Path('/sys/class/power_supply')
    if battery_path.exists() and any(supply.name.startswith('BAT') for supply in battery_path.iterdir()):
        return t("Laptop")
    return t("Desktop PC")

def get_desktop_info() -> Tuple[str, str]:
    """Detecta el entorno de escritorio y el gestor de ventanas."""
    # Variables de entorno (pista rápida)
    xdg_desktop  = os.environ.get('XDG_CURRENT_DESKTOP', '')
    desktop_sess = os.environ.get('DESKTOP_SESSION', '')
    swaysock     = os.environ.get('SWAYSOCK', '')
    hypr_sig     = os.environ.get('HYPRLAND_INSTANCE_SIGNATURE', '')
    i3sock       = os.environ.get('I3SOCK', '')

    # Mapa DE → procesos que lo identifican
    de_processes: Dict[str, List[str]] = {
        'GNOME':    ['gnome-shell'],
        'KDE':      ['plasmashell'],
        'XFCE':     ['xfce4-session'],
        'MATE':     ['mate-session'],
        'Cinnamon': ['cinnamon'],
        'LXQt':     ['lxqt-session', 'lxqt-panel'],
        'LXDE':     ['lxsession'],
        'Budgie':   ['budgie-wm', 'budgie-panel'],
        'COSMIC':   ['cosmic-comp', 'cosmic-panel'],
        'Pantheon': ['io.elementary.wingpanel'],
        'Deepin':   ['dde-dock'],
    }

    # Mapa WM/compositor → procesos que lo identifican
    wm_processes: Dict[str, List[str]] = {
        # Wayland standalone
        'Sway':          ['sway'],
        'Hyprland':      ['Hyprland'],
        'river':         ['river'],
        'wayfire':       ['wayfire'],
        'niri':          ['niri'],
        'labwc':         ['labwc'],
        'weston':        ['weston'],
        'cage':          ['cage'],
        'dwl':           ['dwl'],
        'hikari':        ['hikari'],
        'newm':          ['newm-atha', 'newm'],
        'kiwmi':         ['kiwmi'],
        'velox':         ['velox'],
        'Mir':           ['mir_demo_server', 'ubuntu-frame'],
        'Waybox':        ['waybox'],
        'tinywl':        ['tinywl'],
        # Wayland integrado en DE
        'Mutter':        ['mutter', 'gnome-shell'],
        'KWin':          ['kwin_wayland', 'kwin_x11', 'kwin'],
        'COSMIC-Comp':   ['cosmic-comp'],
        'Budgie-WM':     ['budgie-wm'],
        'Gala':          ['gala'],
        # X11
        'Xfwm':         ['xfwm4'],
        'Marco':        ['marco'],
        'Muffin':       ['cinnamon'],
        'Openbox':      ['openbox'],
        'i3':           ['i3'],
        'bspwm':        ['bspwm'],
        'Fluxbox':      ['fluxbox'],
        'IceWM':        ['icewm'],
        'JWM':          ['jwm'],
        'Enlightenment': ['enlightenment'],
        'awesome':      ['awesome'],
        'xmonad':       ['xmonad'],
        'qtile':        ['qtile'],
        'herbstluftwm': ['herbstluftwm'],
        'spectrwm':     ['spectrwm'],
        'dk':           ['dk'],
    }

    # Detección DE
    unknown = "Desconocido"
    detected_desktop = unknown

    # Hint rápido por variable de entorno
    for env_val in [xdg_desktop, desktop_sess]:
        if not env_val:
            continue
        env_upper = env_val.upper()
        for de_name in de_processes:
            if de_name.upper() in env_upper:
                detected_desktop = de_name
                break
        if detected_desktop != unknown:
            break

    # Confirmación o detección por procesos
    if detected_desktop == unknown:
        for de_name, procs in de_processes.items():
            if any(safe_command(['pgrep', '-x', p]) or
                   safe_command(['pgrep', '-f', p]) for p in procs):
                detected_desktop = de_name
                break

    # Detección WM
    detected_wm = unknown

    # Hints rápidos por socket/variable
    if hypr_sig:
        detected_wm = 'Hyprland'
    elif swaysock:
        detected_wm = 'Sway'
    elif i3sock:
        detected_wm = 'i3'

    if detected_wm == unknown:
        # Intentar _NET_WM_NAME via xprop en X11
        net_wm = safe_command(['xprop', '-root', '-notype', '_NET_WM_NAME'])
        if net_wm:
            m = re.search(r'"([^"]+)"', net_wm)
            if m:
                detected_wm = m.group(1)

    if detected_wm == unknown:
        for wm_name, procs in wm_processes.items():
            if any(safe_command(['pgrep', '-x', p]) for p in procs):
                detected_wm = wm_name
                break

    # Si no hay DE pero hay WM Wayland → "Bare WM"
    _wayland_standalone = {
        'Sway', 'Hyprland', 'river', 'wayfire', 'niri', 'labwc',
        'weston', 'cage', 'dwl', 'hikari', 'newm', 'kiwmi',
        'velox', 'Mir', 'Waybox', 'tinywl',
    }
    if detected_desktop == unknown and detected_wm in _wayland_standalone:
        detected_desktop = f"Bare WM ({detected_wm})"

    return (
        t("Unknown") if detected_desktop == unknown else detected_desktop,
        t("Unknown") if detected_wm == unknown else detected_wm,
    )

def _parse_wlr_randr(output: str) -> List[Dict[str, str]]:
    """Parsea la salida de wlr-randr."""
    displays: List[Dict[str, str]] = []
    current: Optional[Dict[str, str]] = None
    for line in output.splitlines():
        # Línea de monitor: empieza sin sangría y no es una propiedad conocida
        if line and not line.startswith(' ') and not line.startswith('\t'):
            # Guardar el anterior
            if current:
                displays.append(current)
            parts = line.split()
            name = parts[0] if parts else 'Unknown'
            # Descripción entre comillas si existe
            desc_match = re.search(r'"([^"]+)"', line)
            desc = desc_match.group(1) if desc_match else name
            current = {'name': f"{name} ({desc})" if desc != name else name,
                       'resolution': t('Unknown'), 'type': 'Wayland/wlr-randr'}
        elif current:
            stripped = line.strip()
            # Resolución activa: contiene "current"
            if 'current' in stripped:
                res_m = re.search(r'(\d{3,5})x(\d{3,5})', stripped)
                if res_m:
                    current['resolution'] = f"{res_m.group(1)}x{res_m.group(2)}"
                    # Extraer Hz
                    hz_m = re.search(r'([\d.]+)\s*Hz', stripped)
                    if hz_m:
                        current['refresh'] = f"{float(hz_m.group(1)):.2f} Hz"
            # Posición
            pos_m = re.match(r'Position:\s*(\d+),(\d+)', stripped)
            if pos_m:
                current['position'] = f"{pos_m.group(1)},{pos_m.group(2)}"
            # Scale
            sc_m = re.match(r'Scale:\s*([\d.]+)', stripped)
            if sc_m:
                current['scale'] = sc_m.group(1)
    if current:
        displays.append(current)
    return displays


def _parse_hyprctl_monitors(output: str) -> List[Dict[str, str]]:
    """Parsea JSON de `hyprctl monitors`."""
    displays: List[Dict[str, str]] = []
    try:
        monitors = json.loads(output)
        for m in monitors:
            w = m.get('width', 0)
            h = m.get('height', 0)
            scale = m.get('scale', 1.0)
            refresh = m.get('refreshRate', 0)
            name = m.get('name', 'Unknown')
            desc = m.get('description', name)
            displays.append({
                'name': f"{name} ({desc})" if desc and desc != name else name,
                'resolution': f"{w}x{h}" if w and h else t('Unknown'),
                'refresh': f"{refresh:.2f} Hz" if refresh else '',
                'scale': str(scale),
                'type': 'Wayland/Hyprland',
            })
    except Exception:
        pass
    return displays


def _parse_swaymsg_outputs(output: str) -> List[Dict[str, str]]:
    """Parsea JSON de `swaymsg -t get_outputs`."""
    displays: List[Dict[str, str]] = []
    try:
        outputs = json.loads(output)
        for o in outputs:
            if not o.get('active', True):
                continue
            name = o.get('name', 'Unknown')
            mode = o.get('current_mode') or {}
            w = mode.get('width', 0)
            h = mode.get('height', 0)
            refresh = mode.get('refresh', 0)  # en mHz
            scale = o.get('scale', 1.0)
            displays.append({
                'name': name,
                'resolution': f"{w}x{h}" if w and h else t('Unknown'),
                'refresh': f"{refresh / 1000:.2f} Hz" if refresh else '',
                'scale': str(scale),
                'type': 'Wayland/Sway',
            })
    except Exception:
        pass
    return displays


def _parse_wayland_info(output: str) -> List[Dict[str, str]]:
    """Parsea la salida de `wayland-info` buscando bloques wl_output."""
    displays: List[Dict[str, str]] = []
    current: Optional[Dict[str, str]] = None
    in_output = False
    for line in output.splitlines():
        if 'wl_output' in line and 'interface' in line.lower():
            if current:
                displays.append(current)
            current = {'name': 'wl_output', 'resolution': t('Unknown'), 'type': 'Wayland/wayland-info'}
            in_output = True
        elif in_output and current:
            stripped = line.strip()
            name_m = re.search(r'name:\s*"?([^",\s]+)"?', stripped, re.I)
            if name_m:
                current['name'] = name_m.group(1)
            res_m = re.search(r'(\d{3,5})\s*x\s*(\d{3,5})', stripped)
            if res_m and 'current' in stripped.lower():
                current['resolution'] = f"{res_m.group(1)}x{res_m.group(2)}"
            elif res_m and current['resolution'] == t('Unknown'):
                current['resolution'] = f"{res_m.group(1)}x{res_m.group(2)}"
            if stripped == '' and current.get('resolution') != t('Unknown'):
                in_output = False
    if current:
        displays.append(current)
    return displays


def get_display_info() -> Tuple[str, List[Dict[str, str]]]:
    """Detecta el servidor gráfico y la información de cada pantalla."""
    displays: List[Dict[str, str]] = []
    session_type = (os.environ.get('XDG_SESSION_TYPE') or '').lower()
    wayland_display = os.environ.get('WAYLAND_DISPLAY', '')

    is_wl = 'wayland' in session_type or bool(wayland_display)

    # ════════════════════════════════════════════════════════════════════
    if is_wl:
        server_label = "Wayland"

        # 1.
        wlr_out = safe_command(['wlr-randr'])
        if wlr_out:
            displays = _parse_wlr_randr(wlr_out)

        # 2.
        if not displays and os.environ.get('HYPRLAND_INSTANCE_SIGNATURE'):
            hypr_out = safe_command(['hyprctl', 'monitors', '-j'])
            if hypr_out:
                displays = _parse_hyprctl_monitors(hypr_out)
            if not displays:
                # Formato texto plano
                hypr_plain = safe_command(['hyprctl', 'monitors'])
                if hypr_plain:
                    for line in hypr_plain.splitlines():
                        m = re.search(r'(\d{3,5})x(\d{3,5})', line)
                        if m and ('Monitor' in line or '@' in line):
                            name_m = re.match(r'Monitor\s+(\S+)', line)
                            displays.append({
                                'name': name_m.group(1) if name_m else 'Monitor',
                                'resolution': f"{m.group(1)}x{m.group(2)}",
                                'type': 'Wayland/Hyprland',
                            })

        # 3.
        if not displays and os.environ.get('SWAYSOCK'):
            sway_out = safe_command(['swaymsg', '-t', 'get_outputs'])
            if sway_out:
                displays = _parse_swaymsg_outputs(sway_out)

        # 4.
        if not displays and safe_command(['pgrep', '-x', 'niri']):
            niri_out = safe_command(['niri', 'msg', '--json', 'outputs'])
            if niri_out:
                try:
                    niri_data = json.loads(niri_out)
                    for name, info in niri_data.items() if isinstance(niri_data, dict) else []:
                        mode = info.get('current_mode') or {}
                        w = mode.get('width', 0)
                        h = mode.get('height', 0)
                        displays.append({
                            'name': name,
                            'resolution': f"{w}x{h}" if w and h else t('Unknown'),
                            'type': 'Wayland/niri',
                        })
                except Exception:
                    pass

        # 5.
        if not displays:
            winfo_out = safe_command(['wayland-info'])
            if winfo_out:
                displays = _parse_wayland_info(winfo_out)

        # 6.
        if not displays:
            kscreen_out = safe_command(['kscreen-doctor', '-o'])
            if kscreen_out:
                for line in kscreen_out.splitlines():
                    m_res = re.search(r'(\d{3,5})x(\d{3,5})', line)
                    if m_res and ('Output' in line or 'current' in line.lower()):
                        name_m = re.search(r'Output\s+\d+\s+\(([^)]+)\)', line)
                        displays.append({
                            'name': name_m.group(1) if name_m else 'Monitor',
                            'resolution': f"{m_res.group(1)}x{m_res.group(2)}",
                            'type': 'Wayland/KScreen',
                        })

        # 7.
        if not displays:
            try:
                import gi
                gi.require_version('Gdk', '3.0')
                from gi.repository import Gdk as _Gdk
                _disp = _Gdk.Display.get_default()
                if _disp:
                    for i in range(_disp.get_n_monitors()):
                        mon = _disp.get_monitor(i)
                        geo = mon.get_geometry()
                        scale = mon.get_scale_factor()
                        mfr = mon.get_model() or f"Monitor {i+1}"
                        displays.append({
                            'name': mfr,
                            'resolution': f"{geo.width * scale}x{geo.height * scale}",
                            'type': 'Wayland/GDK',
                        })
            except Exception:
                pass

        # 8.
        if not displays:
            displays.append({
                'name': t("Main Display"),
                'resolution': t('Unknown'),
                'type': 'Wayland',
            })

        return server_label, displays

    # ════════════════════════════════════════════════════════════════════
    xrandr_output = safe_command(['xrandr'])
    if xrandr_output:
        current_monitor_name: Optional[str] = None
        for line in xrandr_output.split('\n'):
            line = line.strip()
            if ' connected' in line:
                if current_monitor_name and not any(
                    d['name'] == current_monitor_name for d in displays
                ):
                    displays.append({
                        'name': current_monitor_name,
                        'type': 'X11/RandR',
                        'resolution': t('Unknown')
                    })
                parts = line.split()
                name = parts[0]
                is_primary = 'primary' in line
                name_with_status = f"{name} ({t('Primary')})" if is_primary else name
                res_match = re.search(r'(\d+x\d+)(?:\+\d+\+\d+)', line)
                displays.append({
                    'name': name_with_status,
                    'type': 'X11/RandR',
                    'resolution': res_match.group(1) if res_match else t('Unknown')
                })
                current_monitor_name = name_with_status
            elif current_monitor_name and '*' in line:
                res = parse_resolution(line)
                if displays and displays[-1]['name'] == current_monitor_name \
                        and displays[-1]['resolution'] == t('Unknown'):
                    displays[-1]['resolution'] = res

    if not displays:
        try:
            import tkinter as tk
            root = tk.Tk()
            displays.append({
                'name': t("Main Display"),
                'resolution': f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}",
                'type': t('Unknown')
            })
            root.destroy()
        except Exception:
            displays.append({
                'name': t("Main Display"),
                'resolution': t('Unknown'),
                'type': t('Unknown')
            })

    return "X11", displays


# Detección de Hardware

def get_cpu_info() -> str:
    content = safe_read_file('/proc/cpuinfo')
    if content:
        for line in content.split('\n'):
            if line.startswith('model name'):
                return line.split(':', 1)[1].strip()
    return platform.processor() or t("Unknown")

def get_gpu_info() -> List[Tuple[str, str]]:
    gpus: List[Tuple[str, str]] = []
    lspci_output = safe_command(['lspci', '-nnk'])
    if lspci_output:
        for block in lspci_output.split('\n\n'):
            gpu_name = ""
            driver_name = ""
            if 'VGA compatible controller' in block or '3D controller' in block:
                for line in block.split('\n'):
                    if 'VGA compatible controller' in line or '3D controller' in line:
                        gpu_name = line.split(':', 2)[-1].strip()
                    if 'Kernel driver in use' in line:
                        driver_name = line.split(':', 1)[1].strip()
                if gpu_name:
                    gpus.append((gpu_name, driver_name or t("Unknown")))
    return gpus or [(t("Unknown"), t("Unknown"))]


def _graphics_tool_output(command: List[str]) -> Optional[str]:
    """Ejecuta una herramienta gráfica opcional sin asumir que esté instalada."""
    if not shutil.which(command[0]):
        return None
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=4,
            check=False, encoding='utf-8', errors='replace')
        output = "\n".join((result.stdout or "", result.stderr or ""))
        return output if output.strip() else None
    except Exception:
        return None


def get_opengl_info() -> str:
    """Detecta OpenGL con GLX, EGL surfaceless y, al final, las bibliotecas instaladas."""
    commands = (
        ['glxinfo', '-B'],
        ['eglinfo', '-B', '-p', 'surfaceless'],
        ['eglinfo', '-B', '-p', 'gbm'],
        ['eglinfo', '-B'],
    )
    for command in commands:
        output = _graphics_tool_output(command)
        if not output:
            continue
        version = None
        renderer = None
        for line in output.splitlines():
            match = re.match(
                r'\s*OpenGL(?:\s+(?:core|compatibility|ES)\s+profile)?\s+'
                r'version(?:\s+string)?:\s*(.+)', line, re.IGNORECASE)
            if match and version is None:
                version = match.group(1).strip()
            match = re.match(
                r'\s*OpenGL(?:\s+(?:core|compatibility|ES)\s+profile)?\s+'
                r'renderer(?:\s+string)?:\s*(.+)', line, re.IGNORECASE)
            if match and renderer is None:
                renderer = match.group(1).strip()
        if version:
            return f"{version} · {renderer}" if renderer else version

    libraries = [ctypes.util.find_library(name) for name in ('GL', 'EGL')]
    libraries = [Path(name).name for name in libraries if name]
    if libraries:
        return t("OpenGL runtime detected")
    return t("Not detected")


def _vulkan_version(version: int) -> str:
    major = version >> 22
    minor = (version >> 12) & 0x3ff
    patch = version & 0xfff
    return f"{major}.{minor}.{patch}"


def _vulkan_loader_version() -> Optional[str]:
    library_name = ctypes.util.find_library('vulkan')
    if not library_name:
        return None
    try:
        library = ctypes.CDLL(library_name)
        enumerate_version = getattr(library, 'vkEnumerateInstanceVersion', None)
        if enumerate_version is None:
            return "1.0"
        version = ctypes.c_uint32()
        enumerate_version.argtypes = [ctypes.POINTER(ctypes.c_uint32)]
        enumerate_version.restype = ctypes.c_int
        if enumerate_version(ctypes.byref(version)) == 0:
            return _vulkan_version(version.value)
    except Exception:
        pass
    return None


def _vulkan_icd_details() -> List[Tuple[str, Optional[str]]]:
    """Lee manifests ICD como alternativa a vulkaninfo, sin cargar los drivers."""
    manifest_paths = []
    for variable in ('VK_DRIVER_FILES', 'VK_ICD_FILENAMES'):
        manifest_paths.extend(
            Path(path) for path in os.environ.get(variable, '').split(os.pathsep)
            if path)
    for directory in (
        Path('/etc/vulkan/icd.d'),
        Path('/usr/local/share/vulkan/icd.d'),
        Path('/usr/share/vulkan/icd.d'),
        Path.home() / '.local/share/vulkan/icd.d',
    ):
        if directory.is_dir():
            manifest_paths.extend(directory.glob('*.json'))

    details = []
    seen = set()
    for path in manifest_paths:
        try:
            manifest = json.loads(path.read_text(encoding='utf-8'))
            icd = manifest.get('ICD', {})
            library = str(icd.get('library_path', path.stem))
            base = Path(library).name.lower()
            if 'nvidia' in base:
                name = 'NVIDIA'
            elif 'radeon' in base:
                name = 'RADV'
            elif 'intel' in base:
                name = 'Intel'
            elif 'lvp' in base or 'lavapipe' in base:
                name = 'lavapipe'
            elif 'virtio' in base:
                name = 'VirtIO'
            elif 'nouveau' in base:
                name = 'Nouveau'
            elif 'asahi' in base:
                name = 'Asahi'
            else:
                name = Path(library).stem
            api_version = icd.get('api_version')
            entry = (name, str(api_version) if api_version else None)
            if entry not in seen:
                seen.add(entry)
                details.append(entry)
        except (OSError, ValueError, TypeError):
            continue
    return details


def get_vulkan_info() -> str:
    """Detecta Vulkan con vulkaninfo y, si falta, con loader/ICD de Vulkan."""
    output = _graphics_tool_output(['vulkaninfo', '--summary'])
    if output:
        devices = []
        current_version = None
        instance_version = None
        for line in output.splitlines():
            match = re.match(r'\s*Vulkan Instance Version:\s*(\S+)', line)
            if match:
                instance_version = match.group(1)
            match = re.match(r'\s*apiVersion\s*=\s*(\S+)', line)
            if match:
                current_version = match.group(1)
            match = re.match(r'\s*deviceName\s*=\s*(.+)', line)
            if match:
                name = match.group(1).strip()
                devices.append(f"{current_version} · {name}" if current_version else name)
                current_version = None
        if devices:
            return "; ".join(dict.fromkeys(devices))
        if instance_version:
            return f"{t('Loader')} {instance_version}"

    loader_version = _vulkan_loader_version()
    if loader_version:
        drivers = _vulkan_icd_details()
        if drivers:
            return "; ".join(
                f"{name} {api_version}" if api_version else name
                for name, api_version in drivers)
        return f"{t('Loader')} {loader_version}"
    return t("Not detected")

def get_bluetooth_info() -> Dict[str, str]:
    bt_info = {"status": t("Unknown")}
    bt_status = safe_command(['bluetoothctl', 'show'])
    if bt_status and 'Powered: yes' in bt_status:
        bt_info["status"] = t("Enabled")
    elif bt_status and 'Powered: no' in bt_status:
        bt_info["status"] = t("Disabled")
    return bt_info

def get_power_info() -> Dict[str, str]:
    power_info = {}
    power_supply_path = Path('/sys/class/power_supply')
    if power_supply_path.exists():
        for supply in power_supply_path.iterdir():
            if supply.name.startswith('BAT'):
                capacity = safe_read_file(str(supply / 'capacity'))
                status = safe_read_file(str(supply / 'status'))
                if capacity and status:
                    power_info['battery'] = f"{capacity}% ({status.title()})"
            elif supply.name.startswith('ADP') or supply.name.startswith('AC'):
                online = safe_read_file(str(supply / 'online'))
                if online == '1':
                    power_info['ac'] = t("Connected")
                elif online == '0':
                    power_info['ac'] = t("Disconnected")
        
    return power_info

def get_swap_type() -> List[str] | None:
    """Devuelve identificadores estables para swap activa; None si no se pudo leer."""
    try:
        with open('/proc/swaps', 'r', encoding='utf-8') as f:
            rows = f.read().splitlines()[1:]
    except OSError:
        return None

    kinds = []
    for row in rows:
        fields = row.split()
        if len(fields) < 2:
            continue
        name, kind = fields[0], fields[1].lower()
        if Path(name).name.lower().startswith('zram'):
            label = "zram"
        elif kind == "file":
            label = "file"
        elif kind == "partition":
            label = "partition"
        else:
            label = "unknown"
        if label not in kinds:
            kinds.append(label)

    return kinds


def get_memory_details() -> Dict[str, Any]:
    memory = psutil.virtual_memory()
    swap = psutil.swap_memory()
    mem_slots = "N/A"
    mem_freq = "N/A"
    
    # Intentar obtener detalles físicos (slots, frecuencia) con dmidecode
    output = safe_command(['dmidecode', '-t', 'memory'])
    if output:
        used_slots = 0
        total_slots = 0
        for line in output.split('\n'):
            if 'Size:' in line and 'No Module Installed' not in line and ('MB' in line or 'GB' in line):
                used_slots += 1
            if 'Maximum Capacity:' in line:
                total_slots_match = re.search(r'(\d+)\s+Slots', line)
                if total_slots_match:
                    total_slots = int(total_slots_match.group(1))
            if 'Speed:' in line and 'MHz' in line and mem_freq == "N/A":
                mem_freq = line.split(': ')[1]
        
        if total_slots > 0:
            mem_slots = f"{used_slots}/{total_slots}"
        
    return {
        'total': memory.total,
        'used': memory.used,
        'percent': memory.percent,
        'swap_total': swap.total,
        'swap_used': swap.used,
        'swap_type': get_swap_type(),
        'slots': mem_slots,
        'frequency': mem_freq
    }

def get_firmware_info() -> Dict[str, str]:
    firmware_info = {'Vendor': t("Unknown"), 'Version': t("Unknown"), 'Date': t("Unknown")}
    dmi_output = safe_command(['dmidecode', '-t', 'bios'])
    if dmi_output:
        for line in dmi_output.split('\n'):
            line = line.strip()
            if line.startswith('Vendor:'):
                firmware_info['Vendor'] = line.split(':', 1)[1].strip()
            elif line.startswith('Version:'):
                firmware_info['Version'] = line.split(':', 1)[1].strip()
            elif line.startswith('Release Date:'):
                firmware_info['Date'] = line.split(':', 1)[1].strip()
    if firmware_info['Vendor'] == t("Unknown") and Path('/sys/firmware/efi').exists():
        firmware_info['Vendor'] = "UEFI (Firmware)"
    return firmware_info

# Detección de Red y Almacenamiento

def get_printer_info() -> List[str]:
    printers: List[str] = []
    cups_output = safe_command(['lpstat', '-p'])
    if cups_output:
        for line in cups_output.split('\n'):
            if line.startswith('printer'):
                printer_name = line.split(' ')[1]
                printers.append(printer_name)
    return printers

def get_network_adapters() -> List[Dict[str, str]]:
    adapters: List[Dict[str, str]] = []
    interfaces = psutil.net_if_addrs()
    for name, addresses in interfaces.items():
        if name == 'lo': continue
        adapter_info = {'interface': name, 'mac': t("Unknown"), 'type': t('Unknown')}
        
        for addr in addresses:
            if addr.family == psutil.AF_LINK:
                adapter_info['mac'] = addr.address
            
            interface_lower = name.lower()
            if 'wlan' in interface_lower or 'wifi' in interface_lower or 'wlp' in interface_lower:
                adapter_info['type'] = 'Wi-Fi'
            elif 'eth' in interface_lower or 'enp' in interface_lower or 'lan' in interface_lower:
                adapter_info['type'] = 'Ethernet'

        adapters.append(adapter_info)
    return adapters

# Detección de Audio/Video/Códecs

def get_audio_info() -> List[str]:
    audio_devices: List[str] = []
    content = safe_read_file('/proc/asound/cards')
    if content:
        for line in content.split('\n'):
            if line and ':' in line and not line.strip().startswith(' '):
                description = line.split(':', 1)[1].strip()
                audio_devices.append(description)
    return audio_devices

def get_audio_server() -> str:
    server = t("Unknown")
    if safe_command(['pgrep', 'pipewire']):
        server = "PipeWire"
    elif safe_command(['pgrep', 'pulseaudio']):
        server = "PulseAudio"
    return server

def get_audio_server_backend() -> Dict[str, bool]:
    """Detecta qué backends/compatibilidad de PipeWire están presentes: pipewire-pulse (PulseAudio-pipe)…"""
    import shutil as _shutil

    backend: Dict[str, bool] = {
        "PulseAudio-pipe": False,
        "alsa-pipewire": False,
        "WirePlumber": False,
    }

    # PulseAudio-pipe: pipewire-pulse (daemon o módulo de compatibilidad)
    if (safe_command(['pgrep', '-x', 'pipewire-pulse'])
            or _shutil.which('pipewire-pulse')):
        backend["PulseAudio-pipe"] = True

    # alsa-pipewire: módulo/plugin ALSA de PipeWire
    alsa_conf_paths = [
        '/usr/share/alsa/alsa.conf.d/50-pipewire.conf',
        '/etc/alsa/conf.d/50-pipewire.conf',
        '/usr/lib/alsa-lib/libasound_module_pcm_pipewire.so',
        '/usr/lib64/alsa-lib/libasound_module_pcm_pipewire.so',
    ]
    if any(os.path.exists(p) for p in alsa_conf_paths):
        backend["alsa-pipewire"] = True

    # WirePlumber: gestor de sesión de PipeWire
    if (safe_command(['pgrep', '-x', 'wireplumber'])
            or _shutil.which('wireplumber')):
        backend["WirePlumber"] = True

    return backend

def get_libc_info() -> Tuple[Optional[str], Optional[str]]:
    """Detecta si el sistema usa glibc o musl, junto a su versión."""
    try:
        result = subprocess.run(['ldd', '--version'], capture_output=True, text=True, timeout=2)
        output = (result.stdout or "") + (result.stderr or "")
        if 'musl' in output.lower():
            match = re.search(r'Version\s+([0-9.]+)', output)
            return "musl", (match.group(1) if match else None)
        if result.returncode == 0 and output:
            first_line = output.split('\n')[0]
            version = first_line.split()[-1] if first_line.split() else None
            return "glibc", version
    except Exception:
        pass

    # Fallback: buscar el intérprete musl directamente
    import shutil as _shutil
    for candidate in ('/lib/ld-musl-x86_64.so.1', '/lib/ld-musl-aarch64.so.1'):
        if os.path.exists(candidate):
            output = safe_command([candidate, '--version']) or ""
            match = re.search(r'Version\s+([0-9.]+)', output)
            return "musl", (match.group(1) if match else None)
    if _shutil.which('musl-gcc'):
        return "musl", None

    return None, None

def get_busybox_info() -> Optional[str]:
    """Detecta si BusyBox está instalado y su versión."""
    import shutil as _shutil
    if not _shutil.which('busybox'):
        return None
    output = safe_command(['busybox']) or safe_command(['busybox', '--help'])
    if output:
        match = re.search(r'BusyBox\s+v([0-9.]+)', output)
        if match:
            return match.group(1)
    return t("Detected")

def get_init_system() -> Optional[str]:
    """Detecta el sistema de init empleado (runit, systemd, OpenRC, etc.)."""
    comm = safe_read_file('/proc/1/comm')
    if comm:
        comm = comm.strip().lower()
        known_inits = {
            'init': 'init',
            'systemd': 'systemd',
            'runit': 'runit',
            'openrc': 'OpenRC',
            'sysvinit': 'SysVinit',
            's6-svscan': 's6',
            's6-linux-init': 's6-linux-init',
            'dinit': 'dinit',
            'upstart': 'Upstart',
        }
        if comm in known_inits:
            return known_inits[comm]

    # runit en Void Linux se identifica normalmente por /run/runit o el propio proceso 'runsvdir'
    if os.path.exists('/etc/runit') or safe_command(['pgrep', '-x', 'runsvdir']):
        return 'runit'
    if os.path.isdir('/run/systemd/system'):
        return 'systemd'
    if comm:
        return comm
    return None

def get_audio_devices_detailed() -> Dict[str, List[Dict[str, str]]]:
    """Detecta dispositivos de entrada y salida de audio usando pactl (PulseAudio/PipeWire)"""
    devices: Dict[str, List[Dict[str, str]]] = {
        'sinks': [],     # Salidas (altavoces, auriculares)
        'sources': []    # Entradas (micrófonos)
    }
    
    # Intentar con pactl (funciona con PulseAudio y PipeWire) Se usa el formato largo para obtener el nombre…
    sinks_output = safe_command(['pactl', 'list', 'sinks'])
    sources_output = safe_command(['pactl', 'list', 'sources'])

    def _parse_pactl_devices(output: Optional[str]) -> List[Dict[str, str]]:
        result: List[Dict[str, str]] = []
        if not output:
            return result
        blocks = re.split(r'\n(?=(?:Sink|Source) #)', output)
        for block in blocks:
            name_match = re.search(r'Name:\s*(.+)', block)
            desc_match = re.search(r'Description:\s*(.+)', block)
            if not name_match:
                continue
            name = name_match.group(1).strip()
            # Filtrar dispositivos monitor (son virtuales)
            if '.monitor' in name.lower():
                continue
            display_name = desc_match.group(1).strip() if desc_match else name
            result.append({'name': display_name})
        return result

    for sink in _parse_pactl_devices(sinks_output):
        devices['sinks'].append({'name': sink['name'], 'type': 'output'})

    for source in _parse_pactl_devices(sources_output):
        devices['sources'].append({'name': source['name'], 'type': 'input'})
    
    # Si pactl no funciona, intentar con arecord/aplay (ALSA)
    if not devices['sinks'] and not devices['sources']:
        # Dispositivos de salida
        aplay_output = safe_command(['aplay', '-l'])
        if aplay_output:
            for line in aplay_output.split('\n'):
                if line.startswith('card'):
                    # Extraer nombre de la tarjeta
                    match = re.search(r'card \d+: ([^,]+)', line)
                    if match:
                        devices['sinks'].append({
                            'name': match.group(1).strip(),
                            'type': 'output'
                        })
        
        # Dispositivos de entrada
        arecord_output = safe_command(['arecord', '-l'])
        if arecord_output:
            for line in arecord_output.split('\n'):
                if line.startswith('card'):
                    match = re.search(r'card \d+: ([^,]+)', line)
                    if match:
                        devices['sources'].append({
                            'name': match.group(1).strip(),
                            'type': 'input'
                        })
    
    return devices

def get_dev_tools_info() -> Dict[str, Optional[str]]:
    """Detecta la presencia y versión de herramientas de desarrollo comunes: GCC, Python, Rust y Java (con la(s)…"""
    import shutil as _shutil

    tools: Dict[str, Optional[str]] = {
        "GCC": None,
        "Python": None,
        "Rust": None,
        "Java": None,
    }

    # GCC
    if _shutil.which('gcc'):
        output = safe_command(['gcc', '-dumpversion']) or safe_command(['gcc', '--version'])
        if output:
            match = re.search(r'([0-9]+\.[0-9]+(?:\.[0-9]+)?)', output)
            tools["GCC"] = match.group(1) if match else output.split('\n')[0]

    # Python
    if _shutil.which('python3') or _shutil.which('python'):
        binary = 'python3' if _shutil.which('python3') else 'python'
        output = safe_command([binary, '--version'])
        if output:
            match = re.search(r'Python\s+([0-9.]+)', output)
            tools["Python"] = match.group(1) if match else output.strip()

    # Rust
    if _shutil.which('rustc'):
        output = safe_command(['rustc', '--version'])
        if output:
            match = re.search(r'rustc\s+([0-9.]+(?:-\S+)?)', output)
            tools["Rust"] = match.group(1) if match else output.strip()

    # Java (puede haber varias versiones instaladas)
    java_versions: List[str] = []
    if _shutil.which('java'):
        output = safe_command(['java', '-version']) or safe_command(['java', '--version'])
        if not output:
            # 'java -version' escribe en stderr; safe_command sólo captura stdout en éxito, así que se intenta capturar…
            try:
                result = subprocess.run(['java', '-version'], capture_output=True,
                                       text=True, check=False, timeout=3, encoding='utf-8')
                output = (result.stdout or "") + (result.stderr or "")
            except Exception:
                output = None
        if output:
            match = re.search(r'"?([0-9]+(?:\.[0-9]+)*(?:_[0-9]+)?)"?', output)
            if match:
                java_versions.append(match.group(1))

    # Buscar otras versiones de Java instaladas vía update-alternatives / archinstall JVMs
    jvm_dirs = ['/usr/lib/jvm', '/opt/jdk', '/usr/lib64/jvm']
    for jvm_dir in jvm_dirs:
        p = Path(jvm_dir)
        if p.is_dir():
            for entry in p.iterdir():
                name = entry.name
                if name not in java_versions:
                    java_versions.append(name)

    if java_versions:
        tools["Java"] = ", ".join(java_versions)

    return tools

def get_flatpak_info() -> Optional[Dict[str, Any]]:
    """Detecta si Flatpak está instalado y cuenta las aplicaciones"""
    flatpak_list = safe_command(['flatpak', 'list', '--app'])
    if flatpak_list:
        apps = [line for line in flatpak_list.split('\n') if line.strip()]
        return {
            'installed': True,
            'count': len(apps)
        }
    return None
