"""Reglas deterministas: corrigen lo que la IA no puede saber o suele equivocar (PLAN §4)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from finanzas.lector import normalizar as norm

CHILE = ZoneInfo("America/Santiago")
TIPOS_SIN_MOVIMIENTO = ("rechazada", "no_es_movimiento")


def fecha_respaldo(recibido_utc: datetime) -> norm.Fecha:
    """Si el correo no trae fecha legible, se usa cuándo llegó (hora de Chile)."""
    local = recibido_utc.replace(tzinfo=recibido_utc.tzinfo or UTC).astimezone(CHILE)
    return norm.Fecha(local.replace(tzinfo=None), con_hora=True)


def monto_cargado(tipo: str, monto: norm.Monto | None, texto: str) -> norm.Monto | None:
    """En un pago de tarjeta internacional, lo que sale de la cuenta es el monto en pesos."""
    if tipo == "pago_tarjeta" and monto and monto.moneda == "USD":
        m = re.search(r"\|\s*Monto\s*\|\s*(\$\s?[\d.]+)\s*\|", texto)
        if m:
            return norm.monto(m.group(1)) or monto
    return monto


def tipo_final(tipo_formato: str | None, cuenta_origen: str, cuenta_destino: str, propias: set[str]) -> str | None:
    """Tipo del formato (confirmado por el admin) + cuentas propias del dueño."""
    if tipo_formato in ("transferencia_enviada", "transferencia_recibida"):
        otra = cuenta_destino if tipo_formato == "transferencia_enviada" else cuenta_origen
        if otra and norm.cuenta(otra) in propias:
            return "transferencia_propia"
    return tipo_formato


def dividir_ingreso(monto: Decimal, porcentajes: dict[str, int]) -> list[tuple[str, Decimal]]:
    """Divide un ingreso como el Atajo de iOS (p. ej. Necesidades 70, Entretención 15, Ahorro 15).
    Los montos suman exactamente el total (el redondeo se ajusta en la última parte)."""
    if sum(porcentajes.values()) != 100:
        raise ValueError("los porcentajes deben sumar 100")
    partes, acumulado = [], Decimal(0)
    items = [(k, v) for k, v in porcentajes.items() if v > 0]
    for i, (clase, pct) in enumerate(items):
        parte = monto - acumulado if i == len(items) - 1 else (monto * pct / 100).quantize(Decimal(1))
        acumulado += parte
        partes.append((clase, parte))
    return partes
