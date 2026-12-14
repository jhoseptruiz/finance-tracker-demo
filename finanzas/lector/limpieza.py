"""Limpieza del cuerpo del correo y huella del formato."""

from __future__ import annotations

import re

# Primer renglón de pie de página conocido: desde ahí el resto es publicidad o avisos legales.
PIES = (
    "Si tienes dudas",
    "Sigue estos consejos",
    "Cordialmente",
    "Infórmese sobre",
    "Si no la realizaste",
    "ES CLAVE NO DAR",
)


def limpiar(texto: str) -> str:
    out = []
    for linea in texto.splitlines():
        if any(p in linea for p in PIES):
            break
        linea = linea.strip()
        if linea.strip("|-# ") == "":
            continue
        out.append(linea)
    return "\n".join(out)


def huella(remitente: str, asunto: str) -> str:
    """Identifica el formato: remitente + asunto con números genéricos."""
    return remitente.strip().lower() + " | " + re.sub(r"\d+", "#", asunto.strip().lower())
