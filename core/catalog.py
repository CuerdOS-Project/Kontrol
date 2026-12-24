"""Catálogo de navegación de Kontrol."""

SIDEBAR_SECTIONS = [
    ("MIME",      "Default Programs"),
    ("QT_GTK",    "Qt / GTK"),
    ("PORTALES",  "XDG Portals"),
    ("INICIO",    "Autostart"),
    ("SERVICIOS", "Services"),
    ("USUARIOS",  "User Accounts"),
    ("LOCALE",    "Region & Language"),
    ("DATETIME",  "Date & Time"),
    ("SYSINFO",   "System Info"),
    ("REPOS",     "Repositories"),
    ("LIMINE",    "Boot loader"),
    ("KERNELS",   "Kernels"),
    ("FIREWALL",  "Firewall"),
    ("APPIMAGES", "AppImages"),
    ("STORAGE",   "Storage"),
    ("NETWORK",   "Network diagnostics"),
    ("LOGS",      "System logs"),
    ("WALLPAPER", "Wallpaper"),
    ("DISPLAYS",  "Displays"),
    ("DISKS",     "Disk health"),
    ("ACTIVIDADES", "Resources Area for CuerdOS"),
    ("DRIVERS",   "Drivers"),
    # Cuenta actual: no está en ningún grupo, se abre desde la cabecera de la barra.
    ("USUARIO",   "My account"),
]

SIDEBAR_DESCRIPTIONS: dict[str, str] = {
    "MIME":      "Choose which application opens each file type by default.",
    "QT_GTK":    "Environment variables that control the Qt and GTK look and feel.",
    "PORTALES":  "Choose which backend handles file pickers, screenshots and other XDG portal requests.",
    "INICIO":    "Manage the applications that start automatically with your session.",
    "SERVICIOS": "Start, stop and enable services managed by runit.",
    "USUARIOS":  "Create accounts, manage groups and set permissions.",
    "USUARIO":   "Your name, photo, password and personal settings.",
    "LOCALE":    "System language, region and keyboard layout.",
    "DATETIME":  "Date, time, timezone and network time synchronisation.",
    "SYSINFO":   "Hardware and software information about this computer.",
    "REPOS":     "Choose the XBPS mirror and enable optional repositories.",
    "LIMINE":    "Customize the Limine boot menu and edit its configuration file.",
    "KERNELS":   "List installed kernels and remove old ones with FPM.",
    "FIREWALL":  "Turn the firewall on or off and manage its rules.",
    "APPIMAGES": "Install, update and remove AppImage applications with FPM.",
    "STORAGE":   "Review mounted volumes, filesystem capacity and block devices.",
    "NETWORK":   "Inspect network interfaces, addresses, routing and DNS status.",
    "LOGS":      "Read and filter recent system messages available to your account.",
    "WALLPAPER": "Pick a wallpaper for Sway (with a cwal palette) or LXQt (PCManFM-Qt).",
    "DISPLAYS":  "Arrange, resize and rotate your monitors, and keep the layout between sessions.",
    "DISKS":     "Check the S.M.A.R.T. health, temperature and wear of your drives.",
    "ACTIVIDADES": "Complete what your system needs: fix problems or make some changes easy to do.",
    "DRIVERS":   "Detect your hardware and install the drivers and firmware it needs.",
}

# Secciones que solo existen en ciertas sesiones (Sway, labwc o LXQt); ver engine.section_available().
SESSION_ONLY: set[str] = {"WALLPAPER", "DISPLAYS"}

# Solo estas secciones dibujan su propia barra de acciones superior.
SIDEBAR_TOOLBOX: set[str] = {"MIME", "USUARIOS"}

# Etiqueta de grupo → claves de módulos, en el mismo orden que la barra lateral.
SIDEBAR_GROUPS = [
    # Justo después de «Inicio».
    ("Resources",    ["ACTIVIDADES", "DRIVERS"]),
    ("Appearance",   ["QT_GTK", "WALLPAPER", "DISPLAYS"]),
    ("Applications", ["MIME", "PORTALES", "INICIO", "APPIMAGES"]),
    ("System",       ["SERVICIOS", "REPOS", "LIMINE", "KERNELS", "FIREWALL", "USUARIOS", "STORAGE"]),
    ("Regional",     ["LOCALE", "DATETIME"]),
    ("Diagnostics",  ["SYSINFO", "DISKS", "NETWORK", "LOGS"]),
]
