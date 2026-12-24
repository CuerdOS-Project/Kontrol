"""panels/drivers_panel.py — Drivers y firmware: hardware detectado y lo que necesita instalarse."""
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from core import hardware
from core.settings_list import SettingsGroup, SettingsRow
from core.translations import tr
from panels import activities_panel as ap
from panels.activities_panel import ACTIVITIES, ActivitiesPanel, Status

_KIND_LABELS = {
    hardware.GPU: "Graphics",
    hardware.WIFI: "Wi-Fi",
    hardware.ETHERNET: "Ethernet",
    hardware.AUDIO: "Sound",
    hardware.BLUETOOTH: "Bluetooth",
    hardware.PRINTER: "Printers",
}
# Iconos genéricos (sin logos de marcas: evita problemas de derechos de autor)
_KIND_ICONS = {
    hardware.GPU: "HW_GPU",
    hardware.WIFI: "HW_WIFI",
    hardware.ETHERNET: "HW_ETHERNET",
    hardware.AUDIO: "HW_AUDIO",
    hardware.BLUETOOTH: "HW_WIRELESS",
    hardware.PRINTER: "HW_PRINTER",
}
_ACT_ICONS = {
    "mesa": "DRV_STACK",
    "vulkan": "DRV_STACK",
    "videoaccel": "DRV_VIDEO",
    "firmware": "HW_CHIP",
    "nvidia": "HW_GPU",
    "printerdrivers": "HW_PRINTER",
    "broadcom": "HW_WIFI",
}
_STATE_LABELS = {ap.OK: "Ready", ap.PARTIAL: "Incomplete",
                 ap.MISSING: "Not installed", ap.UNAVAILABLE: "Not available"}


class DriversPanel(ActivitiesPanel):
    GROUP = "drivers"

    def __init__(self, parent=None):
        self._devices: list[hardware.Device] = []
        super().__init__(parent)

    @staticmethod
    def _info_text() -> str:
        return tr("Detect your hardware and install the drivers and firmware it needs.")

    @staticmethod
    def _count_text(count: int) -> str:
        return tr("{count} drivers").format(count=count)

    def _scan_job(self) -> dict[str, Status]:
        devices = hardware.detect()
        statuses = ap.scan(devices)
        self._devices = devices
        return statuses

    def _view_state(self, statuses: dict) -> object:
        return statuses, tuple(self._devices)

    def _populate(self, statuses: dict) -> int:
        if self._devices:
            self.list.add(self._heading(tr("Detected hardware")))
            group = SettingsGroup()
            for dev in self._devices:
                group.add_row(SettingsRow(dev.name, tr(_KIND_LABELS[dev.kind]),
                                          icon=_KIND_ICONS.get(dev.kind, "HW_CHIP"),
                                          value=self._driver_text(dev)))
            self.list.add(group)
        acts = [a for a in ACTIVITIES if a.group == self.GROUP and a.key in statuses]
        if not acts:
            return 0
        self.list.add(self._heading(tr("Drivers and firmware")))
        group = SettingsGroup()
        focus = None
        for act in acts:
            row = group.add_row(self._row(act, statuses[act.key]))
            if act.key == ap.FOCUS_KEY:
                focus = row
        self.list.add(group)
        if focus is not None:
            ap.QTimer.singleShot(0, lambda: self.list.ensureWidgetVisible(focus))
        return len(acts)

    @staticmethod
    def _heading(text: str) -> QLabel:
        label = QLabel(text)
        font = label.font()
        font.setBold(True)
        label.setFont(font)
        label.setContentsMargins(4, 8, 0, 0)
        return label

    @staticmethod
    def _driver_text(dev: hardware.Device) -> str:
        if dev.driver:
            return tr("Driver in use: {driver}").format(driver=dev.driver)
        return "" if dev.kind == hardware.PRINTER else tr("No driver loaded")

    def _row(self, act: ap.Activity, st: Status) -> SettingsRow:
        subtitle = tr(act.description)
        if st.detail:
            subtitle += "\n" + st.detail
        if act.key == "nvidia":
            label, slot = tr(act.button), lambda: self._nvidia_switch(st)
            value = ""
        elif st.state in (ap.MISSING, ap.PARTIAL):
            label, slot = self._button_text(act, st), lambda: self._generic(act, st)
            value = tr(_STATE_LABELS[st.state])
        else:
            label, slot, value = "", None, tr(_STATE_LABELS[st.state])
        button: QWidget | None = None
        if slot is not None:
            button = QPushButton(label)
            button.clicked.connect(lambda _=False: slot())
        return SettingsRow(tr(act.title), subtitle, icon=_ACT_ICONS.get(act.key, "HW_CHIP"),
                           value=value, trailing=button)
