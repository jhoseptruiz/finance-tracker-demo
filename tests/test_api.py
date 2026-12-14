import json
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from finanzas import db
from finanzas.api import seguridad
from finanzas.api.app import crear_app
from finanzas.api.config import Config
from finanzas.conectores.gmail import ALCANCE
from finanzas.cripto import Cifrador

URL = "https://testserver"
CLAVE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWK = {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(CLAVE.public_key())), "kid": "k1", "alg": "RS256"}


class Google:
    """Google simulado: emite ID tokens firmados con nuestra clave de prueba."""

    def __init__(self):
        self.email, self.nonce, self.aud, self.verificado = "ana@ejemplo.cl", None, "cid", True
        self.scope, self.refresh = "openid email", None
        self.desfase_iat = 0  # segundos que el reloj de Google va adelantado

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/certs"):
            return httpx.Response(200, json={"keys": [JWK]})
        datos = parse_qs(req.content.decode())
        assert datos["code_verifier"][0]  # PKCE obligatorio
        id_token = jwt.encode(
            {
                "iss": "https://accounts.google.com",
                "aud": self.aud,
                "sub": "1",
                "email": self.email,
                "email_verified": self.verificado,
                "nonce": self.nonce,
                "iat": int(time.time()) + self.desfase_iat,
                "exp": int(time.time()) + 300,
            },
            CLAVE,
            algorithm="RS256",
            headers={"kid": "k1"},
        )
        cuerpo = {"id_token": id_token, "access_token": "ya29.x", "scope": self.scope}
        if self.refresh:
            cuerpo["refresh_token"] = self.refresh
        return httpx.Response(200, json=cuerpo)


@pytest.fixture
def entorno():
    con = db.conectar()
    admin = db.crear_usuario(con, "admin@ejemplo.cl", "Admin", "admin")
    ana = db.crear_usuario(con, "ana@ejemplo.cl", "Ana")
    beto = db.crear_usuario(con, "beto@ejemplo.cl", "Beto")
    google = Google()
    cfg = Config(url_publica=URL, google_client_id="cid", google_client_secret="sec", access_desactivado=True)
    app = crear_app(cfg, con, httpx.Client(transport=httpx.MockTransport(google)), Cifrador(bytes(32)))
    return TestClient(app, base_url=URL), con, google, {"admin": admin, "ana": ana, "beto": beto}


def _login(cliente, con, google, email="ana@ejemplo.cl", proposito="login"):
    if proposito == "gmail":  # conectar Gmail exige haber aceptado el aviso de privacidad
        from finanzas import privacidad

        for (uid,) in con.execute("SELECT id FROM usuarios"):
            privacidad.registrar_consentimiento(con, uid)
    r = cliente.get(f"/auth/google/iniciar?proposito={proposito}", follow_redirects=False)
    assert r.status_code == 303
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["state"] and q["nonce"]
    google.email, google.nonce = email, q["nonce"][0]
    return q, cliente.get(f"/auth/google/callback?state={q['state'][0]}&code=abc", follow_redirects=False)


H = {"X-Finanzas": "1"}


# ---------------------------------------------------------------- cabeceras y configuración
def test_cabeceras_de_seguridad(entorno):
    cliente, *_ = entorno
    r = cliente.get("/")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["cross-origin-embedder-policy"] == "require-corp"
    assert r.headers["x-frame-options"] == "DENY" and "max-age" in r.headers["strict-transport-security"]
    assert cliente.get("/api/yo").headers["cache-control"] == "no-store"


def test_sin_cloudflare_access_no_arranca():
    with pytest.raises(RuntimeError):
        Config(url_publica=URL).validar()


def test_documentacion_de_api_desactivada(entorno):
    cliente, *_ = entorno
    assert cliente.get("/openapi.json").status_code == 404


# ---------------------------------------------------------------- login
def test_login_completo_y_state_de_un_solo_uso(entorno):
    cliente, con, google, _ = entorno
    q, r = _login(cliente, con, google)
    assert r.status_code == 303 and seguridad.COOKIE in r.cookies
    assert "httponly" in r.headers["set-cookie"].lower() and "samesite=lax" in r.headers["set-cookie"].lower()
    assert cliente.get("/api/yo").json()["email"] == "ana@ejemplo.cl"
    repetido = cliente.get(f"/auth/google/callback?state={q['state'][0]}&code=abc", follow_redirects=False)
    assert repetido.status_code == 400


def test_correo_no_invitado(entorno):
    cliente, con, google, _ = entorno
    _, r = _login(cliente, con, google, email="intruso@ejemplo.cl")
    assert r.status_code == 403


@pytest.mark.parametrize("trampa", ["nonce", "aud", "no_verificado"])
def test_id_token_invalido(entorno, trampa):
    cliente, con, google, _ = entorno
    r = cliente.get("/auth/google/iniciar", follow_redirects=False)
    q = parse_qs(urlparse(r.headers["location"]).query)
    google.nonce = "otro" if trampa == "nonce" else q["nonce"][0]
    google.aud = "otra-app" if trampa == "aud" else "cid"
    google.verificado = trampa != "no_verificado"
    assert cliente.get(f"/auth/google/callback?state={q['state'][0]}&code=x", follow_redirects=False).status_code == 401


