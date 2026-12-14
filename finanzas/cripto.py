"""Cifrado autenticado (AES-256-GCM) para tokens y cuarentena.

La clave maestra (32 bytes, base64) vive en un archivo montado como Docker secret; nunca en la
base de datos, en variables de entorno ni en logs. El 'contexto' se usa como dato asociado:
un texto cifrado para un usuario no se puede descifrar como si fuera de otro.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VARIABLE_ARCHIVO = "FINANZAS_CLAVE_MAESTRA_ARCHIVO"


class Cifrador:
    def __init__(self, clave: bytes):
        if len(clave) != 32:
            raise ValueError("la clave maestra debe tener 32 bytes")
        self._aes = AESGCM(clave)

    @classmethod
    def desde_archivo(cls, ruta: str | os.PathLike | None = None) -> Cifrador:
        ruta = ruta or os.environ.get(VARIABLE_ARCHIVO)
        if not ruta:
            raise RuntimeError(f"falta {VARIABLE_ARCHIVO}")
        return cls(base64.b64decode(Path(ruta).read_text().strip()))

    @staticmethod
    def nueva_clave() -> str:
        return base64.b64encode(AESGCM.generate_key(bit_length=256)).decode()

    def cifrar(self, dato: bytes, contexto: str) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._aes.encrypt(nonce, dato, contexto.encode())

    def descifrar(self, cifrado: bytes, contexto: str) -> bytes:
        return self._aes.decrypt(cifrado[:12], cifrado[12:], contexto.encode())
