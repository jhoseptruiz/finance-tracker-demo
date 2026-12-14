"""Fase 5: clase, titularidad, Terceros, reglas por comercio, presupuesto, correcciones e importación."""

from decimal import Decimal

import pytest

from finanzas import clasificacion, db, importar_notion, presupuesto
from finanzas.lector.procesador import Procesador
from tests.test_api import H, _login, entorno  # noqa: F401  (fixture reutilizada)

CTA_TERCERO = "00-009-99999-01"  # datos-personales: permitido (ficticio)
CTA_TERCERO_ID = "999999901"  # datos-personales: permitido (ficticio)
CTA_MAMA = "00-001-11111-11"  # datos-personales: permitido (ficticio)
CTA_MAMA_ID = "11111111"  # datos-personales: permitido (ficticio)
CTA_RUT = "000012345044"  # datos-personales: permitido (ficticio)
CTA_RUT_ID = "12345044"  # datos-personales: permitido (ficticio)


POR = {"Necesidades": 70, "Entretencion": 15, "Ahorro": 15}


def _mov(con, dueno, mid, tipo, monto, contraparte="", fecha="2026-10-05 12:00", **extra):
    cols = {
        "id": mid,
        "dueno_id": dueno,
        "huella": extra.pop("huella", "h"),
        "tipo": tipo,
        "monto": monto,
        "moneda": extra.pop("moneda", "CLP"),
        "fecha": fecha,
        "contraparte": contraparte,
        "cuenta_origen": extra.pop("cuenta_origen", ""),
        "cuenta_destino": extra.pop("cuenta_destino", ""),
        "via": "IA",
        "estado": extra.pop("estado", "registrado"),
        "creado": db.ahora(),
        **extra,
    }
    con.execute(
        f"INSERT INTO movimientos ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        tuple(cols.values()),
    )


@pytest.fixture
def base():
    con = db.conectar()
    return con, db.crear_usuario(con, "yo@ejemplo.cl", "Yo", "admin")


# ---------------------------------------------------------------- claves de comercio
@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("TELEFONICA DEL SUR S.A", "TELEFONICA DEL SU"),  # un formato corta a 17 caracteres
        ("MERPAGO*MERCADOLIBRE", "MERPAGO*MERCADOLI"),
        ("J671 JUMBO TREBOL", "jumbo trebol"),  # número de local adelante
    ],
)
def test_misma_clave_de_comercio(a, b):
    assert clasificacion.clave_comercio(a) == clasificacion.clave_comercio(b)


def test_regla_por_marca_solo_si_las_sucursales_coinciden(base):
    con, yo = base
    clasificacion.aprender(con, yo, "SODIMAC EL TREBOL", "Necesidades")
    assert clasificacion.regla_para(con, yo, "SODIMAC MALL PLAZA TRE")["clase"] == "Necesidades"
    clasificacion.aprender(con, yo, "SODIMAC HOMECENTER", "Entretencion")
    assert clasificacion.regla_para(con, yo, "SODIMAC MALL PLAZA TRE") is None  # contradicen: se pregunta


# ---------------------------------------------------------------- clasificar y aprender
def test_clasificar_aprende_y_aplica_al_resto_sin_pisar_lo_manual(base):
    con, yo = base
    _mov(con, yo, "a", "compra", "5000", "J671 JUMBO TREBOL")
    _mov(con, yo, "b", "compra", "7000", "JUMBO TREBOL")
    _mov(con, yo, "c", "compra", "9000", "J671 JUMBO TREBOL")
    clasificacion.clasificar(con, yo, "c", clase="Entretencion")  # a mano: no se toca después
    otros = clasificacion.clasificar(con, yo, "a", clase="Necesidades", titularidad="Compartido")
    assert otros == 1
    fila = {r["id"]: r for r in con.execute("SELECT * FROM movimientos")}
    assert (fila["b"]["clase"], fila["b"]["titularidad"], fila["b"]["clase_origen"]) == (
        "Necesidades",
        "Compartido",
        "regla",
    )
    assert fila["c"]["clase"] == "Entretencion"


def test_movimiento_nuevo_se_clasifica_solo(base):
    con, yo = base
    clasificacion.aprender(con, yo, "TWITCH", "Entretencion")
    _mov(con, yo, "t", "compra", "5750", "TWITCH")
    assert clasificacion.aplicar_regla(con, con.execute("SELECT * FROM movimientos WHERE id='t'").fetchone())
    assert con.execute("SELECT clase FROM movimientos WHERE id='t'").fetchone()[0] == "Entretencion"


