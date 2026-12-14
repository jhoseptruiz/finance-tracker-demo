"""Clase de gasto, titularidad y quién debe: lo que en Notion se anotaba a mano.

- Cada movimiento puede tener clase (Necesidades, Entretencion, Ahorro, Terceros), titularidad
  (Individual, Compartido = la mitad es del titular, Familia) y, en Terceros, la persona que debe.
- Al clasificar a mano se aprende una regla por comercio; los movimientos nuevos del mismo
  comercio se clasifican solos. Una clasificación hecha a mano nunca se pisa con una regla.
"""

from __future__ import annotations

import json
import re
import sqlite3

from finanzas import db

CLASES = ("Necesidades", "Entretencion", "Ahorro", "Terceros")
TITULARIDADES = ("Individual", "Compartido", "Familia")
# tipos que se clasifican (los demás no son gasto ni ingreso: propias, pagos de tarjeta…)
CLASIFICABLES = ("compra", "giro", "transferencia_enviada", "transferencia_recibida")
# procesadores de pago que van antes del comercio real: "MERPAGO*JUMBO" → "JUMBO"
_PROCESADORES = re.compile(r"^(MERPAGO|MERCADOPAGO|TUU|DL|SQ|PAYU|FLOW|KHIPU)\s*\*\s*")
LARGO_CLAVE = 17  # un formato de correo corta el comercio a 17 caracteres: se compara igual en todos
ORIGEN_MANUAL, ORIGEN_REGLA, ORIGEN_NOTION = "manual", "regla", "notion"


def clave_comercio(contraparte: str | None) -> str:
    """Nombre comparable del comercio o persona. 'TELEFONICA DEL SUR S.A' y 'TELEFONICA DEL SU'
    (el mismo, cortado por el banco) dan la misma clave."""
    t = re.sub(r"\s+", " ", (contraparte or "").upper()).strip()
    t = t[:LARGO_CLAVE].strip()
    t = re.sub(r"^\S*\d\S*\s+", "", t)  # número de local adelante: "J671 JUMBO TREBOL" → "JUMBO TREBOL"
    return t


def marca(clave: str) -> str:
    """Primera palabra útil, para reconocer el mismo comercio en otra sucursal."""
    t = _PROCESADORES.sub("", clave)
    palabra = re.split(r"[\s*./]", t, maxsplit=1)[0]
    return palabra if len(palabra) >= 4 else ""


def regla_para(con: sqlite3.Connection, dueno_id: int, contraparte: str | None) -> sqlite3.Row | None:
    clave = clave_comercio(contraparte)
    if not clave:
        return None
    exacta = con.execute("SELECT * FROM reglas_comercio WHERE dueno_id = ? AND clave = ?", (dueno_id, clave)).fetchone()
    if exacta:
        return exacta
    m = marca(clave)
    if not m:
        return None
    parecidas = [
        r
        for r in con.execute("SELECT * FROM reglas_comercio WHERE dueno_id = ?", (dueno_id,))
        if marca(r["clave"]) == m
    ]
    # solo si todas las sucursales conocidas dicen lo mismo
    if parecidas and len({(r["clase"], r["titularidad"], r["persona"]) for r in parecidas}) == 1:
        return parecidas[0]
    return None


def aprender(
    con: sqlite3.Connection,
    dueno_id: int,
    contraparte: str | None,
    clase: str,
    titularidad: str = "Individual",
    persona: str | None = None,
    origen: str = ORIGEN_MANUAL,
) -> str | None:
    clave = clave_comercio(contraparte)
    if not clave or clase not in CLASES:
        return None
    con.execute(
        "INSERT INTO reglas_comercio (dueno_id, clave, clase, titularidad, persona, origen, actualizado)"
        " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (dueno_id, clave) DO UPDATE SET clase = excluded.clase,"
        " titularidad = excluded.titularidad, persona = excluded.persona, origen = excluded.origen,"
        " actualizado = excluded.actualizado",
        (dueno_id, clave, clase, titularidad, persona, origen, db.ahora()),
    )
    return clave


def aplicar_regla(con: sqlite3.Connection, mov: sqlite3.Row) -> bool:
    """Clasifica un movimiento sin clase (o clasificado por regla) según las reglas aprendidas."""
    if mov["tipo"] not in CLASIFICABLES or mov["clase_origen"] in (ORIGEN_MANUAL, ORIGEN_NOTION):
        return False
    r = regla_para(con, mov["dueno_id"], mov["contraparte"])
    if r is None:
        return False
    # una transferencia recibida solo puede ser "Terceros" (te devuelven) o un ingreso normal
    if mov["tipo"] == "transferencia_recibida" and r["clase"] != "Terceros":
        return False
    con.execute(
        "UPDATE movimientos SET clase = ?, titularidad = ?, persona = ?, clase_origen = ? WHERE id = ?",
        (r["clase"], r["titularidad"], r["persona"], ORIGEN_REGLA, mov["id"]),
    )
    con.execute(
        "UPDATE reglas_comercio SET usos = usos + 1 WHERE dueno_id = ? AND clave = ?", (mov["dueno_id"], r["clave"])
    )
    return True


