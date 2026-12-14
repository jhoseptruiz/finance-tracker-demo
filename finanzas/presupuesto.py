"""Presupuesto por clase y "Me deben", con las mismas reglas del Finance Tracker de Notion.

- Cada ingreso se divide según los % del usuario (Necesidades, Entretención, Ahorro): eso es lo
  que hay para gastar en cada clase ese mes. Antes lo hacía el Atajo de iOS creando 3 filas.
- Terceros no es gasto ni ingreso personal: compras para otros y lo que te devuelven van aparte.
- Compartido: la mitad es del titular. Ahorro sin Type no suma ni resta (no entra al balance).
- Balance discrecional = ingresos que no son Terceros, sin la parte de Ahorro − gastos que no
  son Terceros.
"""

from __future__ import annotations

import json
import sqlite3
from decimal import Decimal

GASTOS = ("compra", "giro", "transferencia_enviada")
INGRESOS = ("transferencia_recibida",)
PORCENTAJES_POR_DEFECTO = {"Necesidades": 70, "Entretencion": 15, "Ahorro": 15}


DIA_CIERRE_POR_DEFECTO = 25  # cierre de la facturación de la tarjeta de crédito (configurable)


def es_credito(m: sqlite3.Row) -> bool:
    """Compra con tarjeta de crédito: se cobra en la factura, no el día de la compra."""
    return m["tipo"] == "compra" and "crédito" in (m["huella"] or "")


def _sumar_meses(mes: str, n: int) -> str:
    a, m = int(mes[:4]), int(mes[5:7]) - 1 + n
    return f"{a + m // 12:04d}-{m % 12 + 1:02d}"


def imputaciones(m: sqlite3.Row, dia_cierre: int = DIA_CIERRE_POR_DEFECTO) -> list[tuple[str, Decimal]]:
    """En qué mes(es) cuenta un movimiento, como en el Finance Tracker de Notion:
    - débito, transferencias, giros: el mes del movimiento;
    - crédito en 1 cuota: el mes de la factura (compras después del cierre van a la siguiente);
    - crédito en N cuotas: una cuota por mes desde la factura siguiente a la de la compra."""
    monto, mes = Decimal(m["monto"]), m["fecha"][:7]
    if not es_credito(m):
        return [(mes, monto)]
    factura = mes if int(m["fecha"][8:10]) <= dia_cierre else _sumar_meses(mes, 1)
    n = m["cuotas"] or 1
    if n == 1:
        return [(factura, monto)]
    cuota = (monto / n).quantize(Decimal(1))
    partes = [(_sumar_meses(factura, k), cuota) for k in range(1, n + 1)]
    partes[-1] = (partes[-1][0], monto - cuota * (n - 1))  # el redondeo va en la última
    return partes


def _movimientos(con: sqlite3.Connection, dueno_id: int):
    return con.execute(
        "SELECT id, tipo, monto, moneda, fecha, contraparte, clase, titularidad, persona, huella, cuotas"
        " FROM movimientos"
        " WHERE dueno_id = ? AND estado = 'registrado' AND monto IS NOT NULL AND monto != '' AND fecha IS NOT NULL",
        (dueno_id,),
    )


