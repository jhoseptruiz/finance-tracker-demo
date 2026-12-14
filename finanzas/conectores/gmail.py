"""Lectura de Gmail con OAuth (permiso gmail.readonly).

- El refresh token se guarda cifrado (AES-256-GCM) con contexto ligado al usuario.
- Solo se consultan remitentes de bancos; los correos completos no se guardan.
- Sondeo incremental con 'after:<epoch>' del último correo visto; la idempotencia la da el
  id del mensaje (un correo procesado dos veces se ignora).
"""

from __future__ import annotations

import base64
import html
import logging
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from typing import ClassVar

import httpx

from finanzas import db
from finanzas.cripto import Cifrador
from finanzas.lector.procesador import CorreoEntrante

log = logging.getLogger(__name__)

API = "https://gmail.googleapis.com/gmail/v1/users/me"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - es una URL, no un secreto
REVOCAR_URL = "https://oauth2.googleapis.com/revoke"
ALCANCE = "https://www.googleapis.com/auth/gmail.readonly"
CONSULTA_BANCOS = (
    "from:(bancoedwards.cl OR bancochile.cl OR scotiabank.cl OR bancoestado.cl) "
    "-from:comercial.bancoedwards.cl -from:comercial.bancochile.cl"
)
DIAS_CARGA_INICIAL = 90
CONSULTA_FACTURAS = (
    'from:(bancoedwards.cl OR bancochile.cl) subject:"estado de cuenta tarjeta" has:attachment newer_than:70d'
)


@dataclass(frozen=True)
class CredencialesApp:
    client_id: str
    client_secret: str


class AlmacenTokens:
    def __init__(self, con: sqlite3.Connection, cifrador: Cifrador):
        self.con, self.cifrador = con, cifrador

    @staticmethod
    def _contexto(dueno_id: int) -> str:
        return f"token:google:{dueno_id}"

    def guardar(self, dueno_id: int, refresh_token: str) -> None:
        cifrado = self.cifrador.cifrar(refresh_token.encode(), self._contexto(dueno_id))
        self.con.execute(
            "INSERT INTO tokens (dueno_id, proveedor, cifrado, actualizado) VALUES (?, 'google', ?, ?)"
            " ON CONFLICT (dueno_id, proveedor) DO UPDATE SET cifrado = excluded.cifrado,"
            " actualizado = excluded.actualizado",
            (dueno_id, cifrado, db.ahora()),
        )
        db.auditar(self.con, f"usuario:{dueno_id}", "token_guardado", {"proveedor": "google"})

    def obtener(self, dueno_id: int) -> str | None:
        fila = self.con.execute(
            "SELECT cifrado FROM tokens WHERE dueno_id = ? AND proveedor = 'google'", (dueno_id,)
        ).fetchone()
        return self.cifrador.descifrar(fila["cifrado"], self._contexto(dueno_id)).decode() if fila else None

    def borrar(self, dueno_id: int) -> None:
        self.con.execute("DELETE FROM tokens WHERE dueno_id = ? AND proveedor = 'google'", (dueno_id,))
        db.auditar(self.con, f"usuario:{dueno_id}", "token_borrado", {"proveedor": "google"})