def test_tipos_sin_clase(base):
    con, yo = base
    _mov(con, yo, "p", "pago_tarjeta", "90000")
    with pytest.raises(ValueError):
        clasificacion.clasificar(con, yo, "p", clase="Necesidades")


def test_ingreso_normal_no_deja_regla(base):
    con, yo = base
    _mov(con, yo, "r", "transferencia_recibida", "30000", "ALGUIEN")
    clasificacion.clasificar(con, yo, "r", clase="Necesidades")
    assert con.execute("SELECT COUNT(*) FROM reglas_comercio").fetchone()[0] == 0


def test_no_se_clasifica_lo_de_otra_persona(base):
    con, yo = base
    otra = db.crear_usuario(con, "otra@ejemplo.cl", "Otra")
    _mov(con, otra, "x", "compra", "1000", "JUMBO")
    with pytest.raises(LookupError):
        clasificacion.clasificar(con, yo, "x", clase="Necesidades")


# ---------------------------------------------------------------- presupuesto y Terceros
def test_presupuesto_con_las_reglas_del_tracker(base):
    con, yo = base
    _mov(con, yo, "i", "transferencia_recibida", "100000", "SUELDO")
    _mov(con, yo, "dev", "transferencia_recibida", "20000", "PRIMA", clase="Terceros", persona="Prima")
    _mov(con, yo, "n", "compra", "10000", "JUMBO", clase="Necesidades", titularidad="Compartido")  # cuenta 5.000
    _mov(con, yo, "e", "compra", "3000", "TWITCH", clase="Entretencion")
    _mov(con, yo, "t", "compra", "50000", "CELULAR", clase="Terceros", persona="Prima")
    _mov(con, yo, "s", "compra", "1000", "KIOSCO")  # sin clase
    _mov(con, yo, "u", "compra", "10.20", "CLOUDFLARE", moneda="USD")
    _mov(con, yo, "o", "compra", "999", "OTRO MES", fecha="2026-09-30 23:59")
    r = presupuesto.resumen_mes(con, yo, "2026-10", POR)
    assert r["ingresos"] == "100000"  # la devolución de Terceros no es ingreso
    assert r["clases"]["Necesidades"] == {"asignado": "70000", "gastado": "5000", "disponible": "65000"}
    assert r["clases"]["Entretencion"]["disponible"] == "12000"
    assert r["clases"]["Ahorro"]["asignado"] == "15000"
    assert r["sin_clasificar"] == {"monto": "1000", "cantidad": 1}
    assert r["terceros"] == {"comprado": "50000", "devuelto": "20000"}
    # (100.000 − 15 % de Ahorro) − (5.000 + 3.000 + 1.000)
    assert r["balance_discrecional"] == "76000"
    assert r["gastos_usd_sin_convertir"] == 1
    deben = presupuesto.me_deben(con, yo, "2026-10")
    assert len(deben) == 1
    assert {k: deben[0][k] for k in ("persona", "prestado", "devuelto", "por_vencer", "debe")} == {
        "persona": "Prima",
        "prestado": "50000",
        "devuelto": "20000",
        "por_vencer": "0",
        "debe": "30000",
    }


CREDITO = "enviodigital@banco | compra con tarjeta de crédito"


def test_credito_en_cuotas_como_notion(base):
    """MercadoLibre $329.990 en 6 cuotas comprado el 5/10: $54.998 por mes desde la factura siguiente."""
    con, yo = base
    _mov(
        con,
        yo,
        "ml",
        "compra",
        "329990",
        "MERPAGO*MERCADOLIBRE",
        fecha="2026-10-05 10:00",
        huella=CREDITO,
        cuotas=6,
        clase="Terceros",
        persona="Mamá",
    )
    _mov(con, yo, "deb", "compra", "5000", "JUMBO", fecha="2026-10-05 10:00", clase="Necesidades")  # débito
    _mov(con, yo, "tc1", "compra", "10990", "APPLE", fecha="2026-10-26 10:00", huella=CREDITO, clase="Necesidades")
    m = con.execute("SELECT * FROM movimientos WHERE id='ml'").fetchone()
    partes = presupuesto.imputaciones(m, dia_cierre=25)
    assert [p[0] for p in partes] == ["2026-11", "2026-12", "2027-01", "2027-02", "2027-03", "2027-04"]
    assert sum(p[1] for p in partes) == Decimal(329990) and partes[0][1] == Decimal(54998)
    octubre = presupuesto.resumen_mes(con, yo, "2026-10", POR, 25)
    noviembre = presupuesto.resumen_mes(con, yo, "2026-11", POR, 25)
    assert octubre["terceros"]["comprado"] == "0" and noviembre["terceros"]["comprado"] == "54998"
    assert octubre["clases"]["Necesidades"]["gastado"] == "5000"  # débito: el día de la compra
    assert noviembre["clases"]["Necesidades"]["gastado"] == "10990"  # crédito después del cierre: factura siguiente
    deben = presupuesto.me_deben(con, yo, "2026-12", 25)
    assert deben[0]["debe"] == "109996" and deben[0]["por_vencer"] == "219994"