def resumen_mes(
    con: sqlite3.Connection,
    dueno_id: int,
    mes: str,
    porcentajes: dict[str, int],
    dia_cierre: int = DIA_CIERRE_POR_DEFECTO,
) -> dict:
    ingresos = devoluciones = terceros = sin_clase = Decimal(0)
    por_clase = {"Necesidades": Decimal(0), "Entretencion": Decimal(0), "Ahorro": Decimal(0)}
    n_sin_clase = n_usd = 0
    repartos = abonos_por_mov(con, dueno_id)
    for m in _movimientos(con, dueno_id):
        if m["tipo"] not in (*GASTOS, *INGRESOS):
            continue
        if m["moneda"] != "CLP":
            n_usd += m["tipo"] in GASTOS and m["fecha"].startswith(mes)
            continue
        for mes_imputado, monto in imputaciones(m, dia_cierre):
            if mes_imputado != mes:
                continue
            if m["tipo"] in INGRESOS:
                # la parte repartida a personas manda; el resto sigue la clase del movimiento
                for a in repartos.get(m["id"], ()):
                    monto -= Decimal(a["monto"])
                    if a["tipo"] == "trabajo":
                        ingresos += Decimal(a["monto"])
                    else:
                        devoluciones += Decimal(a["monto"])
                if m["clase"] == "Terceros":
                    devoluciones += monto
                else:
                    ingresos += monto
            elif m["clase"] == "Terceros":
                terceros += monto
            else:
                propio = monto / 2 if m["titularidad"] == "Compartido" else monto
                if m["clase"] in por_clase:
                    por_clase[m["clase"]] += propio
                else:
                    sin_clase += propio
                    n_sin_clase += 1
    clases = {}
    for clase, gastado in por_clase.items():
        asignado = (ingresos * porcentajes.get(clase, 0) / 100).quantize(Decimal(1))
        clases[clase] = {
            "asignado": str(asignado),
            "gastado": str(gastado.quantize(Decimal(1))),
            "disponible": str((asignado - gastado).quantize(Decimal(1))),
        }
    gastos_personales = sum(por_clase.values()) + sin_clase
    con_type = ingresos * (100 - porcentajes.get("Ahorro", 0)) / 100
    return {
        "ingresos": str(ingresos),
        "clases": clases,
        "sin_clasificar": {"monto": str(sin_clase.quantize(Decimal(1))), "cantidad": n_sin_clase},
        "terceros": {"comprado": str(terceros), "devuelto": str(devoluciones)},
        "balance_discrecional": str((con_type - gastos_personales).quantize(Decimal(1))),
        "gastos_usd_sin_convertir": n_usd,
    }


def deudas(con: sqlite3.Connection, dueno_id: int, mes: str, dia_cierre: int = DIA_CIERRE_POR_DEFECTO) -> dict:
    """Lo que falta pagar de la tarjeta de crédito: la factura de este mes y las cuotas de los que vienen.
    Incluye las compras de Terceros: la deuda con el banco es tuya aunque te devuelvan la plata.
    shortcut: no descuenta los pagos de la tarjeta (la factura sigue apareciendo después de pagarla);
    se corrige con la tarea "Deudas" (cupo utilizado anotado en el Cuadre)."""
    tarjeta = cuotas = usd = Decimal(0)
    for m in _movimientos(con, dueno_id):
        if not es_credito(m):
            continue
        for mes_imputado, monto in imputaciones(m, dia_cierre):
            if mes_imputado < mes:
                continue
            if m["moneda"] != "CLP":
                usd += monto
            elif mes_imputado == mes:
                tarjeta += monto
            else:
                cuotas += monto
    return {"tarjeta": str(tarjeta), "cuotas": str(cuotas), "usd": str(usd), "total": str(tarjeta + cuotas)}


def tarjeta(con: sqlite3.Connection, dueno_id: int) -> dict | None:
    """La última factura de la tarjeta (del PDF del banco), descontando los pagos hechos después del cierre.
    Las compras de la factura que son de Terceros (o la mitad de las Compartidas) se separan de lo tuyo."""
    f = con.execute(
        "SELECT * FROM facturas WHERE dueno_id = ? ORDER BY cierre DESC, id DESC LIMIT 1", (dueno_id,)
    ).fetchone()
    if f is None:
        return None
    pagado = pagado_usd = Decimal(0)
    for m in con.execute(
        "SELECT monto, huella FROM movimientos WHERE dueno_id = ? AND estado = 'registrado' AND tipo = 'pago_tarjeta'"
        " AND moneda = 'CLP' AND fecha > ?",
        (dueno_id, f["cierre"] + "T23:59:59"),
    ):
        if "internacional" in (m["huella"] or ""):  # se paga en pesos, pero es la factura en dólares
            pagado_usd += Decimal(m["monto"])
        else:
            pagado += Decimal(m["monto"])
    compras = {}
    for m in _movimientos(con, dueno_id):
        if es_credito(m) and m["moneda"] == "CLP":
            compras.setdefault((m["fecha"][:10], str(int(Decimal(m["monto"])))), m)
    de_otros = Decimal(0)
    for linea in json.loads(f["lineas"]):
        m = compras.get((linea["fecha"], linea["monto"])) if linea["moneda"] == "CLP" else None
        if m is None:
            continue
        if m["clase"] == "Terceros":
            de_otros += Decimal(linea["valor_cuota"])
        elif m["titularidad"] == "Compartido":
            de_otros += (Decimal(linea["valor_cuota"]) / 2).quantize(Decimal(1))
    total, cupo_total, cupo_usado = Decimal(f["total"]), Decimal(f["cupo_total"]), Decimal(f["cupo_usado"])
    return {
        "cierre": f["cierre"],
        "pagar_hasta": f["pagar_hasta"],
        "total": str(total),
        "minimo": f["minimo"],
        "pagado": str(pagado),
        "falta": str(max(total - pagado, Decimal(0))),
        "de_otros": str(de_otros),
        "tuyo": str(total - de_otros),
        "usd": f["usd"],
        "usd_pagado": pagado_usd > 0,
        "cupo_total": str(cupo_total),
        "cupo_usado": str(cupo_usado),
        "sobrecupo": str(max(cupo_usado - cupo_total, Decimal(0))),
        "cuotas_futuras": f["cuotas_futuras"],
        "vencimientos": json.loads(f["vencimientos"]),
        "proximo_cierre": f["proximo_cierre"],
    }


