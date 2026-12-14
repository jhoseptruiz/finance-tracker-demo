"""Derechos de cada persona sobre sus datos (Ley 21.719 y política de datos de las APIs de Google):
consentimiento, exportar todo y borrar todo."""

from __future__ import annotations

import csv
import io
import sqlite3

from finanzas import db

VERSION_AVISO = "2026-11-09"


def registrar_consentimiento(con: sqlite3.Connection, dueno_id: int, version: str = VERSION_AVISO) -> None:
    con.execute(
        "INSERT OR IGNORE INTO consentimientos (dueno_id, version, ts) VALUES (?, ?, ?)",
        (dueno_id, version, db.ahora()),
    )
    db.auditar(con, f"usuario:{dueno_id}", "consentimiento", {"version": version})


def tiene_consentimiento(con: sqlite3.Connection, dueno_id: int, version: str = VERSION_AVISO) -> bool:
    return (
        con.execute("SELECT 1 FROM consentimientos WHERE dueno_id = ? AND version = ?", (dueno_id, version)).fetchone()
        is not None
    )


def exportar_csv(con: sqlite3.Connection, dueno_id: int) -> str:
    salida = io.StringIO()
    w = csv.writer(salida)
    w.writerow(
        [
            "seccion",
            "fecha",
            "tipo",
            "monto",
            "moneda",
            "contraparte",
            "estado",
            "clase",
            "titularidad",
            "persona",
            "nota",
        ]
    )
    for m in con.execute("SELECT * FROM movimientos WHERE dueno_id = ? ORDER BY fecha", (dueno_id,)):
        w.writerow(
            [
                "movimiento",
                m["fecha"],
                m["tipo"] or "",
                m["monto"] or "",
                m["moneda"] or "",
                m["contraparte"] or "",
                m["estado"],
                m["clase"] or "",
                m["titularidad"] or "",
                m["persona"] or "",
                m["nota"] or "",
            ]
        )
    for s in con.execute("SELECT * FROM saldos WHERE dueno_id = ? ORDER BY fecha", (dueno_id,)):
        w.writerow(["saldo", s["fecha"], "", s["monto"], "CLP", f"cuenta {s['cuenta']}", ""])
    for c in con.execute("SELECT * FROM cuentas WHERE dueno_id = ?", (dueno_id,)):
        w.writerow(["cuenta_propia", "", "", "", "", c["numero"], c["origen"]])
    for a in con.execute("SELECT * FROM ahorros WHERE dueno_id = ? ORDER BY mes", (dueno_id,)):
        w.writerow(["ahorro_confirmado", a["confirmado"][:10], a["mes"], a["monto"], "CLP", "", "", "", "", "", ""])
    for r in con.execute("SELECT * FROM reglas_comercio WHERE dueno_id = ?", (dueno_id,)):
        w.writerow(
            [
                "regla_comercio",
                "",
                "",
                "",
                "",
                r["clave"],
                r["origen"],
                r["clase"],
                r["titularidad"],
                r["persona"] or "",
            ]
        )
    for c in con.execute("SELECT * FROM cargos WHERE dueno_id = ? ORDER BY fecha", (dueno_id,)):
        detalle = f"{c['cuotas']} cuotas al {c['tasa']}% mensual"
        w.writerow(
            ["cargo", c["fecha"], c["tipo"], c["monto"], "CLP", c["concepto"], detalle, "", "", c["persona"], ""]
        )
    for a in con.execute("SELECT * FROM abonos WHERE dueno_id = ? ORDER BY id", (dueno_id,)):
        w.writerow(
            ["abono", "", a["tipo"], a["monto"], "CLP", f"movimiento {a['mov_id']}", "", "", "", a["persona"], ""]
        )
    for pl in con.execute("SELECT * FROM planes WHERE dueno_id = ? ORDER BY id", (dueno_id,)):
        cada = f"{pl['frecuencia']} día {pl['dia']} hasta {pl['hasta'] or 'sin fin'}"
        w.writerow(
            ["plan", pl["desde"], pl["tipo"], pl["monto"], "CLP", pl["concepto"], cada, "", "", pl["persona"], ""]
        )
    db.auditar(con, f"usuario:{dueno_id}", "datos_exportados")
    return salida.getvalue()


# Sentencias fijas, armadas una vez a partir de la lista de tablas personales (nunca con datos de entrada).
_BORRAR = tuple(f"DELETE FROM {t} WHERE dueno_id = ?" for t in db.TABLAS_PERSONALES)  # noqa: S608  # nosec B608


def borrar_todo(con: sqlite3.Connection, dueno_id: int) -> None:
    """Borra los datos de la persona. La bitácora conserva solo ids (no datos personales)."""
    con.execute("BEGIN")
    try:
        for sentencia in _BORRAR:
            con.execute(sentencia, (dueno_id,))
        con.execute(
            "UPDATE usuarios SET email = ?, nombre = '', estado = 'eliminado' WHERE id = ?",
            (f"eliminado-{dueno_id}@invalido", dueno_id),
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    db.auditar(con, f"usuario:{dueno_id}", "usuario_borrado")
