"""Plantillas deducidas por código a partir de UNA lectura de la IA.

La IA solo copia los valores tal como aparecen; este módulo busca dónde está cada valor y
guarda el texto fijo que lo rodea (ancla). Las plantillas son globales: lo aprendido con el
correo de una persona sirve para todas las que usan el mismo banco.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from finanzas.lector import normalizar as norm

CAMPOS = ("monto", "fecha_hora", "contraparte", "cuenta_origen", "cuenta_destino", "id_transaccion")


@dataclass
class Campo:
    ancla: str
    fin: str
    patron: str | None  # None = texto libre
    n: int  # índice de la coincidencia (p. ej. el 2.º "Nº de Cuenta")


@dataclass
class Plantilla:
    huella: str
    campos: dict[str, Campo]
    estado: str = "candidata"  # candidata → confirmada
    usos: int = 0
    id: int | None = None
    extra: dict = field(default_factory=dict)


def generalizar(valor: str) -> str:
    out = ""
    for m in re.finditer(r"\d+|[^\W\d_]+|\s+|(.)\1*", valor):
        t = m.group(0)
        if t[0].isdigit():
            out += r"\d+"
        elif t[0].isspace():
            out += r"\s+"
        elif t[0].isalpha():
            out += r"[^\W\d_]+"
        else:
            out += re.escape(t[0]) + ("+" if len(t) > 1 else "")
    return out


def patron_de(valor: str) -> str | None:
    """Patrón según la FORMA del valor de ejemplo, no según el valor."""
    if re.fullmatch(r"(US\$|USD\$?|\$)\s?[\d.,]+|[\d.]+(,\d+)?", valor):
        return r"(?:US\$|USD\$?|\$)?\s?[\d.,]+"
    if norm.fecha(valor) and re.search(r"\d", valor):
        return generalizar(valor)
    if sum(c.isdigit() for c in valor) / max(len(valor), 1) >= 0.5:
        return generalizar(valor)
    return None


def regex(campo: Campo) -> str:
    if campo.patron is None:
        captura = r"[^|\n]+?" if campo.fin.strip() else r"[^|\n]+"
        fin = re.escape(campo.fin) if campo.fin.strip() else ""
    else:
        captura, fin = campo.patron, ""
    return re.escape(campo.ancla) + "(" + captura + ")" + fin


def inducir(huella: str, texto: str, valores: dict[str, str]) -> Plantilla:
    campos: dict[str, Campo] = {}
    presentes = [v.strip() for v in valores.values() if isinstance(v, str) and v.strip()]
    fines = [texto.index(v) + len(v) for v in presentes if v in texto]
    for c in CAMPOS:
        val = (valores.get(c) or "").strip()
        if not val or val not in texto:
            continue
        pos = texto.index(val)
        inicio_linea = texto.rfind("\n", 0, pos) + 1
        # el ancla no puede incluir otros valores (son variables) ni dígitos (fechas, montos)
        ini = max([inicio_linea] + [f for f in fines if f <= pos])
        previo = texto[ini:pos]
        m = re.search(r"\d[^\d]*$", previo)
        ancla = m.group(0)[1:] if m else previo
        if len(ancla.strip()) < 2:
            ini2 = texto.rfind("\n", 0, inicio_linea - 1) + 1
            ancla = texto[ini2:pos]
        fin = texto[pos + len(val) : pos + len(val) + 2]
        campo = Campo(ancla=ancla, fin=fin, patron=patron_de(val), n=0)
        posiciones = [h.start(1) for h in re.finditer(regex(campo), texto)]
        if pos not in posiciones:
            continue
        campo.n = posiciones.index(pos)
        campos[c] = campo
    return Plantilla(huella=huella, campos=campos)


def aplicar(plantilla: Plantilla, texto: str) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for c, campo in plantilla.campos.items():
        hits = list(re.finditer(regex(campo), texto))
        out[c] = hits[campo.n].group(1).strip() if len(hits) > campo.n else None
    return out


def completa(plantilla: Plantilla, valores: dict[str, str | None]) -> bool:
    """Todos los campos que la plantilla conoce aparecieron, y monto/fecha son válidos."""
    if any(valores.get(c) is None for c in plantilla.campos):
        return False
    return norm.monto(valores.get("monto")) is not None and (
        "fecha_hora" not in plantilla.campos or norm.fecha(valores.get("fecha_hora")) is not None
    )
