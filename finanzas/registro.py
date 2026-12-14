"""Logs sin datos personales: enmascara RUT, cuentas, correos, tokens y montos."""

from __future__ import annotations

import logging
import re

_PATRONES = [
    (re.compile(r"\b\d{1,2}\.?\d{3}\.?\d{3}-[\dkK]\b"), "[RUT]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[CORREO]"),
    (re.compile(r"\b(ya29|1//)[\w.-]{10,}"), "[TOKEN]"),
    (re.compile(r"\b(ey[\w-]{10,}\.){2}[\w-]+"), "[JWT]"),
    (re.compile(r"\d[\d-]{6,}\d"), "[NUMERO]"),
    (re.compile(r"(US\$|USD\$|\$)\s?[\d.,]+"), "[MONTO]"),
]


def enmascarar(texto: str) -> str:
    for rx, reemplazo in _PATRONES:
        texto = rx.sub(reemplazo, texto)
    return texto


class FiltroDatosPersonales(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = enmascarar(record.getMessage())
        record.args = ()
        return True


def configurar(nivel: int = logging.INFO) -> None:
    manejador = logging.StreamHandler()
    manejador.addFilter(FiltroDatosPersonales())
    manejador.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    raiz = logging.getLogger()
    raiz.handlers[:] = [manejador]
    raiz.setLevel(nivel)
