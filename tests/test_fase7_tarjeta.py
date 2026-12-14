"""Fase 7.3: factura de la tarjeta leída del PDF del estado de cuenta (datos anonimizados)."""

import json
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from finanzas import presupuesto
from finanzas.cripto import Cifrador
from finanzas.lector import factura
from tests.test_api import H, _login, entorno  # noqa: F401  (fixture reutilizada)
from tests.test_fase5 import _mov, base  # noqa: F401

TEXTO = (Path(__file__).parent / "fixtures" / "factura_tarjeta.txt").read_text()
DKIM = {"Authentication-Results": "mx.google.com; dkim=pass header.i=@bancoedwards.cl"}
CIFRADOR = Cifrador(bytes(32))


def _pdf(texto: str, clave: str) -> bytes:
    """PDF con clave cuyo texto es `texto`, una línea por renglón (como el del banco, pero inventado)."""
    w = PdfWriter()
    pagina = w.add_blank_page(612, 900)
    fuente = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Courier"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        }
    )
    recursos = {NameObject("/F1"): w._add_object(fuente)}
    pagina[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject(recursos)})
    renglones = (r.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for r in texto.splitlines())
    contenido = DecodedStreamObject()
    contenido.set_data(
        ("BT /F1 6 Tf 8 TL 10 890 Td " + " ".join(f"({r}) Tj T*" for r in renglones) + " ET").encode("cp1252")
    )
    pagina[NameObject("/Contents")] = w._add_object(contenido)
    w.encrypt(clave, algorithm="AES-128")
    salida = __import__("io").BytesIO()
    w.write(salida)
    return salida.getvalue()


class GmailFalso:
    def __init__(self, correos):
        self.correos, self.consultas = correos, 0

    def estados_de_cuenta(self, dueno_id, saltar):
        self.consultas += 1
        return [c for c in self.correos if c[0] not in saltar]


def test_interpreta_el_estado_de_cuenta():
    f = factura.interpretar(TEXTO)
    assert (f["tarjeta"], f["cierre"], f["pagar_hasta"], f["proximo_cierre"]) == (
        "2646",
        "2026-11-26",
        "2026-12-15",
        "2026-12-28",
    )
    assert (f["total"], f["minimo"], f["cupo_total"], f["cupo_usado"]) == ("120000", "9800", "400000", "410500")
    assert (f["usd"], f["cuotas_futuras"]) == ("12.30", "290500")
    assert f["vencimientos"] == [["Diciembre", "85000"], ["Enero", "55000"], ["Febrero", "55000"], ["Marzo", "55000"]]
    nacional = [linea for linea in f["lineas"] if linea["moneda"] == "CLP"]
    assert nacional[3] == {
        "fecha": "2026-09-10",
        "descripcion": "TIENDA HOGAR SUR",
        "monto": "90000",
        "cuota": 2,
        "cuotas": 3,
        "valor_cuota": "30000",
        "moneda": "CLP",
    }
    # lo facturado = período anterior (30.000) + todas las cuotas del mes, incluido el pago (−30.000)
    assert 30000 + sum(int(linea["valor_cuota"]) for linea in nacional) == 120000
    assert [linea["monto"] for linea in f["lineas"] if linea["moneda"] == "USD"] == ["-40.00", "12.30"]


def test_texto_que_no_es_estado_de_cuenta_falla():
    with pytest.raises(ValueError):
        factura.interpretar("Hola, este es otro PDF")


def test_pdf_con_clave():
    pdf = _pdf(TEXTO, "1234")
    assert factura.interpretar(factura.texto_de(pdf, "1234"))["total"] == "120000"
    with pytest.raises(ValueError):
        factura.texto_de(pdf, "9999")


