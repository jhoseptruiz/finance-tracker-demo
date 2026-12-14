"""¿El correo viene de verdad de un banco? Remitente en la lista + DKIM válido de su dominio.

Gmail agrega la cabecera Authentication-Results con el resultado de DKIM. Un correo que dice
ser de un banco sin dkim=pass del dominio del banco es una posible suplantación (amenaza T1).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DOMINIOS_BANCOS = (
    "bancoedwards.cl",
    "bancochile.cl",
    "scotiabank.cl",
    "bancoestado.cl",
)


@dataclass(frozen=True)
class Veredicto:
    valido: bool
    motivo: str


def _dominio(remitente: str) -> str:
    return remitente.rsplit("@", 1)[-1].strip().lower().rstrip(">")


def _pertenece(dominio: str, base: str) -> bool:
    return dominio == base or dominio.endswith("." + base)


def verificar(remitente: str, cabeceras: dict[str, str]) -> Veredicto:
    dominio = _dominio(remitente)
    banco = next((b for b in DOMINIOS_BANCOS if _pertenece(dominio, b)), None)
    if not banco:
        return Veredicto(False, "remitente fuera de la lista de bancos")
    resultados = " ".join(v for k, v in cabeceras.items() if k.lower() == "authentication-results")
    firmas = re.findall(r"dkim=pass[^;]*?header\.(?:d|i)=@?([\w.-]+)", resultados, re.IGNORECASE)
    if not any(_pertenece(f.lower(), banco) for f in firmas):
        return Veredicto(False, "sin DKIM válido del dominio del banco")
    return Veredicto(True, "ok")
