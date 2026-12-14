"""Aplicación FastAPI: API + PWA estática."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from finanzas import db, registro
from finanzas.api import auth, rutas, seguridad
from finanzas.api.config import Config
from finanzas.conectores.gmail import AlmacenTokens, ClienteGmail, CredencialesApp
from finanzas.cripto import Cifrador

ESTATICO = Path(__file__).parent / "estatico"


def crear_app(
    cfg: Config,
    con: sqlite3.Connection | None = None,
    http: httpx.Client | None = None,
    cifrador: Cifrador | None = None,
) -> FastAPI:
    app = FastAPI(title="Finanzas", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cfg = cfg
    app.state.con = con or db.ConexionPorHilo(cfg.db)
    app.state.http = http or httpx.Client(timeout=20)
    app.state.cifrador = cifrador or Cifrador.desde_archivo()
    app.state.access = seguridad.VerificadorAccess(cfg)
    app.state.google = auth.VerificadorGoogle(cfg, app.state.http)
    app.state.gmail = ClienteGmail(
        CredencialesApp(cfg.google_client_id, cfg.google_client_secret),
        AlmacenTokens(app.state.con, app.state.cifrador),
        app.state.http,
    )
    app.add_middleware(seguridad.CabecerasSeguridad)
    app.include_router(auth.router)
    app.include_router(rutas.router)

    @app.get("/salud", include_in_schema=False)
    def salud():
        return {"ok": True}

    app.mount("/", StaticFiles(directory=ESTATICO, html=True), name="app")
    return app


def principal() -> FastAPI:  # usado por uvicorn --factory
    registro.configurar()
    return crear_app(Config.desde_entorno())
