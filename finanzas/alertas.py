"""Alertas al teléfono del admin (bot de Telegram). Se revisa la bitácora de auditoría y se avisa
de los eventos de seguridad nuevos. El texto pasa por el mismo enmascarado que los logs."""

from __future__ import annotations

import json
import logging
import sqlite3

import httpx

from finanzas.registro import enmascarar

log = logging.getLogger(__name__)

AVISAR = {
    "correo_en_cuarentena": "Correo que dice ser de un banco sin firma válida (posible suplantación)",
    "token_invalido": "Google rechazó el acceso a Gmail de un usuario: debe volver a conectarlo",
    "login_rechazado": "Intento de inicio de sesión rechazado",
    "gmail_rechazado": "Intento de conectar un Gmail que no es del usuario",
    "respaldo_fallido": "Falló el respaldo diario",
    "lector_error": "El lector tuvo un error",
    "correo_no_leido": "Un correo del banco no se pudo leer y quedó en cuarentena para revisarlo",
    "usuario_borrado": "Un usuario borró sus datos",
    "tokens_revocados": "Se revocaron todos los accesos a Gmail (respuesta a incidente)",
    "clave_rotada": "Se rotó la clave maestra",
}


class Telegram:
    def __init__(self, token: str, chat_id: str, http: httpx.Client | None = None):
        self.url = f"https://api.telegram.org/bot{token}/sendMessage"
        self.chat_id, self.http = chat_id, http or httpx.Client(timeout=15)

    def enviar(self, texto: str) -> None:
        self.http.post(self.url, json={"chat_id": self.chat_id, "text": enmascarar(texto)}).raise_for_status()


def revisar(con: sqlite3.Connection, canal: Telegram | None) -> int:
    """Envía las alertas de la bitácora posteriores a la última revisada. Devuelve cuántas envió."""
    fila = con.execute("SELECT valor FROM alertas_estado WHERE clave = 'ultima_auditoria'").fetchone()
    desde = int(fila["valor"]) if fila else 0
    eventos = con.execute("SELECT * FROM auditoria WHERE id > ? ORDER BY id", (desde,)).fetchall()
    enviadas = 0
    for e in eventos:
        if e["accion"] in AVISAR and canal:
            detalle = json.loads(e["detalle"]) if e["detalle"].startswith("{") else {}
            motivo = f" ({detalle['motivo']})" if "motivo" in detalle else ""
            try:
                canal.enviar(f"⚠️ Finanzas: {AVISAR[e['accion']]}{motivo}. {e['ts']}")
                enviadas += 1
            except httpx.HTTPError:
                log.warning("no se pudo enviar la alerta; se reintenta en el próximo ciclo")
                return enviadas
        desde = e["id"]
    con.execute(
        "INSERT INTO alertas_estado (clave, valor) VALUES ('ultima_auditoria', ?) "
        "ON CONFLICT (clave) DO UPDATE SET valor = excluded.valor",
        (str(desde),),
    )
    return enviadas
