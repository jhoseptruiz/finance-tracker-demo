import json
import logging
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from finanzas import db, registro
from finanzas.cripto import Cifrador
from finanzas.lector import autenticidad, duplicados, ia, reglas
from finanzas.lector import normalizar as norm
from finanzas.lector.procesador import CorreoEntrante, Procesador

DKIM_OK = {"Authentication-Results": "mx.google.com; dkim=pass header.i=@bancoedwards.cl header.s=s1; spf=pass"}


# ---------------------------------------------------------------- normalización
@pytest.mark.parametrize(
    ("raw", "valor", "moneda"),
    [
        ("$6.680", "6680", "CLP"),
        ("$ 27.990", "27990", "CLP"),
        ("US$1,00", "1.00", "USD"),
        ("USD$65,42", "65.42", "USD"),
        ("$0", "0", "CLP"),
    ],
)
def test_montos_chilenos(raw, valor, moneda):
    assert norm.monto(raw) == norm.Monto(Decimal(valor), moneda)


@pytest.mark.parametrize("raw", ["", None, "sin número", "$"])
def test_montos_invalidos(raw):
    assert norm.monto(raw) is None


@pytest.mark.parametrize(
    ("raw", "iso"),
    [
        ("29/10/2026 15:12", "2026-10-29 15:12"),
        ("viernes 23 de octubre de 2026 11:38", "2026-10-23 11:38"),
        ("Miércoles 21 de Octubre 2026 18:55", "2026-10-21 18:55"),
        ("02/11/2026", "2026-11-02"),
    ],
)
def test_fechas(raw, iso):
    assert norm.fecha(raw).iso() == iso


def test_cuentas_equivalentes():
    assert norm.cuenta("00-012-34567-89") == norm.cuenta("123456789")  # datos-personales: permitido (ficticio)


# ---------------------------------------------------------------- autenticidad (T1)
def test_dkim_valido_del_banco():
    assert autenticidad.verificar("enviodigital@bancoedwards.cl", DKIM_OK).valido


@pytest.mark.parametrize(
    ("remitente", "cab", "motivo"),
    [
        ("enviodigital@bancoedwards.cl", {}, "sin DKIM"),
        (
            "enviodigital@bancoedwards.cl",
            {"Authentication-Results": "dkim=pass header.i=@atacante.com"},
            "sin DKIM",
        ),
        (
            "enviodigital@bancoedwards.cl",
            {"Authentication-Results": "dkim=fail header.i=@bancoedwards.cl"},
            "sin DKIM",
        ),
        ("alertas@bancoedwards.cl.atacante.com", DKIM_OK, "fuera de la lista"),
    ],
)
def test_suplantacion_rechazada(remitente, cab, motivo):
    v = autenticidad.verificar(remitente, cab)
    assert not v.valido and motivo in v.motivo


# ---------------------------------------------------------------- cifrado (T3)
def test_cifrado_ligado_al_contexto():
    cif = Cifrador(bytes(range(32)))
    dato = cif.cifrar(b"refresh-token", "token:1")
    assert b"refresh-token" not in dato
    assert cif.descifrar(dato, "token:1") == b"refresh-token"
    with pytest.raises(Exception):  # noqa: B017 - cualquier fallo de autenticación sirve
        cif.descifrar(dato, "token:2")  # no se puede usar como si fuera de otro usuario


def test_clave_maestra_desde_archivo(tmp_path):
    archivo = tmp_path / "clave"
    archivo.write_text(Cifrador.nueva_clave())
    Cifrador.desde_archivo(archivo).cifrar(b"x", "c")


# ---------------------------------------------------------------- logs sin datos personales (T11)
def test_logs_enmascaran_datos_personales(caplog):
    logger = logging.getLogger("prueba")
    logger.addFilter(registro.FiltroDatosPersonales())
    with caplog.at_level(logging.INFO):
        logger.info(
            "RUT %s cuenta %s correo %s monto %s token %s",
            "12.345.678-5",  # datos-personales: permitido (ficticio)
            "00-012-34567-89",  # datos-personales: permitido (ficticio)
            "ana@gmail.com",
            "$6.680",
            "ya29.a0AfH6SMBxxxxxxxxxx",
        )
    texto = caplog.text
    sensibles = (
        "12.345.678-5",  # datos-personales: permitido (ficticio)
        "00-012-34567-89",  # datos-personales: permitido (ficticio)
        "ana@gmail.com",
        "6.680",
        "ya29.a0",
    )
    for sensible in sensibles:
        assert sensible not in texto


# ---------------------------------------------------------------- IA
def test_ia_valor_no_literal_se_repara_o_descarta():
    texto = "| Monto pagado | USD$65,42 |"
    out = ia.anclar_literal({"tipo": "pago_tarjeta", "monto": "US$65,42", "contraparte": "INVENTADO"}, texto)
    assert out["monto"] == "USD$65,42"
    assert out["contraparte"] == ""


