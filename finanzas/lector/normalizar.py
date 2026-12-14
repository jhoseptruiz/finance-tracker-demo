"""Normalización de montos y fechas en formato chileno."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

MESES = {
    m: i
    for i, m in enumerate(
        [
            "enero",
            "febrero",
            "marzo",
            "abril",
            "mayo",
            "junio",
            "julio",
            "agosto",
            "septiembre",
            "octubre",
            "noviembre",
            "diciembre",
        ],
        1,
    )
}


@dataclass(frozen=True)
class Monto:
    valor: Decimal
    moneda: str  # "CLP" | "USD"


@dataclass(frozen=True)
class Fecha:
    momento: datetime
    con_hora: bool

    def iso(self) -> str:
        return self.momento.strftime("%Y-%m-%d %H:%M" if self.con_hora else "%Y-%m-%d")


def sin_tildes(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn")


def monto(raw: str | None) -> Monto | None:
    """'$6.680' → 6680 CLP · 'US$1,00' / 'USD$65,42' → 1.00 / 65.42 USD."""
    if not raw:
        return None
    moneda = "USD" if re.search(r"US\$|USD", raw) else "CLP"
    n = re.sub(r"[^\d.,]", "", raw)
    if not re.search(r"\d", n):
        return None
    n = n.replace(".", "").replace(",", ".")
    try:
        v = Decimal(n)
    except InvalidOperation:
        return None
    if v < 0:
        return None
    return Monto(v.quantize(Decimal("0.01")) if moneda == "USD" else v.quantize(Decimal(1)), moneda)


def fecha(raw: str | None) -> Fecha | None:
    """'29/10/2026 15:12', 'viernes 23 de octubre de 2026 11:38', 'Miércoles 21 de Octubre 2026'."""
    if not raw:
        return None
    s = sin_tildes(raw.lower())
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+(\d{1,2}):(\d{2}))?", s)
    if m:
        d, mo, y, h, mi = m.groups()
    else:
        m = re.search(r"(\d{1,2}) de ([a-z]+)(?: de)? (\d{4})(?:\s+(\d{1,2}):(\d{2}))?", s)
        if not m or m.group(2) not in MESES:
            return None
        d, mo, y, h, mi = m.group(1), MESES[m.group(2)], m.group(3), m.group(4), m.group(5)
    try:
        return Fecha(datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0)), h is not None)
    except ValueError:
        return None


def cuenta(raw: str | None) -> str:
    """Identificador comparable: solo dígitos, sin ceros a la izquierda.

    Ejemplo ficticio: '00-012-34567-89' equivale a '123456789'.  # datos-personales: permitido
    '****1234' → '1234' (últimos dígitos de una tarjeta).
    """
    if not raw:
        return ""
    return re.sub(r"\D", "", raw).lstrip("0")
