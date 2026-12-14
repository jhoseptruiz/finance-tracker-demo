"""Trae lo aprendido en el Finance Tracker de Notion y compara los dos sistemas mes a mes.

    python -m finanzas.importar_notion transacciones.csv --dueno 1            → solo informa
    python -m finanzas.importar_notion transacciones.csv --dueno 1 --aplicar  → guarda

El CSV es la exportación de la base "Transactions" (Name, Amount, Clase de Gasto, Date, Notes,
Titularidad, Type, ...). Se usa para:
1. Aprender reglas por comercio (Jumbo → Necesidades) de las compras ya clasificadas en Notion.
2. Copiar clase, titularidad y nota a los movimientos de la app que calzan (mismo monto, ±1 día).
3. Comparar el balance discrecional de cada mes en Notion y en la app (período en paralelo).
No crea movimientos: las filas de Notion de ingresos vienen divididas en 3 y las cuotas futuras
son filas a mano, así que copiarlas duplicaría plata.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from finanzas import clasificacion, db, presupuesto
from finanzas.lector import normalizar as norm

_MESES_EN = {
    m: i
    for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)
}


def _fecha(texto: str) -> datetime | None:
    t = (texto or "").strip()
    if not t:
        return None
    t = t.split("→")[0].strip()  # rango de fechas: se usa el inicio
    try:
        return datetime.fromisoformat(t.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        pass
    # exportación de Notion en español: "31 de mayo de 2026" o "1 de junio de 2026 18:24"
    m = re.match(r"(\d{1,2}) de ([a-záéíóú]+) de (\d{4})(?: (\d{1,2}):(\d{2}))?", t.lower())
    if m and m.group(2) in norm.MESES:
        return datetime(
            int(m.group(3)), norm.MESES[m.group(2)], int(m.group(1)), int(m.group(4) or 0), int(m.group(5) or 0)
        )
    m = re.match(r"([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4})(?: (\d{1,2}):(\d{2}) ?([AP]M)?)?", t)
    if not m or m.group(1).lower() not in _MESES_EN:
        return None
    h, mi = int(m.group(4) or 0), int(m.group(5) or 0)
    if m.group(6) == "PM" and h < 12:
        h += 12
    if m.group(6) == "AM" and h == 12:
        h = 0
    return datetime(int(m.group(3)), _MESES_EN[m.group(1).lower()], int(m.group(2)), h, mi)


def _monto(texto: str) -> Decimal | None:
    t = (texto or "").strip()
    if not t:
        return None
    negativo = t.startswith("-")
    if re.fullmatch(r"-?\d+(\.\d+)?", t):  # número plano (exportación por API)
        return Decimal(t)
    digitos = re.sub(r"[^\d]", "", t.split(",")[0])  # "$8.795" o "CLP 8.795,00"
    if not digitos:
        return None
    return -Decimal(digitos) if negativo else Decimal(digitos)


def leer_csv(ruta: Path) -> list[dict]:
    with ruta.open(encoding="utf-8-sig", newline="") as f:
        filas = []
        for r in csv.DictReader(f):
            filas.append(
                {
                    "nombre": (r.get("Name") or "").strip(),
                    "monto": _monto(r.get("Amount", "")),
                    "fecha": _fecha(r.get("Date", "")),
                    "clase": (r.get("Clase de Gasto") or "").strip() or None,
                    "titularidad": (r.get("Titularidad") or "").strip() or None,
                    "tipo": (r.get("Type") or "").strip() or None,
                    "nota": (r.get("Notes") or "").strip(),
                }
            )
        return [f for f in filas if f["monto"] is not None and f["fecha"] is not None]


def balance_notion(filas: list[dict]) -> dict[str, Decimal]:
    """Income(no Terceros, con Type) − Expense(no Terceros), como en las instrucciones del tracker."""
    por_mes: dict[str, Decimal] = defaultdict(Decimal)
    for f in filas:
        if f["clase"] == "Terceros" or f["tipo"] is None:
            continue
        mes = f["fecha"].strftime("%Y-%m")
        if f["tipo"] == "Income":
            por_mes[mes] += f["monto"]
        elif f["tipo"] == "Expense":
            por_mes[mes] -= f["monto"]
    return dict(por_mes)


_CUOTA = re.compile(r"^(.*?)\s*C(\d{1,2})/(\d{1,2})\s*$")


def _base_y_cuota(nombre: str) -> tuple[str, int | None, int | None]:
    """'SODIMAC MALL PLAZA TRE C1/3' → ('SODIMAC MALL PLAZA TRE', 1, 3)."""
    m = _CUOTA.match(nombre)
    return (m.group(1).rstrip(" ,"), int(m.group(2)), int(m.group(3))) if m else (nombre, None, None)


def _mismo_comercio(a: str, b: str) -> bool:
    ca, cb = clasificacion.clave_comercio(a), clasificacion.clave_comercio(b)
    if not ca or not cb:
        return False
    return (
        ca == cb
        or ca.startswith(cb)
        or cb.startswith(ca)
        or (bool(clasificacion.marca(ca)) and clasificacion.marca(ca) == clasificacion.marca(cb))
    )


def _gastos_app(con: sqlite3.Connection, dueno_id: int, desde: datetime, hasta: datetime) -> list[sqlite3.Row]:
    return con.execute(
        "SELECT * FROM movimientos WHERE dueno_id = ? AND estado = 'registrado' AND moneda = 'CLP'"
        " AND tipo IN ('compra', 'giro', 'transferencia_enviada') AND fecha >= ? AND fecha < ?",
        (dueno_id, desde.strftime("%Y-%m-%d"), hasta.strftime("%Y-%m-%d")),
    ).fetchall()


def _copiar(con: sqlite3.Connection, m: sqlite3.Row, f: dict, cuotas: int | None = None) -> bool:
    if m["clase_origen"] == clasificacion.ORIGEN_MANUAL:
        return False
    # una transferencia "Terceros" ya dice quién debe: la persona a la que se le transfirió
    persona = m["contraparte"] if f["clase"] == "Terceros" and m["tipo"] == "transferencia_enviada" else None
    con.execute(
        "UPDATE movimientos SET clase = ?, titularidad = ?, clase_origen = ?, nota = COALESCE(NULLIF(?, ''), nota),"
        " cuotas = COALESCE(?, cuotas), persona = COALESCE(?, persona) WHERE id = ?",
        (
            f["clase"],
            f["titularidad"] or "Individual",
            clasificacion.ORIGEN_NOTION,
            f["nota"][:500],
            cuotas,
            persona,
            m["id"],
        ),
    )
    return True


def importar(con: sqlite3.Connection, dueno_id: int, filas: list[dict]) -> dict:
    gastos = sorted((f for f in filas if f["tipo"] == "Expense" and f["clase"]), key=lambda f: f["fecha"])
    reglas = clasificacion.aprender_de_historial(
        con, dueno_id, [(_base_y_cuota(f["nombre"])[0], f["clase"], f["titularidad"] or "Individual") for f in gastos]
    )
    reglas += clasificacion.reglas_desde_bandeja(con, dueno_id)
    usados: set[str] = set()
    calzados = en_cuotas = 0

    # 1) compras en cuotas: Notion tiene una fila por cuota ("… C2/6"); la app, la compra completa
    grupos: dict[tuple, list[dict]] = defaultdict(list)
    for f in gastos:
        base, k, n = _base_y_cuota(f["nombre"])
        if n and n > 1:
            grupos[(clasificacion.clave_comercio(base), n, f["monto"])].append({**f, "base": base, "k": k})
    for (_, n, cuota), cuotas in grupos.items():
        primera = min(cuotas, key=lambda c: c["k"])
        fecha_c1 = primera["fecha"] - timedelta(days=31 * (primera["k"] - 1))  # cuándo se cobró (o cobraría) la 1.ª
        posibles = [
            m
            for m in _gastos_app(con, dueno_id, fecha_c1 - timedelta(days=75), fecha_c1 + timedelta(days=1))
            if m["id"] not in usados
            and presupuesto.es_credito(m)
            and abs(Decimal(m["monto"]) - cuota * n) <= n
            and _mismo_comercio(m["contraparte"], primera["base"])
        ]
        if len(posibles) == 1:
            usados.add(posibles[0]["id"])
            en_cuotas += _copiar(con, posibles[0], primera, cuotas=n)

    # 2) mismo monto, ±1 día;  3) mismo monto y comercio, hasta 45 días antes (crédito fechado a fin de mes)
    for f in gastos:
        if _base_y_cuota(f["nombre"])[2]:
            continue
        cerca = [
            m
            for m in _gastos_app(con, dueno_id, f["fecha"] - timedelta(days=1), f["fecha"] + timedelta(days=2))
            if m["id"] not in usados and Decimal(m["monto"]) == f["monto"]
        ]
        if len(cerca) != 1:
            cerca = [
                m
                for m in _gastos_app(con, dueno_id, f["fecha"] - timedelta(days=45), f["fecha"] + timedelta(days=3))
                if m["id"] not in usados
                and Decimal(m["monto"]) == f["monto"]
                and _mismo_comercio(m["contraparte"], f["nombre"])
            ]
        if len(cerca) != 1:  # ninguno o ambiguo: no se adivina
            continue
        usados.add(cerca[0]["id"])
        calzados += _copiar(con, cerca[0], f)
    por_regla = clasificacion.aplicar_a_todos(con, dueno_id)
    db.auditar(
        con, f"usuario:{dueno_id}", "notion_importado", {"reglas": reglas, "calzados": calzados, "cuotas": en_cuotas}
    )
    return {"filas": len(filas), "reglas": reglas, "calzados": calzados, "en_cuotas": en_cuotas, "por_regla": por_regla}


def comparar(
    con: sqlite3.Connection,
    dueno_id: int,
    filas: list[dict],
    porcentajes: dict[str, int],
    dia_cierre: int = presupuesto.DIA_CIERRE_POR_DEFECTO,
) -> list[dict]:
    notion = balance_notion(filas)
    meses = sorted(
        {
            r["mes"]
            for r in con.execute(
                "SELECT DISTINCT substr(fecha, 1, 7) AS mes FROM movimientos"
                " WHERE dueno_id = ? AND estado = 'registrado'"
                " AND fecha IS NOT NULL",
                (dueno_id,),
            )
        }
        & set(notion)
    )
    salida = []
    for mes in meses:
        app = Decimal(presupuesto.resumen_mes(con, dueno_id, mes, porcentajes, dia_cierre)["balance_discrecional"])
        salida.append({"mes": mes, "notion": str(notion[mes]), "app": str(app), "diferencia": str(app - notion[mes])})
    return salida


def principal(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("csv", type=Path)
    ap.add_argument("--dueno", type=int, required=True)
    ap.add_argument("--db", default="/datos/finanzas.sqlite3")
    ap.add_argument("--aplicar", action="store_true", help="guarda los cambios (sin esto, solo informa)")
    a = ap.parse_args(argv)
    con = db.conectar(a.db)
    filas = leer_csv(a.csv)
    fila = con.execute("SELECT datos FROM preferencias WHERE dueno_id = ?", (a.dueno,)).fetchone()
    datos = json.loads(fila["datos"]) if fila else {}
    porcentajes = datos.get("porcentajes") or presupuesto.PORCENTAJES_POR_DEFECTO
    dia_cierre = datos.get("dia_cierre") or presupuesto.DIA_CIERRE_POR_DEFECTO
    con.execute("BEGIN IMMEDIATE")
    try:
        r = importar(con, a.dueno, filas)
        comparacion = comparar(con, a.dueno, filas, porcentajes, dia_cierre)
    finally:
        con.execute("COMMIT" if a.aplicar else "ROLLBACK")
    print(
        f"{r['filas']} filas leídas · {r['reglas']} reglas por comercio · {r['calzados']} movimientos calzados"
        f" · {r['en_cuotas']} compras en cuotas · {r['por_regla']} clasificados por regla"
        + ("" if a.aplicar else "  (simulación: no se guardó)")
    )
    print("mes      notion        app   diferencia")
    for c in comparacion:
        print(f"{c['mes']}  {c['notion']:>9}  {c['app']:>9}  {c['diferencia']:>9}")
    return 0


if __name__ == "__main__":
    sys.exit(principal())
