"""Base de DEMOSTRACIÓN con los fixtures anonimizados, para probar la app en local.
    uv run python scripts/demo.py /tmp/demo.sqlite3     → imprime un token de sesión de prueba
Nunca usar con datos reales ni en el PC de producción."""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from finanzas import db
from finanzas.api import seguridad
from finanzas.api.config import Config
from finanzas.lector.ia import ClienteIAGrabado
from finanzas.lector.limpieza import huella, limpiar
from finanzas.lector.procesador import CorreoEntrante, Procesador

correos = json.loads((Path(__file__).parent.parent / "tests/fixtures/correos.json").read_text(encoding="utf-8"))
con = db.conectar(sys.argv[1])
admin = db.crear_usuario(con, "demo@ejemplo.cl", "Demo", "admin")
p = Procesador(con, ClienteIAGrabado({limpiar(c["cuerpo"]): c["ia"] for c in correos}), verificar_dkim=False)
for c in correos:
    recibido = datetime.fromisoformat(c.get("recibido", "2026-10-15T15:00:00+00:00")).astimezone(UTC)
    p.procesar(CorreoEntrante(admin, c["id"], c["remitente"], c["asunto"], c["cuerpo"], recibido))
# confirma los tipos de todos los formatos salvo uno, para que la bandeja muestre ejemplos
tipos = {huella(c["remitente"], c["asunto"]): c["esperado"]["tipo"] for c in correos}
for i, item in enumerate(con.execute("SELECT * FROM bandeja WHERE clase = 'tipo_formato'").fetchall()):
    if i:
        p.responder(item["id"], tipos[item["clave"]], admin)
con.execute(
    "INSERT INTO saldos (dueno_id, cuenta, monto, fecha, creado) VALUES (?, '1111', '480000', '2026-10-01 09:00', ?)",
    (admin, db.ahora()),
)
print(seguridad.crear_sesion(con, Config(access_desactivado=True), admin))