def test_cuotas_solo_en_credito(base):
    con, yo = base
    _mov(con, yo, "deb", "compra", "5000", "JUMBO")
    with pytest.raises(ValueError):
        clasificacion.clasificar(con, yo, "deb", clase="Necesidades", cuotas=3)
    _mov(con, yo, "tc", "compra", "30000", "SODIMAC", huella=CREDITO)
    clasificacion.clasificar(con, yo, "tc", clase="Necesidades", cuotas=3)
    assert con.execute("SELECT cuotas FROM movimientos WHERE id='tc'").fetchone()[0] == 3


def test_destinatario_terceros_deja_regla_y_se_puede_corregir(base):
    con, yo = base
    p = Procesador(con, ia=None)
    _mov(con, yo, "tef", "transferencia_enviada", "2000", "acsa", cuenta_destino=CTA_TERCERO)
    p._bandeja(yo, "destinatario", CTA_TERCERO_ID, {"contraparte": "acsa", "cuenta": CTA_TERCERO})
    item = con.execute("SELECT id FROM bandeja").fetchone()["id"]
    p.responder(item, "terceros", yo)
    m = con.execute("SELECT clase, persona FROM movimientos WHERE id='tef'").fetchone()
    assert (m["clase"], m["persona"]) == ("Terceros", "acsa")
    p.cambiar_destinatario(item, "familiar", yo)  # me equivoqué: era gasto
    m = con.execute("SELECT clase, persona FROM movimientos WHERE id='tef'").fetchone()
    assert (m["clase"], m["persona"]) == (None, None)
    assert con.execute("SELECT respuesta FROM bandeja WHERE id = ?", (item,)).fetchone()[0] == "familiar"


def test_respuestas_viejas_de_terceros_se_vuelven_reglas(base):
    con, yo = base
    con.execute(
        "INSERT INTO bandeja (dueno_id, clase, clave, datos, respuesta, creado, resuelto)"
        " VALUES (?, 'destinatario', '1', '{\"contraparte\": \"acsa\"}', 'terceros', 'x', 'x')",
        (yo,),
    )
    _mov(con, yo, "t", "transferencia_enviada", "2000", "acsa")
    assert clasificacion.reglas_desde_bandeja(con, yo) == 1
    clasificacion.aplicar_a_todos(con, yo)
    assert tuple(con.execute("SELECT clase, persona FROM movimientos").fetchone()) == ("Terceros", "acsa")


def test_quitar_cuenta_propia_mal_marcada(base):
    """El caso real del 19/11: la cuenta de un familiar marcada como propia escondía gastos."""
    con, yo = base
    p = Procesador(con, ia=None)
    con.execute(
        "INSERT INTO formatos (huella, tipo_confirmado, creado) VALUES ('tef', 'transferencia_enviada', ?)",
        (db.ahora(),),
    )
    _mov(con, yo, "m", "transferencia_enviada", "10000", "Mamá", huella="tef", cuenta_destino=CTA_MAMA)
    p._bandeja(yo, "destinatario", CTA_MAMA_ID, {"contraparte": "Mamá", "cuenta": CTA_MAMA})
    item = con.execute("SELECT id FROM bandeja").fetchone()["id"]
    p.responder(item, "propia", yo)
    assert con.execute("SELECT tipo FROM movimientos WHERE id='m'").fetchone()[0] == "transferencia_propia"
    p.cambiar_destinatario(item, "familiar", yo)
    assert con.execute("SELECT tipo FROM movimientos WHERE id='m'").fetchone()[0] == "transferencia_enviada"
    assert con.execute("SELECT COUNT(*) FROM cuentas").fetchone()[0] == 0


