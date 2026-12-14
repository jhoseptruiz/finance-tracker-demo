"""Falla si un archivo contiene patrones de RUT o número de cuenta con formato chileno.

Los fixtures anonimizados (tests/fixtures/) quedan excluidos en la configuración de pre-commit:
ahí los RUT son sintéticos, generados por scripts/anonimizar.py.
"""

import re
import sys

PATRONES = {
    "RUT": re.compile(r"\b\d{1,2}\.?\d{3}\.?\d{3}-[\dkK]\b"),
    "cuenta Banco de Chile": re.compile(r"\b\d{2}-\d{3}-\d{5}-\d{2}\b"),
    "número de cuenta o tarjeta": re.compile(r"(?<![\w.:/=-])\d{9,12}(?![\w.:/-])"),
}
PERMITIDO = "datos-personales: permitido"  # marca para una línea con falso positivo


def revisar(ruta: str) -> list[str]:
    hallazgos = []
    try:
        with open(ruta, encoding="utf-8") as f:
            lineas = f.read().splitlines()
    except (UnicodeDecodeError, OSError):
        return hallazgos
    for n, linea in enumerate(lineas, 1):
        if PERMITIDO in linea:
            continue
        for nombre, rx in PATRONES.items():
            if rx.search(linea):
                hallazgos.append(f"{ruta}:{n}: posible {nombre}")
    return hallazgos


if __name__ == "__main__":
    todos = [h for r in sys.argv[1:] for h in revisar(r)]
    print("\n".join(todos))
    sys.exit(1 if todos else 0)
