"""Metadatos de la aplicación (fuente única de verdad)."""
from __future__ import annotations

APP_NAME = "Kontrol"
APP_ID = "kontrol"
APP_VERSION = "1.0"
APP_LICENSE = "GNU GPL v3.0"
APP_AUTHORS = "CuerdOS Dev. Team"
APP_COPYRIGHT = "© 2026 CuerdOS Project"
APP_WEBSITE = "https://github.com/CuerdOS"
APP_ORGANIZATION = "CuerdOS"
APP_DISTRO = "CuerdOS GNU/Linux"

# Identificador de acción de polkit y ubicación del helper de pkexec.
POLKIT_ACTION_ID = f"org.cuerdos.{APP_ID}.run"

# Los espacios no son válidos dentro de un token de User-Agent.
USER_AGENT = f"{APP_NAME}/{APP_VERSION.replace(' ', '-')}"
