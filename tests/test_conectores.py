import base64
import json
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from finanzas import db
from finanzas.conectores import gmail, notion
from finanzas.cripto import Cifrador

HTML = """<html><head><style>.x{color:red}</style></head><body>
<table><tr><td>Comprobante de Transferencia a terceros</td></tr>
<tr><td>Nº de Cuenta</td><td>11-111-11111-11</td></tr>  <!-- datos-personales: permitido (ficticio) -->
<tr><td>Monto</td><td>$3.000</td></tr></table>
<p>Si tienes dudas o consultas, llama.</p></body></html>"""


def _b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def test_html_a_texto_conserva_celdas():
    texto = gmail.html_a_texto(HTML)
    assert "| Monto | $3.000 |" in texto
    assert "color:red" not in texto


@pytest.fixture
def base():
    con = db.conectar()
    uid = db.crear_usuario(con, "ana@ejemplo.cl")
    return con, uid, gmail.AlmacenTokens(con, Cifrador(bytes(32)))


def test_token_guardado_cifrado(base):
    con, uid, tokens = base
    tokens.guardar(uid, "1//refresh-secreto")
    crudo = con.execute("SELECT cifrado FROM tokens").fetchone()["cifrado"]
    assert b"refresh-secreto" not in crudo
    assert tokens.obtener(uid) == "1//refresh-secreto"


def test_lectura_incremental_y_solo_bancos(base):
    con, uid, tokens = base
    tokens.guardar(uid, "1//r")
    consultas = []

    def api(req):
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "ya29.acceso"})
        if req.url.path.endswith("/messages"):
            consultas.append(req.url.params["q"])
            return httpx.Response(200, json={"messages": [{"id": "abc"}]})
        return httpx.Response(
            200,
            json={
                "internalDate": str(int(datetime(2026, 11, 2, 12, tzinfo=UTC).timestamp() * 1000)),
                "payload": {
                    "mimeType": "multipart/alternative",
                    "headers": [
                        {"name": "From", "value": "Banco <serviciodetransferencias@bancochile.cl>"},
                        {"name": "Subject", "value": "Transferencia a Terceros"},
                        {
                            "name": "Authentication-Results",
                            "value": "dkim=pass header.i=@bancochile.cl",
                        },
                    ],
                    "parts": [{"mimeType": "text/html", "body": {"data": _b64(HTML)}}],
                },
            },
        )

    cliente = gmail.ClienteGmail(
        gmail.CredencialesApp("id", "secreto"),
        tokens,
        httpx.Client(transport=httpx.MockTransport(api)),
    )
    correos = list(cliente.nuevos(uid))
    assert correos[0].remitente == "serviciodetransferencias@bancochile.cl"
    assert "| Monto | $3.000 |" in correos[0].cuerpo
    assert "from:(bancoedwards.cl" in consultas[0] and "-from:comercial" in consultas[0]
    list(cliente.nuevos(uid))
    assert consultas[1].endswith(f"after:{int(datetime(2026, 11, 2, 12, tzinfo=UTC).timestamp())}")


def test_estados_de_cuenta_bajan_solo_el_pdf(base):
    con, uid, tokens = base
    tokens.guardar(uid, "1//r")
    pdf = b"%PDF-1.7 falso"

    def api(req):
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "ya29.acceso"})
        if req.url.path.endswith("/messages"):
            assert "estado de cuenta tarjeta" in req.url.params["q"]
            return httpx.Response(200, json={"messages": [{"id": "visto"}, {"id": "nuevo"}]})
        if "/attachments/" in req.url.path:
            assert req.url.path.endswith("/messages/nuevo/attachments/adj-pdf")
            return httpx.Response(200, json={"data": base64.urlsafe_b64encode(pdf).decode().rstrip("=")})
        assert req.url.path.endswith("/messages/nuevo")
        cabeceras = [
            {"name": "From", "value": "Banco Edwards <enviodigital@bancoedwards.cl>"},
            {"name": "Authentication-Results", "value": "dkim=pass header.i=@bancoedwards.cl"},
        ]
        partes = [
            {"mimeType": "text/html", "body": {"data": _b64(HTML)}},
            {"mimeType": "image/png", "filename": "logo.png", "body": {"attachmentId": "adj-png"}},
            {"mimeType": "application/octet-stream", "filename": "EECC.PDF", "body": {"attachmentId": "adj-pdf"}},
        ]
        return httpx.Response(200, json={"payload": {"headers": cabeceras, "parts": partes}})

    cliente = gmail.ClienteGmail(
        gmail.CredencialesApp("id", "s"), tokens, httpx.Client(transport=httpx.MockTransport(api))
    )
    assert list(cliente.estados_de_cuenta(uid, {"visto"})) == [
        (
            "nuevo",
            "enviodigital@bancoedwards.cl",
            {"Authentication-Results": "dkim=pass header.i=@bancoedwards.cl"},
            pdf,
        )
    ]


