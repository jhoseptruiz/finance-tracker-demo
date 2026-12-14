import base64
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from nacl.exceptions import CryptoError
from nacl.public import PrivateKey, SealedBox

from finanzas import alertas, db, incidentes, privacidad, respaldo
from finanzas.conectores.gmail import AlmacenTokens
from finanzas.cripto import Cifrador

from .test_api import H, _login, _movimiento, entorno  # noqa: F401  (fixture reutilizada)


# ---------------------------------------------------------------- consentimiento y Gmail
def test_gmail_exige_aceptar_el_aviso(entorno):  # noqa: F811
    cliente, con, google, _ = entorno
    _login(cliente, con, google)
    assert cliente.get("/auth/google/iniciar?proposito=gmail", follow_redirects=False).status_code == 403
    assert cliente.post("/api/yo/consentimiento", json={"version": "vieja"}, headers=H).status_code == 409
    assert (
        cliente.post("/api/yo/consentimiento", json={"version": privacidad.VERSION_AVISO}, headers=H).status_code == 200
    )
    assert cliente.get("/auth/google/iniciar?proposito=gmail", follow_redirects=False).status_code == 303


# ---------------------------------------------------------------- exportar y borrar
def test_exportar_solo_lo_propio(entorno):  # noqa: F811
    cliente, con, google, u = entorno
    _movimiento(con, u["ana"], "m-ana")
    _movimiento(con, u["beto"], "m-beto")
    con.execute("UPDATE movimientos SET contraparte = 'DE-BETO' WHERE id = 'm-beto'")
    _login(cliente, con, google)
    csv = cliente.get("/api/yo/exportar").text
    assert "JUMBO" in csv and "DE-BETO" not in csv


def test_borrar_todo(entorno):  # noqa: F811
    cliente, con, google, u = entorno
    _login(cliente, con, google)
    _movimiento(con, u["ana"], "m-ana")
    _movimiento(con, u["beto"], "m-beto")
    AlmacenTokens(con, Cifrador(bytes(32))).guardar(u["ana"], "1//token-ana")
    privacidad.registrar_consentimiento(con, u["ana"])
    assert cliente.post("/api/yo/borrar", json={"confirmacion": "si"}, headers=H).status_code == 422
    assert cliente.post("/api/yo/borrar", json={"confirmacion": "BORRAR"}, headers=H).status_code == 200
    for tabla in db.TABLAS_PERSONALES:
        n = con.execute(f"SELECT COUNT(*) FROM {tabla} WHERE dueno_id = ?", (u["ana"],)).fetchone()[0]
        assert n == 0, tabla
    assert con.execute("SELECT COUNT(*) FROM movimientos WHERE dueno_id = ?", (u["beto"],)).fetchone()[0] == 1
    fila = con.execute("SELECT email, estado FROM usuarios WHERE id = ?", (u["ana"],)).fetchone()
    assert fila["estado"] == "eliminado" and "ana" not in fila["email"]
    assert "ana@" not in " ".join(r["detalle"] for r in con.execute("SELECT detalle FROM auditoria"))
    assert cliente.get("/api/yo").status_code == 401  # su sesión ya no existe


def test_admin_no_se_borra_desde_la_app(entorno):  # noqa: F811
    cliente, con, google, _ = entorno
    _login(cliente, con, google, email="admin@ejemplo.cl")
    assert cliente.post("/api/yo/borrar", json={"confirmacion": "BORRAR"}, headers=H).status_code == 409


def test_preferencias_validadas(entorno):  # noqa: F811
    cliente, con, google, _ = entorno
    _login(cliente, con, google)
    malo = {"porcentajes": {"Necesidades": 80, "Entretencion": 15, "Ahorro": 15}}
    assert cliente.put("/api/yo/preferencias", json=malo, headers=H).status_code == 422
    bueno = {"porcentajes": {"Necesidades": 60, "Entretencion": 20, "Ahorro": 20}}
    assert cliente.put("/api/yo/preferencias", json=bueno, headers=H).status_code == 200
    assert cliente.get("/api/yo/preferencias").json() == {**bueno, "dia_cierre": 25}


# ---------------------------------------------------------------- panel de admin
def test_panel_admin_sin_movimientos_ajenos(entorno):  # noqa: F811
    cliente, con, google, u = entorno
    _movimiento(con, u["ana"], "m-ana")
    _login(cliente, con, google, email="admin@ejemplo.cl")
    est = cliente.get("/api/admin/estado").json()
    texto = str(est)
    assert "JUMBO" not in texto and "5000" not in texto  # ni comercios ni montos de otros
    assert {x["email"] for x in est["usuarios"]} >= {"ana@ejemplo.cl", "beto@ejemplo.cl"}
    assert cliente.post(f"/api/admin/usuarios/{u['ana']}/suspender", headers=H).status_code == 200
    assert con.execute("SELECT estado FROM usuarios WHERE id = ?", (u["ana"],)).fetchone()[0] == "suspendido"
    assert cliente.get("/api/admin/auditoria").status_code == 200