def test_ia_tipo_fuera_del_esquema_se_descarta():
    assert ia.anclar_literal({"tipo": "borrar_todo"}, "x")["tipo"] == ""


def test_cliente_ollama_envia_esquema_y_opciones():
    enviado = {}

    def responder(req):
        enviado.update(json.loads(req.content))
        contenido = json.dumps({"tipo": "compra", "monto": "$6.680"})
        return httpx.Response(200, json={"message": {"content": contenido}})

    cliente = ia.ClienteOllama(http=httpx.Client(transport=httpx.MockTransport(responder)))
    out = cliente.leer("r", "a", "compra por $6.680")
    assert out["monto"] == "$6.680"
    assert enviado["format"] == ia.ESQUEMA and enviado["options"]["num_thread"] == 2
    assert enviado["options"]["temperature"] == 0


# ---------------------------------------------------------------- reglas y duplicados
def test_monto_cargado_en_pesos_para_pago_internacional():
    texto = "| Monto pagado | USD$65,42 |\n| Monto | $66.163 |"
    assert reglas.monto_cargado("pago_tarjeta", norm.monto("USD$65,42"), texto) == norm.Monto(Decimal(66163), "CLP")


CUENTA_FICTICIA = "123456789"  # datos-personales: permitido (ficticio)


def test_transferencia_a_cuenta_propia():
    propias = {CUENTA_FICTICIA}
    assert reglas.tipo_final("transferencia_enviada", "", CUENTA_FICTICIA, propias) == "transferencia_propia"
    assert reglas.tipo_final("transferencia_enviada", "", "999", propias) == "transferencia_enviada"


def test_fecha_de_respaldo_en_hora_de_chile():
    f = reglas.fecha_respaldo(datetime(2026, 11, 3, 1, 34, tzinfo=UTC))
    assert f.iso() == "2026-11-02 22:34"


def test_division_de_ingreso_suma_exacta():
    partes = reglas.dividir_ingreso(Decimal(30001), {"Necesidades": 70, "Entretencion": 15, "Ahorro": 15})
    assert sum(p for _, p in partes) == Decimal(30001)
    with pytest.raises(ValueError):
        reglas.dividir_ingreso(Decimal(1), {"a": 50})


def test_duplicados():
    t = datetime(2026, 11, 2, 22, 38)
    assert duplicados.es_duplicado(
        "27990",
        "CLP",
        t,
        "TELEFONICA DEL SU",
        "27990",
        "CLP",
        t.replace(minute=39),
        "TELEFONICA DEL SUR S",
    )
    assert not duplicados.es_duplicado(
        "27990", "CLP", t, "TELEFONICA", "27990", "CLP", t.replace(hour=23, minute=30), "TELEFONICA"
    )


# ---------------------------------------------------------------- procesador: seguridad
class _IAFalsa:
    def __init__(self):
        self.llamadas = 0

    def leer(self, remitente, asunto, texto):
        self.llamadas += 1
        return ia.anclar_literal(
            {
                "tipo": "compra",
                "monto": "$1.000",
                "fecha_hora": "01/11/2026 10:00",
                "contraparte": "JUMBO",
            },
            texto,
        )


CUERPO = (
    "| Te informamos que se ha realizado una compra por $1.000 con cargo a Cuenta ****1 en JUMBO el 01/11/2026 10:00. |"
)


@pytest.fixture
def entorno():
    con = db.conectar()
    admin = db.crear_usuario(con, "admin@x.cl", rol="admin")
    familiar = db.crear_usuario(con, "fam@x.cl")
    p = Procesador(con, _IAFalsa(), Cifrador(bytes(32)))
    return con, p, admin, familiar


def _correo(dueno, mid="m1", remitente="enviodigital@bancoedwards.cl", cab=DKIM_OK):
    return CorreoEntrante(dueno, mid, remitente, "Cargo en Cuenta", CUERPO, datetime.now(UTC), cab)


def test_correo_falso_va_a_cuarentena_cifrada(entorno):
    con, p, admin, _ = entorno
    r = p.procesar(_correo(admin, cab={}))
    assert r.estado == "cuarentena"
    fila = con.execute("SELECT cifrado FROM cuarentena").fetchone()
    assert b"JUMBO" not in fila["cifrado"]
    # queda marcado como "cuarentena" (para no repetirlo), pero sin ningún dato del movimiento
    fila = con.execute("SELECT estado, monto, contraparte FROM movimientos").fetchone()
    assert tuple(fila) == ("cuarentena", None, None)


def test_cuarentena_se_purga_al_vencer(entorno):
    con, p, admin, _ = entorno
    p.procesar(_correo(admin, cab={}))
    con.execute("UPDATE cuarentena SET expira = '2000-01-01T00:00:00+00:00'")
    assert p.purgar_cuarentena() == 1


def test_mismo_correo_no_se_procesa_dos_veces(entorno):
    _, p, admin, _ = entorno
    p.procesar(_correo(admin))
    assert p.procesar(_correo(admin)).estado == "ya_procesado"


