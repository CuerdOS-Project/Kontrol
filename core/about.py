"""core/about.py — Diálogo «Acerca de» de Kontrol (nativo, sin QSS)."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QSize, QRectF, QUrl
from PySide6.QtGui import (QDesktopServices, QIcon, QPainter, QPalette,
                           QPixmap)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QFrame,
                               QHBoxLayout, QLabel, QStyle, QVBoxLayout)

from core.app_info import (
    APP_AUTHORS, APP_COPYRIGHT, APP_ID, APP_LICENSE, APP_NAME, APP_VERSION,
    APP_WEBSITE,
)
from core.native_theme import readable_accent, scaled_font, set_text_color
from core.paths import data_file
from core.primary_button import PrimaryButton
from core.translations import tr


def _hsep() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFrameShadow(QFrame.Shadow.Sunken)
    return line


def _theme_icon(name: str, fallback_sp=None) -> QIcon:
    icon = QIcon.fromTheme(name)
    if not icon.isNull():
        return icon
    if fallback_sp is not None:
        return QApplication.style().standardIcon(fallback_sp)
    return QIcon()


def _load_logo(path: str | None, icon_name: str | None, size: int = 80):
    """Logo nítido en HiDPI: SVG vectorial o PNG, o icono del tema."""
    dpr = QApplication.primaryScreen().devicePixelRatio() if QApplication.primaryScreen() else 1.0
    if path and os.path.isfile(path):
        if path.lower().endswith(".svg"):
            renderer = QSvgRenderer(path)
            if renderer.isValid():
                side = max(1, round(size * dpr))
                pm = QPixmap(side, side)
                pm.setDevicePixelRatio(dpr)
                pm.fill(Qt.GlobalColor.transparent)
                painter = QPainter(pm)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                renderer.render(painter, QRectF(0, 0, size, size))
                painter.end()
                return pm
        else:
            pm = QPixmap(path)
            if not pm.isNull():
                return pm.scaled(QSize(size, size) * dpr,
                                 Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
    if icon_name:
        icon = QIcon.fromTheme(icon_name)
        if not icon.isNull():
            return icon.pixmap(QSize(size, size))
    return None


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        app_name, version = APP_NAME, APP_VERSION
        license, authors = APP_LICENSE, APP_AUTHORS
        copyright, website = APP_COPYRIGHT, APP_WEBSITE
        description = tr("App description")
        logo_path, icon_name = data_file("kontrol.svg"), APP_ID
        L = dict(title=tr("About title window"), version=tr("Version"),
                 license=tr("License"), authors=tr("Authors"),
                 website=tr("Visit website"), close=tr("Close"))

        self.setWindowTitle(L["title"])
        self.setWindowIcon(_theme_icon(icon_name or "help-about",
                                       QStyle.StandardPixmap.SP_MessageBoxInformation))
        self.setFixedWidth(460)
        self.setModal(True)

        pal = self.palette()
        accent = readable_accent(pal.color(QPalette.ColorRole.Window),
                                 pal.color(QPalette.ColorRole.Highlight))

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Cabecera
        head = QVBoxLayout()
        head.setContentsMargins(28, 24, 28, 16)
        head.setSpacing(2)
        logo = _load_logo(logo_path, icon_name)
        if logo:
            lbl_icon = QLabel()
            lbl_icon.setPixmap(logo)
            lbl_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            head.addWidget(lbl_icon)
            head.addSpacing(6)
        lbl_name = QLabel(app_name)
        lbl_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_name.setFont(scaled_font(lbl_name.font(), 1.7, bold=True))
        head.addWidget(lbl_name)
        if copyright:
            lbl_sub = QLabel(copyright)
            lbl_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_sub.setFont(scaled_font(lbl_sub.font(), 0.9))
            set_text_color(lbl_sub, accent)
            head.addWidget(lbl_sub)
        outer.addLayout(head)
        outer.addWidget(_hsep())

        # Cuerpo
        body = QVBoxLayout()
        body.setContentsMargins(40, 16, 40, 16)
        body.setSpacing(10)
        label_width = self.fontMetrics().horizontalAdvance("M" * 10)
        for label, value in ((L["version"], version), (L["license"], license),
                             (L["authors"], authors)):
            if not value:
                continue
            row = QHBoxLayout()
            row.setSpacing(12)
            lbl_l = QLabel(label)
            lbl_l.setFont(scaled_font(lbl_l.font(), 1.0, bold=True))
            lbl_l.setMinimumWidth(label_width)
            lbl_v = QLabel(value)
            lbl_v.setWordWrap(True)
            row.addWidget(lbl_l)
            row.addWidget(lbl_v, 1)
            body.addLayout(row)
        if description:
            body.addSpacing(6)
            lbl_desc = QLabel(description)
            lbl_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_desc.setWordWrap(True)
            lbl_desc.setFont(scaled_font(lbl_desc.font(), 0.9, italic=True))
            lbl_desc.setForegroundRole(QPalette.ColorRole.PlaceholderText)
            body.addWidget(lbl_desc)
        outer.addLayout(body)
        outer.addWidget(_hsep())

        # Botones
        buttons = QDialogButtonBox()
        close_btn = buttons.addButton(QDialogButtonBox.StandardButton.Close)
        close_btn.setText(L["close"])
        close_btn.setIcon(_theme_icon("window-close",
                                      QStyle.StandardPixmap.SP_DialogCloseButton))
        if website:
            web_btn = PrimaryButton(L["website"])
            buttons.addButton(web_btn, QDialogButtonBox.ButtonRole.ActionRole)
            web_btn.setIcon(_theme_icon("internet-web-browser",
                                        QStyle.StandardPixmap.SP_DriveNetIcon))
            web_btn.clicked.connect(
                lambda: QDesktopServices.openUrl(QUrl(website)))
        buttons.rejected.connect(self.accept)

        foot = QHBoxLayout()
        foot.setContentsMargins(24, 12, 24, 14)
        foot.addWidget(buttons)
        outer.addLayout(foot)
