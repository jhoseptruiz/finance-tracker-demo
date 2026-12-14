"""Estado de cuenta de la tarjeta de crédito (PDF adjunto al correo del banco).

El PDF viene con clave (en Edwards / Banco de Chile: 4 dígitos del RUT). La clave se guarda cifrada
en `tokens` (proveedor 'pdf') y la escribe la persona en Cuenta. Del PDF se guardan solo los
números de la factura; el PDF no se guarda.
"""

from __future__ import annotations

import io
import json
import logging
import re
import sqlite3
import time
from decimal import Decimal

from pypdf import PdfReader

from finanzas import db
from finanzas.cripto import Cifrador
from finanzas.lector import autenticidad

log = logging.getLogger(__name__)
REVISAR_CADA = 3600  # segundos entre búsquedas de estados de cuenta en Gmail


# ---------------------------------------------------------------- clave del PDF
def _contexto(dueno_id: int) -> str:
    return f"token:pdf:{dueno_id}"


def guardar_clave(con: sqlite3.Connection, cifrador: Cifrador, dueno_id: int, clave: str) -> None:
    con.execute(
        "INSERT INTO tokens (dueno_id, proveedor, cifrado, actualizado) VALUES (?, 'pdf', ?, ?)"
        " ON CONFLICT (dueno_id, proveedor) DO UPDATE SET cifrado = excluded.cifrado,"
        " actualizado = excluded.actualizado",
        (dueno_id, cifrador.cifrar(clave.encode(), _contexto(dueno_id)), db.ahora()),
    )
    db.auditar(con, f"usuario:{dueno_id}", "token_guardado", {"proveedor": "pdf"})


def obtener_clave(con: sqlite3.Connection, cifrador: Cifrador, dueno_id: int) -> str | None:
    f = con.execute("SELECT cifrado FROM tokens WHERE dueno_id = ? AND proveedor = 'pdf'", (dueno_id,)).fetchone()
    return cifrador.descifrar(f["cifrado"], _contexto(dueno_id)).decode() if f else None


# ---------------------------------------------------------------- lectura del PDF
def texto_de(pdf: bytes, clave: str) -> str:
    lector = PdfReader(io.BytesIO(pdf))
    if lector.is_encrypted and not lector.decrypt(clave):
        raise ValueError("clave del PDF incorrecta")
    return "\n".join(p.extract_text() or "" for p in lector.pages)


def _pesos(s: str) -> str:
    return str(int(s.replace(".", "")))


def _dolares(s: str) -> str:
    return str(Decimal(s.replace(".", "").replace(",", ".")))


def _fecha(s: str) -> str:
    d, m, a = s.split("/")
    return f"{'20' + a if len(a) == 2 else a}-{m}-{d}"


_NAC = re.compile(
    r"^\s*(?:\S.*?\s+)?(\d\d/\d\d/\d\d)\s+\d{12}\s+(.+?)\s+\$\s+(-?[\d.]+)\s+\$\s+-?[\d.]+"
    r"\s+(\d\d)/(\d\d)\s+\$\s+(-?[\d.]+)\s*$",
    re.M,
)
_INT = re.compile(r"^\s*\d{4}\s+\d+\s+(\d\d/\d\d/\d\d)\s+(.+?)\s+[A-Z]{2}\s+-?[\d.]+,\d\d\s+(-?[\d.]+,\d\d)\s*$", re.M)


def _buscar(patron: str, texto: str, flags: int = 0) -> re.Match:
    m = re.search(patron, texto, flags)
    if not m:
        raise ValueError(f"no se encontró en el estado de cuenta: {patron[:40]}")
    return m


