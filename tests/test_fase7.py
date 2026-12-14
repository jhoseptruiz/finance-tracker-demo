"""Fase 7: Por cobrar — préstamos con interés, trabajos, ingresos repartidos entre personas y planes."""

from datetime import date, timedelta
from decimal import Decimal

from finanzas import db, presupuesto
from tests.test_api import H, _login, entorno  # noqa: F401  (fixture reutilizada)
from tests.test_fase5 import POR, _mov, base  # noqa: F401


def _cargo(con, dueno, persona, tipo, monto, fecha="2026-10-05", cuotas=1, tasa="0", mov_id=None, concepto="x"):
    con.execute(
        "INSERT INTO cargos (dueno_id, persona, tipo, concepto, monto, fecha, cuotas, tasa, mov_id, creado)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (dueno, persona, tipo, concepto, monto, fecha, cuotas, tasa, mov_id, db.ahora()),
    )


def _de(deben, persona):
    return next(p for p in deben if p["persona"] == persona)


def test_cuotas_de_un_cargo_sin_y_con_interes():
    simple = {"monto": "30000", "fecha": "2026-10-05", "cuotas": 1, "tasa": "0"}
    assert presupuesto.cuotas_cargo(simple) == [("2026-10", Decimal(30000))]
    tres = presupuesto.cuotas_cargo({**simple, "monto": "100000", "cuotas": 3})
    assert [m for m, _ in tres] == ["2026-11", "2026-12", "2027-01"]
    assert sum(x for _, x in tres) == Decimal(100000)
    # 400.000 en 4 cuotas al 2 % mensual: cuota fija de 105.050 (sistema francés)
    con_interes = presupuesto.cuotas_cargo({**simple, "monto": "400000", "cuotas": 4, "tasa": "2"})
    assert [x for _, x in con_interes] == [Decimal(105050)] * 4


def test_prestamo_ligado_a_la_transferencia_cuenta_una_sola_vez(base):  # noqa: F811
    con, yo = base
    _mov(con, yo, "t", "transferencia_enviada", "400000", "ANA PEREZ", clase="Terceros", persona="Ana")
    _cargo(con, yo, "Ana", "prestamo", "400000", cuotas=4, tasa="2", mov_id="t")
    ana = _de(presupuesto.me_deben(con, yo, "2026-11"), "Ana")
    assert ana["prestado"] == "105050"  # vence la primera cuota en noviembre, no los 400.000 de la transferencia
    assert ana["por_vencer"] == "315150"
    assert ana["debe"] == "105050"


def test_ingreso_repartido_entre_personas_y_plata_de_paso(base):  # noqa: F811
    """Ana paga 39.000: 31.000 de lo suyo y 8.000 que eran para Bea (que luego le transfieres a Bea)."""
    con, yo = base
    _mov(con, yo, "c1", "compra", "20000", "AGRO", clase="Terceros", persona="Ana")
    _mov(con, yo, "c2", "compra", "11000", "KIOSKO", clase="Terceros", persona="ana ")  # mismo nombre, otra forma
    _mov(con, yo, "i", "transferencia_recibida", "39000", "ANA PEREZ")
    _mov(con, yo, "b", "transferencia_enviada", "8000", "BEA", clase="Terceros", persona="Bea")
    sugeridas = presupuesto.sugerencias_abono(con, yo, presupuesto.me_deben(con, yo, "2026-10"))
    assert sugeridas == []  # el ingreso es de 2026-10, fuera de los últimos 60 días de hoy
    for persona, monto in (("Ana", "31000"), ("Bea", "8000")):
        con.execute(
            "INSERT INTO abonos (dueno_id, mov_id, persona, tipo, monto, creado)"
            " VALUES (?, 'i', ?, 'devolucion', ?, ?)",
            (yo, persona, monto, db.ahora()),
        )
    deben = presupuesto.me_deben(con, yo, "2026-10")
    assert _de(deben, "Ana")["debe"] == "0"
    assert _de(deben, "Bea")["debe"] == "0"  # te pasaron 8.000 para ella y se los diste
    r = presupuesto.resumen_mes(con, yo, "2026-10", POR)
    assert r["ingresos"] == "0"  # nada de eso es ingreso tuyo
    assert r["terceros"] == {"comprado": "39000", "devuelto": "39000"}


