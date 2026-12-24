"""Diálogo «Acerca de» de Kontrol, implementado con About Kit."""
from __future__ import annotations

from core.about_kit import AboutKitDialog
from core.app_info import (
    APP_AUTHORS, APP_COPYRIGHT, APP_LICENSE, APP_NAME, APP_VERSION, APP_WEBSITE,
)
from core.paths import data_file
from core.translations import tr


class AboutDialog(AboutKitDialog):
    """About Kit integrado con la identidad y el catálogo de Kontrol."""

    def __init__(self, parent=None):
        super().__init__(
            parent,
            name=APP_NAME,
            version=APP_VERSION,
            logo=str(data_file("kontrol.svg")),
            description=tr("App description"),
            website=APP_WEBSITE,
            license=APP_LICENSE,
            authors=APP_AUTHORS,
            copyright=APP_COPYRIGHT,
            texts={
                "title": tr("About title window"),
                "version": tr("Version"),
                "license": tr("License"),
                "authors": tr("Authors"),
                "web": tr("Visit website"),
                "close": tr("Close"),
            },
        )
