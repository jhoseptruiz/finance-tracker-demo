"""Pipeline de un correo: autenticidad → plantilla o IA → reglas → duplicados → guardar."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta

from finanzas import clasificacion, db
from finanzas.cripto import Cifrador
from finanzas.lector import autenticidad, duplicados, plantillas, reglas
from finanzas.lector import normalizar as norm
from finanzas.lector.ia import ClienteIA, ErrorIAPermanente
from finanzas.lector.limpieza import huella as calcular_huella
from finanzas.lector.limpieza import limpiar

log = logging.getLogger(__name__)
DIAS_CUARENTENA = 7


@dataclass
class CorreoEntrante:
    dueno_id: int
    mensaje_id: str
    remitente: str
    asunto: str
    cuerpo: str
    recibido: datetime
    cabeceras: dict[str, str] = field(default_factory=dict)


@dataclass
class Resultado:
    id: str
    estado: str  # registrado | pendiente_tipo | ignorado | duplicado | cuarentena | ya_procesado
    via: str  # plantilla | plantilla+IA | IA | -
    tipo: str | None = None
    monto: str | None = None
    moneda: str | None = None
    fecha: str | None = None
    contraparte: str = ""
    duplicado_de: str | None = None
    ia_llamadas: int = 0


class Procesador:
    def __init__(
        self,
        con: sqlite3.Connection,
        ia: ClienteIA,
        cifrador: Cifrador | None = None,
        verificar_dkim: bool = True,
    ):
        self.con, self.ia, self.cifrador, self.verificar_dkim = con, ia, cifrador, verificar_dkim

    # ------------------------------------------------------------------ entrada
    def procesar(self, c: CorreoEntrante) -> Resultado:
        mov_id = hashlib.sha256(f"{c.dueno_id}|{c.mensaje_id}".encode()).hexdigest()[:32]
        previo = self.con.execute("SELECT * FROM movimientos WHERE id = ?", (mov_id,)).fetchone()
        if previo:
            return Resultado(mov_id, "ya_procesado", "-", previo["tipo"])

        if self.verificar_dkim:
            veredicto = autenticidad.verificar(c.remitente, c.cabeceras)
            if not veredicto.valido:
                self._cuarentena(c, veredicto.motivo)
                self._marcar(c, mov_id, "cuarentena")
                return Resultado(mov_id, "cuarentena", "-")

        texto, huella = limpiar(c.cuerpo), calcular_huella(c.remitente, c.asunto)
        try:
            valores, via, llamadas = self._leer(c, texto, huella)
        except ErrorIAPermanente as e:
            # Un correo que la IA no puede leer no debe bloquear a los demás: se aparta (cifrado,
            # 7 días) y se marca como procesado. Los errores pasajeros (IA caída) sí se propagan,
            # para reintentar el correo en el próximo ciclo.
            if self.cifrador is not None:
                self._cuarentena(c, f"no se pudo leer: {e}")
            self._marcar(c, mov_id, "no_leido", huella)
            db.auditar(self.con, "lector", "correo_no_leido", {"dueno_id": c.dueno_id})
            return Resultado(mov_id, "no_leido", "-")
        formato = self._formato(huella, valores.get("tipo") or None)
        return self._guardar(c, mov_id, texto, huella, valores, via, llamadas, formato)

    # ------------------------------------------------------------------ lectura
    def _leer(self, c: CorreoEntrante, texto: str, huella: str) -> tuple[dict, str, int]:
        llamadas = 0
        for fila in self.con.execute(
            "SELECT * FROM plantillas WHERE huella = ? ORDER BY estado = 'confirmada' DESC, usos DESC",
            (huella,),
        ).fetchall():
            p = self._plantilla(fila)
            valores = plantillas.aplicar(p, texto)
            if not plantillas.completa(p, valores):
                continue
            if fila["estado"] == "candidata":  # 2.º correo del formato: se confirma con la IA
                ia = self.ia.leer(c.remitente, c.asunto, texto)
                llamadas += 1
                if self._coinciden(valores, ia):
                    self.con.execute(
                        "UPDATE plantillas SET estado='confirmada', usos=usos+1 WHERE id=?",
                        (fila["id"],),
                    )
                    return {**valores, "tipo": ia.get("tipo")}, "plantilla+IA", llamadas
                self.con.execute("DELETE FROM plantillas WHERE id = ?", (fila["id"],))
                self._nueva_plantilla(huella, texto, ia)
                return ia, "IA", llamadas
            self.con.execute("UPDATE plantillas SET usos = usos + 1 WHERE id = ?", (fila["id"],))
            return valores, "plantilla", llamadas

        ia = self.ia.leer(c.remitente, c.asunto, texto)
        llamadas += 1
        self._nueva_plantilla(huella, texto, ia)
        return ia, "IA", llamadas

    @staticmethod
    def _coinciden(a: dict, b: dict) -> bool:
        fa, fb = norm.fecha(a.get("fecha_hora")), norm.fecha(b.get("fecha_hora"))
        return norm.monto(a.get("monto")) == norm.monto(b.get("monto")) and (
            (fa.iso() if fa else None) == (fb.iso() if fb else None)
        )

    def _nueva_plantilla(self, huella: str, texto: str, valores: dict) -> None:
        self._formato(huella, valores.get("tipo") or None)
        if valores.get("tipo") in reglas.TIPOS_SIN_MOVIMIENTO:
            return
        p = plantillas.inducir(huella, texto, valores)
        if "monto" not in p.campos:
            return
        recuperados = plantillas.aplicar(p, texto)
        if any(recuperados[k] != (valores.get(k) or "").strip() for k in p.campos):
            return  # autoprueba falló: no se guarda
        campos = {k: asdict(v) for k, v in p.campos.items()}
        self.con.execute(
            "INSERT INTO plantillas (huella, campos, estado, creado) VALUES (?, ?, ?, ?)",
            (huella, json.dumps(campos, ensure_ascii=False), "candidata", db.ahora()),
        )

    @staticmethod
    def _plantilla(fila: sqlite3.Row) -> plantillas.Plantilla:
        campos = {k: plantillas.Campo(**v) for k, v in json.loads(fila["campos"]).items()}
        return plantillas.Plantilla(fila["huella"], campos, fila["estado"], fila["usos"], fila["id"])

    # ------------------------------------------------------------------ formato y tipo
    def _formato(self, huella: str, tipo_sugerido: str | None) -> sqlite3.Row:
        self.con.execute(
            "INSERT OR IGNORE INTO formatos (huella, tipo_sugerido, creado) VALUES (?, ?, ?)",
            (huella, tipo_sugerido, db.ahora()),
        )
        f = self.con.execute("SELECT * FROM formatos WHERE huella = ?", (huella,)).fetchone()
        if f["tipo_confirmado"] is None:
            # Para el admin: solo datos del FORMATO (nunca montos ni nombres de un familiar)
            self._bandeja(
                None,
                "tipo_formato",
                huella,
                {"huella": huella, "tipo_sugerido": f["tipo_sugerido"]},
            )
        return f

    def _propias(self, dueno_id: int) -> set[str]:
        return {
            r["numero"]
            for r in self.con.execute("SELECT numero FROM cuentas WHERE dueno_id = ? AND propia = 1", (dueno_id,))
        }

    def _aprender_propias(self, dueno_id: int, *cuentas: str) -> None:
        for cta in cuentas:
            if n := norm.cuenta(cta):
                self.con.execute(
                    "INSERT OR IGNORE INTO cuentas (dueno_id, numero, origen) VALUES (?, ?, ?)",
                    (dueno_id, n, "transferencia_propia"),
                )

    # ------------------------------------------------------------------ guardar
    def _guardar(self, c, mov_id, texto, huella, v, via, llamadas, formato) -> Resultado:
        tipo_formato = formato["tipo_confirmado"]
        if tipo_formato == "transferencia_propia":
            self._aprender_propias(c.dueno_id, v.get("cuenta_origen", ""), v.get("cuenta_destino", ""))
        tipo = reglas.tipo_final(
            tipo_formato,
            v.get("cuenta_origen", ""),
            v.get("cuenta_destino", ""),
            self._propias(c.dueno_id),
        )
        monto = reglas.monto_cargado(tipo or v.get("tipo", ""), norm.monto(v.get("monto")), texto)
        fecha = norm.fecha(v.get("fecha_hora")) or reglas.fecha_respaldo(c.recibido)
        contraparte = (v.get("contraparte") or "").strip()

        if tipo in reglas.TIPOS_SIN_MOVIMIENTO:
            estado = "ignorado"
        elif tipo is None:
            estado = "pendiente_tipo"
        else:
            estado = "registrado"

        dup = None
        if estado in ("registrado", "pendiente_tipo") and monto:
            dup = self._buscar_duplicado(c.dueno_id, monto, fecha, contraparte)
            if dup:
                estado = "duplicado"

        self.con.execute(
            """INSERT INTO movimientos (id, dueno_id, huella, tipo, tipo_sugerido, monto, moneda, fecha,
               contraparte, cuenta_origen, cuenta_destino, id_transaccion, via, estado, duplicado_de, creado)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                mov_id,
                c.dueno_id,
                huella,
                tipo,
                v.get("tipo"),
                str(monto.valor) if monto else None,
                monto.moneda if monto else None,
                fecha.iso(),
                contraparte,
                v.get("cuenta_origen", ""),
                v.get("cuenta_destino", ""),
                v.get("id_transaccion", ""),
                via,
                estado,
                dup,
                db.ahora(),
            ),
        )
        if estado == "registrado":
            clasificacion.aplicar_regla(
                self.con, self.con.execute("SELECT * FROM movimientos WHERE id = ?", (mov_id,)).fetchone()
            )

        self._preguntar_destinatario(c.dueno_id, tipo, v.get("cuenta_destino", ""), contraparte)
        return Resultado(
            mov_id,
            estado,
            via,
            tipo,
            str(monto.valor) if monto else None,
            monto.moneda if monto else None,
            fecha.iso(),
            contraparte,
            dup,
            llamadas,
        )

    def _preguntar_destinatario(self, dueno_id: int, tipo: str | None, cuenta: str, contraparte: str) -> None:
        """Cada cuenta de destino nueva se pregunta una vez: ¿gasto, préstamo o cuenta propia?"""
        if tipo == "transferencia_enviada" and cuenta:
            self._bandeja(dueno_id, "destinatario", norm.cuenta(cuenta), {"contraparte": contraparte, "cuenta": cuenta})

    def _buscar_duplicado(self, dueno_id: int, monto: norm.Monto, fecha: norm.Fecha, contraparte: str) -> str | None:
        if not fecha.con_hora:
            return None
        for r in self.con.execute(
            "SELECT id, fecha, contraparte FROM movimientos WHERE dueno_id = ? AND monto = ? AND moneda = ?"
            " AND estado IN ('registrado', 'pendiente_tipo')",
            (dueno_id, str(monto.valor), monto.moneda),
        ):
            f = _iso(r["fecha"])
            if f and duplicados.es_duplicado(
                str(monto.valor),
                monto.moneda,
                fecha.momento,
                contraparte,
                str(monto.valor),
                monto.moneda,
                f,
                r["contraparte"] or "",
            ):
                return r["id"]
        return None

    # ------------------------------------------------------------------ bandeja y cuarentena
    def _bandeja(self, dueno_id: int | None, clase: str, clave: str, datos: dict) -> None:
        existe = self.con.execute(
            "SELECT 1 FROM bandeja WHERE dueno_id IS ? AND clase = ? AND clave = ?",
            (dueno_id, clase, clave),
        ).fetchone()
        if not existe:
            self.con.execute(
                "INSERT INTO bandeja (dueno_id, clase, clave, datos, creado) VALUES (?, ?, ?, ?, ?)",
                (dueno_id, clase, clave, json.dumps(datos, ensure_ascii=False), db.ahora()),
            )

    def _cuarentena(self, c: CorreoEntrante, motivo: str) -> None:
        if self.cifrador is None:
            raise RuntimeError("se necesita un cifrador para la cuarentena")
        contexto = f"cuarentena:{c.dueno_id}"
        cifrado = self.cifrador.cifrar(
            json.dumps({"remitente": c.remitente, "asunto": c.asunto, "cuerpo": c.cuerpo}).encode(),
            contexto,
        )
        expira = (datetime.now(UTC) + timedelta(days=DIAS_CUARENTENA)).isoformat(timespec="seconds")
        self.con.execute(
            "INSERT INTO cuarentena (dueno_id, motivo, cifrado, expira) VALUES (?, ?, ?, ?)",
            (c.dueno_id, motivo, cifrado, expira),
        )
        db.auditar(self.con, "lector", "correo_en_cuarentena", {"dueno_id": c.dueno_id, "motivo": motivo})
        log.warning("Correo en cuarentena: %s", motivo)

    def _marcar(self, c: CorreoEntrante, mov_id: str, estado: str, huella: str = "") -> None:
        """Deja constancia de que el correo ya se miró, sin datos del movimiento."""
        huella = huella or calcular_huella(c.remitente, c.asunto)
        self.con.execute(
            "INSERT OR IGNORE INTO movimientos (id, dueno_id, huella, via, estado, creado) VALUES (?, ?, ?, '-', ?, ?)",
            (mov_id, c.dueno_id, huella, estado, db.ahora()),
        )

    def purgar_cuarentena(self) -> int:
        return self.con.execute("DELETE FROM cuarentena WHERE expira < ?", (db.ahora(),)).rowcount

    # ------------------------------------------------------------------ respuestas de la bandeja
    def responder(self, item_id: int, respuesta: str, actor_id: int) -> None:
        item = self.con.execute("SELECT * FROM bandeja WHERE id = ?", (item_id,)).fetchone()
        if item is None or item["resuelto"]:
            raise ValueError("ítem inexistente o ya resuelto")
        actor = self.con.execute("SELECT * FROM usuarios WHERE id = ?", (actor_id,)).fetchone()
        if item["dueno_id"] is None and actor["rol"] != "admin":
            raise PermissionError("solo el admin confirma tipos de formato")
        if item["dueno_id"] is not None and item["dueno_id"] != actor_id:
            raise PermissionError("ítem de otra persona")

        if item["clase"] == "tipo_formato":
            self.con.execute(
                "UPDATE formatos SET tipo_confirmado = ?, confirmado_por = ? WHERE huella = ?",
                (respuesta, actor_id, item["clave"]),
            )
            self._reevaluar(huella=item["clave"])
        elif item["clase"] == "destinatario":
            self._aplicar_destinatario(actor_id, item, respuesta)
        self.con.execute(
            "UPDATE bandeja SET respuesta = ?, resuelto = ? WHERE id = ?",
            (respuesta, db.ahora(), item_id),
        )
        db.auditar(self.con, f"usuario:{actor_id}", "bandeja_respondida", {"clase": item["clase"]})

    def _aplicar_destinatario(self, dueno_id: int, item: sqlite3.Row, respuesta: str) -> None:
        """propia → la cuenta es tuya; terceros → lo que le transfieres te lo devuelve (Terceros)."""
        datos = json.loads(item["datos"])
        if respuesta == "propia":
            self.con.execute(
                "INSERT OR IGNORE INTO cuentas (dueno_id, numero, origen) VALUES (?, ?, ?)",
                (dueno_id, item["clave"], "bandeja"),
            )
        elif respuesta == "terceros" and datos.get("contraparte"):
            clasificacion.aprender(
                self.con, dueno_id, datos["contraparte"], "Terceros", "Individual", datos["contraparte"], "bandeja"
            )
        self._reevaluar(dueno_id=dueno_id)
        clasificacion.aplicar_a_todos(self.con, dueno_id)

    # ------------------------------------------------------------------ correcciones (Fase 5)
    def cambiar_destinatario(self, item_id: int, respuesta: str, actor_id: int) -> None:
        """Corrige una respuesta ya dada sobre un destinatario."""
        item = self.con.execute(
            "SELECT * FROM bandeja WHERE id = ? AND clase = 'destinatario' AND resuelto IS NOT NULL", (item_id,)
        ).fetchone()
        if item is None:
            raise ValueError("destinatario inexistente o sin responder")
        if item["dueno_id"] != actor_id:
            raise PermissionError("ítem de otra persona")
        if respuesta not in ("familiar", "terceros", "propia"):
            raise ValueError("respuesta inválida")
        if item["respuesta"] == "propia":
            self.con.execute(
                "DELETE FROM cuentas WHERE dueno_id = ? AND numero = ? AND origen = 'bandeja'",
                (actor_id, item["clave"]),
            )
        if item["respuesta"] == "terceros":
            contraparte = json.loads(item["datos"]).get("contraparte")
            clave = clasificacion.clave_comercio(contraparte)
            self.con.execute(
                "DELETE FROM reglas_comercio WHERE dueno_id = ? AND clave = ? AND origen = 'bandeja'", (actor_id, clave)
            )
            self.con.execute(
                "UPDATE movimientos SET clase = NULL, titularidad = NULL, persona = NULL, clase_origen = NULL"
                " WHERE dueno_id = ? AND clase_origen = 'regla' AND clase = 'Terceros' AND persona = ?",
                (actor_id, contraparte),
            )
        self._aplicar_destinatario(actor_id, item, respuesta)
        self.con.execute("UPDATE bandeja SET respuesta = ? WHERE id = ?", (respuesta, item_id))
        db.auditar(self.con, f"usuario:{actor_id}", "destinatario_corregido", {"respuesta": respuesta})

    def cambiar_formato(self, huella: str, tipo: str, actor_id: int) -> None:
        """Corrige el tipo confirmado de un formato (solo admin) y re-evalúa sus movimientos."""
        actor = self.con.execute("SELECT rol FROM usuarios WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or actor["rol"] != "admin":
            raise PermissionError("solo el admin confirma tipos de formato")
        if (
            self.con.execute(
                "UPDATE formatos SET tipo_confirmado = ?, confirmado_por = ? WHERE huella = ?", (tipo, actor_id, huella)
            ).rowcount
            == 0
        ):
            raise ValueError("formato inexistente")
        self.con.execute(
            "UPDATE bandeja SET respuesta = ?, resuelto = COALESCE(resuelto, ?)"
            " WHERE clase = 'tipo_formato' AND clave = ?",
            (tipo, db.ahora(), huella),
        )
        self._reevaluar(huella=huella)
        for (dueno_id,) in self.con.execute(
            "SELECT DISTINCT dueno_id FROM movimientos WHERE huella = ?", (huella,)
        ).fetchall():
            clasificacion.aplicar_a_todos(self.con, dueno_id)
        db.auditar(self.con, f"usuario:{actor_id}", "formato_corregido", {"tipo": tipo})

    def agregar_cuenta(self, dueno_id: int, numero: str, etiqueta: str = "") -> None:
        n = norm.cuenta(numero)
        if len(n) < 4:
            raise ValueError("número de cuenta muy corto")
        self.con.execute(
            "INSERT INTO cuentas (dueno_id, numero, origen, etiqueta) VALUES (?, ?, 'manual', ?)"
            " ON CONFLICT (dueno_id, numero) DO UPDATE SET etiqueta = excluded.etiqueta, propia = 1",
            (dueno_id, n, etiqueta[:40]),
        )
        self._reevaluar(dueno_id=dueno_id)
        db.auditar(self.con, f"usuario:{dueno_id}", "cuenta_agregada")

    def quitar_cuenta(self, dueno_id: int, cuenta_id: int) -> None:
        if self.con.execute("DELETE FROM cuentas WHERE id = ? AND dueno_id = ?", (cuenta_id, dueno_id)).rowcount == 0:
            raise ValueError("cuenta inexistente")
        self._reevaluar(dueno_id=dueno_id)
        db.auditar(self.con, f"usuario:{dueno_id}", "cuenta_quitada")

    def _reevaluar(self, huella: str | None = None, dueno_id: int | None = None) -> None:
        for m in self.con.execute(
            "SELECT * FROM movimientos WHERE (? IS NULL OR huella = ?) AND (? IS NULL OR dueno_id = ?)"
            " AND estado IN ('registrado', 'pendiente_tipo', 'ignorado')",
            (huella, huella, dueno_id, dueno_id),
        ).fetchall():
            f = self.con.execute("SELECT tipo_confirmado FROM formatos WHERE huella = ?", (m["huella"],)).fetchone()
            if f is None:  # movimiento sin formato de correo (no vino de un correo): no hay tipo que re-evaluar
                continue
            if f["tipo_confirmado"] == "transferencia_propia":
                self._aprender_propias(m["dueno_id"], m["cuenta_origen"], m["cuenta_destino"])
            tipo = reglas.tipo_final(
                f["tipo_confirmado"],
                m["cuenta_origen"],
                m["cuenta_destino"],
                self._propias(m["dueno_id"]),
            )
            estado = (
                "ignorado"
                if tipo in reglas.TIPOS_SIN_MOVIMIENTO
                else "pendiente_tipo"
                if tipo is None
                else "registrado"
            )
            self.con.execute("UPDATE movimientos SET tipo = ?, estado = ? WHERE id = ?", (tipo, estado, m["id"]))
            self._preguntar_destinatario(m["dueno_id"], tipo, m["cuenta_destino"], m["contraparte"] or "")


def _iso(texto: str) -> datetime | None:
    try:
        return datetime.fromisoformat(texto)
    except ValueError:
        return None
