"""Cliente de la IA local (Ollama). La IA no tiene herramientas: solo devuelve JSON con un
esquema fijo, y cada valor que devuelve debe aparecer literal en el correo."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Protocol

import httpx

log = logging.getLogger(__name__)

TIPOS = (
    "compra",
    "giro",
    "transferencia_enviada",
    "transferencia_recibida",
    "transferencia_propia",
    "pago_tarjeta",
    "pago_linea_credito",
    "rechazada",
    "no_es_movimiento",
)
CAMPOS = ("monto", "fecha_hora", "contraparte", "cuenta_origen", "cuenta_destino", "id_transaccion")
ESQUEMA = {
    "type": "object",
    "required": ["tipo", *CAMPOS],
    "properties": {
        "tipo": {"type": "string", "enum": list(TIPOS)},
        **{c: {"type": "string"} for c in CAMPOS},
    },
}
OPCIONES = {"num_thread": 2, "num_ctx": 2048, "temperature": 0}
PROMPT = """Eres un lector de correos bancarios chilenos. Devuelve JSON.
- tipo: compra (pago a un comercio), giro (retiro en cajero), transferencia_enviada (a otra persona),
  transferencia_recibida (otra persona te transfiere), transferencia_propia (entre cuentas del mismo titular),
  pago_tarjeta (pago de tarjeta de crédito), pago_linea_credito, rechazada (transacción bloqueada o rechazada),
  no_es_movimiento (publicidad u otro aviso sin movimiento de dinero).
- Los demás campos: cópialos EXACTAMENTE como aparecen en el texto, sin cambiar formato. Cadena vacía si no existen.
- monto: el monto en pesos que salió o entró de la cuenta (con su símbolo, ej. "$3.000" o "US$1,00").
- contraparte: comercio o persona del otro lado (no el titular).

Remitente: {remitente}
Asunto: {asunto}
Correo:
{texto}"""


class ClienteIA(Protocol):
    def leer(self, remitente: str, asunto: str, texto: str) -> dict[str, str]: ...


def anclar_literal(valores: dict[str, str], texto: str) -> dict[str, str]:
    """Descarta valores que no están en el texto. Repara el caso conocido del símbolo de moneda
    cambiado (la IA devolvió 'US$65,42' cuando el texto dice 'USD$65,42')."""
    out = {"tipo": valores.get("tipo", "")}
    for c in CAMPOS:
        v = (valores.get(c) or "").strip()
        if v and v not in texto:
            numero = re.sub(r"^(US\$|USD\$?|\$)\s?", "", v)
            m = re.search(r"(?:USD\$|US\$|\$)\s?" + re.escape(numero), texto) if numero else None
            v = m.group(0) if m else ""
            if not v:
                log.info("IA devolvió un valor que no está en el correo; se descarta (campo %s)", c)
        out[c] = v
    if out["tipo"] not in TIPOS:
        out["tipo"] = ""
    return out


# Límite del texto que se manda a la IA. El contexto es de 2.048 tokens (num_ctx) y debe caber
# también el prompt (~350) y la respuesta (~250). En español son ~3-4 caracteres por token; los
# datos del movimiento están siempre al comienzo del correo y lo que sobra es pie de página.
MAX_CARACTERES_IA = 3500


class ErrorIAPermanente(RuntimeError):
    """La IA rechazó el correo (p. ej. demasiado largo): reintentar no sirve."""


def recortar(texto: str) -> str:
    return texto if len(texto) <= MAX_CARACTERES_IA else texto[:MAX_CARACTERES_IA]


class ClienteOllama:
    def __init__(
        self,
        url: str = "http://finanzas-ollama:11434",
        modelo: str = "qwen3:4b-instruct",
        timeout: float = 900,
        reintentos: int = 2,
        http: httpx.Client | None = None,
    ):
        self.url, self.modelo, self.reintentos = url.rstrip("/"), modelo, reintentos
        self.http = http or httpx.Client(timeout=timeout)
        self.llamadas = 0
        self.segundos = 0.0

    def leer(self, remitente: str, asunto: str, texto: str) -> dict[str, str]:
        if len(texto) > MAX_CARACTERES_IA:
            log.info("correo largo (%d caracteres): se envía a la IA solo el comienzo", len(texto))
            texto = recortar(texto)
        cuerpo = {
            "model": self.modelo,
            "stream": False,
            "format": ESQUEMA,
            "options": OPCIONES,
            "messages": [
                {
                    "role": "user",
                    "content": PROMPT.format(remitente=remitente, asunto=asunto, texto=texto),
                }
            ],
        }
        ultimo: Exception | None = None
        for intento in range(self.reintentos + 1):
            try:
                t = time.monotonic()
                r = self.http.post(f"{self.url}/api/chat", json=cuerpo)
                r.raise_for_status()
                valores = json.loads(r.json()["message"]["content"])
                self.llamadas += 1
                self.segundos += time.monotonic() - t
                return anclar_literal(valores, texto)
            except httpx.HTTPStatusError as e:
                if 400 <= e.response.status_code < 500:
                    log.warning("IA rechazó el correo (HTTP %d); no se reintenta", e.response.status_code)
                    raise ErrorIAPermanente(f"la IA rechazó el correo (HTTP {e.response.status_code})") from e
                ultimo = e
                log.warning("IA falló (intento %d): %s", intento + 1, type(e).__name__)
                time.sleep(min(2**intento, 10))
            except (httpx.HTTPError, KeyError, ValueError) as e:
                ultimo = e
                log.warning("IA falló (intento %d): %s", intento + 1, type(e).__name__)
                time.sleep(min(2**intento, 10))
        raise RuntimeError("la IA no respondió") from ultimo


class ClienteIAGrabado:
    """Para pruebas: devuelve respuestas de IA reales ya grabadas en los fixtures."""

    def __init__(self, respuestas: dict[str, dict[str, str]]):
        self.respuestas = respuestas  # texto limpio → valores
        self.llamadas = 0

    def leer(self, remitente: str, asunto: str, texto: str) -> dict[str, str]:
        self.llamadas += 1
        return anclar_literal(self.respuestas[texto], texto)
