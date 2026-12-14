"""Configuración de la API. Falla cerrada: sin Cloudflare Access configurado no arranca,
salvo que se desactive explícitamente para desarrollo/CI."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _secreto(variable: str, defecto: str = "") -> str:
    ruta = os.environ.get(variable)
    return Path(ruta).read_text().strip() if ruta else defecto


@dataclass
class Config:
    url_publica: str = "https://finanzas.example.cl"
    google_client_id: str = ""
    google_client_secret: str = field(default="", repr=False)
    access_aud: str = ""  # Application Audience (AUD) de Cloudflare Access
    access_equipo: str = ""  # <equipo>.cloudflareaccess.com
    access_desactivado: bool = False
    horas_inactividad: int = 168  # 7 días sin usar la app (decisión 2026-12-03: menos logins en el teléfono)
    dias_maximos_sesion: int = 30
    db: str = "/datos/finanzas.sqlite3"

    @classmethod
    def desde_entorno(cls) -> Config:
        c = cls(
            url_publica=os.environ.get("FINANZAS_URL_PUBLICA", cls.url_publica),
            google_client_id=os.environ.get("GOOGLE_CLIENT_ID", ""),
            google_client_secret=_secreto("GOOGLE_CLIENT_SECRET_ARCHIVO"),
            access_aud=os.environ.get("CF_ACCESS_AUD", ""),
            access_equipo=os.environ.get("CF_ACCESS_EQUIPO", ""),
            access_desactivado=os.environ.get("FINANZAS_ACCESS_DESACTIVADO") == "1",
            db=os.environ.get("FINANZAS_DB", cls.db),
        )
        c.validar()
        return c

    def validar(self) -> None:
        if not self.access_desactivado and not (self.access_aud and self.access_equipo):
            raise RuntimeError("Cloudflare Access no está configurado (CF_ACCESS_AUD, CF_ACCESS_EQUIPO)")
        if not self.url_publica.startswith("https://") and not self.access_desactivado:
            raise RuntimeError("FINANZAS_URL_PUBLICA debe ser https")
