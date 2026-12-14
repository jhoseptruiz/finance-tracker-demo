"""Escritura en el Finance Tracker de Notion (solo los movimientos del admin).

Respeta las reglas del tracker:
- Gastos → Type 'Expense'; ingresos → divididos en 3 como el Atajo de iOS: Necesidades y
  Entretención con Type 'Income', y Ahorro SIN Type (no suma ni resta: es intencional).
- Transferencias propias y pagos de tarjeta/línea NO se escriben (no son gasto ni ingreso).
- Por defecto funciona en modo 'dry-run': arma las páginas y las devuelve sin enviarlas.
- Idempotente: guarda los ids de página en movimientos.notion_id.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from decimal import Decimal

import httpx

from finanzas import db
from finanzas.lector import reglas

log = logging.getLogger(__name__)

API = "https://api.notion.com/v1/pages"
VERSION = "2022-06-28"
NO_SE_ESCRIBEN = {"transferencia_propia", "pago_tarjeta", "pago_linea_credito"}


@dataclass
class Configuracion:
    database_id: str
    token: str = field(repr=False)
    # últimos dígitos de la cuenta → opción de "Payment Method" (vive en el .env, no en el repo)
    medios_de_pago: dict[str, str] = field(default_factory=dict)
    porcentajes_ingreso: dict[str, int] = field(
        default_factory=lambda: {"Necesidades": 70, "Entretencion": 15, "Ahorro": 15}
    )
    # La automatización actual Gmail→Notion ya escribe las compras con débito/crédito en pesos.
    # Para no duplicarlas, al inicio solo se escribe lo que hoy se pierde.
    tipos: set[str] = field(default_factory=lambda: {"transferencia_enviada", "transferencia_recibida", "compra_usd"})
    dry_run: bool = True


def _medio(cfg: Configuracion, mov: sqlite3.Row) -> str | None:
    cuenta = mov["cuenta_origen"] or mov["cuenta_destino"] or ""
    digitos = "".join(ch for ch in cuenta if ch.isdigit())
    for sufijo, opcion in cfg.medios_de_pago.items():
        if digitos.endswith(sufijo):
            return opcion
    return None


def paginas_para(cfg: Configuracion, mov: sqlite3.Row) -> list[dict]:
    tipo = mov["tipo"]
    if mov["estado"] != "registrado" or tipo in NO_SE_ESCRIBEN or tipo in reglas.TIPOS_SIN_MOVIMIENTO:
        return []
    clave = "compra_usd" if tipo == "compra" and mov["moneda"] == "USD" else tipo
    if clave not in cfg.tipos:
        return []

    base = {
        "Date": {"date": {"start": mov["fecha"].replace(" ", "T")}},
        "Revisado": {"checkbox": False},
        "Titularidad": {"select": {"name": "Individual"}},
        "Notes": {"rich_text": [{"text": {"content": f"Automático ({mov['via']}). {mov['moneda']}"}}]},
    }
    if medio := _medio(cfg, mov):
        base["Payment Method"] = {"select": {"name": medio}}
    nombre = mov["contraparte"] or tipo.replace("_", " ").capitalize()

    def pagina(nombre: str, monto: Decimal, tipo_notion: str | None, clase: str | None) -> dict:
        props = {
            **base,
            "Name": {"title": [{"text": {"content": nombre[:100]}}]},
            "Amount": {"number": float(monto)},
        }
        if tipo_notion:
            props["Type"] = {"select": {"name": tipo_notion}}
        if clase:
            props["Clase de Gasto"] = {"select": {"name": clase}}
        return {"parent": {"database_id": cfg.database_id}, "properties": props}

    monto = Decimal(mov["monto"])
    if tipo == "transferencia_recibida":
        return [
            pagina(nombre, parte, None if clase == "Ahorro" else "Income", clase)
            for clase, parte in reglas.dividir_ingreso(monto, cfg.porcentajes_ingreso)
        ]
    return [pagina(nombre, monto, "Expense", None)]


class EscritorNotion:
    def __init__(self, con: sqlite3.Connection, cfg: Configuracion, http: httpx.Client | None = None):
        self.con, self.cfg = con, cfg
        self.http = http or httpx.Client(timeout=30)

    def sincronizar(self, dueno_id: int) -> list[dict]:
        """Devuelve las páginas que se crearon (o que se crearían, en dry-run)."""
        hechas = []
        for mov in self.con.execute(
            "SELECT * FROM movimientos WHERE dueno_id = ? AND estado = 'registrado' AND notion_id IS NULL"
            " ORDER BY fecha",
            (dueno_id,),
        ).fetchall():
            paginas = paginas_para(self.cfg, mov)
            if not paginas:
                continue
            if self.cfg.dry_run:
                hechas += paginas
                continue
            ids = []
            for p in paginas:
                r = self.http.post(
                    API,
                    json=p,
                    headers={
                        "Authorization": f"Bearer {self.cfg.token}",
                        "Notion-Version": VERSION,
                    },
                )
                r.raise_for_status()
                ids.append(r.json()["id"])
            self.con.execute("UPDATE movimientos SET notion_id = ? WHERE id = ?", (json.dumps(ids), mov["id"]))
            db.auditar(self.con, "notion", "paginas_creadas", {"movimiento": mov["id"], "n": len(ids)})
            hechas += paginas
        return hechas
