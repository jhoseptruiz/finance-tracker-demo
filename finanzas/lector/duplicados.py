"""Un mismo pago puede llegar en dos correos (p. ej. 'Cargo en Cuenta' + 'Comprobante de Pago')."""

from __future__ import annotations

from datetime import datetime, timedelta
from difflib import SequenceMatcher

VENTANA = timedelta(minutes=10)


def comercio_similar(a: str, b: str) -> bool:
    a, b = a.upper().strip(), b.upper().strip()
    if not a or not b:
        return False
    if a.startswith(b) or b.startswith(a):
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.75


def es_duplicado(
    monto_a: str,
    moneda_a: str,
    fecha_a: datetime,
    comercio_a: str,
    monto_b: str,
    moneda_b: str,
    fecha_b: datetime,
    comercio_b: str,
) -> bool:
    return (
        monto_a == monto_b
        and moneda_a == moneda_b
        and abs(fecha_a - fecha_b) <= VENTANA
        and comercio_similar(comercio_a, comercio_b)
    )