def test_tipo_lo_confirma_solo_el_admin(entorno):
    con, p, admin, familiar = entorno
    assert p.procesar(_correo(familiar)).estado == "pendiente_tipo"
    item = con.execute("SELECT id FROM bandeja WHERE clase = 'tipo_formato'").fetchone()["id"]
    with pytest.raises(PermissionError):
        p.responder(item, "compra", familiar)
    p.responder(item, "compra", admin)
    assert con.execute("SELECT estado FROM movimientos").fetchone()["estado"] == "registrado"


def test_bandeja_del_admin_no_expone_datos_del_familiar(entorno):
    con, p, _, familiar = entorno
    p.procesar(_correo(familiar))
    datos = con.execute("SELECT datos FROM bandeja WHERE dueno_id IS NULL").fetchone()["datos"]
    assert "1.000" not in datos and "1000" not in datos and "JUMBO" not in datos


def test_auditoria_es_de_solo_escritura(entorno):
    con, *_ = entorno
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("DELETE FROM auditoria")
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("UPDATE auditoria SET accion = 'x'")


# ---------------------------------------------------------------- correos largos y fallas de la IA
# Reproduce la falla real de producción (2026-11-18): un correo de 2.495 tokens superó el contexto
# de 2.048 de la IA; Ollama respondió 400 y el lector se atascaba en ese correo en cada ciclo.
def _ollama_que_rechaza_largos(enviados):
    def responder(req):
        contenido = json.loads(req.content)["messages"][0]["content"]
        enviados.append(len(contenido))
        if len(contenido) > ia.MAX_CARACTERES_IA + 2000:
            return httpx.Response(400, json={"error": "request exceeds the available context size"})
        return httpx.Response(200, json={"message": {"content": json.dumps({"tipo": "compra", "monto": "$1.000"})}})

    return responder


def test_correo_largo_se_recorta_antes_de_la_ia():
    enviados = []
    cliente = ia.ClienteOllama(http=httpx.Client(transport=httpx.MockTransport(_ollama_que_rechaza_largos(enviados))))
    texto = "compra por $1.000 en JUMBO\n" + "pie de página legal. " * 1000
    assert cliente.leer("r", "a", texto)["monto"] == "$1.000"
    assert enviados[0] < ia.MAX_CARACTERES_IA + 2000


def test_error_4xx_de_la_ia_no_se_reintenta(monkeypatch):
    monkeypatch.setattr(ia.time, "sleep", lambda s: None)
    llamadas = []
    cliente = ia.ClienteOllama(
        http=httpx.Client(transport=httpx.MockTransport(lambda r: llamadas.append(1) or httpx.Response(400)))
    )
    with pytest.raises(ia.ErrorIAPermanente):
        cliente.leer("r", "a", "x")
    assert len(llamadas) == 1


class _IAQueRechaza:
    def __init__(self, ilegible):
        self.ilegible, self.llamadas = ilegible, 0

    def leer(self, remitente, asunto, texto):
        self.llamadas += 1
        if self.ilegible in texto:
            raise ia.ErrorIAPermanente("la IA rechazó el correo (HTTP 400)")
        return _IAFalsa().leer(remitente, asunto, texto)


def test_correo_ilegible_no_bloquea_a_los_demas(entorno):
    con, _, admin, _ = entorno
    p = Procesador(con, _IAQueRechaza("ILEGIBLE"), Cifrador(bytes(32)))
    malo = CorreoEntrante(
        admin, "m-malo", "enviodigital@bancoedwards.cl", "Otro asunto", "ILEGIBLE " + CUERPO, datetime.now(UTC), DKIM_OK
    )
    assert p.procesar(malo).estado == "no_leido"
    assert p.procesar(malo).estado == "ya_procesado"  # no se vuelve a intentar en cada ciclo
    assert con.execute("SELECT COUNT(*) FROM cuarentena").fetchone()[0] == 1
    assert p.procesar(_correo(admin, "m-bueno")).estado in ("pendiente_tipo", "registrado")


def test_error_pasajero_de_la_ia_se_propaga_para_reintentar(entorno):
    con, _, admin, _ = entorno

    class IACaida:
        def leer(self, *a):
            raise RuntimeError("la IA no respondió")

    p = Procesador(con, IACaida(), Cifrador(bytes(32)))
    with pytest.raises(RuntimeError):
        p.procesar(_correo(admin, "m1"))
    assert con.execute("SELECT COUNT(*) FROM movimientos").fetchone()[0] == 0  # se reintenta después


def test_correo_en_cuarentena_queda_marcado(entorno):
    con, p, admin, _ = entorno
    assert p.procesar(_correo(admin, cab={})).estado == "cuarentena"
    assert p.procesar(_correo(admin, cab={})).estado == "ya_procesado"
    assert con.execute("SELECT COUNT(*) FROM cuarentena").fetchone()[0] == 1