def test_familiar_no_ve_panel_ni_auditoria(entorno):  # noqa: F811
    cliente, con, google, _ = entorno
    _login(cliente, con, google)
    assert cliente.get("/api/admin/estado").status_code == 403
    assert cliente.get("/api/admin/auditoria").status_code == 403


def test_usuario_suspendido_pierde_la_sesion(entorno):  # noqa: F811
    cliente, con, google, u = entorno
    _login(cliente, con, google)
    incidentes.suspender(con, "ana@ejemplo.cl")
    assert cliente.get("/api/yo").status_code == 401


# ---------------------------------------------------------------- respaldos (T12)
def _base_con_datos() -> sqlite3.Connection:
    con = db.conectar()
    uid = db.crear_usuario(con, "x@ejemplo.cl")
    _movimiento(con, uid, "m1")
    return con


def test_respaldo_cifrado_y_restaurable(tmp_path):
    publica, privada = respaldo.nuevas_claves()
    archivo = respaldo.respaldar(_base_con_datos(), publica, tmp_path)
    assert b"JUMBO" not in archivo.read_bytes() and b"SQLite" not in archivo.read_bytes()
    with pytest.raises(CryptoError):  # otra clave privada no lo abre
        SealedBox(PrivateKey.generate()).decrypt(archivo.read_bytes())
    restaurada = sqlite3.connect(respaldo.restaurar(archivo, privada, tmp_path / "r.sqlite3"))
    assert restaurada.execute("SELECT contraparte FROM movimientos").fetchone()[0] == "JUMBO"


def test_el_servidor_no_puede_abrir_sus_respaldos():
    publica, _ = respaldo.nuevas_claves()
    assert len(base64.b64decode(publica)) == 32  # solo la pública vive en el servidor


def test_retencion_30_diarios_y_12_mensuales(tmp_path):
    hoy = datetime(2026, 11, 9, tzinfo=UTC)
    for d in range(400):
        f = hoy - timedelta(days=d)
        (tmp_path / f"finanzas-{f:%Y-%m-%d}.sqlite3.sellado").write_bytes(b"x")
    respaldo.podar(tmp_path, hoy)
    quedan = sorted(p.name for p in Path(tmp_path).iterdir())
    diarios = [q for q in quedan if q >= f"finanzas-{hoy - timedelta(days=29):%Y-%m-%d}"]
    assert len(diarios) == 30
    assert len(quedan) <= 30 + 12


# ---------------------------------------------------------------- alertas (§7)
RUT_FICTICIO = "12.345.678-5"  # datos-personales: permitido (ficticio)


def test_alertas_solo_eventos_de_seguridad_y_enmascaradas():
    con = db.conectar()
    enviados = []
    canal = alertas.Telegram(
        "t",
        "1",
        httpx.Client(
            transport=httpx.MockTransport(lambda r: enviados.append(r.content.decode()) or httpx.Response(200))
        ),
    )
    db.auditar(con, "api", "login_rechazado", {"motivo": "no invitado"})
    db.auditar(con, "api", "sesion_iniciada")
    db.auditar(con, "lector", "correo_en_cuarentena", {"motivo": "sin DKIM", "rut": RUT_FICTICIO})
    assert alertas.revisar(con, canal) == 2  # el usuario_creado/sesion_iniciada no alertan
    assert RUT_FICTICIO not in " ".join(enviados)
    assert alertas.revisar(con, canal) == 0  # no se repiten


def test_alerta_fallida_se_reintenta():
    con = db.conectar()
    canal = alertas.Telegram("t", "1", httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    db.auditar(con, "respaldo", "respaldo_fallido")
    assert alertas.revisar(con, canal) == 0
    ok = alertas.Telegram("t", "1", httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))))
    assert alertas.revisar(con, ok) == 1


# ---------------------------------------------------------------- incidentes (§9)
def test_rotar_clave_maestra():
    con = db.conectar()
    uid = db.crear_usuario(con, "x@ejemplo.cl")
    vieja, nueva = Cifrador(bytes(32)), Cifrador(bytes(range(32)))
    AlmacenTokens(con, vieja).guardar(uid, "1//secreto")
    assert incidentes.rotar_clave(con, vieja, nueva) == 1
    assert AlmacenTokens(con, nueva).obtener(uid) == "1//secreto"
    with pytest.raises(Exception):  # noqa: B017
        AlmacenTokens(con, vieja).obtener(uid)


def test_revocar_todos_y_cerrar_sesiones():
    con = db.conectar()
    for i in range(3):
        uid = db.crear_usuario(con, f"u{i}@ejemplo.cl")
        AlmacenTokens(con, Cifrador(bytes(32))).guardar(uid, f"1//t{i}")
    assert incidentes.revocar_todos(con, None) == 3
    assert con.execute("SELECT COUNT(*) FROM tokens").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM auditoria WHERE accion = 'tokens_revocados'").fetchone()[0] == 1
