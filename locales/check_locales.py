#!/usr/bin/env python3
"""Comprueba que todos los catálogos tengan las mismas claves que EN.json."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
catalogs = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(HERE.glob("*.json"))}
reference = set(catalogs["EN"])
bad = False
for lang, data in catalogs.items():
    missing, extra = sorted(reference - set(data)), sorted(set(data) - reference)
    status = "OK" if not (missing or extra) else f"faltan {len(missing)}, sobran {len(extra)}"
    print(f"{lang}: {len(data)} claves — {status}")
    for key in missing + extra:
        print(f"    {key!r}")
    bad |= bool(missing or extra)
sys.exit(1 if bad else 0)