def test_agregar_cuenta_propia_convierte_ingresos_falsos(base):
    """El otro caso real: plata movida desde la CuentaRUT contaba como ingreso."""
    con, yo = base
    con.execute(
        "INSERT INTO formatos (huella, tipo_confirmado, creado) VALUES ('be', 'transferencia_recibida', ?)",
        (db.ahora(),),
    )
    _mov(con, yo, "r", "transferencia_recibida", "88000", "Yo mismo", huella="be", cuenta_origen=CTA_RUT)
    Procesador(con, ia=None).agregar_cuenta(yo, CTA_RUT_ID, "CuentaRUT")
    assert con.execute("SELECT tipo FROM movimientos WHERE id='r'").fetchone()[0] == "transferencia_propia"


def test_cambiar_formato_solo_admin(base):
    con, yo = base
    fam = db.crear_usuario(con, "fam@ejemplo.cl", "Fam")
    con.execute("INSERT INTO formatos (huella, tipo_confirmado, creado) VALUES ('f', 'pago_tarjeta', ?)", (db.ahora(),))
    _mov(con, yo, "k", "pago_tarjeta", "11672", "PAGO ONLINE KUSHKI", huella="f")
    p = Procesador(con, ia=None)
    with pytest.raises(PermissionError):
        p.cambiar_formato("f", "compra", fam)
    p.cambiar_formato("f", "compra", yo)
    assert con.execute("SELECT tipo FROM movimientos WHERE id='k'").fetchone()[0] == "compra"


# ---------------------------------------------------------------- API
def test_api_clasificar_y_presupuesto(entorno):  # noqa: F811
    cliente, con, google, u = entorno
    _login(cliente, con, google)
    _mov(con, u["ana"], "x1", "compra", "4000", "JUMBO", fecha="2026-10-01 10:00")
    _mov(con, u["ana"], "x2", "compra", "6000", "JUMBO", fecha="2026-10-02 10:00")
    r = cliente.post("/api/movimientos/x1/clasificar", json={"clase": "Necesidades", "uuid": "clas-0001"}, headers=H)
    assert r.json() == {"ok": True, "otros": 1}
    movs = cliente.get("/api/movimientos?mes=2026-10").json()
    assert {m["clase"] for m in movs} == {"Necesidades"}
    ini = cliente.get("/api/inicio?mes=2026-10").json()
    assert ini["presupuesto"]["clases"]["Necesidades"]["gastado"] == "10000"
    assert (
        cliente.post(
            "/api/movimientos/x1/clasificar", json={"clase": "Inventada", "uuid": "clas-0002"}, headers=H
        ).status_code
        == 422
    )


def test_api_no_toca_movimientos_ajenos(entorno):  # noqa: F811
    cliente, con, google, u = entorno
    _mov(con, u["beto"], "b1", "compra", "4000", "JUMBO")
    _login(cliente, con, google)  # Ana
    r = cliente.post("/api/movimientos/b1/clasificar", json={"clase": "Necesidades", "uuid": "clas-ajena"}, headers=H)
    assert r.status_code == 404
    assert cliente.get("/api/terceros").json() == []
    con.execute("INSERT INTO cuentas (dueno_id, numero, origen) VALUES (?, '99998888', 'manual')", (u["beto"],))
    cuenta_beto = con.execute("SELECT id FROM cuentas").fetchone()["id"]
    assert cliente.get("/api/yo/cuentas").json() == []
    r = cliente.post(f"/api/yo/cuentas/{cuenta_beto}/quitar", json={"uuid": "quitar-ajena"}, headers=H)
    assert r.status_code == 404
    assert (
        cliente.post(
            "/api/admin/formatos", json={"huella": "h", "tipo": "compra", "uuid": "fmt-ajeno"}, headers=H
        ).status_code
        == 403
    )