def ahorro(con: sqlite3.Connection, dueno_id: int, mes: str, asignado: str) -> dict:
    """El ahorro del mes queda pendiente hasta que la persona confirma; el total solo suma lo confirmado."""
    filas = con.execute("SELECT mes, monto FROM ahorros WHERE dueno_id = ? ORDER BY mes", (dueno_id,)).fetchall()
    total, historial = Decimal(0), []
    for f in filas:
        total += Decimal(f["monto"])
        historial.append({"mes": f["mes"], "total": str(total)})
    confirmado = any(f["mes"] == mes for f in filas)
    return {"mes": asignado, "confirmado": confirmado, "total": str(total), "historial": historial[-6:]}


def abonos_por_mov(con: sqlite3.Connection, dueno_id: int) -> dict[str, list[sqlite3.Row]]:
    salida: dict[str, list[sqlite3.Row]] = {}
    for a in con.execute("SELECT * FROM abonos WHERE dueno_id = ? ORDER BY id", (dueno_id,)):
        salida.setdefault(a["mov_id"], []).append(a)
    return salida


def cuotas_cargo(c: sqlite3.Row | dict) -> list[tuple[str, Decimal]]:
    """Cuándo vence cada parte de un cargo. Sin cuotas ni interés vence el mismo mes (como una compra
    Terceros); si no, cuota fija (sistema francés con la tasa mensual) desde el mes siguiente."""
    monto, mes, n = Decimal(c["monto"]), c["fecha"][:7], int(c["cuotas"])
    r = Decimal(c["tasa"]) / 100
    if n == 1 and r == 0:
        return [(mes, monto)]
    cuota = (monto / n if r == 0 else monto * r / (1 - (1 + r) ** -n)).quantize(Decimal(1))
    partes = [(_sumar_meses(mes, k), cuota) for k in range(1, n + 1)]
    if r == 0:
        partes[-1] = (partes[-1][0], monto - cuota * (n - 1))  # el redondeo va en la última
    return partes


def _clave(persona: str | None) -> str:
    return " ".join((persona or "").split()).casefold()


