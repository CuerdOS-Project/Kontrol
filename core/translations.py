"""core/translations.py — Motor de traducciones de Kontrol."""
from __future__ import annotations

import json
import locale
import os
import subprocess

from PySide6.QtCore import QObject, Signal

from core.paths import CONFIG_DIR, CONFIG_FILE, LOCALES_DIR

# Constantes públicas

AUTO = "auto"
DEFAULT_LANG = "en"

SUPPORTED_LANGS: dict[str, str] = {
    "en": "English",
    "es": "Español",
    "pt": "Português",
    "ca": "Català",
    "de": "Deutsch",
    "fr": "Français",
    "it": "Italiano",
    "ja": "日本語",
    "ko": "한국어",
    "pl": "Polski",
    "ru": "Русский",
    "tr": "Türkçe",
}


class _LanguageSignals(QObject):
    """Singleton que emite ``language_changed(código)`` al cambiar de idioma."""
    language_changed = Signal(str)


language_signals = _LanguageSignals()

# Estado interno

_active_lang: str = AUTO
_catalog: dict[str, str] = {}
_fallback: dict[str, str] = {}

# Detección del idioma del sistema


def _code_from_locale(value: str | None) -> str | None:
    """'es_ES.UTF-8' → 'es' si está soportado; si no, None."""
    if not value:
        return None
    code = value.split(":")[0].split(".")[0].split("_")[0].split("@")[0].lower()
    return code if code in SUPPORTED_LANGS else None


def detect_system_language() -> str:
    """Devuelve el código de idioma del sistema (o ``DEFAULT_LANG``)."""
    for var in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        code = _code_from_locale(os.environ.get(var))
        if code:
            return code
    try:
        code = _code_from_locale(locale.getlocale()[0])
        if code:
            return code
    except (ValueError, TypeError):
        pass
    try:
        result = subprocess.run(["localectl", "status"], capture_output=True,
                                text=True, timeout=2)
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                if "LANG=" in line:
                    code = _code_from_locale(line.split("LANG=", 1)[1].strip())
                    if code:
                        return code
    except (OSError, subprocess.SubprocessError):
        pass
    return DEFAULT_LANG


# Carga de catálogos


def _load_catalog(lang: str) -> dict[str, str]:
    path = LOCALES_DIR / f"{lang.upper()}.json"
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _resolve(lang: str) -> str:
    resolved = detect_system_language() if lang == AUTO else lang
    return resolved if resolved in SUPPORTED_LANGS else DEFAULT_LANG


def _activate(lang: str) -> str:
    """Carga los catálogos del idioma pedido sin emitir señales."""
    global _active_lang, _catalog, _fallback
    resolved = _resolve(lang)
    _active_lang = resolved
    _catalog = _load_catalog(resolved)
    _fallback = _load_catalog(DEFAULT_LANG) if resolved != DEFAULT_LANG else {}
    return resolved


# Configuración persistente


def _read_config() -> dict:
    try:
        with open(CONFIG_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_language(lang: str) -> None:
    """Persiste la preferencia de idioma y la activa de inmediato."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config = _read_config()
    config["language"] = lang
    with open(CONFIG_FILE, "w", encoding="utf-8") as fh:
        json.dump(config, fh, ensure_ascii=False, indent=2)
    set_language(lang)


# API pública


def set_language(lang: str) -> None:
    """Establece el idioma activo (``'auto'`` o un código) y avisa a la UI."""
    language_signals.language_changed.emit(_activate(lang))


def get_language() -> str:
    return _active_lang


def get_display_language(lang: str) -> str:
    if lang == AUTO:
        detected = detect_system_language()
        return f"Auto ({SUPPORTED_LANGS.get(detected, detected.upper())})"
    return SUPPORTED_LANGS.get(lang, lang.upper())


def tr(key: str) -> str:
    """Traduce ``key``; si no existe devuelve el inglés o la propia clave."""
    return _catalog.get(key) or _fallback.get(key) or key


def ftr(key: str, **kwargs) -> str:
    """Como :func:`tr`, pero sustituye los marcadores ``{nombre}`` por kwargs."""
    text = tr(key)
    if not kwargs:
        return text
    try:
        return text.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        return text


# Carga inicial silenciosa (QApplication todavía no existe).
_activate(_read_config().get("language", AUTO))