def test_api_anotar_a_mano_y_borrar(entorno):  # noqa: F811
    cliente, con, google, u = entorno
    _login(cliente, con, google)
    cuerpo = {"tipo": "ingreso", "monto": "70000", "descripcion": "Mesada", "fecha": "2026-10-28", "uuid": "anota-001"}
    r = cliente.post("/api/movimientos", json=cuerpo, headers=H)
    assert r.status_code == 200
    cliente.post("/api/movimientos", json=cuerpo, headers=H)  # reintento sin conexión: no duplica
    assert con.execute("SELECT COUNT(*) FROM movimientos WHERE via='manual'").fetchone()[0] == 1
    ini = cliente.get("/api/inicio?mes=2026-10").json()
    assert ini["presupuesto"]["ingresos"] == "70000"
    gasto = {
        "tipo": "gasto",
        "monto": "4948",
        "descripcion": "Comisión",
        "fecha": "2026-10-31",
        "clase": "Necesidades",
        "uuid": "anota-002",
    }
    assert cliente.post("/api/movimientos", json=gasto, headers=H).status_code == 200
    assert cliente.get("/api/inicio?mes=2026-10").json()["presupuesto"]["clases"]["Necesidades"]["gastado"] == "4948"
    malo = {**cuerpo, "clase": "Necesidades", "uuid": "anota-003"}
    assert cliente.post("/api/movimientos", json=malo, headers=H).status_code == 422
    mov_id = r.json()["id"]
    assert cliente.post(f"/api/movimientos/{mov_id}/borrar", json={"uuid": "borra-001"}, headers=H).json() == {
        "ok": True
    }
    _mov(con, u["ana"], "de-correo", "compra", "1000", "JUMBO")
    r = cliente.post("/api/movimientos/de-correo/borrar", json={"uuid": "borra-002"}, headers=H)
    assert r.status_code == 404  # lo que vino de un correo no se borra


def test_api_cuentas_propias(entorno):  # noqa: F811
    cliente, con, google, _ = entorno
    _login(cliente, con, google)
    assert cliente.post(
        "/api/yo/cuentas", json={"numero": CTA_RUT, "etiqueta": "CuentaRUT", "uuid": "cta-00001"}, headers=H
    ).json() == {"ok": True}
    cuentas = cliente.get("/api/yo/cuentas").json()
    assert cuentas[0]["ultimos"] == "5044" and cuentas[0]["etiqueta"] == "CuentaRUT"
    assert "numero" not in cuentas[0]  # la app solo muestra los últimos dígitos
    cliente.post(f"/api/yo/cuentas/{cuentas[0]['id']}/quitar", json={"uuid": "cta-00002"}, headers=H)
    assert cliente.get("/api/yo/cuentas").json() == []


# ---------------------------------------------------------------- importar de Notion
CSV = """Name,Amount,Clase de Gasto,Date,Notes,Payment Method,Receipt,Revisado,Titularidad,Type
J671 JUMBO TREBOL,"$5.000",Necesidades,"October 5, 2026 12:00 PM",,Banco Edwards Débito,,No,Individual,Expense
TWITCH,5750,Entretencion,2026-10-07,,,,No,Individual,Expense
Sueldo Necesidades,"$70.000",Necesidades,"October 1, 2026",,,,No,,Income
Sueldo Entretencion,"$15.000",Entretencion,"October 1, 2026",,,,No,,Income
Sueldo Ahorro,"$15.000",Ahorro,"October 1, 2026",,,,No,,
Celular prima,"$50.000",Terceros,"October 3, 2026",cuota 1,,,No,Familia,Expense
"""


def test_importar_notion(base, tmp_path):
    con, yo = base
    ruta = tmp_path / "t.csv"
    ruta.write_text(CSV, encoding="utf-8")
    filas = importar_notion.leer_csv(ruta)
    assert len(filas) == 6 and filas[0]["monto"] == Decimal(5000)
    assert importar_notion.balance_notion(filas) == {"2026-10": Decimal(85000 - 5000 - 5750)}
    _mov(con, yo, "j", "compra", "5000", "JUMBO TREBOL", fecha="2026-10-05 12:03")
    _mov(con, yo, "t", "compra", "9990", "TWITCH", fecha="2026-11-07 10:00")  # no calza: se clasifica por regla
    _mov(con, yo, "cel", "compra", "50000", "TIENDA", fecha="2026-10-03 18:00")
    r = importar_notion.importar(con, yo, filas)
    assert r["calzados"] == 2 and r["reglas"] >= 2
    fila = {m["id"]: m for m in con.execute("SELECT * FROM movimientos")}
    assert (fila["j"]["clase"], fila["j"]["clase_origen"]) == ("Necesidades", "notion")
    assert fila["t"]["clase"] == "Entretencion" and fila["t"]["clase_origen"] == "regla"
    assert (fila["cel"]["clase"], fila["cel"]["titularidad"], fila["cel"]["nota"]) == ("Terceros", "Familia", "cuota 1")


