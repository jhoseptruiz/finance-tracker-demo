"""Respuesta a incidentes (ver docs/amenazas.md §5). Uso dentro del contenedor del lector:
python -m finanzas.incidentes revocar-todos          # revoca TODOS los accesos a Gmail
python -m finanzas.incidentes cerrar-sesiones        # obliga a todos a iniciar sesión de nuevo
python -m finanzas.incidentes suspender CORREO
python -m finanzas.incidentes rotar-clave NUEVA_CLAVE_ARCHIVO
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import sys

from finanzas import db
from finanzas.cripto import Cifrador


def revocar_todos(con: sqlite3.Connection, revocar_en_google) -> int:
    """revocar_en_google(refresh_token) avisa a Google; los tokens se borran pase lo que pase."""
    from finanzas.conectores.gmail import AlmacenTokens

    tokens = AlmacenTokens(con, Cifrador.desde_archivo()) if revocar_en_google else None
    n = 0
    for fila in con.execute("SELECT dueno_id FROM tokens WHERE proveedor = 'google'").fetchall():
        if tokens:
            with contextlib.suppress(Exception):  # se borra igual aunque Google no responda
                revocar_en_google(tokens.obtener(fila["dueno_id"]))
        n += 1
    con.execute("DELETE FROM tokens")
    db.auditar(con, "incidente", "tokens_revocados", {"n": n})
    return n


def cerrar_sesiones(con: sqlite3.Connection) -> int:
    n = con.execute("DELETE FROM sesiones").rowcount
    db.auditar(con, "incidente", "sesiones_cerradas", {"n": n})
    return n


def suspender(con: sqlite3.Connection, email: str) -> None:
    fila = con.execute("SELECT id FROM usuarios WHERE email = ?", (email.lower(),)).fetchone()
    if fila is None:
        raise SystemExit("no existe ese usuario")
    con.execute("UPDATE usuarios SET estado = 'suspendido' WHERE id = ?", (fila["id"],))
    con.execute("DELETE FROM sesiones WHERE dueno_id = ?", (fila["id"],))
    db.auditar(con, "incidente", "usuario_suspendido", {"id": fila["id"]})


def rotar_clave(con: sqlite3.Connection, vieja: Cifrador, nueva: Cifrador) -> int:
    """Vuelve a cifrar tokens y cuarentena con la clave nueva, en una sola transacción."""
    n = 0
    con.execute("BEGIN")
    try:
        for t in con.execute("SELECT * FROM tokens").fetchall():
            ctx = f"token:{t['proveedor']}:{t['dueno_id']}"
            con.execute(
                "UPDATE tokens SET cifrado = ? WHERE dueno_id = ? AND proveedor = ?",
                (nueva.cifrar(vieja.descifrar(t["cifrado"], ctx), ctx), t["dueno_id"], t["proveedor"]),
            )
            n += 1
        for q in con.execute("SELECT * FROM cuarentena").fetchall():
            ctx = f"cuarentena:{q['dueno_id']}"
            con.execute(
                "UPDATE cuarentena SET cifrado = ? WHERE id = ?",
                (nueva.cifrar(vieja.descifrar(q["cifrado"], ctx), ctx), q["id"]),
            )
            n += 1
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    db.auditar(con, "incidente", "clave_rotada", {"n": n})
    return n


def main(argv: list[str]) -> None:
    con = db.conectar(os.environ.get("FINANZAS_DB", "/datos/finanzas.sqlite3"))
    orden = argv[1] if len(argv) > 1 else ""
    if orden == "revocar-todos":
        import httpx

        from finanzas.conectores.gmail import REVOCAR_URL

        print(
            f"{revocar_todos(con, lambda t: httpx.post(REVOCAR_URL, data={'token': t}, timeout=15))} accesos revocados"
        )
    elif orden == "cerrar-sesiones":
        print(f"{cerrar_sesiones(con)} sesiones cerradas")
    elif orden == "suspender" and len(argv) > 2:
        suspender(con, argv[2])
        print("usuario suspendido")
    elif orden == "rotar-clave" and len(argv) > 2:
        n = rotar_clave(con, Cifrador.desde_archivo(), Cifrador.desde_archivo(argv[2]))
        print(f"{n} registros cifrados con la clave nueva; reemplaza secrets/clave_maestra y reinicia")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
