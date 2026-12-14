"""Herramientas de administración por consola (una sola vez):
python -m finanzas.api.admin crear-admin correo@gmail.com "Nombre"
"""

import os
import sys

from finanzas import db


def main(argv: list[str]) -> None:
    if len(argv) < 3 or argv[1] != "crear-admin":
        sys.exit(__doc__)
    con = db.conectar(os.environ.get("FINANZAS_DB", "/datos/finanzas.sqlite3"))
    if con.execute("SELECT 1 FROM usuarios WHERE rol = 'admin'").fetchone():
        sys.exit("ya existe un administrador")
    uid = db.crear_usuario(con, argv[2].lower(), argv[3] if len(argv) > 3 else "", rol="admin")
    print(f"administrador creado (id {uid})")


if __name__ == "__main__":
    main(sys.argv)
