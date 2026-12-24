"""core/hardware.py — Detección de hardware y del driver que lo controla (sysfs; lspci solo para los nombres)."""
import os
import re
import shlex
from dataclasses import dataclass

from core import engine

GPU, WIFI, ETHERNET, AUDIO, BLUETOOTH, PRINTER = "gpu", "wifi", "ethernet", "audio", "bluetooth", "printer"

_PCI = "/sys/bus/pci/devices"
_NET = "/sys/class/net"
_USB = "/sys/bus/usb/devices"
_VENDORS = {"0x8086": "intel", "0x1002": "amd", "0x1022": "amd", "0x10de": "nvidia",
            "0x14e4": "broadcom"}
_USB_PRINTER_VENDORS = {"03f0": "hp", "04b8": "epson", "04f9": "brother", "04e8": "samsung",
                        "04a9": "canon"}
# Paquete de NVIDIA según el chip (docs.voidlinux.org): Turing+ nvidia, Maxwell–Volta nvidia580,
# Kepler nvidia470, Fermi nvidia390; Tesla y anteriores solo nouveau.
_NVIDIA_CHIP = re.compile(r"\b(TU|GA|AD|GB|GH|GP|GM|GV|GK|GF)\d{2,3}", re.I)
_NVIDIA_FAMILY = {"TU": "open", "GA": "open", "AD": "open", "GB": "open", "GH": "open",
                  "GP": "580", "GM": "580", "GV": "580", "GK": "470", "GF": "390"}
_VENDOR_NOISE = re.compile(r"\s*(Corporation|Corp\.?|Inc\.?|Co\.,? Ltd\.?|Technologies|\[AMD/ATI\])\s*$", re.I)
_ID_TAIL = re.compile(r"\s*\[[0-9a-f]{4}\]\s*$", re.I)


@dataclass(frozen=True)
class Device:
    kind: str
    name: str
    vendor: str = ""       # intel | amd | nvidia | broadcom | ""
    driver: str = ""       # módulo del kernel en uso; vacío si ninguno
    family: str = ""       # NVIDIA: open | 580 | 470 | 390; vacío si no se pudo identificar


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def _driver(dev_path: str) -> str:
    try:
        return os.path.basename(os.readlink(os.path.join(dev_path, "driver")))
    except OSError:
        return ""


def _pci_names() -> dict[str, str]:
    """{slot completo: «Fabricante Modelo»} según lspci; vacío si lspci no está."""
    rc, out = engine.run(["lspci", "-mm", "-nn", "-D"], timeout=10)
    names: dict[str, str] = {}
    for line in (out.splitlines() if rc == 0 else ()):
        try:
            parts = shlex.split(line)
        except ValueError:
            continue
        if len(parts) < 4:
            continue
        vendor = _VENDOR_NOISE.sub("", _ID_TAIL.sub("", parts[2])).strip()
        model = _ID_TAIL.sub("", parts[3]).strip()
        names[parts[0]] = f"{vendor} {model}".strip()
    return names


def _usb_name(dev_path: str) -> str:
    """Sube desde el dispositivo hasta el nodo USB que declara `product`."""
    path = os.path.realpath(dev_path)
    while path.startswith("/sys/devices") and path != "/sys/devices":
        product = _read(os.path.join(path, "product"))
        if product:
            maker = _read(os.path.join(path, "manufacturer"))
            return product if not maker or maker in product else f"{maker} {product}"
        path = os.path.dirname(path)
    return ""


def _nvidia_family(name: str) -> str:
    m = _NVIDIA_CHIP.search(name)
    return _NVIDIA_FAMILY.get(m.group(1).upper(), "") if m else ""