def test_trabajo_cobrado_es_ingreso_y_se_divide(base):  # noqa: F811
    con, yo = base
    _cargo(con, yo, "Ciro", "trabajo", "34000", concepto="Clase 2 h")
    _mov(con, yo, "i", "transferencia_recibida", "34000", "CIRO")
    assert _de(presupuesto.me_deben(con, yo, "2026-10"), "Ciro")["debe"] == "34000"
    con.execute(
        "INSERT INTO abonos (dueno_id, mov_id, persona, tipo, monto, creado) VALUES (?, 'i', 'Ciro', 'trabajo', ?, ?)",
        (yo, "34000", db.ahora()),
    )
    assert _de(presupuesto.me_deben(con, yo, "2026-10"), "Ciro")["debe"] == "0"
    r = presupuesto.resumen_mes(con, yo, "2026-10", POR)
    assert r["ingresos"] == "34000"
    assert r["clases"]["Ahorro"]["asignado"] == "5100"  # 15 %


def test_sugiere_abono_por_el_nombre_del_remitente(base):  # noqa: F811
    con, yo = base
    hoy = date.today().isoformat()
    _mov(con, yo, "c", "compra", "10000", "AGRO", clase="Terceros", persona="Ana", fecha=f"{hoy} 10:00")
    _mov(con, yo, "i", "transferencia_recibida", "10000", "ANA MARIA PEREZ", fecha=f"{hoy} 11:00")
    _mov(con, yo, "x", "transferencia_recibida", "5000", "OTRA PERSONA", fecha=f"{hoy} 11:00")
    _mov(con, yo, "y", "transferencia_recibida", "5000", "TAMARA ANA MORALES", fecha=f"{hoy} 11:00")
    viejo = (date.today() - timedelta(days=90)).isoformat()
    _mov(con, yo, "v", "transferencia_recibida", "5000", "ANA PEREZ", fecha=f"{viejo} 11:00")
    deben = presupuesto.me_deben(con, yo, hoy[:7])
    assert [s["mov_id"] for s in presupuesto.sugerencias_abono(con, yo, deben)] == ["i"]


def test_api_cargo_reparto_y_plan(entorno):  # noqa: F811
    cliente, con, google, u = entorno
    _login(cliente, con, google)
    _mov(con, u["ana"], "t", "transferencia_enviada", "100000", "PRIMO")
    _mov(con, u["ana"], "i", "transferencia_recibida", "60000", "PRIMO")
    cargo = {"persona": "Primo", "tipo": "prestamo", "concepto": "Préstamo", "monto": "100000", "fecha": "2026-10-05"}
    for uuid in ("cargo-0001", "cargo-0001"):  # reintento: no duplica
        r = cliente.post("/api/cargos", json={**cargo, "mov_id": "t", "uuid": uuid}, headers=H)
        assert r.status_code == 200
    assert con.execute("SELECT COUNT(*) FROM cargos").fetchone()[0] == 1
    assert con.execute("SELECT clase, persona FROM movimientos WHERE id = 't'").fetchone()[:] == ("Terceros", "Primo")

    malo = {"partes": [{"persona": "Primo", "monto": "70000"}], "uuid": "rep-0001"}
    assert cliente.post("/api/movimientos/i/abonos", json=malo, headers=H).status_code == 422
    bueno = {"partes": [{"persona": "Primo", "monto": "60000"}], "uuid": "rep-0002"}
    assert cliente.post("/api/movimientos/i/abonos", json=bueno, headers=H).status_code == 200
    assert cliente.post("/api/movimientos/t/abonos", json={**bueno, "uuid": "rep-0003"}, headers=H).status_code == 422

    plan = {"persona": "Primo", "concepto": "Cuota", "tipo": "cobro", "monto": "10000", "dia": 5, "desde": "2026-11"}
    assert (
        cliente.post("/api/planes", json={**plan, "hasta": "2027-04", "uuid": "plan-0001"}, headers=H).status_code
        == 200
    )
    assert (
        cliente.post("/api/planes", json={**plan, "hasta": "2026-01", "uuid": "plan-0002"}, headers=H).status_code
        == 422
    )

    datos = cliente.get("/api/por-cobrar?mes=2026-10").json()
    primo = datos["personas"][0]
    assert (primo["persona"], primo["debe"]) == ("Primo", "40000")
    assert datos["planes"][0]["hasta"] == "2027-04" and "dueno_id" not in datos["planes"][0]
    movs = {m["id"]: m for m in cliente.get("/api/movimientos?mes=2026-10").json()}
    assert movs["i"]["abonos"] == [{"persona": "Primo", "monto": "60000", "tipo": "devolucion"}]

    cargo_id = con.execute("SELECT id FROM cargos").fetchone()[0]
    assert cliente.post(f"/api/cargos/{cargo_id}/borrar", json={"uuid": "borra-001"}, headers=H).status_code == 200
    assert con.execute("SELECT COUNT(*) FROM cargos").fetchone()[0] == 0


