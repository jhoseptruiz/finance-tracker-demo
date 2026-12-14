"""Regresión de la tarea 1.10: 27 correos anonimizados, respuestas reales de la IA grabadas,
procesados en 21 órdenes. El 'admin' confirma el tipo de cada formato una vez y el 'usuario'
responde a quién va cada transferencia; ambos responden con la verdad del fixture."""

import json
import random
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from finanzas import db
from finanzas.lector import normalizar as norm
from finanzas.lector.ia import ClienteIAGrabado
from finanzas.lector.limpieza import huella, limpiar
from finanzas.lector.procesador import CorreoEntrante, Procesador

CORREOS = json.loads((Path(__file__).parent / "fixtures" / "correos.json").read_text(encoding="utf-8"))
POR_ID = {c["id"]: c for c in CORREOS}
# Lo que el admin responde para cada FORMATO. El comprobante TEF de BancoEstado sirve para
# cualquier transferencia: el formato es "enviada" y la bandeja del usuario decide si la cuenta
# de destino es suya (en este corpus, sí).
FORMATO_GENERICO = {"bancoestado1": "transferencia_enviada"}
TIPO_REAL_POR_FORMATO = {}
for _c in CORREOS:
    TIPO_REAL_POR_FORMATO.setdefault(
        huella(_c["remitente"], _c["asunto"]), FORMATO_GENERICO.get(_c["id"], _c["esperado"]["tipo"])
    )


def _ejecutar(orden):
    con = db.conectar()
    admin = db.crear_usuario(con, "admin@ejemplo.cl", "Admin", "admin")
    ia = ClienteIAGrabado({limpiar(c["cuerpo"]): c["ia"] for c in CORREOS})
    p = Procesador(con, ia, verificar_dkim=False)  # DKIM se prueba aparte (los fixtures no traen cabeceras)
    resultados = {}
    for c in orden:
        recibido = datetime.fromisoformat(c.get("recibido", "2026-10-15T15:00:00+00:00")).astimezone(UTC)
        r = p.procesar(CorreoEntrante(admin, c["id"], c["remitente"], c["asunto"], c["cuerpo"], recibido))
        resultados[c["id"]] = r
        _responder_bandeja(con, p, admin)
    finales = {r["id"]: r for r in con.execute("SELECT * FROM movimientos")}
    preguntas = con.execute("SELECT COUNT(*) FROM bandeja").fetchone()[0]
    return resultados, finales, ia.llamadas, preguntas


def _responder_bandeja(con, p, admin):
    # Responder puede generar preguntas nuevas (p. ej. confirmar un formato como "enviada"
    # abre la pregunta del destinatario): se responde hasta dejar la bandeja vacía.
    while items := con.execute("SELECT * FROM bandeja WHERE resuelto IS NULL").fetchall():
        _responder_una_vez(p, admin, items)


def _responder_una_vez(p, admin, items):
    for item in items:
        if item["clase"] == "tipo_formato":
            p.responder(item["id"], TIPO_REAL_POR_FORMATO[item["clave"]], admin)
        elif item["clase"] == "destinatario":
            # La única transferencia "a otra persona" que en verdad es propia es la de BancoEstado
            propia = norm.cuenta(POR_ID["bancoestado1"]["ia"]["cuenta_destino"]) == item["clave"]
            p.responder(item["id"], "propia" if propia else "familiar", admin)


def _evaluar(c, mov):
    esp = c["esperado"]
    if esp["tipo"] in ("rechazada", "no_es_movimiento"):
        return mov["estado"] == "ignorado"
    if mov["estado"] == "duplicado":  # solo válido para el par debito5 / comprobante_pago
        return c["id"] in PAR_DUPLICADO
    if mov["estado"] != "registrado" or mov["tipo"] != esp["tipo"]:
        return False
    if (
        Decimal(mov["monto"]) != Decimal(str(esp["monto"])).quantize(Decimal(mov["monto"]))
        or mov["moneda"] != esp["moneda"]
    ):
        return False
    esperada = norm.fecha(esp["fecha"])
    if not mov["fecha"].startswith(esperada.iso()):
        return False
    contra = esp.get("contraparte")
    return not contra or contra.lower() in (mov["contraparte"] or "").lower()


ORDENES = [
    (
        "cronologico",
        sorted(
            CORREOS,
            key=lambda c: (
                norm.fecha(c["esperado"]["fecha"]).momento if c["esperado"]["fecha"] else datetime(2100, 1, 1)
            ),
        ),
    )
]
ORDENES += [(f"aleatorio-{s}", random.Random(s).sample(CORREOS, len(CORREOS))) for s in range(1, 21)]


PAR_DUPLICADO = ("debito5", "comprobante_pago")  # el mismo pago llega en 2 correos


@pytest.mark.parametrize(("nombre", "orden"), ORDENES, ids=[n for n, _ in ORDENES])
def test_27_correos_correctos_en_cualquier_orden(nombre, orden):
    _, finales, llamadas, preguntas = _ejecutar(orden)
    malos = [c["id"] for c in CORREOS if not _evaluar(c, finales[_id(c)])]
    assert malos == [], f"{nombre}: incorrectos {malos}"
    estados_par = sorted(finales[_id(POR_ID[i])]["estado"] for i in PAR_DUPLICADO)
    assert estados_par == ["duplicado", "registrado"], "el pago repetido debe contarse una sola vez"
    assert llamadas < len(CORREOS), "las plantillas deberían ahorrar llamadas a la IA"
    assert preguntas <= 13 + 4, "13 formatos + destinatarios de transferencias"


def test_ahorro_de_ia_y_preguntas_estables():
    vistos = {(_ejecutar(o)[2], _ejecutar(o)[3]) for _, o in ORDENES[:3]}
    llamadas, preguntas = sorted(vistos)[0]
    assert llamadas <= 20
    assert preguntas <= 17


def _id(c):
    import hashlib

    return hashlib.sha256(f"1|{c['id']}".encode()).hexdigest()[:32]
