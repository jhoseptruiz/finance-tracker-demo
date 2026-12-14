"""Respaldo diario de SQLite cifrado con SealedBox (libsodium): el servidor solo tiene la clave
PÚBLICA; la privada vive fuera del PC (gestor de contraseñas). Un respaldo robado del PC no se
puede abrir, ni siquiera con acceso al servidor."""

from __future__ import annotations

import base64
import logging
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from nacl.public import PrivateKey, PublicKey, SealedBox

from finanzas import db

log = logging.getLogger(__name__)
DIARIOS, MENSUALES = 30, 12


def nuevas_claves() -> tuple[str, str]:
    privada = PrivateKey.generate()
    return (base64.b64encode(bytes(privada.public_key)).decode(), base64.b64encode(bytes(privada)).decode())


def respaldar(con: sqlite3.Connection, publica_b64: str, carpeta: Path, ahora: datetime | None = None) -> Path:
    ahora = ahora or datetime.now(UTC)
    carpeta.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        copia = Path(tmp) / "copia.sqlite3"
        destino = sqlite3.connect(copia)
        con.backup(destino)  # copia consistente aunque el lector esté escribiendo
        destino.close()
        cifrado = SealedBox(PublicKey(base64.b64decode(publica_b64))).encrypt(copia.read_bytes())
    archivo = carpeta / f"finanzas-{ahora:%Y-%m-%d}.sqlite3.sellado"
    archivo.write_bytes(cifrado)
    podar(carpeta, ahora)
    db.auditar(con, "respaldo", "respaldo_creado", {"archivo": archivo.name})
    return archivo


def podar(carpeta: Path, ahora: datetime) -> None:
    """Conserva los últimos 30 días y el primer respaldo de cada uno de los últimos 12 meses."""
    archivos = sorted(carpeta.glob("finanzas-*.sqlite3.sellado"))
    fechas = {a: datetime.strptime(a.name[9:19], "%Y-%m-%d").replace(tzinfo=UTC) for a in archivos}
    mensuales: dict[str, Path] = {}
    for a in archivos:
        mensuales.setdefault(fechas[a].strftime("%Y-%m"), a)
    conservar_meses = sorted(mensuales)[-MENSUALES:]
    for a in archivos:
        reciente = (ahora - fechas[a]).days < DIARIOS
        mensual = a in (mensuales[m] for m in conservar_meses)
        if not (reciente or mensual):
            a.unlink()


def restaurar(archivo: Path, privada_b64: str, destino: Path) -> Path:
    datos = SealedBox(PrivateKey(base64.b64decode(privada_b64))).decrypt(archivo.read_bytes())
    destino.write_bytes(datos)
    sqlite3.connect(destino).execute("PRAGMA integrity_check").fetchone()
    return destino


def main(argv: list[str]) -> None:
    """python -m finanzas.respaldo claves                     → genera un par de claves
    python -m finanzas.respaldo restaurar ARCHIVO DESTINO   → pide la clave privada (no se muestra)"""
    import getpass
    import sys

    if len(argv) > 1 and argv[1] == "claves":
        publica, privada = nuevas_claves()
        print(f"RESPALDO_CLAVE_PUBLICA={publica}\nCLAVE PRIVADA (a tu gestor de contraseñas, NO al PC): {privada}")
    elif len(argv) > 3 and argv[1] == "restaurar":
        destino = restaurar(Path(argv[2]), getpass.getpass("Clave privada de respaldo: "), Path(argv[3]))
        n = sqlite3.connect(destino).execute("SELECT COUNT(*) FROM movimientos").fetchone()[0]
        print(f"Restaurado y verificado: {destino} ({n} movimientos)")
    else:
        sys.exit(main.__doc__)


if __name__ == "__main__":
    import sys

    main(sys.argv)