def test_csv_de_notion_en_espanol(tmp_path):
    """Formato real de la exportación: fechas en español y montos '13.670 CLP' (con espacio duro)."""
    ruta = tmp_path / "t.csv"
    ruta.write_text(
        "\ufeffName,Amount,Balance,Clase de Gasto,Date,Notes,Payment Method,Receipt,Revisado,Titularidad,Type\n"
        "PAYU *UBER EATS SANTIAGO CL,13.670\u00a0CLP,-13.670\u00a0CLP,Necesidades,31 de mayo de 2026,,,,Yes,"
        "Individual,Expense\n"
        "Sueldo,90000\u00a0CLP,90000\u00a0CLP,Necesidades,1 de junio de 2026 18:24 ,,,,No,,Income\n",
        encoding="utf-8",
    )
    filas = importar_notion.leer_csv(ruta)
    assert [(f["monto"], f["fecha"].isoformat()) for f in filas] == [
        (Decimal(13670), "2026-05-31T00:00:00"),
        (Decimal(90000), "2026-06-01T18:24:00"),
    ]


def test_historial_titularidad_mas_reciente_y_clase_contradictoria(base):
    con, yo = base
    filas = [
        ("APPLE.COM/BILL", "Necesidades", "Individual"),
        ("APPLE.COM/BILL", "Necesidades", "Compartido"),
        ("MERPAGO*MERCADOLI", "Entretencion", "Individual"),
        ("MERPAGO*MERCADOLIBRE", "Terceros", "Familia"),
    ]
    assert clasificacion.aprender_de_historial(con, yo, filas) == 1
    r = clasificacion.regla_para(con, yo, "APPLE.COM/BILL")
    assert (r["clase"], r["titularidad"]) == ("Necesidades", "Compartido")
    assert clasificacion.regla_para(con, yo, "MERPAGO*MERCADOLIBRE") is None  # clases distintas: se pregunta


def test_importar_notion_no_pisa_lo_manual(base, tmp_path):
    con, yo = base
    ruta = tmp_path / "t.csv"
    ruta.write_text(CSV, encoding="utf-8")
    _mov(con, yo, "j", "compra", "5000", "JUMBO TREBOL", fecha="2026-10-05 12:03")
    clasificacion.clasificar(con, yo, "j", clase="Entretencion")
    importar_notion.importar(con, yo, importar_notion.leer_csv(ruta))
    assert con.execute("SELECT clase FROM movimientos WHERE id='j'").fetchone()[0] == "Entretencion"
    regla = con.execute("SELECT origen FROM reglas_comercio WHERE clave = 'JUMBO TREBOL'").fetchone()
    assert regla["origen"] == "manual"


def test_exportar_incluye_clase(base):
    from finanzas import privacidad

    con, yo = base
    _mov(con, yo, "j", "compra", "5000", "JUMBO", clase="Necesidades")
    assert "Necesidades" in privacidad.exportar_csv(con, yo)


def test_borrar_todo_borra_reglas(base):
    from finanzas import privacidad

    con, _ = base
    fam = db.crear_usuario(con, "fam@ejemplo.cl", "Fam")
    clasificacion.aprender(con, fam, "JUMBO", "Necesidades")
    privacidad.borrar_todo(con, fam)
    assert con.execute("SELECT COUNT(*) FROM reglas_comercio").fetchone()[0] == 0


def test_migracion_sobre_base_existente(tmp_path):
    """La base de producción ya está en la versión 4: la 5 se aplica sin perder nada."""
    ruta = tmp_path / "v4.sqlite3"
    import sqlite3

    c = sqlite3.connect(ruta)
    for i, sql in enumerate(db.MIGRACIONES[:4], start=1):
        c.executescript(f"BEGIN; {sql}; PRAGMA user_version = {i}; COMMIT;")
    c.execute("INSERT INTO usuarios (email, creado) VALUES ('a@b.cl', 'x')")
    c.execute(
        "INSERT INTO movimientos (id, dueno_id, huella, via, estado, creado)"
        " VALUES ('m', 1, 'h', 'IA', 'registrado', 'x')"
    )
    c.commit()
    c.close()
    con = db.conectar(ruta)
    assert con.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRACIONES)
    assert tuple(con.execute("SELECT revisado, clase FROM movimientos").fetchone()) == (0, None)