# ---------------------------------------------------------------- HTML → texto con celdas "| a | b |"
class _ATexto(HTMLParser):
    BLOQUES: ClassVar[set[str]] = {"p", "div", "br", "h1", "h2", "h3", "h4", "li", "table", "tbody"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lineas: list[str] = []
        self.actual: list[str] = []
        self.fila: list[str] | None = None
        self.celda: list[str] | None = None
        self.ignorar = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.ignorar += 1
        elif tag == "tr":
            self._cortar()
            self.fila = []
        elif tag in ("td", "th"):
            self.celda = []
        elif tag in self.BLOQUES:
            self._cortar()

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.ignorar = max(0, self.ignorar - 1)
        elif tag in ("td", "th") and self.celda is not None and self.fila is not None:
            self.fila.append(" ".join("".join(self.celda).split()))
            self.celda = None
        elif tag == "tr" and self.fila is not None:
            celdas = [c for c in self.fila if c]
            if celdas:
                self.lineas.append("| " + " | ".join(celdas) + " |")
            self.fila = None
        elif tag in self.BLOQUES:
            self._cortar()

    def handle_data(self, data):
        if self.ignorar:
            return
        (self.celda if self.celda is not None else self.actual).append(data)

    def _cortar(self):
        texto = " ".join("".join(self.actual).split())
        if texto:
            self.lineas.append(texto)
        self.actual = []


def html_a_texto(contenido: str) -> str:
    p = _ATexto()
    p.feed(contenido)
    p._cortar()
    return html.unescape("\n".join(p.lineas))


def _b64(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def cuerpo_de(payload: dict) -> str:
    """Prefiere text/html convertido a tabla de texto; si no hay, text/plain."""
    partes, pila = {}, [payload]
    while pila:
        p = pila.pop()
        pila.extend(p.get("parts", []))
        datos = p.get("body", {}).get("data")
        if datos and p.get("mimeType") in ("text/html", "text/plain"):
            partes.setdefault(p["mimeType"], _b64(datos))
    if "text/html" in partes:
        return html_a_texto(partes["text/html"])
    return partes.get("text/plain", "")


# ---------------------------------------------------------------- cliente
class ClienteGmail:
    def __init__(self, app: CredencialesApp, tokens: AlmacenTokens, http: httpx.Client | None = None):
        self.app, self.tokens = app, tokens
        self.http = http or httpx.Client(timeout=30)

    def _acceso(self, dueno_id: int) -> str:
        refresh = self.tokens.obtener(dueno_id)
        if not refresh:
            raise PermissionError("el usuario no ha conectado Gmail")
        r = self.http.post(
            TOKEN_URL,
            data={
                "client_id": self.app.client_id,
                "client_secret": self.app.client_secret,
                "refresh_token": refresh,
                "grant_type": "refresh_token",
            },
        )
        if r.status_code in (400, 401):
            db.auditar(self.tokens.con, "lector", "token_invalido", {"dueno_id": dueno_id})
            raise PermissionError("Google rechazó el acceso: el usuario debe volver a conectar Gmail")
        r.raise_for_status()
        return r.json()["access_token"]

    def nuevos(self, dueno_id: int) -> Iterator[CorreoEntrante]:
        con = self.tokens.con
        fila = con.execute(
            "SELECT ultimo_epoch FROM sincronizacion WHERE dueno_id = ? AND proveedor = 'gmail'",
            (dueno_id,),
        ).fetchone()
        desde = (
            fila["ultimo_epoch"] if fila else int((datetime.now(UTC) - timedelta(days=DIAS_CARGA_INICIAL)).timestamp())
        )
        cabeza = {"Authorization": f"Bearer {self._acceso(dueno_id)}"}
        ids, pagina = [], None
        while True:
            params = {"q": f"{CONSULTA_BANCOS} after:{desde}", "maxResults": 100}
            if pagina:
                params["pageToken"] = pagina
            r = self.http.get(f"{API}/messages", params=params, headers=cabeza)
            r.raise_for_status()
            datos = r.json()
            ids += [m["id"] for m in datos.get("messages", [])]
            pagina = datos.get("nextPageToken")
            if not pagina:
                break
        maximo = desde
        for mid in reversed(ids):  # del más antiguo al más nuevo
            # Al volver aquí, el correo anterior ya se procesó: se guarda el avance. Se resta 1 s
            # porque 'after:' trabaja en segundos; repetir un correo no importa (es idempotente).
            if maximo > desde:
                self._guardar_avance(dueno_id, maximo - 1)
            r = self.http.get(f"{API}/messages/{mid}", params={"format": "full"}, headers=cabeza)
            r.raise_for_status()
            m = r.json()
            cab = {h["name"]: h["value"] for h in m["payload"].get("headers", [])}
            recibido = datetime.fromtimestamp(int(m["internalDate"]) / 1000, UTC)
            maximo = max(maximo, int(recibido.timestamp()))
            remitente = re.sub(r".*<([^>]+)>.*", r"\1", cab.get("From", "")).strip()
            yield CorreoEntrante(
                dueno_id,
                mid,
                remitente,
                cab.get("Subject", ""),
                cuerpo_de(m["payload"]),
                recibido,
                {k: v for k, v in cab.items() if k.lower() == "authentication-results"},
            )
        self._guardar_avance(dueno_id, maximo)

    def estados_de_cuenta(self, dueno_id: int, saltar: set[str]) -> Iterator[tuple[str, str, dict, bytes]]:
        """Estados de cuenta de tarjeta recientes: (id, remitente, cabeceras de autenticidad, PDF)."""
        cabeza = {"Authorization": f"Bearer {self._acceso(dueno_id)}"}
        r = self.http.get(f"{API}/messages", params={"q": CONSULTA_FACTURAS, "maxResults": 10}, headers=cabeza)
        r.raise_for_status()
        for mid in [m["id"] for m in r.json().get("messages", []) if m["id"] not in saltar]:
            r = self.http.get(f"{API}/messages/{mid}", params={"format": "full"}, headers=cabeza)
            r.raise_for_status()
            m = r.json()
            cab = {h["name"]: h["value"] for h in m["payload"].get("headers", [])}
            pila = [m["payload"]]
            while pila:
                p = pila.pop()
                pila.extend(p.get("parts", []))
                adjunto = p.get("body", {}).get("attachmentId")
                if adjunto and p.get("filename", "").lower().endswith(".pdf"):
                    a = self.http.get(f"{API}/messages/{mid}/attachments/{adjunto}", headers=cabeza)
                    a.raise_for_status()
                    datos = a.json()["data"]
                    yield (
                        mid,
                        re.sub(r".*<([^>]+)>.*", r"\1", cab.get("From", "")).strip(),
                        {k: v for k, v in cab.items() if k.lower() == "authentication-results"},
                        base64.urlsafe_b64decode(datos + "=" * (-len(datos) % 4)),
                    )
                    break

    def _guardar_avance(self, dueno_id: int, epoch: int) -> None:
        self.tokens.con.execute(
            "INSERT INTO sincronizacion (dueno_id, proveedor, ultimo_epoch, actualizado) VALUES (?, 'gmail', ?, ?)"
            " ON CONFLICT (dueno_id, proveedor) DO UPDATE SET ultimo_epoch = excluded.ultimo_epoch,"
            " actualizado = excluded.actualizado",
            (dueno_id, epoch, db.ahora()),
        )

    def revocar(self, dueno_id: int) -> None:
        """'Desconectar y borrar': revoca ante Google y elimina el token local."""
        refresh = self.tokens.obtener(dueno_id)
        if refresh:
            self.http.post(REVOCAR_URL, data={"token": refresh})
        self.tokens.borrar(dueno_id)
