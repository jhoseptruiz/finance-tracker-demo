"""Run the app locally with the anonymized demo data. DEMO ONLY: never with real data.

    python scripts/demo_servidor.py            → http://localhost:8000/demo

Builds a throwaway SQLite database from tests/fixtures with scripts/demo.py, generates a
random encryption key, turns off Cloudflare Access and adds a /demo route that signs you in
as the demo user. Production keeps Google sign-in behind Cloudflare Access.
"""

from __future__ import annotations

import base64
import os
import sqlite3
import subprocess  # nosec B404: solo ejecuta scripts/demo.py de este repo
import sys
import tempfile
from datetime import date
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

import uvicorn  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402

from finanzas.api import seguridad  # noqa: E402
from finanzas.api.app import crear_app  # noqa: E402
from finanzas.api.config import Config  # noqa: E402

PUERTO = int(os.environ.get("PUERTO", "8000"))


def preparar() -> tuple[str, str]:
    carpeta = Path(os.environ.get("DEMO_DIR") or tempfile.mkdtemp(prefix="finanzas-demo-"))
    carpeta.mkdir(parents=True, exist_ok=True)
    base = carpeta / "demo.sqlite3"
    clave = carpeta / "clave"
    if not clave.exists():
        clave.write_text(base64.b64encode(os.urandom(32)).decode())
        clave.chmod(0o600)
    if not base.exists():
        subprocess.run(  # noqa: S603  # nosec B603: argumentos fijos, sin shell
            [sys.executable, "-I", str(RAIZ / "scripts/demo.py"), str(base)], check=True, stdout=subprocess.DEVNULL
        )
        acercar_al_mes_actual(base)
    return str(base), str(clave)


def _mover(fecha: str, meses: int) -> str:
    """Mueve 'AAAA-MM-DD ...' n meses, ajustando el día al largo del mes."""
    a, m = int(fecha[:4]), int(fecha[5:7]) + meses
    a, m = a + (m - 1) // 12, (m - 1) % 12 + 1
    dia = min(int(fecha[8:10]), 28 if m == 2 else 30 if m in (4, 6, 9, 11) else 31)
    return f"{a:04d}-{m:02d}-{dia:02d}{fecha[10:]}"


def acercar_al_mes_actual(base: Path) -> None:
    """Los correos de ejemplo son de oct-nov 2026: se corren para que el último mes sea el actual."""
    con = sqlite3.connect(base)
    ultimo = con.execute("SELECT max(fecha) FROM movimientos").fetchone()[0]
    if ultimo:
        hoy = date.today()
        meses = (hoy.year - int(ultimo[:4])) * 12 + hoy.month - int(ultimo[5:7])
        if meses:
            consultas = (
                ("SELECT rowid, fecha FROM movimientos", "UPDATE movimientos SET fecha = ? WHERE rowid = ?"),
                ("SELECT rowid, fecha FROM saldos", "UPDATE saldos SET fecha = ? WHERE rowid = ?"),
            )
            for leer, escribir in consultas:
                filas = con.execute(leer).fetchall()
                con.executemany(escribir, [(_mover(f, meses), r) for r, f in filas if f])
            con.commit()
    con.close()


def principal() -> None:
    base, clave = preparar()
    os.environ["FINANZAS_CLAVE_MAESTRA_ARCHIVO"] = clave
    cfg = Config(access_desactivado=True, url_publica=f"http://localhost:{PUERTO}", db=base, google_client_id="demo")
    app = crear_app(cfg)

    def entrar_demo():
        con = app.state.con
        dueno = con.execute("SELECT id FROM usuarios ORDER BY id LIMIT 1").fetchone()["id"]
        respuesta = RedirectResponse("/", status_code=303)
        seguridad.poner_cookie(respuesta, seguridad.crear_sesion(con, cfg, dueno), cfg)
        return respuesta

    # antes del montaje estático en "/", que captura todo lo demás
    app.router.routes.insert(0, APIRoute("/demo", entrar_demo, methods=["GET"], include_in_schema=False))
    print(f"Demo: http://localhost:{PUERTO}/demo  (base {base})")
    uvicorn.run(app, host="127.0.0.1", port=PUERTO)


if __name__ == "__main__":
    principal()
