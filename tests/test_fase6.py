"""Fase 6: Inicio visual — deudas de la tarjeta y ahorro que solo suma al confirmarse."""

from finanzas import db, presupuesto
from tests.test_api import H, _login, entorno  # noqa: F401  (fixture reutilizada)
from tests.test_fase5 import _mov


def test_deudas_factura_del_mes_cuotas_y_dolares():
    con = db.conectar()
    yo = db.crear_usuario(con, "yo@ejemplo.cl", "Yo", "admin")
    _mov(con, yo, "c1", "compra", "30000", fecha="2026-10-10 10:00", huella="crédito")  # factura de octubre
    _mov(con, yo, "c2", "compra", "90000", fecha="2026-10-10 10:00", huella="crédito", cuotas=3)  # nov, dic, ene
    _mov(con, yo, "c3", "compra", "50", fecha="2026-10-10 10:00", huella="crédito", moneda="USD")
    _mov(con, yo, "d1", "compra", "7000", fecha="2026-10-10 10:00")  # débito: no es deuda
    _mov(con, yo, "v", "compra", "1000", fecha="2026-09-10 10:00", huella="crédito")  # factura pasada
    d = presupuesto.deudas(con, yo, "2026-10")
    assert d == {"tarjeta": "30000", "cuotas": "90000", "usd": "50", "total": "120000"}
    assert presupuesto.deudas(con, yo, "2026-12")["cuotas"] == "30000"  # queda la cuota de enero


def test_ahorro_pendiente_hasta_confirmar_y_no_suma_dos_veces(entorno):  # noqa: F811
    cliente, con, google, u = entorno
    _login(cliente, con, google)
    _mov(con, u["ana"], "i1", "transferencia_recibida", "500000", fecha="2026-10-01 09:00")
    ahorro = cliente.get("/api/inicio?mes=2026-10").json()["ahorro"]
    assert ahorro == {"mes": "75000", "confirmado": False, "total": "0", "historial": []}

    for uuid in ("ahorro-0001", "ahorro-0001", "ahorro-0002"):  # reintento y doble toque
        r = cliente.post("/api/ahorro/confirmar", json={"mes": "2026-10", "uuid": uuid}, headers=H)
        assert r.status_code == 200
    ahorro = cliente.get("/api/inicio?mes=2026-10").json()["ahorro"]
    assert ahorro["confirmado"] is True
    assert ahorro["total"] == "75000"
    assert ahorro["historial"] == [{"mes": "2026-10", "total": "75000"}]


def test_ahorro_sin_ingresos_no_se_confirma_ni_toca_a_otros(entorno):  # noqa: F811
    cliente, con, google, u = entorno
    _mov(con, u["beto"], "b1", "transferencia_recibida", "500000", fecha="2026-10-01 09:00")
    _login(cliente, con, google)  # Ana, sin ingresos
    r = cliente.post("/api/ahorro/confirmar", json={"mes": "2026-10", "uuid": "ahorro-ana1"}, headers=H)
    assert r.status_code == 409
    assert con.execute("SELECT COUNT(*) FROM ahorros").fetchone()[0] == 0
    malo = cliente.post("/api/ahorro/confirmar", json={"mes": "2026-13", "uuid": "ahorro-ana2"}, headers=H)
    assert malo.status_code == 422