def test_lector_guarda_la_factura_una_vez_y_respeta_dkim_y_clave(base):  # noqa: F811
    con, yo = base
    pdf = _pdf(TEXTO, "1234")
    gmail = GmailFalso(
        [("m1", "enviodigital@bancoedwards.cl", DKIM, pdf), ("falso", "enviodigital@bancoedwards.cl", {}, pdf)]
    )
    lector = factura.LectorFacturas(con, gmail, CIFRADOR)
    assert lector.revisar(yo, ahora=0) == 0 and gmail.consultas == 0  # sin clave no se busca nada

    factura.guardar_clave(con, CIFRADOR, yo, "1234")
    assert b"1234" not in con.execute("SELECT cifrado FROM tokens WHERE proveedor = 'pdf'").fetchone()[0]
    lector = factura.LectorFacturas(con, gmail, CIFRADOR)
    assert lector.revisar(yo, ahora=0) == 1  # el correo sin DKIM del banco no se guarda
    assert lector.revisar(yo, ahora=60) == 0 and gmail.consultas == 1  # una búsqueda por hora
    assert lector.revisar(yo, ahora=4000) == 0 and gmail.consultas == 2
    assert con.execute("SELECT COUNT(*) FROM facturas").fetchone()[0] == 1

    factura.guardar_clave(con, CIFRADOR, yo, "0000")  # clave equivocada: no rompe y no repite
    gmail.correos.append(("m2", "enviodigital@bancoedwards.cl", DKIM, _pdf(TEXTO, "1234")))
    assert lector.revisar(yo, ahora=8000) == 0
    assert con.execute("SELECT COUNT(*) FROM facturas").fetchone()[0] == 1


def test_resumen_de_la_tarjeta(base):  # noqa: F811
    con, yo = base
    assert presupuesto.tarjeta(con, yo) is None
    factura.guardar_clave(con, CIFRADOR, yo, "1234")
    gmail = GmailFalso([("m1", "enviodigital@bancoedwards.cl", DKIM, _pdf(TEXTO, "1234"))])
    factura.LectorFacturas(con, gmail, CIFRADOR).revisar(yo, ahora=0)
    credito = "enviodigital@bancoedwards.cl | compra con tarjeta de crédito"
    _mov(con, yo, "c1", "compra", "18000", "SUPER", "2026-11-20 13:00", huella=credito, clase="Terceros", persona="Ana")
    _mov(con, yo, "c2", "compra", "90000", "HOGAR", "2026-09-10 10:00", huella=credito, titularidad="Compartido")
    _mov(con, yo, "c3", "compra", "12000", "FARMACIA", "2026-11-12 09:00", huella=credito)
    _mov(con, yo, "p0", "pago_tarjeta", "30000", "", "2026-11-26 10:00")  # el día del cierre: ya está en la factura
    _mov(
        con, yo, "p1", "pago_tarjeta", "50000", "", "2026-12-01 10:00", huella="x | pago de tarjeta de crédito nacional"
    )
    pago_usd = "x | pago de tarjeta de crédito internacional"
    _mov(con, yo, "p2", "pago_tarjeta", "11000", "", "2026-12-01 10:01", huella=pago_usd)
    t = presupuesto.tarjeta(con, yo)
    assert (t["total"], t["pagado"], t["falta"]) == ("120000", "50000", "70000")
    assert (t["de_otros"], t["tuyo"]) == ("33000", "87000")  # 18.000 de Ana + la mitad de la cuota compartida
    assert (t["sobrecupo"], t["usd_pagado"], t["pagar_hasta"]) == ("10500", True, "2026-12-15")


def test_api_clave_pdf_y_factura_solo_del_dueno(entorno):  # noqa: F811
    cliente, con, google, u = entorno
    factura.guardar_clave(con, CIFRADOR, u["beto"], "1234")
    gmail = GmailFalso([("m1", "enviodigital@bancoedwards.cl", DKIM, _pdf(TEXTO, "1234"))])
    factura.LectorFacturas(con, gmail, CIFRADOR).revisar(u["beto"], ahora=0)
    _login(cliente, con, google)  # Ana
    assert cliente.get("/api/yo").json()["clave_pdf"] is False
    assert cliente.get("/api/inicio").json()["factura"] is None  # la de Beto no se ve
    malo = cliente.post("/api/yo/clave-pdf", json={"uuid": "pdf-00001", "clave": "con espacio"}, headers=H)
    assert malo.status_code == 422
    assert cliente.post("/api/yo/clave-pdf", json={"uuid": "pdf-00002", "clave": "5678"}, headers=H).status_code == 200
    assert cliente.get("/api/yo").json()["clave_pdf"] is True
    assert factura.obtener_clave(con, cliente.app.state.cifrador, u["ana"]) == "5678"
    assert json.loads(con.execute("SELECT detalle FROM auditoria ORDER BY id DESC").fetchone()[0]) == {
        "proveedor": "pdf"
    }