def aplicar_a_todos(con: sqlite3.Connection, dueno_id: int) -> int:
    n = 0
    for m in con.execute(
        "SELECT * FROM movimientos WHERE dueno_id = ? AND estado = 'registrado' AND clase_origen IS NOT ?",
        (dueno_id, ORIGEN_MANUAL),
    ).fetchall():
        n += aplicar_regla(con, m)
    return n


def clasificar(
    con: sqlite3.Connection,
    dueno_id: int,
    mov_id: str,
    *,
    clase: str | None,
    titularidad: str | None = None,
    persona: str | None = None,
    nota: str | None = None,
    revisado: bool | None = None,
    cuotas: int | None = None,
    aprender_regla: bool = True,
) -> int:
    """Clasificación a mano. Devuelve cuántos movimientos más se clasificaron con la regla nueva."""
    mov = con.execute("SELECT * FROM movimientos WHERE id = ? AND dueno_id = ?", (mov_id, dueno_id)).fetchone()
    if mov is None:
        raise LookupError("movimiento inexistente")
    if clase is not None and clase not in CLASES:
        raise ValueError("clase inválida")
    if titularidad is not None and titularidad not in TITULARIDADES:
        raise ValueError("titularidad inválida")
    if clase is not None and mov["tipo"] not in CLASIFICABLES:
        raise ValueError("este tipo de movimiento no lleva clase")
    if cuotas is not None and not (
        1 <= cuotas <= 48 and mov["tipo"] == "compra" and "crédito" in (mov["huella"] or "")
    ):
        raise ValueError("las cuotas son solo para compras con tarjeta de crédito (1 a 48)")
    titularidad = titularidad or ("Individual" if clase else None)
    persona = (persona or "").strip()[:80] or (
        mov["contraparte"] if clase == "Terceros" and mov["tipo"] != "compra" else None
    )
    if clase != "Terceros":
        persona = None
    con.execute(
        "UPDATE movimientos SET clase = ?, titularidad = ?, persona = ?, clase_origen = ?,"
        " nota = COALESCE(?, nota), revisado = COALESCE(?, revisado), cuotas = COALESCE(?, cuotas) WHERE id = ?",
        (
            clase,
            titularidad,
            persona,
            ORIGEN_MANUAL if clase else None,
            (nota or "").strip()[:500] if nota is not None else None,
            int(revisado) if revisado is not None else None,
            cuotas,
            mov_id,
        ),
    )
    otros = 0
    # Un ingreso "normal" no deja regla (cada transferencia recibida se decide sola);
    # una compra o transferencia enviada sí: el próximo cobro del mismo comercio se clasifica solo.
    if aprender_regla and clase and (mov["tipo"] != "transferencia_recibida" or clase == "Terceros"):
        clave = aprender(con, dueno_id, mov["contraparte"], clase, titularidad, persona)
        if clave:
            otros = aplicar_a_todos(con, dueno_id)
    db.auditar(con, f"usuario:{dueno_id}", "movimiento_clasificado", {"otros": otros})
    return otros


def aprender_de_historial(con: sqlite3.Connection, dueno_id: int, filas: list[tuple[str, str, str]]) -> int:
    """filas = (comercio, clase, titularidad) de un historial (p. ej. Notion), de la más antigua a la
    más nueva. Se aprende cuando el comercio tiene siempre la misma clase (si no, mejor preguntar);
    la titularidad es la más reciente. Nunca pisa una regla hecha a mano."""
    clases: dict[str, set[str]] = {}
    ultima_titularidad: dict[str, str] = {}
    for comercio, clase, titularidad in filas:
        clave = clave_comercio(comercio)
        if clave and clase in CLASES:
            clases.setdefault(clave, set()).add(clase)
            ultima_titularidad[clave] = titularidad if titularidad in TITULARIDADES else "Individual"
    n = 0
    for clave, vistas in clases.items():
        if len(vistas) != 1:
            continue
        previa = con.execute(
            "SELECT origen FROM reglas_comercio WHERE dueno_id = ? AND clave = ?", (dueno_id, clave)
        ).fetchone()
        if previa and previa["origen"] == ORIGEN_MANUAL:
            continue
        aprender(con, dueno_id, clave, vistas.pop(), ultima_titularidad[clave], origen=ORIGEN_NOTION)
        n += 1
    return n


def reglas_desde_bandeja(con: sqlite3.Connection, dueno_id: int) -> int:
    """Destinatarios respondidos "Me lo devuelve" antes de que existieran las reglas: se vuelven reglas."""
    n = 0
    for f in con.execute(
        "SELECT datos FROM bandeja WHERE dueno_id = ? AND clase = 'destinatario' AND respuesta = 'terceros'",
        (dueno_id,),
    ).fetchall():
        contraparte = json.loads(f["datos"]).get("contraparte")
        clave = clave_comercio(contraparte)
        previa = con.execute(
            "SELECT 1 FROM reglas_comercio WHERE dueno_id = ? AND clave = ?", (dueno_id, clave)
        ).fetchone()
        if clave and not previa:
            aprender(con, dueno_id, contraparte, "Terceros", "Individual", contraparte, "bandeja")
            n += 1
    return n
