"""Sesiones, cabeceras de seguridad, CSRF y verificación de Cloudflare Access."""

from __future__ import annotations

import hashlib
import logging
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from finanzas import db
from finanzas.api.config import Config

log = logging.getLogger(__name__)
COOKIE = "__Host-sesion"
CABECERA_CSRF = "X-Finanzas"

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; manifest-src 'self'; worker-src 'self'; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'self'; object-src 'none'"
)
CABECERAS = {
    "Content-Security-Policy": CSP,
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",  # todo se carga desde el mismo origen
    "Cross-Origin-Resource-Policy": "same-origin",
}


class CabecerasSeguridad(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        respuesta = await call_next(request)
        for k, v in CABECERAS.items():
            respuesta.headers.setdefault(k, v)
        if request.url.path.startswith("/api/") or request.url.path.startswith("/auth/"):
            respuesta.headers["Cache-Control"] = "no-store"
        return respuesta


# ---------------------------------------------------------------- Cloudflare Access (T4)
class VerificadorAccess:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._jwks = (
            None
            if cfg.access_desactivado
            else jwt.PyJWKClient(f"https://{cfg.access_equipo}/cdn-cgi/access/certs", cache_keys=True)
        )

    def verificar(self, request: Request) -> str | None:
        """Devuelve el correo que autenticó Cloudflare Access. Falla si falta o es inválido."""
        if self.cfg.access_desactivado:
            return None
        token = request.headers.get("Cf-Access-Jwt-Assertion")
        if not token:
            raise HTTPException(403, "acceso solo a través de Cloudflare Access")
        try:
            clave = self._jwks.get_signing_key_from_jwt(token).key
            datos = jwt.decode(
                token,
                clave,
                algorithms=["RS256"],
                audience=self.cfg.access_aud,
                issuer=f"https://{self.cfg.access_equipo}",
                leeway=60,  # diferencias de reloj con Cloudflare
            )
        except jwt.PyJWTError as e:
            log.warning("validación de Cloudflare Access falló: %s", type(e).__name__)
            raise HTTPException(403, "token de Cloudflare Access inválido") from e
        return (datos.get("email") or "").lower()


# ---------------------------------------------------------------- sesiones (T6)
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def crear_sesion(con: sqlite3.Connection, cfg: Config, dueno_id: int) -> str:
    token = secrets.token_urlsafe(32)
    ahora = datetime.now(UTC)
    con.execute(
        "INSERT INTO sesiones (hash, dueno_id, creado, ultimo_uso, expira) VALUES (?, ?, ?, ?, ?)",
        (
            _hash(token),
            dueno_id,
            ahora.isoformat(),
            ahora.isoformat(),
            (ahora + timedelta(days=cfg.dias_maximos_sesion)).isoformat(),
        ),
    )
    db.auditar(con, f"usuario:{dueno_id}", "sesion_iniciada")
    return token


def poner_cookie(respuesta: Response, token: str, cfg: Config) -> None:
    respuesta.set_cookie(
        COOKIE, token, httponly=True, secure=True, samesite="lax", path="/", max_age=cfg.dias_maximos_sesion * 86400
    )


def cerrar_sesion(con: sqlite3.Connection, token: str | None) -> None:
    if token:
        con.execute("DELETE FROM sesiones WHERE hash = ?", (_hash(token),))


def usuario_de_sesion(con: sqlite3.Connection, cfg: Config, token: str | None) -> sqlite3.Row | None:
    if not token:
        return None
    fila = con.execute(
        "SELECT s.hash, s.ultimo_uso, s.expira, u.* FROM sesiones s JOIN usuarios u ON u.id = s.dueno_id"
        " WHERE s.hash = ?",
        (_hash(token),),
    ).fetchone()
    if fila is None:
        return None
    ahora = datetime.now(UTC)
    vencida = datetime.fromisoformat(fila["expira"]) < ahora or datetime.fromisoformat(
        fila["ultimo_uso"]
    ) < ahora - timedelta(hours=cfg.horas_inactividad)
    if vencida or fila["estado"] != "activo":
        con.execute("DELETE FROM sesiones WHERE hash = ?", (fila["hash"],))
        return None
    con.execute("UPDATE sesiones SET ultimo_uso = ? WHERE hash = ?", (ahora.isoformat(), fila["hash"]))
    return fila


def exigir_csrf(request: Request, cfg: Config) -> None:
    """Para métodos que cambian datos: cabecera propia + mismo origen (además de SameSite=Lax)."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if request.headers.get(CABECERA_CSRF) != "1":
        raise HTTPException(403, "falta la cabecera de la app")
    origen = request.headers.get("Origin")
    if origen and origen.rstrip("/") != cfg.url_publica.rstrip("/"):
        raise HTTPException(403, "origen no permitido")