def test_token_rechazado_queda_auditado(base):
    con, uid, tokens = base
    tokens.guardar(uid, "1//r")
    cliente = gmail.ClienteGmail(
        gmail.CredencialesApp("id", "s"),
        tokens,
        httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(400))),
    )
    with pytest.raises(PermissionError):
        list(cliente.nuevos(uid))
    assert con.execute("SELECT COUNT(*) FROM auditoria WHERE accion = 'token_invalido'").fetchone()[0] == 1


def test_revocar_borra_token(base):
    con, uid, tokens = base
    tokens.guardar(uid, "1//r")
    revocados = []
    cliente = gmail.ClienteGmail(
        gmail.CredencialesApp("id", "s"),
        tokens,
        httpx.Client(transport=httpx.MockTransport(lambda r: revocados.append(r.url.path) or httpx.Response(200))),
    )
    cliente.revocar(uid)
    assert revocados == ["/revoke"] and tokens.obtener(uid) is None


# ---------------------------------------------------------------- Notion
def _mov(con, uid, **kw):
    datos = {
        "id": "m1",
        "dueno_id": uid,
        "huella": "h",
        "tipo": "transferencia_recibida",
        "monto": "30000",
        "moneda": "CLP",
        "fecha": "2026-11-02 22:34",
        "contraparte": "Ana",
        "cuenta_origen": "",
        "cuenta_destino": "",
        "id_transaccion": "",
        "via": "plantilla",
        "estado": "registrado",
        "creado": db.ahora(),
        **kw,
    }
    con.execute(
        f"INSERT INTO movimientos ({','.join(datos)}) VALUES ({','.join('?' * len(datos))})",
        tuple(datos.values()),
    )
    return con.execute("SELECT * FROM movimientos WHERE id = ?", (datos["id"],)).fetchone()


def test_ingreso_se_divide_en_3_con_ahorro_sin_type(base):
    con, uid, _ = base
    paginas = notion.paginas_para(notion.Configuracion("db", "t"), _mov(con, uid))
    tipos = {p["properties"]["Clase de Gasto"]["select"]["name"]: p["properties"].get("Type") for p in paginas}
    assert tipos["Ahorro"] is None and tipos["Necesidades"] == {"select": {"name": "Income"}}
    assert sum(Decimal(str(p["properties"]["Amount"]["number"])) for p in paginas) == 30000


@pytest.mark.parametrize("tipo", ["transferencia_propia", "pago_tarjeta", "pago_linea_credito"])
def test_movimientos_internos_no_van_a_notion(base, tipo):
    con, uid, _ = base
    assert notion.paginas_para(notion.Configuracion("db", "t"), _mov(con, uid, tipo=tipo)) == []


def test_dry_run_no_envia_nada_y_real_es_idempotente(base):
    con, uid, _ = base
    _mov(con, uid)
    enviados = []
    http = httpx.Client(
        transport=httpx.MockTransport(
            lambda r: enviados.append(json.loads(r.content)) or httpx.Response(200, json={"id": f"p{len(enviados)}"})
        )
    )
    assert len(notion.EscritorNotion(con, notion.Configuracion("db", "t"), http).sincronizar(uid)) == 3
    assert enviados == []
    real = notion.EscritorNotion(con, notion.Configuracion("db", "t", dry_run=False), http)
    assert len(real.sincronizar(uid)) == 3 and len(enviados) == 3
    assert real.sincronizar(uid) == []  # ya escrito: no se repite


def test_avance_se_guarda_correo_a_correo(base):
    """Si el ciclo falla en el 2.º correo, el 1.º no se vuelve a leer desde cero."""
    con, uid, tokens = base
    tokens.guardar(uid, "1//r")
    t1, t2 = (int(datetime(2026, 11, d, 12, tzinfo=UTC).timestamp()) for d in (1, 2))

    def api(req):
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "ya29.acceso"})
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": "b"}, {"id": "a"}]})  # Gmail: más nuevo primero
        epoch = t1 if req.url.path.endswith("/a") else t2
        return httpx.Response(
            200,
            json={
                "internalDate": str(epoch * 1000),
                "payload": {
                    "mimeType": "text/plain",
                    "headers": [{"name": "From", "value": "x@bancochile.cl"}],
                    "body": {"data": _b64("hola")},
                },
            },
        )

    cliente = gmail.ClienteGmail(
        gmail.CredencialesApp("id", "s"), tokens, httpx.Client(transport=httpx.MockTransport(api))
    )
    correos = cliente.nuevos(uid)
    next(correos)  # se procesa el 1.º
    next(correos)  # al pedir el 2.º se guarda el avance del 1.º; el 2.º "falla" y el ciclo se corta
    correos.close()
    avance = con.execute("SELECT ultimo_epoch FROM sincronizacion").fetchone()[0]
    assert avance == t1 - 1