def _from_pci(names: dict[str, str]) -> list[Device]:
    found: list[Device] = []
    try:
        slots = sorted(os.listdir(_PCI))
    except OSError:
        return found
    for slot in slots:
        path = os.path.join(_PCI, slot)
        cls = _read(os.path.join(path, "class"))
        if cls.startswith("0x03"):
            kind = GPU
        elif cls.startswith(("0x0401", "0x0403")):
            kind = AUDIO
        elif cls.startswith("0x0200"):
            kind = ETHERNET
        elif cls.startswith(("0x0280", "0x0282")):
            kind = WIFI
        else:
            continue
        vendor_id = _read(os.path.join(path, "vendor")).lower()
        device_id = _read(os.path.join(path, "device")).lower()
        fallback = f"{vendor_id[2:]}:{device_id[2:]}"
        name = names.get(slot) or fallback
        vendor = _VENDORS.get(vendor_id, "")
        found.append(Device(kind, name, vendor, _driver(path),
                            _nvidia_family(name) if kind == GPU and vendor == "nvidia" else ""))
    return found


def _from_net(known: list[Device]) -> list[Device]:
    """Adaptadores USB (los PCI ya salen de _from_pci)."""
    found: list[Device] = []
    try:
        ifaces = sorted(os.listdir(_NET))
    except OSError:
        return found
    have = {d.driver for d in known if d.kind in (WIFI, ETHERNET)}
    for iface in ifaces:
        dev = os.path.join(_NET, iface, "device")
        if not os.path.exists(dev) or os.path.basename(
                os.path.realpath(os.path.join(dev, "subsystem"))) != "usb":
            continue
        driver = _driver(dev)
        if driver in have:
            continue
        wireless = os.path.exists(os.path.join(_NET, iface, "wireless")) or \
            os.path.exists(os.path.join(_NET, iface, "phy80211"))
        found.append(Device(WIFI if wireless else ETHERNET, _usb_name(dev) or iface, "", driver))
        have.add(driver)
    return found


def _bluetooth() -> list[Device]:
    found: list[Device] = []
    try:
        entries = sorted(os.listdir(_USB))
    except OSError:
        return found
    seen: set[str] = set()
    for entry in entries:
        if ":" not in entry:
            continue
        path = os.path.join(_USB, entry)
        if _read(os.path.join(path, "bInterfaceClass")) != "e0" or \
                _read(os.path.join(path, "bInterfaceSubClass")) != "01":
            continue
        parent = entry.split(":")[0]
        if parent in seen:
            continue
        seen.add(parent)
        found.append(Device(BLUETOOTH, _usb_name(path) or "Bluetooth", "", _driver(path)))
    return found


def _printers() -> list[Device]:
    found: list[Device] = []
    try:
        entries = sorted(os.listdir(_USB))
    except OSError:
        return found
    seen: set[str] = set()
    for entry in entries:
        if ":" not in entry:
            continue
        path = os.path.join(_USB, entry)
        if _read(os.path.join(path, "bInterfaceClass")) != "07" or \
                _read(os.path.join(path, "bInterfaceSubClass")) != "01":
            continue
        parent = entry.split(":")[0]
        if parent in seen:
            continue
        seen.add(parent)
        vendor = _USB_PRINTER_VENDORS.get(_read(os.path.join(_USB, parent, "idVendor")).lower(), "")
        found.append(Device(PRINTER, _usb_name(path) or "Printer", vendor, _driver(path)))
    return found


def detect() -> list[Device]:
    """Dispositivos relevantes para drivers y firmware, sin repetidos y en orden estable."""
    pci = _from_pci(_pci_names())
    devices = pci + _from_net(pci) + _bluetooth() + _printers()
    order = (GPU, WIFI, ETHERNET, AUDIO, BLUETOOTH, PRINTER)
    return sorted(devices, key=lambda d: (order.index(d.kind), d.name))


def has(devices: list[Device], need: str) -> bool:
    """`need` = «tipo», «tipo:fabricante» o «tipo:fabricante:familia» (p. ej. «gpu:nvidia:470»)."""
    kind, vendor, family = (need.split(":") + ["", ""])[:3]
    return any(d.kind == kind and (not vendor or d.vendor == vendor)
               and (not family or d.family == family) for d in devices)