def interpretar(texto: str) -> dict:
    """Texto del estado de cuenta (formato Banco de Chile / Edwards, extraído con pypdf) → factura."""
    nacional, _, internacional = texto.partition("ESTADO DE CUENTA INTERNACIONAL")
    cupo = _buscar(r"^\s*\$ ([\d.]+) \$ ([\d.]+) \$ (-?[\d.]+)\s*$", nacional, re.M)
    lineas = [
        {
            "fecha": _fecha(m[1]),
            "descripcion": re.sub(r"\s+TASA INT\.\s+[\d,]+%$", "", " ".join(m[2].split())),
            "monto": _pesos(m[3]),
            "cuota": int(m[4]),
            "cuotas": int(m[5]),
            "valor_cuota": _pesos(m[6]),
            "moneda": "CLP",
        }
        for m in _NAC.finditer(nacional)
    ]
    lineas += [
        {"fecha": _fecha(m[1]), "descripcion": " ".join(m[2].split()), "monto": _dolares(m[3]), "moneda": "USD"}
        for m in _INT.finditer(internacional)
    ]
    venc = re.search(
        r"VENCIMIENTO PR[ÓO]XIMOS \d MESES\s*\n\s*ACTUAL ([A-ZÁÉÍÓÚ ]+?)\s*\n((?:\s*\$\s*[\d.]+)+)", nacional
    )
    meses, valores = (venc[1].split(), re.findall(r"\$\s*([\d.]+)", venc[2])) if venc else ([], [])
    proximo = re.search(r"PR[ÓO]XIMO PER[ÍI]ODO DE FACTURACI[ÓO]N (\d\d/\d\d/\d{4}) (\d\d/\d\d/\d{4})", nacional)
    usd = re.search(r"TOTAL TARJETA X[X ]+\d{4}\s+(-?[\d.]+,\d\d)", internacional)
    return {
        "tarjeta": _buscar(r"N° DE TARJETA DE CR[ÉE]DITO .*?(\d{4})\s*$", nacional, re.M)[1],
        "cierre": _fecha(_buscar(r"FECHA ESTADO DE CUENTA (\d\d/\d\d/\d{4})", nacional)[1]),
        "pagar_hasta": _fecha(_buscar(r"^\s*(\d\d/\d\d/\d{4}) \1\s*$", nacional, re.M)[1]),
        "total": _pesos(_buscar(r"MONTO TOTAL FACTURADO A PAGAR \(\s*\$\s*(-?[\d.]+)", nacional)[1]),
        "minimo": _pesos(_buscar(r"MONTO M[ÍI]NIMO A PAGAR\s+\$\s*([\d.]+)", nacional)[1]),
        "cupo_total": _pesos(cupo[1]),
        "cupo_usado": _pesos(cupo[2]),
        "usd": _dolares(usd[1]) if usd else "0",
        # "ACTUAL" del cuadro de vencimientos: lo que queda en cuotas después de esta factura
        "cuotas_futuras": _pesos(valores[0]) if valores else "0",
        "vencimientos": [[mes.capitalize(), _pesos(v)] for mes, v in zip(meses, valores[1:], strict=False)],
        "proximo_cierre": _fecha(proximo[2]) if proximo else None,
        "lineas": lineas,
    }


# ---------------------------------------------------------------- importación desde Gmail
class LectorFacturas:
    """Una vez por hora busca en Gmail los estados de cuenta nuevos de cada persona con clave guardada."""

    def __init__(self, con: sqlite3.Connection, gmail, cifrador: Cifrador):
        self.con, self.gmail, self.cifrador = con, gmail, cifrador
        self._ultima: dict[int, float] = {}
        self._fallidos: dict[tuple[int, str], set[str]] = {}  # (dueño, clave) → correos que no se pudieron leer

    def revisar(self, dueno_id: int, ahora: float | None = None) -> int:
        ahora = time.time() if ahora is None else ahora
        if dueno_id in self._ultima and ahora - self._ultima[dueno_id] < REVISAR_CADA:
            return 0
        self._ultima[dueno_id] = ahora
        clave = obtener_clave(self.con, self.cifrador, dueno_id)
        if not clave:
            return 0
        fallidos = self._fallidos.setdefault((dueno_id, clave), set())
        vistos = {r[0] for r in self.con.execute("SELECT mensaje_id FROM facturas WHERE dueno_id = ?", (dueno_id,))}
        nuevas = 0
        for mid, remitente, cabeceras, pdf in self.gmail.estados_de_cuenta(dueno_id, vistos | fallidos):
            if not autenticidad.verificar(remitente, cabeceras).valido:
                fallidos.add(mid)
                db.auditar(self.con, "lector", "factura_no_autentica", {"dueno_id": dueno_id})
                continue
            try:
                f = interpretar(texto_de(pdf, clave))
            except Exception as e:  # PDF con otra clave o de otro formato: no bloquea a los demás
                fallidos.add(mid)
                log.warning("usuario %s: no se pudo leer un estado de cuenta: %s", dueno_id, e)
                db.auditar(self.con, "lector", "factura_no_leida", {"dueno_id": dueno_id})
                continue
            self.con.execute(
                """INSERT OR IGNORE INTO facturas (dueno_id, mensaje_id, tarjeta, cierre, pagar_hasta, total, minimo,
                   cupo_total, cupo_usado, usd, cuotas_futuras, proximo_cierre, vencimientos, lineas, creado)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    dueno_id,
                    mid,
                    *(f[k] for k in ("tarjeta", "cierre", "pagar_hasta", "total", "minimo", "cupo_total")),
                    *(f[k] for k in ("cupo_usado", "usd", "cuotas_futuras", "proximo_cierre")),
                    json.dumps(f["vencimientos"]),
                    json.dumps(f["lineas"], ensure_ascii=False),
                    db.ahora(),
                ),
            )
            nuevas += 1
        return nuevas