def test_sesion_vence_por_inactividad(entorno):
    cliente, con, google, _ = entorno
    _login(cliente, con, google)
    con.execute("UPDATE sesiones SET ultimo_uso = ?", ((datetime.now(UTC) - timedelta(days=6)).isoformat(),))
    assert cliente.get("/api/yo").status_code == 200  # 6 días sin usarla: sigue abierta
    con.execute("UPDATE sesiones SET ultimo_uso = ?", ((datetime.now(UTC) - timedelta(days=8)).isoformat(),))
    assert cliente.get("/api/yo").status_code == 401


# ---------------------------------------------------------------- Gmail
def test_solo_se_conecta_el_gmail_propio(entorno):
    cliente, con, google, _ = entorno
    _login(cliente, con, google)
    google.scope, google.refresh = f"openid email {ALCANCE}", "1//refresh"
    _, r = _login(cliente, con, google, email="beto@ejemplo.cl", proposito="gmail")
    assert r.status_code == 403
    _, r = _login(cliente, con, google, email="ana@ejemplo.cl", proposito="gmail")
    assert r.status_code == 303 and cliente.get("/api/yo").json()["gmail_conectado"]
    assert b"1//refresh" not in con.execute("SELECT cifrado FROM tokens").fetchone()["cifrado"]


def test_gmail_sin_permiso_otorgado(entorno):
    cliente, con, google, _ = entorno
    _login(cliente, con, google)
    google.scope, google.refresh = "openid email", None
    _, r = _login(cliente, con, google, proposito="gmail")
    assert r.status_code == 400


# ---------------------------------------------------------------- CSRF
def test_csrf(entorno):
    cliente, con, google, _ = entorno
    _login(cliente, con, google)
    cuerpo = {"cuenta": "1234", "monto": "1000", "uuid": "abcdefgh1"}
    assert cliente.post("/api/saldos", json=cuerpo).status_code == 403
    assert cliente.post("/api/saldos", json=cuerpo, headers={**H, "Origin": "https://malo.cl"}).status_code == 403
    assert cliente.post("/api/saldos", json=cuerpo, headers={**H, "Origin": URL}).status_code == 200


# ---------------------------------------------------------------- IDOR entre familiares (T5)
def _movimiento(con, dueno, mid):
    con.execute(
        "INSERT INTO movimientos (id, dueno_id, huella, tipo, monto, moneda, fecha, contraparte, via,"
        " estado, creado) VALUES (?, ?, 'h', 'compra', '5000', 'CLP', ?, 'JUMBO', 'IA', 'registrado', ?)",
        (mid, dueno, datetime.now().strftime("%Y-%m-%d %H:%M"), db.ahora()),
    )


def test_un_familiar_no_ve_datos_de_otro(entorno):
    cliente, con, google, u = entorno
    _movimiento(con, u["beto"], "mov-beto")
    con.execute(
        "INSERT INTO bandeja (dueno_id, clase, clave, datos, creado) VALUES (?, 'destinatario', 'x', '{}', ?)",
        (u["beto"], db.ahora()),
    )
    item_beto = con.execute("SELECT id FROM bandeja").fetchone()["id"]
    _login(cliente, con, google)  # Ana
    assert cliente.get("/api/movimientos").json() == []
    assert cliente.get("/api/bandeja").json() == []
    assert cliente.get("/api/inicio").json()["gastos"] == "0"
    r = cliente.post(f"/api/bandeja/{item_beto}", json={"respuesta": "propia", "uuid": "uuid-ana-1"}, headers=H)
    assert r.status_code == 403


def test_familiar_no_administra(entorno):
    cliente, con, google, _ = entorno
    _login(cliente, con, google)
    r = cliente.post("/api/admin/usuarios", json={"email": "x@y.cl"}, headers=H)
    assert r.status_code == 403
    con.execute("INSERT INTO formatos (huella, creado) VALUES ('f', ?)", (db.ahora(),))
    con.execute(
        "INSERT INTO bandeja (dueno_id, clase, clave, datos, creado) VALUES (NULL, 'tipo_formato', 'f', '{}', ?)",
        (db.ahora(),),
    )
    assert cliente.get("/api/bandeja").json() == []  # los ítems del admin no se le muestran


def test_admin_invita(entorno):
    cliente, con, google, _ = entorno
    _login(cliente, con, google, email="admin@ejemplo.cl")
    assert cliente.post("/api/admin/usuarios", json={"email": "Nuevo@Ejemplo.cl"}, headers=H).status_code == 200
    assert con.execute("SELECT 1 FROM usuarios WHERE email = 'nuevo@ejemplo.cl'").fetchone()


# ---------------------------------------------------------------- acciones sin conexión
def test_accion_repetida_por_reintento_no_se_duplica(entorno):
    cliente, con, google, u = entorno
    _login(cliente, con, google)
    cuerpo = {"cuenta": "1234", "monto": "1000", "uuid": "mismo-uuid-1"}
    cliente.post("/api/saldos", json=cuerpo, headers=H)
    cliente.post("/api/saldos", json=cuerpo, headers=H)
    assert con.execute("SELECT COUNT(*) FROM saldos").fetchone()[0] == 1


