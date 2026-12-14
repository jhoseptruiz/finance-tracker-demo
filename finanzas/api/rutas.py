"""Rutas de la API. Toda consulta filtra por el dueño de la sesión (amenaza T5, IDOR)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from finanzas import clasificacion, db, presupuesto
from finanzas.api import seguridad
from finanzas.lector import factura
from finanzas.lector import normalizar as norm
from finanzas.lector.ia import TIPOS
from finanzas.lector.procesador import Procesador

router = APIRouter(prefix="/api")
GASTOS = presupuesto.GASTOS
INGRESOS = presupuesto.INGRESOS


def usuario_actual(request: Request) -> sqlite3.Row:
    app = request.app.state
    correo_access = app.access.verificar(request)
    usuario = seguridad.usuario_de_sesion(app.con, app.cfg, request.cookies.get(seguridad.COOKIE))
    if usuario is None:
        raise HTTPException(401, "inicia sesión")
    if correo_access is not None and correo_access != usuario["email"]:
        raise HTTPException(403, "la sesión no corresponde a la cuenta de Cloudflare Access")
    seguridad.exigir_csrf(request, app.cfg)
    return usuario


Usuario = Annotated[sqlite3.Row, Depends(usuario_actual)]


def solo_admin(u: Usuario) -> sqlite3.Row:
    if u["rol"] != "admin":
        raise HTTPException(403, "solo el administrador")
    return u


def _ya_aplicado(con: sqlite3.Connection, uuid: str, dueno_id: int) -> bool:
    """Las acciones hechas sin conexión llegan con un UUID: si ya se aplicó, no se repite."""
    try:
        con.execute(
            "INSERT INTO eventos_cliente (uuid, dueno_id, creado) VALUES (?, ?, ?)", (uuid, dueno_id, db.ahora())
        )
        return False
    except sqlite3.IntegrityError:
        return True


class SoloUuidBorrar(BaseModel):
    uuid: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")


# ---------------------------------------------------------------- lectura
@router.get("/yo")
def yo(u: Usuario, request: Request):
    con = request.app.state.con
    gmail = con.execute("SELECT 1 FROM tokens WHERE dueno_id = ? AND proveedor = 'google'", (u["id"],)).fetchone()
    movimientos = con.execute("SELECT COUNT(*) FROM movimientos WHERE dueno_id = ?", (u["id"],)).fetchone()[0]
    pdf = con.execute("SELECT 1 FROM tokens WHERE dueno_id = ? AND proveedor = 'pdf'", (u["id"],)).fetchone()
    return {
        "email": u["email"],
        "nombre": u["nombre"],
        "rol": u["rol"],
        "gmail_conectado": bool(gmail),
        "clave_pdf": bool(pdf),
        "movimientos": movimientos,
    }


def _mes(mes: str | None) -> str:
    mes = mes or datetime.now(UTC).strftime("%Y-%m")
    if not (len(mes) == 7 and mes[4] == "-" and mes.replace("-", "").isdigit()):
        raise HTTPException(422, "mes debe ser AAAA-MM")
    return mes


@router.get("/movimientos")
def movimientos(u: Usuario, request: Request, mes: str | None = None):
    filas = request.app.state.con.execute(
        "SELECT id, tipo, monto, moneda, fecha, contraparte, estado, via, clase, titularidad, persona, nota,"
        " revisado, clase_origen, cuotas, huella FROM movimientos"
        " WHERE dueno_id = ? AND fecha LIKE ? AND estado NOT IN ('duplicado', 'ignorado') ORDER BY fecha DESC",
        (u["id"], _mes(mes) + "%"),
    ).fetchall()
    repartos = presupuesto.abonos_por_mov(request.app.state.con, u["id"])
    salida = []
    for f in filas:
        d = {k: f[k] for k in f.keys() if k != "huella"}  # noqa: SIM118 (sqlite3.Row itera valores)
        salida.append(
            {
                **d,
                "clasificable": f["tipo"] in clasificacion.CLASIFICABLES,
                "credito": presupuesto.es_credito(f),
                "manual": f["via"] == "manual",
                "abonos": [
                    {"persona": a["persona"], "monto": a["monto"], "tipo": a["tipo"]} for a in repartos.get(f["id"], ())
                ],
            }
        )
    return salida


def _preferencias(con: sqlite3.Connection, dueno_id: int) -> dict:
    fila = con.execute("SELECT datos FROM preferencias WHERE dueno_id = ?", (dueno_id,)).fetchone()
    datos = json.loads(fila["datos"]) if fila else {}
    return {
        "porcentajes": datos.get("porcentajes") or dict(presupuesto.PORCENTAJES_POR_DEFECTO),
        "dia_cierre": datos.get("dia_cierre") or presupuesto.DIA_CIERRE_POR_DEFECTO,
    }


def saldo_estimado(con: sqlite3.Connection, dueno_id: int, cuenta: str) -> dict | None:
    """Último saldo informado + movimientos posteriores de esa cuenta."""
    ultimo = con.execute(
        "SELECT * FROM saldos WHERE dueno_id = ? AND cuenta = ? ORDER BY fecha DESC LIMIT 1", (dueno_id, cuenta)
    ).fetchone()
    if ultimo is None:
        return None
    total = Decimal(ultimo["monto"])
    for m in con.execute(
        "SELECT * FROM movimientos WHERE dueno_id = ? AND estado = 'registrado' AND fecha > ? AND moneda = 'CLP'",
        (dueno_id, ultimo["fecha"]),
    ):
        origen, destino = norm.cuenta(m["cuenta_origen"]), norm.cuenta(m["cuenta_destino"])
        if origen and origen.endswith(cuenta[-4:]):
            total -= Decimal(m["monto"])
        elif destino and destino.endswith(cuenta[-4:]) and m["tipo"] in (*INGRESOS, "transferencia_propia"):
            total += Decimal(m["monto"])
    return {"cuenta": cuenta, "saldo_informado": ultimo["monto"], "fecha": ultimo["fecha"], "estimado": str(total)}


@router.get("/inicio")
def inicio(u: Usuario, request: Request, mes: str | None = None):
    con, mes = request.app.state.con, _mes(mes)
    totales = {"gastos": Decimal(0), "ingresos": Decimal(0)}
    for m in con.execute(
        "SELECT tipo, monto FROM movimientos WHERE dueno_id = ? AND estado = 'registrado'"
        " AND moneda = 'CLP' AND fecha LIKE ?",
        (u["id"], mes + "%"),
    ):
        if m["tipo"] in GASTOS:
            totales["gastos"] += Decimal(m["monto"])
        elif m["tipo"] in INGRESOS:
            totales["ingresos"] += Decimal(m["monto"])
    cuentas = [r["cuenta"] for r in con.execute("SELECT DISTINCT cuenta FROM saldos WHERE dueno_id = ?", (u["id"],))]
    pendientes = con.execute(
        "SELECT COUNT(*) FROM bandeja WHERE resuelto IS NULL AND (dueno_id = ? OR (dueno_id IS NULL AND ? = 'admin'))",
        (u["id"], u["rol"]),
    ).fetchone()[0]
    pref = _preferencias(con, u["id"])
    deben = presupuesto.me_deben(con, u["id"], mes, pref["dia_cierre"])
    resumen = presupuesto.resumen_mes(con, u["id"], mes, pref["porcentajes"], pref["dia_cierre"])
    return {
        "mes": mes,
        "gastos": str(totales["gastos"]),
        "ingresos": str(totales["ingresos"]),
        "cuentas": [saldo_estimado(con, u["id"], c) for c in cuentas],
        "pendientes": pendientes,
        "presupuesto": resumen,
        "me_deben": str(sum(Decimal(p["debe"]) for p in deben if Decimal(p["debe"]) > 0)),
        "deudas": presupuesto.deudas(con, u["id"], mes, pref["dia_cierre"]),
        "factura": presupuesto.tarjeta(con, u["id"]),
        "ahorro": presupuesto.ahorro(con, u["id"], mes, resumen["clases"]["Ahorro"]["asignado"]),
    }


class ConfirmarAhorro(BaseModel):
    uuid: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")
    mes: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


@router.post("/ahorro/confirmar")
def confirmar_ahorro(cuerpo: ConfirmarAhorro, u: Usuario, request: Request):
    """'Ya lo ahorré': guarda el monto que tocaba ese mes. Confirmar dos veces el mismo mes no suma dos veces."""
    con = request.app.state.con
    pref = _preferencias(con, u["id"])
    resumen = presupuesto.resumen_mes(con, u["id"], cuerpo.mes, pref["porcentajes"], pref["dia_cierre"])
    monto = resumen["clases"]["Ahorro"]["asignado"]
    if Decimal(monto) <= 0:
        raise HTTPException(409, "no hay ahorro que confirmar este mes")
    if not _ya_aplicado(con, cuerpo.uuid, u["id"]):
        con.execute(
            "INSERT OR IGNORE INTO ahorros (dueno_id, mes, monto, confirmado) VALUES (?, ?, ?, ?)",
            (u["id"], cuerpo.mes, monto, db.ahora()),
        )
        db.auditar(con, f"usuario:{u['id']}", "ahorro_confirmado", {"mes": cuerpo.mes})
    return {"ok": True}


@router.get("/terceros")
def terceros(u: Usuario, request: Request, mes: str | None = None):
    con = request.app.state.con
    return presupuesto.me_deben(con, u["id"], _mes(mes), _preferencias(con, u["id"])["dia_cierre"])


@router.get("/por-cobrar")
def por_cobrar(u: Usuario, request: Request, mes: str | None = None):
    con = request.app.state.con
    deben = presupuesto.me_deben(con, u["id"], _mes(mes), _preferencias(con, u["id"])["dia_cierre"])
    planes = [dict(f) for f in con.execute("SELECT * FROM planes WHERE dueno_id = ? ORDER BY id", (u["id"],))]
    for pl in planes:
        del pl["dueno_id"]
    return {"personas": deben, "sugerencias": presupuesto.sugerencias_abono(con, u["id"], deben), "planes": planes}


Uuid = Annotated[str, Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")]
Persona = Annotated[str, Field(min_length=1, max_length=80)]
Monto = Annotated[str, Field(max_length=13, pattern=r"^[1-9]\d{0,11}$")]


def _fecha_valida(fecha: str) -> None:
    try:
        datetime.strptime(fecha, "%Y-%m-%d")
    except ValueError as e:
        raise HTTPException(422, "fecha inválida") from e


class Cargo(BaseModel):
    """Lo que alguien te debe sin ser una compra Terceros: un préstamo (con interés y cuotas) o un trabajo."""

    persona: Persona
    tipo: Literal["prestamo", "trabajo", "otro"]
    concepto: str = Field(min_length=1, max_length=80)
    monto: Monto
    fecha: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    cuotas: int = Field(default=1, ge=1, le=48)
    tasa: str = Field(default="0", pattern=r"^\d{1,2}(\.\d{1,2})?$")  # % mensual
    mov_id: str | None = Field(default=None, max_length=200)
    uuid: Uuid


@router.post("/cargos")
def crear_cargo(cuerpo: Cargo, u: Usuario, request: Request):
    con = request.app.state.con
    _fecha_valida(cuerpo.fecha)
    if cuerpo.mov_id is not None:
        m = con.execute(
            "SELECT tipo FROM movimientos WHERE id = ? AND dueno_id = ?", (cuerpo.mov_id, u["id"])
        ).fetchone()
        if m is None:
            raise HTTPException(404, "movimiento inexistente")
        if m["tipo"] not in GASTOS:
            raise HTTPException(422, "un cargo solo se liga a plata que salió (préstamo o compra)")
    if _ya_aplicado(con, cuerpo.uuid, u["id"]):
        return {"ok": True, "repetido": True}
    persona = " ".join(cuerpo.persona.split())
    cur = con.execute(
        "INSERT INTO cargos (dueno_id, persona, tipo, concepto, monto, fecha, cuotas, tasa, mov_id, creado)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            u["id"],
            persona,
            cuerpo.tipo,
            cuerpo.concepto.strip(),
            cuerpo.monto,
            cuerpo.fecha,
            cuerpo.cuotas,
            cuerpo.tasa,
            cuerpo.mov_id,
            db.ahora(),
        ),
    )
    if cuerpo.mov_id is not None:  # la plata que salió no es gasto tuyo: es de esa persona
        con.execute(
            "UPDATE movimientos SET clase = 'Terceros', titularidad = 'Individual', persona = ?, clase_origen = ?"
            " WHERE id = ? AND dueno_id = ?",
            (persona, clasificacion.ORIGEN_MANUAL, cuerpo.mov_id, u["id"]),
        )
    db.auditar(con, f"usuario:{u['id']}", "cargo_creado")
    return {"ok": True, "id": cur.lastrowid}


@router.post("/cargos/{cargo_id}/borrar")
def borrar_cargo(cargo_id: int, cuerpo: SoloUuidBorrar, u: Usuario, request: Request):
    con = request.app.state.con
    if not _ya_aplicado(con, cuerpo.uuid, u["id"]):
        if con.execute("DELETE FROM cargos WHERE id = ? AND dueno_id = ?", (cargo_id, u["id"])).rowcount == 0:
            raise HTTPException(404, "cargo inexistente")
        db.auditar(con, f"usuario:{u['id']}", "cargo_borrado")
    return {"ok": True}


class Parte(BaseModel):
    persona: Persona
    monto: Monto
    tipo: Literal["devolucion", "trabajo"] = "devolucion"


class Reparto(BaseModel):
    """Qué parte de un ingreso paga a quién. Reemplaza el reparto anterior; partes vacías lo quita."""

    partes: list[Parte] = Field(max_length=10)
    uuid: Uuid


@router.post("/movimientos/{mov_id}/abonos")
def repartir(mov_id: str, cuerpo: Reparto, u: Usuario, request: Request):
    con = request.app.state.con
    m = con.execute(
        "SELECT tipo, monto, moneda FROM movimientos WHERE id = ? AND dueno_id = ?", (mov_id, u["id"])
    ).fetchone()
    if m is None:
        raise HTTPException(404, "movimiento inexistente")
    if m["tipo"] not in INGRESOS or m["moneda"] != "CLP" or not m["monto"]:
        raise HTTPException(422, "solo se reparte plata que llegó, en pesos")
    if sum(Decimal(p.monto) for p in cuerpo.partes) > Decimal(m["monto"]):
        raise HTTPException(422, "las partes suman más que el ingreso")
    if _ya_aplicado(con, cuerpo.uuid, u["id"]):
        return {"ok": True, "repetido": True}
    con.execute("BEGIN")
    con.execute("DELETE FROM abonos WHERE mov_id = ? AND dueno_id = ?", (mov_id, u["id"]))
    for p in cuerpo.partes:
        con.execute(
            "INSERT INTO abonos (dueno_id, mov_id, persona, tipo, monto, creado) VALUES (?, ?, ?, ?, ?, ?)",
            (u["id"], mov_id, " ".join(p.persona.split()), p.tipo, p.monto, db.ahora()),
        )
    con.execute("COMMIT")
    db.auditar(con, f"usuario:{u['id']}", "ingreso_repartido", {"partes": len(cuerpo.partes)})
    return {"ok": True}


class Plan(BaseModel):
    """Lo que se espera cada mes o semana: un cobro (alguien te paga), un ingreso fijo o un pago (suscripción)."""

    persona: str = Field(default="", max_length=80)
    concepto: str = Field(min_length=1, max_length=80)
    tipo: Literal["cobro", "ingreso", "pago"]
    monto: Monto
    frecuencia: Literal["mensual", "semanal"] = "mensual"
    dia: int = Field(ge=1, le=31)  # día del mes; en semanal, 1 = lunes … 7 = domingo
    desde: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    hasta: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    uuid: Uuid


@router.post("/planes")
def crear_plan(cuerpo: Plan, u: Usuario, request: Request):
    con = request.app.state.con
    if cuerpo.frecuencia == "semanal" and cuerpo.dia > 7:
        raise HTTPException(422, "en un plan semanal el día va de 1 (lunes) a 7 (domingo)")
    if cuerpo.hasta is not None and cuerpo.hasta < cuerpo.desde:
        raise HTTPException(422, "el plan termina antes de empezar")
    if _ya_aplicado(con, cuerpo.uuid, u["id"]):
        return {"ok": True, "repetido": True}
    cur = con.execute(
        "INSERT INTO planes (dueno_id, persona, concepto, tipo, monto, frecuencia, dia, desde, hasta, creado)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            u["id"],
            " ".join(cuerpo.persona.split()),
            cuerpo.concepto.strip(),
            cuerpo.tipo,
            cuerpo.monto,
            cuerpo.frecuencia,
            cuerpo.dia,
            cuerpo.desde,
            cuerpo.hasta,
            db.ahora(),
        ),
    )
    db.auditar(con, f"usuario:{u['id']}", "plan_creado")
    return {"ok": True, "id": cur.lastrowid}


@router.post("/planes/{plan_id}/borrar")
def borrar_plan(plan_id: int, cuerpo: SoloUuidBorrar, u: Usuario, request: Request):
    con = request.app.state.con
    if not _ya_aplicado(con, cuerpo.uuid, u["id"]):
        if con.execute("DELETE FROM planes WHERE id = ? AND dueno_id = ?", (plan_id, u["id"])).rowcount == 0:
            raise HTTPException(404, "plan inexistente")
        db.auditar(con, f"usuario:{u['id']}", "plan_borrado")
    return {"ok": True}


class Anotacion(BaseModel):
    """Movimiento a mano: lo que no llega por correo (efectivo, mesada, comisiones del banco)."""

    tipo: Literal["gasto", "ingreso"]
    monto: str = Field(max_length=13, pattern=r"^\d{1,12}$")
    descripcion: str = Field(min_length=1, max_length=80)
    fecha: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    clase: Literal[clasificacion.CLASES] | None = None  # type: ignore[valid-type]
    titularidad: Literal[clasificacion.TITULARIDADES] | None = None  # type: ignore[valid-type]
    persona: str | None = Field(default=None, max_length=80)
    nota: str = Field(default="", max_length=500)
    uuid: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")


@router.post("/movimientos")
def anotar(cuerpo: Anotacion, u: Usuario, request: Request):
    con = request.app.state.con
    try:
        datetime.strptime(cuerpo.fecha, "%Y-%m-%d")
    except ValueError as e:
        raise HTTPException(422, "fecha inválida") from e
    if cuerpo.tipo == "ingreso" and cuerpo.clase not in (None, "Terceros"):
        raise HTTPException(422, "un ingreso solo puede ser normal o una devolución (Terceros)")
    if _ya_aplicado(con, cuerpo.uuid, u["id"]):
        return {"ok": True, "repetido": True}
    mov_id = "m-" + cuerpo.uuid  # el UUID viene del teléfono: reintentar no duplica
    con.execute(
        "INSERT INTO movimientos (id, dueno_id, huella, tipo, monto, moneda, fecha, contraparte, via, estado,"
        " clase, titularidad, persona, nota, clase_origen, creado)"
        " VALUES (?, ?, 'manual', ?, ?, 'CLP', ?, ?, 'manual', 'registrado', ?, ?, ?, ?, ?, ?)",
        (
            mov_id,
            u["id"],
            "compra" if cuerpo.tipo == "gasto" else "transferencia_recibida",
            cuerpo.monto,
            cuerpo.fecha + " 12:00",
            cuerpo.descripcion.strip(),
            cuerpo.clase,
            (cuerpo.titularidad or "Individual") if cuerpo.clase else None,
            (cuerpo.persona or "").strip() or None if cuerpo.clase == "Terceros" else None,
            cuerpo.nota.strip(),
            clasificacion.ORIGEN_MANUAL if cuerpo.clase else None,
            db.ahora(),
        ),
    )
    db.auditar(con, f"usuario:{u['id']}", "movimiento_anotado")
    return {"ok": True, "id": mov_id}


@router.post("/movimientos/{mov_id}/borrar")
def borrar_anotacion(mov_id: str, cuerpo: SoloUuidBorrar, u: Usuario, request: Request):
    con = request.app.state.con
    if not _ya_aplicado(con, cuerpo.uuid, u["id"]):
        n = con.execute(
            "DELETE FROM movimientos WHERE id = ? AND dueno_id = ? AND via = 'manual'", (mov_id, u["id"])
        ).rowcount
        if n == 0:
            raise HTTPException(404, "solo se borran movimientos anotados a mano")
        db.auditar(con, f"usuario:{u['id']}", "movimiento_borrado")
    return {"ok": True}


@router.get("/bandeja")
def bandeja(u: Usuario, request: Request):
    filas = request.app.state.con.execute(
        "SELECT id, dueno_id, clase, datos, creado FROM bandeja WHERE resuelto IS NULL AND"
        " (dueno_id = ? OR (dueno_id IS NULL AND ? = 'admin')) ORDER BY creado",
        (u["id"], u["rol"]),
    ).fetchall()
    return [
        {"id": f["id"], "clase": f["clase"], "datos": json.loads(f["datos"]), "para_admin": f["dueno_id"] is None}
        for f in filas
    ]


# ---------------------------------------------------------------- escritura
class Respuesta(BaseModel):
    respuesta: Literal[(*TIPOS, "familiar", "terceros", "propia")]  # type: ignore[valid-type]
    uuid: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")


@router.post("/bandeja/{item_id}")
def responder(item_id: int, cuerpo: Respuesta, u: Usuario, request: Request):
    con = request.app.state.con
    if _ya_aplicado(con, cuerpo.uuid, u["id"]):
        return {"ok": True, "repetido": True}
    try:
        Procesador(con, ia=None).responder(item_id, cuerpo.respuesta, u["id"])
    except PermissionError as e:
        raise HTTPException(403, "no puedes responder este ítem") from e
    except ValueError as e:
        raise HTTPException(404, "ítem inexistente o ya resuelto") from e
    return {"ok": True}


class Saldo(BaseModel):
    cuenta: str = Field(min_length=4, max_length=40, pattern=r"^[\d*\- ]+$")
    monto: str = Field(max_length=20, pattern=r"^-?\d{1,13}$")
    uuid: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")


@router.post("/saldos")
def informar_saldo(cuerpo: Saldo, u: Usuario, request: Request):
    con = request.app.state.con
    cuenta = norm.cuenta(cuerpo.cuenta)
    antes = saldo_estimado(con, u["id"], cuenta)
    if not _ya_aplicado(con, cuerpo.uuid, u["id"]):
        con.execute(
            "INSERT INTO saldos (dueno_id, cuenta, monto, fecha, creado) VALUES (?, ?, ?, ?, ?)",
            (u["id"], cuenta, cuerpo.monto, datetime.now().strftime("%Y-%m-%d %H:%M"), db.ahora()),
        )
    diferencia = None if antes is None else str(Decimal(cuerpo.monto) - Decimal(antes["estimado"]))
    return {"ok": True, "diferencia": diferencia}


class Clasificacion(BaseModel):
    clase: Literal[clasificacion.CLASES] | None = None  # type: ignore[valid-type]
    titularidad: Literal[clasificacion.TITULARIDADES] | None = None  # type: ignore[valid-type]
    persona: str | None = Field(default=None, max_length=80)
    nota: str | None = Field(default=None, max_length=500)
    revisado: bool | None = None
    cuotas: int | None = Field(default=None, ge=1, le=48)
    aprender: bool = True
    uuid: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")


@router.post("/movimientos/{mov_id}/clasificar")
def clasificar(mov_id: str, cuerpo: Clasificacion, u: Usuario, request: Request):
    con = request.app.state.con
    if _ya_aplicado(con, cuerpo.uuid, u["id"]):
        return {"ok": True, "repetido": True}
    try:
        otros = clasificacion.clasificar(
            con,
            u["id"],
            mov_id,
            clase=cuerpo.clase,
            titularidad=cuerpo.titularidad,
            persona=cuerpo.persona,
            nota=cuerpo.nota,
            revisado=cuerpo.revisado,
            cuotas=cuerpo.cuotas,
            aprender_regla=cuerpo.aprender,
        )
    except LookupError as e:
        raise HTTPException(404, "movimiento inexistente") from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return {"ok": True, "otros": otros}


# ---------------------------------------------------------------- correcciones: cuentas y destinatarios
@router.get("/yo/cuentas")
def mis_cuentas(u: Usuario, request: Request):
    return [
        {"id": c["id"], "ultimos": c["numero"][-4:], "origen": c["origen"], "etiqueta": c["etiqueta"]}
        for c in request.app.state.con.execute("SELECT * FROM cuentas WHERE dueno_id = ? ORDER BY id", (u["id"],))
    ]


class CuentaPropia(BaseModel):
    numero: str = Field(min_length=4, max_length=40, pattern=r"^[\d\- ]+$")
    etiqueta: str = Field(default="", max_length=40)
    uuid: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")


@router.post("/yo/cuentas")
def agregar_cuenta(cuerpo: CuentaPropia, u: Usuario, request: Request):
    con = request.app.state.con
    if not _ya_aplicado(con, cuerpo.uuid, u["id"]):
        try:
            Procesador(con, ia=None).agregar_cuenta(u["id"], cuerpo.numero, cuerpo.etiqueta)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    return {"ok": True}


class SoloUuid(BaseModel):
    uuid: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")


class ClavePdf(BaseModel):
    uuid: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")
    clave: str = Field(min_length=1, max_length=32, pattern=r"^\S+$")


@router.post("/yo/clave-pdf")
def guardar_clave_pdf(cuerpo: ClavePdf, u: Usuario, request: Request):
    """Clave de los PDF del banco (estado de cuenta). Se guarda cifrada; no es la clave del banco."""
    con = request.app.state.con
    if not _ya_aplicado(con, cuerpo.uuid, u["id"]):
        factura.guardar_clave(con, request.app.state.cifrador, u["id"], cuerpo.clave)
    return {"ok": True}


@router.post("/yo/cuentas/{cuenta_id}/quitar")
def quitar_cuenta(cuenta_id: int, cuerpo: SoloUuid, u: Usuario, request: Request):
    con = request.app.state.con
    if not _ya_aplicado(con, cuerpo.uuid, u["id"]):
        try:
            Procesador(con, ia=None).quitar_cuenta(u["id"], cuenta_id)
        except ValueError as e:
            raise HTTPException(404, "cuenta inexistente") from e
    return {"ok": True}


@router.get("/yo/destinatarios")
def mis_destinatarios(u: Usuario, request: Request):
    salida = []
    for f in request.app.state.con.execute(
        "SELECT id, clave, datos, respuesta FROM bandeja WHERE dueno_id = ? AND clase = 'destinatario'"
        " AND resuelto IS NOT NULL ORDER BY id",
        (u["id"],),
    ):
        datos = json.loads(f["datos"])
        salida.append(
            {
                "id": f["id"],
                "contraparte": datos.get("contraparte", ""),
                "ultimos": f["clave"][-4:],
                "respuesta": f["respuesta"],
            }
        )
    return salida


class CambioDestinatario(BaseModel):
    respuesta: Literal["familiar", "terceros", "propia"]
    uuid: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")


@router.post("/yo/destinatarios/{item_id}")
def cambiar_destinatario(item_id: int, cuerpo: CambioDestinatario, u: Usuario, request: Request):
    con = request.app.state.con
    if _ya_aplicado(con, cuerpo.uuid, u["id"]):
        return {"ok": True, "repetido": True}
    try:
        Procesador(con, ia=None).cambiar_destinatario(item_id, cuerpo.respuesta, u["id"])
    except PermissionError as e:
        raise HTTPException(403, "no puedes cambiar este ítem") from e
    except ValueError as e:
        raise HTTPException(404, "destinatario inexistente") from e
    return {"ok": True}


@router.post("/salir")
def salir(u: Usuario, request: Request, response: Response):
    seguridad.cerrar_sesion(request.app.state.con, request.cookies.get(seguridad.COOKIE))
    response.delete_cookie(seguridad.COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return {"ok": True}


class Invitacion(BaseModel):
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    nombre: str = Field(default="", max_length=80)


@router.post("/admin/usuarios")
def invitar(cuerpo: Invitacion, admin: Annotated[sqlite3.Row, Depends(solo_admin)], request: Request):
    con = request.app.state.con
    try:
        uid = db.crear_usuario(con, cuerpo.email.lower(), cuerpo.nombre)
    except sqlite3.IntegrityError as e:
        raise HTTPException(409, "ese correo ya está invitado") from e
    db.auditar(con, f"usuario:{admin['id']}", "usuario_invitado", {"id": uid})
    return {"id": uid}


# ---------------------------------------------------------------- Fase 3: privacidad y familia
class Consentimiento(BaseModel):
    version: str = Field(max_length=20)


@router.post("/yo/consentimiento")
def consentir(cuerpo: Consentimiento, u: Usuario, request: Request):
    from finanzas import privacidad

    if cuerpo.version != privacidad.VERSION_AVISO:
        raise HTTPException(409, "el aviso de privacidad cambió; vuelve a leerlo")
    privacidad.registrar_consentimiento(request.app.state.con, u["id"])
    return {"ok": True}


@router.get("/yo/exportar")
def exportar(u: Usuario, request: Request):
    from finanzas import privacidad

    return Response(
        privacidad.exportar_csv(request.app.state.con, u["id"]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="mis-finanzas.csv"'},
    )


class Borrado(BaseModel):
    confirmacion: Literal["BORRAR"]


@router.post("/yo/borrar")
def borrar(cuerpo: Borrado, u: Usuario, request: Request, response: Response):
    from finanzas import privacidad

    app = request.app.state
    if u["rol"] == "admin":
        raise HTTPException(409, "el administrador no puede borrarse desde la app")
    with contextlib.suppress(Exception):  # el borrado local sigue aunque Google no responda
        app.gmail.revocar(u["id"])  # revoca ante Google y borra el token
    privacidad.borrar_todo(app.con, u["id"])
    response.delete_cookie(seguridad.COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return {"ok": True}


class Preferencias(BaseModel):
    porcentajes: dict[Literal["Necesidades", "Entretencion", "Ahorro"], int]
    dia_cierre: int = Field(default=presupuesto.DIA_CIERRE_POR_DEFECTO, ge=1, le=31)


@router.get("/yo/preferencias")
def ver_preferencias(u: Usuario, request: Request):
    return _preferencias(request.app.state.con, u["id"])


@router.put("/yo/preferencias")
def guardar_preferencias(cuerpo: Preferencias, u: Usuario, request: Request):
    if sum(cuerpo.porcentajes.values()) != 100 or any(v < 0 for v in cuerpo.porcentajes.values()):
        raise HTTPException(422, "los porcentajes deben sumar 100")
    request.app.state.con.execute(
        "INSERT INTO preferencias (dueno_id, datos, actualizado) VALUES (?, ?, ?) ON CONFLICT (dueno_id) DO UPDATE"
        " SET datos = excluded.datos, actualizado = excluded.actualizado",
        (u["id"], cuerpo.model_dump_json(), db.ahora()),
    )
    return {"ok": True}


Admin = Annotated[sqlite3.Row, Depends(solo_admin)]


@router.get("/admin/estado")
def estado_admin(admin: Admin, request: Request):
    """Estado del sistema SIN movimientos ajenos: solo formatos, conteos y conexión."""
    con = request.app.state.con
    usuarios = [
        dict(f)
        for f in con.execute(
            "SELECT u.id, u.email, u.rol, u.estado, (SELECT COUNT(*) FROM tokens t WHERE t.dueno_id = u.id"
            " AND t.proveedor = 'google') AS gmail,"
            " (SELECT actualizado FROM sincronizacion s WHERE s.dueno_id = u.id) AS ultima_lectura,"
            " (SELECT COUNT(*) FROM movimientos m WHERE m.dueno_id = u.id) AS movimientos"
            " FROM usuarios u WHERE u.estado != 'eliminado' ORDER BY u.id"
        )
    ]
    formatos = [
        dict(f)
        for f in con.execute(
            "SELECT f.huella, f.tipo_sugerido, f.tipo_confirmado, (SELECT COUNT(*) FROM plantillas p WHERE"
            " p.huella = f.huella AND p.estado = 'confirmada') AS plantillas FROM formatos f ORDER BY f.creado"
        )
    ]
    cuarentena = con.execute("SELECT COUNT(*) FROM cuarentena").fetchone()[0]
    return {"usuarios": usuarios, "formatos": formatos, "cuarentena": cuarentena}


class CambioFormato(BaseModel):
    huella: str = Field(min_length=1, max_length=300)
    tipo: Literal[TIPOS]  # type: ignore[valid-type]
    uuid: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")


@router.post("/admin/formatos")
def cambiar_formato(cuerpo: CambioFormato, admin: Admin, request: Request):
    con = request.app.state.con
    if _ya_aplicado(con, cuerpo.uuid, admin["id"]):
        return {"ok": True, "repetido": True}
    try:
        Procesador(con, ia=None).cambiar_formato(cuerpo.huella, cuerpo.tipo, admin["id"])
    except ValueError as e:
        raise HTTPException(404, "formato inexistente") from e
    return {"ok": True}


@router.post("/admin/usuarios/{usuario_id}/suspender")
def suspender_usuario(usuario_id: int, admin: Admin, request: Request):
    con = request.app.state.con
    if usuario_id == admin["id"]:
        raise HTTPException(409, "no puedes suspenderte a ti mismo")
    if (
        con.execute(
            "UPDATE usuarios SET estado = 'suspendido' WHERE id = ? AND estado = 'activo'", (usuario_id,)
        ).rowcount
        == 0
    ):
        raise HTTPException(404, "usuario inexistente o no activo")
    con.execute("DELETE FROM sesiones WHERE dueno_id = ?", (usuario_id,))
    db.auditar(con, f"usuario:{admin['id']}", "usuario_suspendido", {"id": usuario_id})
    return {"ok": True}


@router.get("/admin/auditoria")
def auditoria(admin: Admin, request: Request, limite: int = 200):
    limite = max(1, min(limite, 1000))
    return [
        dict(f)
        for f in request.app.state.con.execute(
            "SELECT ts, actor, accion, detalle FROM auditoria ORDER BY id DESC LIMIT ?", (limite,)
        )
    ]
