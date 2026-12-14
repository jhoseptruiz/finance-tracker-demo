"""Base SQLite. Todo dato de una persona lleva dueno_id; las plantillas y formatos son globales."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path

MIGRACIONES = [
    """
    CREATE TABLE usuarios (
        id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, nombre TEXT NOT NULL DEFAULT '',
        rol TEXT NOT NULL DEFAULT 'familiar' CHECK (rol IN ('admin', 'familiar')),
        estado TEXT NOT NULL DEFAULT 'activo', creado TEXT NOT NULL);
    CREATE TABLE cuentas (
        id INTEGER PRIMARY KEY, dueno_id INTEGER NOT NULL REFERENCES usuarios(id),
        numero TEXT NOT NULL, propia INTEGER NOT NULL DEFAULT 1, origen TEXT NOT NULL,
        etiqueta TEXT NOT NULL DEFAULT '', UNIQUE (dueno_id, numero));
    CREATE TABLE formatos (
        huella TEXT PRIMARY KEY, tipo_sugerido TEXT, tipo_confirmado TEXT,
        confirmado_por INTEGER REFERENCES usuarios(id), creado TEXT NOT NULL);
    CREATE TABLE plantillas (
        id INTEGER PRIMARY KEY, huella TEXT NOT NULL REFERENCES formatos(huella),
        campos TEXT NOT NULL, estado TEXT NOT NULL, usos INTEGER NOT NULL DEFAULT 0,
        creado TEXT NOT NULL);
    CREATE TABLE movimientos (
        id TEXT PRIMARY KEY, dueno_id INTEGER NOT NULL REFERENCES usuarios(id),
        huella TEXT NOT NULL, tipo TEXT, tipo_sugerido TEXT,
        monto TEXT, moneda TEXT, fecha TEXT, contraparte TEXT,
        cuenta_origen TEXT, cuenta_destino TEXT, id_transaccion TEXT,
        via TEXT NOT NULL, estado TEXT NOT NULL, duplicado_de TEXT, notion_id TEXT,
        creado TEXT NOT NULL);
    CREATE INDEX movimientos_dueno ON movimientos (dueno_id, fecha);
    CREATE TABLE bandeja (
        id INTEGER PRIMARY KEY, dueno_id INTEGER REFERENCES usuarios(id),
        clase TEXT NOT NULL, clave TEXT NOT NULL, datos TEXT NOT NULL,
        respuesta TEXT, creado TEXT NOT NULL, resuelto TEXT, UNIQUE (dueno_id, clase, clave));
    CREATE TABLE cuarentena (
        id INTEGER PRIMARY KEY, dueno_id INTEGER NOT NULL REFERENCES usuarios(id),
        motivo TEXT NOT NULL, cifrado BLOB NOT NULL, expira TEXT NOT NULL);
    CREATE TABLE tokens (
        dueno_id INTEGER NOT NULL REFERENCES usuarios(id), proveedor TEXT NOT NULL,
        cifrado BLOB NOT NULL, actualizado TEXT NOT NULL, PRIMARY KEY (dueno_id, proveedor));
    CREATE TABLE auditoria (
        id INTEGER PRIMARY KEY, ts TEXT NOT NULL, actor TEXT NOT NULL, accion TEXT NOT NULL,
        detalle TEXT NOT NULL DEFAULT '');
    CREATE TRIGGER auditoria_sin_cambios BEFORE UPDATE ON auditoria
        BEGIN SELECT RAISE(ABORT, 'auditoria es de solo escritura'); END;
    CREATE TRIGGER auditoria_sin_borrar BEFORE DELETE ON auditoria
        BEGIN SELECT RAISE(ABORT, 'auditoria es de solo escritura'); END;
    """,
    """
    CREATE TABLE sincronizacion (
        dueno_id INTEGER NOT NULL REFERENCES usuarios(id), proveedor TEXT NOT NULL,
        ultimo_epoch INTEGER NOT NULL DEFAULT 0, actualizado TEXT NOT NULL,
        PRIMARY KEY (dueno_id, proveedor));
    """,
    """
    CREATE TABLE sesiones (
        hash TEXT PRIMARY KEY, dueno_id INTEGER NOT NULL REFERENCES usuarios(id),
        creado TEXT NOT NULL, ultimo_uso TEXT NOT NULL, expira TEXT NOT NULL);
    CREATE TABLE oauth_pendientes (
        estado TEXT PRIMARY KEY, verificador TEXT NOT NULL, nonce TEXT NOT NULL,
        proposito TEXT NOT NULL, dueno_id INTEGER, expira TEXT NOT NULL);
    CREATE TABLE saldos (
        id INTEGER PRIMARY KEY, dueno_id INTEGER NOT NULL REFERENCES usuarios(id),
        cuenta TEXT NOT NULL, monto TEXT NOT NULL, fecha TEXT NOT NULL, creado TEXT NOT NULL);
    CREATE TABLE eventos_cliente (
        uuid TEXT PRIMARY KEY, dueno_id INTEGER NOT NULL REFERENCES usuarios(id), creado TEXT NOT NULL);
    """,
    """
    CREATE TABLE preferencias (
        dueno_id INTEGER PRIMARY KEY REFERENCES usuarios(id), datos TEXT NOT NULL, actualizado TEXT NOT NULL);
    CREATE TABLE consentimientos (
        dueno_id INTEGER NOT NULL REFERENCES usuarios(id), version TEXT NOT NULL, ts TEXT NOT NULL,
        PRIMARY KEY (dueno_id, version));
    CREATE TABLE alertas_estado (clave TEXT PRIMARY KEY, valor TEXT NOT NULL);
    """,
    # Fase 5: lo que hoy se anota a mano en Notion (clase, titularidad, quién debe) + reglas por comercio.
    """
    ALTER TABLE movimientos ADD COLUMN clase TEXT
        CHECK (clase IN ('Necesidades', 'Entretencion', 'Ahorro', 'Terceros'));
    ALTER TABLE movimientos ADD COLUMN titularidad TEXT
        CHECK (titularidad IN ('Individual', 'Compartido', 'Familia'));
    ALTER TABLE movimientos ADD COLUMN persona TEXT;
    ALTER TABLE movimientos ADD COLUMN nota TEXT;
    ALTER TABLE movimientos ADD COLUMN revisado INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE movimientos ADD COLUMN clase_origen TEXT;
    ALTER TABLE movimientos ADD COLUMN cuotas INTEGER CHECK (cuotas BETWEEN 1 AND 48);
    CREATE TABLE reglas_comercio (
        dueno_id INTEGER NOT NULL REFERENCES usuarios(id), clave TEXT NOT NULL,
        clase TEXT NOT NULL, titularidad TEXT NOT NULL DEFAULT 'Individual', persona TEXT,
        origen TEXT NOT NULL, usos INTEGER NOT NULL DEFAULT 0, actualizado TEXT NOT NULL,
        PRIMARY KEY (dueno_id, clave));
    """,
    # Fase 6: el ahorro del mes solo cuenta cuando la persona confirma que lo separó.
    """
    CREATE TABLE ahorros (
        dueno_id INTEGER NOT NULL REFERENCES usuarios(id), mes TEXT NOT NULL, monto TEXT NOT NULL,
        confirmado TEXT NOT NULL, PRIMARY KEY (dueno_id, mes));
    """,
    # Fase 7: Por cobrar. Lo que te deben sin pasar por una compra Terceros (préstamos con interés,
    # trabajos), qué parte de cada ingreso paga a quién, y lo que se espera cada mes (planes).
    """
    CREATE TABLE cargos (
        id INTEGER PRIMARY KEY, dueno_id INTEGER NOT NULL REFERENCES usuarios(id),
        persona TEXT NOT NULL, tipo TEXT NOT NULL CHECK (tipo IN ('prestamo', 'trabajo', 'otro')),
        concepto TEXT NOT NULL, monto TEXT NOT NULL, fecha TEXT NOT NULL,
        cuotas INTEGER NOT NULL DEFAULT 1 CHECK (cuotas BETWEEN 1 AND 48),
        tasa TEXT NOT NULL DEFAULT '0', mov_id TEXT, creado TEXT NOT NULL);
    CREATE TABLE abonos (
        id INTEGER PRIMARY KEY, dueno_id INTEGER NOT NULL REFERENCES usuarios(id),
        mov_id TEXT NOT NULL, persona TEXT NOT NULL,
        tipo TEXT NOT NULL CHECK (tipo IN ('devolucion', 'trabajo')),
        monto TEXT NOT NULL, creado TEXT NOT NULL);
    CREATE INDEX abonos_mov ON abonos (dueno_id, mov_id);
    CREATE TABLE planes (
        id INTEGER PRIMARY KEY, dueno_id INTEGER NOT NULL REFERENCES usuarios(id),
        persona TEXT NOT NULL DEFAULT '', concepto TEXT NOT NULL,
        tipo TEXT NOT NULL CHECK (tipo IN ('cobro', 'ingreso', 'pago')),
        monto TEXT NOT NULL, frecuencia TEXT NOT NULL CHECK (frecuencia IN ('mensual', 'semanal')),
        dia INTEGER NOT NULL CHECK (dia BETWEEN 1 AND 31), desde TEXT NOT NULL, hasta TEXT,
        creado TEXT NOT NULL);
    """,
    """
    CREATE TABLE facturas (
        id INTEGER PRIMARY KEY, dueno_id INTEGER NOT NULL REFERENCES usuarios(id),
        mensaje_id TEXT NOT NULL, tarjeta TEXT NOT NULL DEFAULT '', cierre TEXT NOT NULL,
        pagar_hasta TEXT NOT NULL, total TEXT NOT NULL, minimo TEXT NOT NULL DEFAULT '0',
        cupo_total TEXT NOT NULL, cupo_usado TEXT NOT NULL, usd TEXT NOT NULL DEFAULT '0',
        cuotas_futuras TEXT NOT NULL DEFAULT '0', proximo_cierre TEXT,
        vencimientos TEXT NOT NULL DEFAULT '[]', lineas TEXT NOT NULL DEFAULT '[]',
        creado TEXT NOT NULL, UNIQUE (dueno_id, mensaje_id));
    """,
]

# Tablas con datos de una persona (se borran con "Desconectar y borrar todo").
TABLAS_PERSONALES = (
    "movimientos",
    "bandeja",
    "cuentas",
    "saldos",
    "cuarentena",
    "tokens",
    "sesiones",
    "eventos_cliente",
    "sincronizacion",
    "preferencias",
    "consentimientos",
    "oauth_pendientes",
    "reglas_comercio",
    "ahorros",
    "cargos",
    "abonos",
    "planes",
    "facturas",
)


def ahora() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def conectar(ruta: str | Path = ":memory:") -> sqlite3.Connection:
    con = sqlite3.connect(ruta, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA busy_timeout = 5000")  # lector y API comparten la base
    version = con.execute("PRAGMA user_version").fetchone()[0]
    for i, sql in enumerate(MIGRACIONES[version:], start=version + 1):
        con.executescript(f"BEGIN; {sql}; PRAGMA user_version = {i}; COMMIT;")
    return con


class ConexionPorHilo:
    """Una conexión por hilo a la misma base. La API atiende pedidos en paralelo (un hilo cada uno) y
    una conexión compartida se rompe ('bad parameter or other API misuse' → 500 al abrir la app)."""

    def __init__(self, ruta: str | Path):
        self.ruta, self._local = ruta, threading.local()
        self._local.con = conectar(ruta)  # migra una sola vez, al partir

    def __getattr__(self, nombre: str):
        con = getattr(self._local, "con", None)
        if con is None:
            con = self._local.con = conectar(self.ruta)
        return getattr(con, nombre)


def auditar(con: sqlite3.Connection, actor: str, accion: str, detalle: dict | str = "") -> None:
    if isinstance(detalle, dict):
        detalle = json.dumps(detalle, ensure_ascii=False, sort_keys=True)
    con.execute(
        "INSERT INTO auditoria (ts, actor, accion, detalle) VALUES (?, ?, ?, ?)",
        (ahora(), actor, accion, detalle),
    )


def crear_usuario(con: sqlite3.Connection, email: str, nombre: str = "", rol: str = "familiar") -> int:
    cur = con.execute(
        "INSERT INTO usuarios (email, nombre, rol, creado) VALUES (?, ?, ?, ?)",
        (email, nombre, rol, ahora()),
    )
    auditar(con, "sistema", "usuario_creado", {"id": cur.lastrowid, "rol": rol})
    return int(cur.lastrowid)
