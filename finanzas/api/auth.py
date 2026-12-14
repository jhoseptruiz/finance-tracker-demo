"""Inicio de sesión con Google (OIDC + PKCE + state + nonce) y conexión de Gmail (paso aparte).

- Solo entran correos invitados por el admin (tabla usuarios).
- Si Cloudflare Access está activo, su correo debe ser el mismo de Google.
- Conectar Gmail exige que la cuenta de Google sea la MISMA del usuario con sesión: nadie
  puede conectar el correo de otra persona a su cuenta.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from finanzas import db
from finanzas.api import seguridad
from finanzas.api.config import Config
from finanzas.conectores.gmail import ALCANCE as ALCANCE_GMAIL
from finanzas.conectores.gmail import AlmacenTokens

log = logging.getLogger(__name__)
# Margen para diferencias de reloj entre Google y este servidor (estándar en OIDC). Sin él, un
# token emitido 1-2 s "en el futuro" según nuestro reloj se rechazaba (ImmatureSignatureError).
MARGEN_RELOJ_S = 60

AUTORIZAR = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"  # noqa: S105 - URL
JWKS = "https://www.googleapis.com/oauth2/v3/certs"
EMISORES = ("https://accounts.google.com", "accounts.google.com")
MINUTOS_PENDIENTE = 10

router = APIRouter(prefix="/auth")


class VerificadorGoogle:
    def __init__(self, cfg: Config, http: httpx.Client):
        self.cfg, self.http = cfg, http
        self._claves = {}

    def _clave(self, kid: str):
        if kid not in self._claves:
            r = self.http.get(JWKS)
            r.raise_for_status()
            self._claves = {k["kid"]: jwt.PyJWK(k).key for k in r.json()["keys"]}
        if kid not in self._claves:
            raise HTTPException(401, "firma de Google desconocida")
        return self._claves[kid]

    def validar(self, id_token: str, nonce: str) -> dict:
        try:
            kid = jwt.get_unverified_header(id_token)["kid"]
            datos = jwt.decode(
                id_token,
                self._clave(kid),
                algorithms=["RS256"],
                audience=self.cfg.google_client_id,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
                leeway=MARGEN_RELOJ_S,
            )
        except (jwt.PyJWTError, KeyError) as e:
            log.warning("validación de identidad de Google falló: %s", type(e).__name__)
            raise HTTPException(401, "identidad de Google inválida") from e
        if datos.get("iss") not in EMISORES or datos.get("nonce") != nonce:
            log.warning(
                "validación de identidad de Google falló: %s", "emisor" if datos.get("iss") not in EMISORES else "nonce"
            )
            raise HTTPException(401, "identidad de Google inválida")
        if not datos.get("email_verified"):
            raise HTTPException(401, "el correo de Google no está verificado")
        return datos


def _pkce() -> tuple[str, str]:
    verificador = secrets.token_urlsafe(64)
    reto = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).decode().rstrip("=")
    return verificador, reto


def _redireccion(cfg: Config) -> str:
    return cfg.url_publica.rstrip("/") + "/auth/google/callback"


def iniciar(con: sqlite3.Connection, cfg: Config, proposito: str, usuario: sqlite3.Row | None) -> str:
    estado, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    verificador, reto = _pkce()
    expira = (datetime.now(UTC) + timedelta(minutes=MINUTOS_PENDIENTE)).isoformat()
    con.execute("DELETE FROM oauth_pendientes WHERE expira < ?", (datetime.now(UTC).isoformat(),))
    con.execute(
        "INSERT INTO oauth_pendientes (estado, verificador, nonce, proposito, dueno_id, expira)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (estado, verificador, nonce, proposito, usuario["id"] if usuario else None, expira),
    )
    params = {
        "client_id": cfg.google_client_id,
        "redirect_uri": _redireccion(cfg),
        "response_type": "code",
        "state": estado,
        "nonce": nonce,
        "code_challenge": reto,
        "code_challenge_method": "S256",
    }
    if proposito == "gmail":
        params |= {
            "scope": f"openid email {ALCANCE_GMAIL}",
            "access_type": "offline",
            "prompt": "consent",
            "login_hint": usuario["email"],
            "include_granted_scopes": "false",
        }
    else:
        params |= {"scope": "openid email profile", "prompt": "select_account"}
    return f"{AUTORIZAR}?{urlencode(params)}"


@router.get("/google/iniciar")
def ruta_iniciar(request: Request, proposito: str = "login"):
    app = request.app.state
    if proposito not in ("login", "gmail"):
        raise HTTPException(400, "propósito inválido")
    usuario = None
    if proposito == "gmail":
        usuario = seguridad.usuario_de_sesion(app.con, app.cfg, request.cookies.get(seguridad.COOKIE))
        if usuario is None:
            raise HTTPException(401, "inicia sesión primero")
        from finanzas import privacidad

        if not privacidad.tiene_consentimiento(app.con, usuario["id"]):
            raise HTTPException(403, "acepta el aviso de privacidad antes de conectar Gmail")
    return RedirectResponse(iniciar(app.con, app.cfg, proposito, usuario), status_code=303)


@router.get("/google/callback")
def ruta_callback(request: Request, state: str = "", code: str = "", error: str = ""):
    app = request.app.state
    con, cfg = app.con, app.cfg
    pendiente = con.execute("SELECT * FROM oauth_pendientes WHERE estado = ?", (state,)).fetchone()
    con.execute("DELETE FROM oauth_pendientes WHERE estado = ?", (state,))  # un solo uso
    if pendiente is None or datetime.fromisoformat(pendiente["expira"]) < datetime.now(UTC):
        raise HTTPException(400, "solicitud vencida o inválida; vuelve a intentarlo")
    if error or not code:
        return RedirectResponse("/?error=google", status_code=303)

    r = app.http.post(
        TOKEN,
        data={
            "client_id": cfg.google_client_id,
            "client_secret": cfg.google_client_secret,
            "code": code,
            "code_verifier": pendiente["verificador"],
            "grant_type": "authorization_code",
            "redirect_uri": _redireccion(cfg),
        },
    )
    if r.status_code != 200:
        raise HTTPException(401, "Google rechazó el código")
    tokens = r.json()
    identidad = app.google.validar(tokens.get("id_token", ""), pendiente["nonce"])
    email = identidad["email"].lower()
    correo_access = app.access.verificar(request)
    if correo_access is not None and correo_access != email:
        db.auditar(con, "api", "login_rechazado", {"motivo": "correo distinto a Cloudflare Access"})
        raise HTTPException(403, "la cuenta de Google no coincide con la de Cloudflare Access")

    if pendiente["proposito"] == "gmail":
        usuario = con.execute("SELECT * FROM usuarios WHERE id = ?", (pendiente["dueno_id"],)).fetchone()
        if usuario is None or usuario["email"] != email:
            db.auditar(con, "api", "gmail_rechazado", {"motivo": "cuenta de Google distinta"})
            raise HTTPException(403, "solo puedes conectar tu propio Gmail")
        if ALCANCE_GMAIL not in tokens.get("scope", "").split() or not tokens.get("refresh_token"):
            raise HTTPException(400, "no se otorgó el permiso de lectura de Gmail")
        AlmacenTokens(con, app.cifrador).guardar(usuario["id"], tokens["refresh_token"])
        return RedirectResponse("/?gmail=conectado", status_code=303)

    usuario = con.execute("SELECT * FROM usuarios WHERE email = ? AND estado = 'activo'", (email,)).fetchone()
    if usuario is None:
        db.auditar(con, "api", "login_rechazado", {"motivo": "no invitado"})
        raise HTTPException(403, "este correo no está invitado")
    respuesta = RedirectResponse("/", status_code=303)
    seguridad.poner_cookie(respuesta, seguridad.crear_sesion(con, cfg, usuario["id"]), cfg)
    return respuesta
