"""Anonimiza correos bancarios reales para usarlos como fixtures de prueba.

Reemplaza de forma CONSISTENTE (el mismo valor real da siempre el mismo valor falso):
nombres de personas, RUT (con dígito verificador válido), números de cuenta, tarjetas,
IDs de transacción, códigos de autorización y montos. Conserva el formato de cada dato
para que las plantillas y la IA se comporten igual que con los correos reales.

La correspondencia usa una sal secreta que NO se guarda: los datos falsos no permiten
recuperar los reales. Al final verifica que no quede ningún dato original en la salida.

Uso (los datos reales viven FUERA del repo):
    python scripts/anonimizar.py ENTRADA_DIR NOMBRES.txt SALIDA.json

ENTRADA_DIR contiene corpus.json ([{id, remitente, asunto, cuerpo, esperado}]) y,
opcionalmente, ia_<id>.json (respuestas de la IA ya calculadas). NOMBRES.txt: un nombre
de persona por línea, en cualquier mayúscula/minúscula.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sys
from pathlib import Path

SAL = secrets.token_bytes(32)

NOMBRES_FALSOS = [
    "Ana",
    "Bruno",
    "Carla",
    "Diego",
    "Elena",
    "Felipe",
    "Gabriela",
    "Hugo",
    "Inés",
    "Julián",
    "Karen",
    "Lucas",
    "Marta",
    "Nicolás",
    "Olga",
    "Pablo",
    "Rocío",
    "Sergio",
    "Tamara",
    "Víctor",
]
APELLIDOS_FALSOS = [
    "Araya",
    "Bravo",
    "Castro",
    "Díaz",
    "Espinoza",
    "Fuentes",
    "Gutiérrez",
    "Herrera",
    "Ibáñez",
    "Jara",
    "Lagos",
    "Morales",
    "Núñez",
    "Orellana",
    "Pizarro",
    "Quiroz",
]


def _h(valor: str, etiqueta: str) -> int:
    return int.from_bytes(hmac.new(SAL, f"{etiqueta}:{valor}".encode(), hashlib.sha256).digest()[:8])


def _digitos(valor: str, etiqueta: str) -> str:
    """Mismos separadores, dígitos reemplazados de forma determinista."""
    semilla = _h(valor, etiqueta)
    return "".join(str((semilla >> (i * 3 % 60)) % 10) if ch.isdigit() else ch for i, ch in enumerate(valor))


def _dv(numero: int) -> str:
    s, m = 0, 2
    for d in reversed(str(numero)):
        s += int(d) * m
        m = 2 if m == 7 else m + 1
    r = 11 - s % 11
    return {11: "0", 10: "K"}.get(r, str(r))


def _rut(m: re.Match) -> str:
    real = m.group(0)
    con_puntos = "." in real
    numero = 10_000_000 + _h(real, "rut") % 15_000_000
    cuerpo = f"{numero:,}".replace(",", ".") if con_puntos else str(numero)
    return f"{cuerpo}-{_dv(numero)}"


def _monto_num(valor: float, moneda: str) -> float:
    return round(valor * 1.3, 2) if moneda == "USD" else float(round(valor * 1.3 + 7))


def _monto(m: re.Match) -> str:
    simbolo, espacio, num = m.group(1), m.group(2), m.group(3)
    moneda = "USD" if "US" in simbolo else "CLP"
    v = float(num.replace(".", "").replace(",", "."))
    nuevo = _monto_num(v, moneda)
    if "," in num:  # con decimales (US$1,00 / USD$65,42)
        entero, dec = f"{nuevo:.2f}".split(".")
        texto = f"{int(entero):,}".replace(",", ".") + "," + dec
    else:
        texto = f"{int(nuevo):,}".replace(",", ".")
    return f"{simbolo}{espacio}{texto}"


def _variantes(nombre: str) -> list[str]:
    return sorted({nombre, nombre.upper(), nombre.lower(), nombre.title()}, key=len, reverse=True)


def construir_nombres(nombres: list[str]) -> dict[str, str]:
    """Nombre real (en sus variantes de mayúsculas) → nombre falso con el mismo estilo."""
    mapa: dict[str, str] = {}
    for real in sorted(nombres, key=len, reverse=True):
        palabras = real.split()
        n_nombres = max(1, len(palabras) - 2)  # los 2 últimos son apellidos
        falso_palabras = []
        for i, p in enumerate(palabras):
            lista = NOMBRES_FALSOS if i < n_nombres else APELLIDOS_FALSOS
            falso_palabras.append(lista[_h(p.lower(), "palabra") % len(lista)])
        falso = " ".join(falso_palabras)
        mapa[real.upper()] = falso.upper()
        mapa[real.lower()] = falso.lower()
        mapa[real.title()] = falso
        mapa[real] = falso if real != real.upper() else falso.upper()
    return mapa


RX = [
    ("rut", re.compile(r"\b\d{1,2}\.?\d{3}\.?\d{3}-[\dkK]\b"), _rut),
    ("cuenta", re.compile(r"\b\d{2}-\d{3}-\d{5}-\d{2}\b"), lambda m: _digitos(m.group(0), "cta")),
    (
        "id",
        re.compile(r"\b([A-Z][A-Z_]{3,})(\d{8,})\b"),
        lambda m: m.group(1) + _digitos(m.group(2), "id"),
    ),
    (
        "hex",
        re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{12,}\b"),
        lambda m: hashlib.sha256(SAL + m.group(0).encode()).hexdigest()[: len(m.group(0))],
    ),
    (
        "tarjeta",
        re.compile(r"(\*{4,}|terminada en )(\d{4})"),
        lambda m: m.group(1) + _digitos(m.group(2), "tarjeta"),
    ),
    (
        "monto",
        re.compile(r"(USD\$|US\$|\$)(\s?)(\d{1,3}(?:\.\d{3})*(?:,\d+)?|\d+(?:,\d+)?)"),
        _monto,
    ),
    # números sueltos de 7+ dígitos (cuentas sin guiones, N° de TEF); no toca RUT ya reemplazados
    (
        "numero_largo",
        re.compile(r"(?<![\d.])\d{7,}(?!\d|-[\dkK]\b)"),
        lambda m: _digitos(m.group(0), "num"),
    ),
]


def anon(texto: str, nombres: dict[str, str], vistos: set[str]) -> str:
    if not texto:
        return texto
    for real in sorted(nombres, key=len, reverse=True):
        if real in texto:
            vistos.add(real)
            texto = texto.replace(real, nombres[real])
    for nombre, rx, fn in RX:
        for m in rx.finditer(texto):
            if nombre != "monto":
                vistos.add(m.group(0))
        texto = rx.sub(fn, texto)
    return texto


def main(entrada: Path, archivo_nombres: Path, salida: Path) -> None:
    corpus = json.loads((entrada / "corpus.json").read_text(encoding="utf-8"))
    reales = [n.strip() for n in archivo_nombres.read_text(encoding="utf-8").splitlines() if n.strip()]
    nombres = construir_nombres(reales)
    vistos: set[str] = set()

    out = []
    for c in corpus:
        esp = dict(c["esperado"])
        if esp.get("monto") is not None:
            esp["monto"] = _monto_num(float(esp["monto"]), esp.get("moneda", "CLP"))
        if esp.get("contraparte"):
            esp["contraparte"] = anon(esp["contraparte"], nombres, vistos)
        item = {
            "id": c["id"],
            "remitente": c["remitente"],
            "asunto": anon(c["asunto"], nombres, vistos),
            "cuerpo": anon(c["cuerpo"], nombres, vistos),
            "esperado": esp,
        }
        ia = entrada / f"ia_{c['id']}.json"
        if ia.exists():
            r = json.loads(ia.read_text(encoding="utf-8"))
            item["ia"] = {k: anon(v, nombres, vistos) if isinstance(v, str) else v for k, v in r["valores"].items()}
            item["ia_segundos"] = r.get("segundos")
        out.append(item)

    texto = json.dumps(out, ensure_ascii=False, indent=1)
    # Verificación: ningún dato real puede sobrevivir
    fugas = [v for v in vistos if v in texto]
    palabras = {p.lower() for n in reales for p in n.split() if len(p) >= 4}
    fugas += [p for p in palabras if re.search(rf"\b{re.escape(p)}\b", texto, re.IGNORECASE)]
    if fugas:
        sys.exit(f"ERROR: quedaron datos reales en la salida: {sorted(set(fugas))[:10]}")
    salida.write_text(texto + "\n", encoding="utf-8")
    print(f"{len(out)} correos anonimizados → {salida} ({len(vistos)} valores reemplazados)")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
