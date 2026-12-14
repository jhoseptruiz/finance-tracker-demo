"""Servicio del lector: cada N minutos lee Gmail de cada usuario conectado, procesa los correos
y (solo para el admin) sincroniza con Notion. Configuración por variables y Docker secrets."""

from __future__ import annotations

import json
import logging
import os
import signal
import time
from datetime import UTC, datetime
from pathlib import Path

from finanzas import alertas, db, registro, respaldo
from finanzas.conectores.gmail import AlmacenTokens, ClienteGmail, CredencialesApp
from finanzas.conectores.notion import Configuracion, EscritorNotion
from finanzas.cripto import Cifrador
from finanzas.lector.factura import LectorFacturas
from finanzas.lector.ia import ClienteOllama
from finanzas.lector.procesador import Procesador

log = logging.getLogger("lector")
LATIDO = Path(os.environ.get("FINANZAS_LATIDO", "/tmp/latido"))  # noqa: S108  # nosec B108 - tmpfs privado del contenedor


def _secreto(variable: str) -> str:
    ruta = os.environ.get(variable)
    if not ruta:
        raise RuntimeError(f"falta {variable}")
    return Path(ruta).read_text().strip()


def respaldo_diario(con, publica: str | None, carpeta: Path) -> None:
    if not publica:
        return
    hoy = datetime.now(UTC).strftime("%Y-%m-%d")
    if (carpeta / f"finanzas-{hoy}.sqlite3.sellado").exists():
        return
    try:
        respaldo.respaldar(con, publica, carpeta)
    except Exception:
        log.exception("falló el respaldo")
        db.auditar(con, "respaldo", "respaldo_fallido")


def ciclo(
    con,
    procesador: Procesador,
    gmail: ClienteGmail,
    notion: EscritorNotion | None,
    canal: alertas.Telegram | None = None,
    publica: str | None = None,
    carpeta_respaldos: Path = Path("/respaldos"),
    facturas: LectorFacturas | None = None,
) -> None:
    usuarios = con.execute(
        "SELECT u.id, u.rol FROM usuarios u JOIN tokens t ON t.dueno_id = u.id AND t.proveedor = 'google'"
        " WHERE u.estado = 'activo'"
    ).fetchall()
    for u in usuarios:
        try:
            estados: dict[str, int] = {}
            for correo in gmail.nuevos(u["id"]):
                r = procesador.procesar(correo)
                estados[r.estado] = estados.get(r.estado, 0) + 1
            if estados:
                log.info("usuario %s: %s", u["id"], estados)
            if facturas and (n := facturas.revisar(u["id"])):
                log.info("usuario %s: %d estados de cuenta nuevos", u["id"], n)
            if notion and u["rol"] == "admin":
                paginas = notion.sincronizar(u["id"])
                if paginas:
                    log.info(
                        "Notion: %d páginas %s",
                        len(paginas),
                        "(dry-run, no enviadas)" if notion.cfg.dry_run else "creadas",
                    )
        except PermissionError as e:
            log.warning("usuario %s: %s", u["id"], e)
        except Exception:
            log.exception("usuario %s: error en el ciclo", u["id"])
            db.auditar(con, "lector", "lector_error", {"dueno_id": u["id"]})
    procesador.purgar_cuarentena()
    respaldo_diario(con, publica, carpeta_respaldos)
    alertas.revisar(con, canal)
    LATIDO.write_text(str(int(time.time())))


def main() -> None:
    registro.configurar()
    if not os.environ.get("GOOGLE_CLIENT_ID"):
        raise SystemExit("falta GOOGLE_CLIENT_ID en .env (ver docs/PLAN.md §6)")
    con = db.conectar(os.environ.get("FINANZAS_DB", "/datos/finanzas.sqlite3"))
    cifrador = Cifrador.desde_archivo()
    procesador = Procesador(con, ClienteOllama(os.environ.get("OLLAMA_URL", "http://finanzas-ollama:11434")), cifrador)
    gmail = ClienteGmail(
        CredencialesApp(os.environ["GOOGLE_CLIENT_ID"], _secreto("GOOGLE_CLIENT_SECRET_ARCHIVO")),
        AlmacenTokens(con, cifrador),
    )
    notion = None
    if os.environ.get("NOTION_DATABASE_ID"):
        notion = EscritorNotion(
            con,
            Configuracion(
                database_id=os.environ["NOTION_DATABASE_ID"],
                token=_secreto("NOTION_TOKEN_ARCHIVO"),
                medios_de_pago=json.loads(_secreto("NOTION_MEDIOS_ARCHIVO"))
                if os.environ.get("NOTION_MEDIOS_ARCHIVO")
                else {},
                dry_run=os.environ.get("NOTION_DRY_RUN", "1") != "0",
            ),
        )

    canal = None
    if os.environ.get("TELEGRAM_CHAT_ID"):
        canal = alertas.Telegram(_secreto("TELEGRAM_TOKEN_ARCHIVO"), os.environ["TELEGRAM_CHAT_ID"])
    publica = os.environ.get("RESPALDO_CLAVE_PUBLICA") or None
    if not publica:
        log.warning("sin RESPALDO_CLAVE_PUBLICA: no se harán respaldos")

    facturas = LectorFacturas(con, gmail, cifrador)
    minutos = int(os.environ.get("FINANZAS_CADA_MINUTOS", "5"))
    detener = {"si": False}
    signal.signal(signal.SIGTERM, lambda *_: detener.update(si=True))
    log.info(
        "lector iniciado; ciclo cada %d min; Notion %s",
        minutos,
        "desactivado" if not notion else ("dry-run" if notion.cfg.dry_run else "escritura real"),
    )
    while not detener["si"]:
        ciclo(con, procesador, gmail, notion, canal, publica, facturas=facturas)
        for _ in range(minutos * 60):
            if detener["si"]:
                break
            time.sleep(1)


if __name__ == "__main__":
    main()