def me_deben(
    con: sqlite3.Connection, dueno_id: int, hasta_mes: str, dia_cierre: int = DIA_CIERRE_POR_DEFECTO
) -> list[dict]:
    """Por persona: lo vencido hasta este mes (compras Terceros, préstamos, trabajos) menos lo que te pagó.
    Lo que vence después se muestra aparte ("por_vencer"). Un movimiento ligado a un cargo cuenta por el
    cargo (con su interés y cuotas), no dos veces. "debe" negativo = tú le debes (p. ej. plata que te
    pasaron para ella)."""
    personas: dict[str, dict] = {}

    def de(nombre: str | None) -> dict:
        nombre = " ".join((nombre or "").split()) or "Sin persona"
        return personas.setdefault(
            _clave(nombre),
            {
                "persona": nombre,
                "prestado": Decimal(0),
                "trabajo": Decimal(0),
                "devuelto": Decimal(0),
                "por_vencer": Decimal(0),
                "detalle": [],
            },
        )

    cargos = con.execute("SELECT * FROM cargos WHERE dueno_id = ? ORDER BY fecha", (dueno_id,)).fetchall()
    ligados = {c["mov_id"] for c in cargos if c["mov_id"]}
    repartos = abonos_por_mov(con, dueno_id)
    for m in _movimientos(con, dueno_id):
        if m["moneda"] != "CLP" or m["id"] in ligados:
            continue
        fecha = m["fecha"][:10]
        if m["tipo"] in INGRESOS:
            resto = Decimal(m["monto"])
            for a in repartos.get(m["id"], ()):
                resto -= Decimal(a["monto"])
                p = de(a["persona"])
                p["devuelto"] += Decimal(a["monto"])
                p["detalle"].append(
                    {"fecha": fecha, "concepto": m["contraparte"] or "Pago", "monto": a["monto"], "tipo": "abono"}
                )
            if m["clase"] == "Terceros" and resto > 0:
                p = de(m["persona"])
                p["devuelto"] += resto
                p["detalle"].append(
                    {"fecha": fecha, "concepto": m["contraparte"] or "Pago", "monto": str(resto), "tipo": "abono"}
                )
            continue
        if m["clase"] != "Terceros":
            continue
        p = de(m["persona"])
        p["detalle"].append(
            {"fecha": fecha, "concepto": m["contraparte"] or "Compra", "monto": m["monto"], "tipo": "compra"}
        )
        for mes, monto in imputaciones(m, dia_cierre):
            p["prestado" if mes <= hasta_mes else "por_vencer"] += monto
    for c in cargos:
        p = de(c["persona"])
        partes = cuotas_cargo(c)
        p["detalle"].append(
            {
                "fecha": c["fecha"],
                "concepto": c["concepto"],
                "monto": str(sum(x for _, x in partes)),
                "tipo": c["tipo"],
                "cargo_id": c["id"],
                "cuotas": c["cuotas"],
                "tasa": c["tasa"],
            }
        )
        for mes, monto in partes:
            if mes > hasta_mes:
                p["por_vencer"] += monto
            else:
                p["trabajo" if c["tipo"] == "trabajo" else "prestado"] += monto
    salida = [
        {
            **{k: str(v) for k, v in p.items() if k not in ("persona", "detalle")},
            "persona": p["persona"],
            "debe": str(p["prestado"] + p["trabajo"] - p["devuelto"]),
            "detalle": sorted(p["detalle"], key=lambda d: d["fecha"], reverse=True),
        }
        for p in personas.values()
    ]
    return sorted(salida, key=lambda p: -Decimal(p["debe"]))


def sugerencias_abono(con: sqlite3.Connection, dueno_id: int, deben: list[dict]) -> list[dict]:
    """Ingresos recientes sin repartir cuyo remitente se parece a alguien que te debe: la app propone el abono."""
    nombres = {
        p["persona"]: [t for t in _clave(p["persona"]).split() if len(t) >= 3] for p in deben if Decimal(p["debe"]) > 0
    }
    repartidos = abonos_por_mov(con, dueno_id)
    salida = []
    for m in con.execute(
        "SELECT id, monto, fecha, contraparte, clase FROM movimientos WHERE dueno_id = ? AND estado = 'registrado'"
        " AND moneda = 'CLP' AND tipo = 'transferencia_recibida'"
        " AND date(substr(fecha, 1, 10)) >= date('now', '-60 days')"
        " ORDER BY fecha DESC",
        (dueno_id,),
    ):
        if m["id"] in repartidos or m["clase"] == "Terceros":
            continue
        palabras = _clave(m["contraparte"]).split()
        for persona, tokens in nombres.items():
            # el remitente parte con su nombre ("ANA PEREZ"), no basta un segundo nombre ("TAMARA ANA ...")
            if tokens and palabras and palabras[0] == tokens[0] and all(t in palabras for t in tokens):
                salida.append(
                    {
                        "mov_id": m["id"],
                        "fecha": m["fecha"][:10],
                        "contraparte": m["contraparte"],
                        "monto": m["monto"],
                        "persona": persona,
                    }
                )
                break
    return salida