def test_api_por_cobrar_no_cruza_usuarios(entorno):  # noqa: F811
    cliente, con, google, u = entorno
    _mov(con, u["beto"], "bt", "transferencia_enviada", "5000", "X")
    _mov(con, u["beto"], "bi", "transferencia_recibida", "5000", "X")
    _cargo(con, u["beto"], "Secreto", "prestamo", "999")
    con.execute(
        "INSERT INTO planes (dueno_id, concepto, tipo, monto, frecuencia, dia, desde, creado)"
        " VALUES (?, 'x', 'pago', '1', 'mensual', 1, '2026-10', 'x')",
        (u["beto"],),
    )
    _login(cliente, con, google)  # Ana
    cargo = {"persona": "P", "tipo": "otro", "concepto": "c", "monto": "1", "fecha": "2026-10-05"}
    assert (
        cliente.post("/api/cargos", json={**cargo, "mov_id": "bt", "uuid": "idor-0001"}, headers=H).status_code == 404
    )
    rep = {"partes": [{"persona": "P", "monto": "1"}], "uuid": "idor-0002"}
    assert cliente.post("/api/movimientos/bi/abonos", json=rep, headers=H).status_code == 404
    cargo_beto = con.execute("SELECT id FROM cargos").fetchone()[0]
    assert cliente.post(f"/api/cargos/{cargo_beto}/borrar", json={"uuid": "idor-0003"}, headers=H).status_code == 404
    plan_beto = con.execute("SELECT id FROM planes").fetchone()[0]
    assert cliente.post(f"/api/planes/{plan_beto}/borrar", json={"uuid": "idor-0004"}, headers=H).status_code == 404
    assert cliente.get("/api/por-cobrar").json() == {"personas": [], "sugerencias": [], "planes": []}
    assert con.execute("SELECT COUNT(*) FROM abonos").fetchone()[0] == 0


def test_exportar_incluye_lo_que_te_deben(base):  # noqa: F811
    from finanzas import privacidad

    con, yo = base
    _cargo(con, yo, "Ana", "prestamo", "400000", cuotas=4, tasa="2", concepto="Préstamo")
    con.execute(
        "INSERT INTO planes (dueno_id, persona, concepto, tipo, monto, frecuencia, dia, desde, creado)"
        " VALUES (?, 'Ana', 'Cuota', 'cobro', '10000', 'mensual', 5, '2026-11', 'x')",
        (yo,),
    )
    csv = privacidad.exportar_csv(con, yo)
    assert "cargo,2026-10-05,prestamo,400000,CLP,Préstamo,4 cuotas al 2% mensual" in csv
    assert "plan,2026-11,cobro,10000,CLP,Cuota,mensual día 5 hasta sin fin" in csv