def test_cuadre_calcula_diferencia(entorno):
    cliente, con, google, u = entorno
    _login(cliente, con, google)
    cliente.post("/api/saldos", json={"cuenta": "1234", "monto": "100000", "uuid": "s-1-abcdef"}, headers=H)
    con.execute("UPDATE saldos SET fecha = '2026-01-01 00:00'")
    con.execute(
        "INSERT INTO movimientos (id, dueno_id, huella, tipo, monto, moneda, fecha, cuenta_origen, via,"
        " estado, creado) VALUES ('g', ?, 'h', 'compra', '5000', 'CLP', '2026-02-01 10:00', '****1234',"
        " 'IA', 'registrado', ?)",
        (u["ana"], db.ahora()),
    )
    r = cliente.post("/api/saldos", json={"cuenta": "1234", "monto": "94000", "uuid": "s-2-abcdef"}, headers=H)
    assert r.json()["diferencia"] == "-1000"  # se esperaban 95.000


def test_entrada_validada(entorno):
    cliente, con, google, _ = entorno
    _login(cliente, con, google)
    malo = {"cuenta": "<script>", "monto": "1e9", "uuid": "x"}
    assert cliente.post("/api/saldos", json=malo, headers=H).status_code == 422
    assert cliente.get("/api/movimientos?mes=2026-13-01' OR 1=1").status_code == 422


# ---------------------------------------------------------------- Cloudflare Access (T4)
def test_cloudflare_access_obligatorio_y_coincidente(entorno, monkeypatch):
    _, con, google, _ = entorno
    cfg = Config(
        url_publica=URL, google_client_id="cid", access_aud="aud1", access_equipo="equipo.cloudflareaccess.com"
    )
    app = crear_app(cfg, con, httpx.Client(transport=httpx.MockTransport(google)), Cifrador(bytes(32)))
    clave_access = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(
        app.state.access._jwks,
        "get_signing_key_from_jwt",
        lambda t: type("K", (), {"key": clave_access.public_key()})(),
    )
    cliente = TestClient(app, base_url=URL)

    def token_access(email):
        return jwt.encode(
            {"aud": "aud1", "iss": "https://equipo.cloudflareaccess.com", "email": email, "exp": int(time.time()) + 60},
            clave_access,
            algorithm="RS256",
        )

    assert cliente.get("/api/yo").status_code == 403  # sin token de Access
    assert cliente.get("/api/yo", headers={"Cf-Access-Jwt-Assertion": "basura"}).status_code == 403
    token = seguridad.crear_sesion(
        con, cfg, con.execute("SELECT id FROM usuarios WHERE email='ana@ejemplo.cl'").fetchone()[0]
    )
    cliente.cookies.set(seguridad.COOKIE, token)
    assert (
        cliente.get("/api/yo", headers={"Cf-Access-Jwt-Assertion": token_access("beto@ejemplo.cl")}).status_code == 403
    )
    assert (
        cliente.get("/api/yo", headers={"Cf-Access-Jwt-Assertion": token_access("ana@ejemplo.cl")}).status_code == 200
    )


def test_reloj_de_google_adelantado_unos_segundos(entorno):
    """Google firmó el token 2 s 'en el futuro' según nuestro reloj: debe aceptarse (margen OIDC).
    Reproduce la falla real del primer inicio de sesión en producción (2026-11-18)."""
    cliente, con, google, _ = entorno
    google.desfase_iat = 2
    _, r = _login(cliente, con, google)
    assert r.status_code == 303 and cliente.get("/api/yo").status_code == 200


def test_token_de_google_muy_en_el_futuro_se_rechaza(entorno):
    cliente, con, google, _ = entorno
    google.desfase_iat = 600  # 10 minutos: no es desfase de reloj, es un token inválido
    _, r = _login(cliente, con, google)
    assert r.status_code == 401


def test_pedidos_simultaneos_no_rompen_la_base(entorno, tmp_path):
    """Regresión: la app pide /api/yo e /api/inicio a la vez y la conexión compartida daba 500."""
    from concurrent.futures import ThreadPoolExecutor

    _, _, google, _ = entorno
    ruta = str(tmp_path / "x.sqlite3")  # en archivo, como en el PC (WAL)
    db.crear_usuario(db.conectar(ruta), "ana@ejemplo.cl", "Ana")
    cfg = Config(url_publica=URL, google_client_id="cid", google_client_secret="sec", access_desactivado=True, db=ruta)
    app = crear_app(cfg, None, httpx.Client(transport=httpx.MockTransport(google)), Cifrador(bytes(32)))
    con = app.state.con
    cliente = TestClient(app, base_url=URL)
    _login(cliente, con, google)
    rutas = ["/api/inicio", "/api/yo", "/api/por-cobrar", "/api/movimientos"] * 25
    with ThreadPoolExecutor(16) as ex:
        assert set(ex.map(lambda r: cliente.get(r).status_code, rutas)) == {200}
