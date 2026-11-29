"""Base propia del agente (SQLite): conversaciones, mensajes, auditoría de herramientas, costo de IA,
acciones pendientes de confirmación, derivaciones y sesiones del widget.

Fechas en UTC con zona (ISO 8601). Costos en micro-dólares (enteros), nunca float.
"""

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ESQUEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS conversaciones (
    id INTEGER PRIMARY KEY, canal TEXT NOT NULL, externo TEXT NOT NULL, cliente_id TEXT, cliente_nombre TEXT,
    estado TEXT NOT NULL DEFAULT 'bot', creada TEXT NOT NULL, actualizada TEXT NOT NULL,
    micro_usd INTEGER NOT NULL DEFAULT 0, UNIQUE (canal, externo));
CREATE TABLE IF NOT EXISTS mensajes (
    id INTEGER PRIMARY KEY, conversacion_id INTEGER NOT NULL REFERENCES conversaciones(id), rol TEXT NOT NULL,
    texto TEXT NOT NULL, fecha TEXT NOT NULL, externo_id TEXT UNIQUE, marca TEXT);
CREATE INDEX IF NOT EXISTS ix_mensajes_conv ON mensajes (conversacion_id, id);
CREATE TABLE IF NOT EXISTS llamadas (
    id INTEGER PRIMARY KEY, conversacion_id INTEGER NOT NULL REFERENCES conversaciones(id), herramienta TEXT NOT NULL,
    parametros TEXT NOT NULL, resultado TEXT, estado TEXT NOT NULL, detalle TEXT, ms INTEGER, fecha TEXT NOT NULL,
    despues_de INTEGER NOT NULL DEFAULT 0);  -- id del último mensaje al hacer la consulta (orden en el panel)
CREATE INDEX IF NOT EXISTS ix_llamadas_conv ON llamadas (conversacion_id, id);
CREATE TABLE IF NOT EXISTS uso_ia (
    id INTEGER PRIMARY KEY, conversacion_id INTEGER REFERENCES conversaciones(id), proveedor TEXT, modelo TEXT,
    tokens_entrada INTEGER NOT NULL, tokens_salida INTEGER NOT NULL, micro_usd INTEGER NOT NULL, fecha TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_uso_fecha ON uso_ia (fecha);
CREATE TABLE IF NOT EXISTS pendientes (
    id INTEGER PRIMARY KEY, conversacion_id INTEGER NOT NULL UNIQUE REFERENCES conversaciones(id),
    herramienta TEXT NOT NULL, parametros TEXT NOT NULL, clave TEXT NOT NULL, texto TEXT NOT NULL,
    vence TEXT NOT NULL, llamada_id INTEGER);
CREATE TABLE IF NOT EXISTS derivaciones (
    id INTEGER PRIMARY KEY, conversacion_id INTEGER NOT NULL REFERENCES conversaciones(id), motivo TEXT NOT NULL,
    resumen TEXT NOT NULL, fecha TEXT NOT NULL, atendida INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sesiones (
    token TEXT PRIMARY KEY, conversacion_id INTEGER NOT NULL REFERENCES conversaciones(id), creada TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS intentos (
    id INTEGER PRIMARY KEY, clave TEXT NOT NULL, fecha TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_intentos ON intentos (clave, fecha);
"""


def iso(momento: datetime) -> str:
    if momento.tzinfo is None:
        raise ValueError("Las fechas se guardan con zona horaria")
    return momento.astimezone(timezone.utc).isoformat(timespec="seconds")


class Almacen:
    def __init__(self, ruta: str | Path):
        if str(ruta) != ":memory:":
            Path(ruta).parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(ruta), check_same_thread=False, timeout=10)
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA foreign_keys = ON")
        self._candado = threading.RLock()
        with self._candado:
            self._con.executescript(ESQUEMA)

    def _q(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._candado:
            return [dict(f) for f in self._con.execute(sql, params).fetchall()]

    def _x(self, sql: str, params: tuple = ()) -> int:
        with self._candado, self._con:
            return self._con.execute(sql, params).lastrowid or 0

    # ---------------------------------------------------------------- conversaciones
    def conversacion(self, canal: str, externo: str, ahora: datetime) -> dict:
        with self._candado, self._con:
            self._con.execute("INSERT OR IGNORE INTO conversaciones (canal, externo, creada, actualizada) "
                              "VALUES (?, ?, ?, ?)", (canal, externo, iso(ahora), iso(ahora)))
            return dict(self._con.execute("SELECT * FROM conversaciones WHERE canal = ? AND externo = ?",
                                          (canal, externo)).fetchone())

    def ver(self, conversacion_id: int) -> dict | None:
        filas = self._q("SELECT * FROM conversaciones WHERE id = ?", (conversacion_id,))
        return filas[0] if filas else None

    def identificar(self, conversacion_id: int, cliente_id: Any, nombre: str) -> None:
        self._x("UPDATE conversaciones SET cliente_id = ?, cliente_nombre = ? WHERE id = ?",
                (str(cliente_id), nombre, conversacion_id))

    def cambiar_estado(self, conversacion_id: int, estado: str) -> None:
        self._x("UPDATE conversaciones SET estado = ? WHERE id = ?", (estado, conversacion_id))

    def conversaciones(self, limite: int = 100) -> list[dict]:
        return self._q("""
            SELECT c.*, (SELECT COUNT(*) FROM mensajes m WHERE m.conversacion_id = c.id) AS cantidad,
                   (SELECT texto FROM mensajes m WHERE m.conversacion_id = c.id ORDER BY m.id DESC LIMIT 1) AS ultimo,
                   (SELECT COUNT(*) FROM llamadas l WHERE l.conversacion_id = c.id) AS herramientas,
                   (SELECT COUNT(*) FROM mensajes m WHERE m.conversacion_id = c.id AND m.marca = 'sospechoso') AS sospechosos
            FROM conversaciones c ORDER BY c.actualizada DESC, c.id DESC LIMIT ?""", (limite,))

    # ---------------------------------------------------------------- mensajes
    def mensaje(self, conversacion_id: int, rol: str, texto: str, ahora: datetime, externo_id: str | None = None,
                marca: str | None = None) -> bool:
        """Guarda un mensaje. Devuelve False si ese externo_id ya estaba (aviso repetido de WhatsApp)."""
        try:
            with self._candado, self._con:
                self._con.execute("INSERT INTO mensajes (conversacion_id, rol, texto, fecha, externo_id, marca) "
                                  "VALUES (?, ?, ?, ?, ?, ?)", (conversacion_id, rol, texto, iso(ahora), externo_id, marca))
                self._con.execute("UPDATE conversaciones SET actualizada = ? WHERE id = ?", (iso(ahora), conversacion_id))
            return True
        except sqlite3.IntegrityError:
            return False

    def mensajes(self, conversacion_id: int, limite: int = 200, desde_id: int = 0) -> list[dict]:
        filas = self._q("SELECT * FROM mensajes WHERE conversacion_id = ? AND id > ? ORDER BY id DESC LIMIT ?",
                        (conversacion_id, desde_id, limite))
        return list(reversed(filas))

    def mensajes_cliente_desde(self, conversacion_id: int, desde: datetime) -> int:
        return self._q("SELECT COUNT(*) AS n FROM mensajes WHERE conversacion_id = ? AND rol = 'cliente' AND fecha >= ?",
                       (conversacion_id, iso(desde)))[0]["n"]

    # ---------------------------------------------------------------- auditoría de herramientas
    def llamada(self, conversacion_id: int, herramienta: str, parametros: Any, resultado: Any, estado: str,
                detalle: str | None, ms: int | None, ahora: datetime) -> int:
        return self._x("INSERT INTO llamadas (conversacion_id, herramienta, parametros, resultado, estado, detalle, ms, "
                       "fecha, despues_de) VALUES (?, ?, ?, ?, ?, ?, ?, ?, "
                       "(SELECT COALESCE(MAX(id), 0) FROM mensajes WHERE conversacion_id = ?))",
                       (conversacion_id, herramienta, json.dumps(parametros, ensure_ascii=False, default=str),
                        None if resultado is None else json.dumps(resultado, ensure_ascii=False, default=str),
                        estado, detalle, ms, iso(ahora), conversacion_id))

    def actualizar_llamada(self, llamada_id: int, estado: str, resultado: Any = None, detalle: str | None = None,
                           ms: int | None = None) -> None:
        self._x("UPDATE llamadas SET estado = ?, resultado = COALESCE(?, resultado), detalle = COALESCE(?, detalle), "
                "ms = COALESCE(?, ms) WHERE id = ?",
                (estado, None if resultado is None else json.dumps(resultado, ensure_ascii=False, default=str),
                 detalle, ms, llamada_id))

    def llamadas(self, conversacion_id: int) -> list[dict]:
        return self._q("SELECT * FROM llamadas WHERE conversacion_id = ? ORDER BY id LIMIT 500", (conversacion_id,))

    # ---------------------------------------------------------------- costo de IA
    def uso(self, conversacion_id: int | None, proveedor: str, modelo: str, entrada: int, salida: int,
            micro_usd: int, ahora: datetime) -> None:
        with self._candado, self._con:
            self._con.execute("INSERT INTO uso_ia (conversacion_id, proveedor, modelo, tokens_entrada, tokens_salida, "
                              "micro_usd, fecha) VALUES (?, ?, ?, ?, ?, ?, ?)",
                              (conversacion_id, proveedor, modelo, entrada, salida, micro_usd, iso(ahora)))
            if conversacion_id:
                self._con.execute("UPDATE conversaciones SET micro_usd = micro_usd + ? WHERE id = ?",
                                  (micro_usd, conversacion_id))

    def gasto_desde(self, desde: datetime) -> int:
        return self._q("SELECT COALESCE(SUM(micro_usd), 0) AS s FROM uso_ia WHERE fecha >= ?", (iso(desde),))[0]["s"]

    def uso_por_dia(self, zona, ahora: datetime, dias: int = 14) -> list[dict]:
        """Uso de la IA agrupado por día LOCAL (no UTC), del más nuevo al más viejo."""
        inicio = (ahora.astimezone(zona) - timedelta(days=dias - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        filas = self._q("SELECT fecha, tokens_entrada, tokens_salida, micro_usd FROM uso_ia WHERE fecha >= ? ORDER BY id",
                        (iso(inicio),))
        por_dia: dict[str, dict] = {}
        for f in filas:
            dia = datetime.fromisoformat(f["fecha"]).astimezone(zona).date().isoformat()
            d = por_dia.setdefault(dia, {"dia": dia, "llamadas": 0, "entrada": 0, "salida": 0, "micro_usd": 0})
            d["llamadas"] += 1
            d["entrada"] += f["tokens_entrada"]
            d["salida"] += f["tokens_salida"]
            d["micro_usd"] += f["micro_usd"]
        return sorted(por_dia.values(), key=lambda d: d["dia"], reverse=True)

    # ---------------------------------------------------------------- acciones pendientes de confirmación
    def guardar_pendiente(self, conversacion_id: int, herramienta: str, parametros: dict, clave: str, texto: str,
                          vence: datetime, llamada_id: int) -> None:
        self._x("INSERT OR REPLACE INTO pendientes (conversacion_id, herramienta, parametros, clave, texto, vence, "
                "llamada_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (conversacion_id, herramienta, json.dumps(parametros, ensure_ascii=False), clave, texto, iso(vence),
                 llamada_id))

    def pendiente(self, conversacion_id: int) -> dict | None:
        filas = self._q("SELECT * FROM pendientes WHERE conversacion_id = ?", (conversacion_id,))
        if not filas:
            return None
        p = filas[0]
        p["parametros"] = json.loads(p["parametros"])
        p["vence"] = datetime.fromisoformat(p["vence"])
        return p

    def tomar_pendiente(self, conversacion_id: int) -> bool:
        """Borra la acción pendiente. True solo para el primero que la toma (dos "sí" seguidos no la hacen dos veces)."""
        with self._candado, self._con:
            return self._con.execute("DELETE FROM pendientes WHERE conversacion_id = ?", (conversacion_id,)).rowcount == 1

    # ---------------------------------------------------------------- derivaciones
    def derivar(self, conversacion_id: int, motivo: str, resumen: str, ahora: datetime) -> int:
        with self._candado, self._con:
            self._con.execute("UPDATE conversaciones SET estado = 'persona' WHERE id = ?", (conversacion_id,))
            return self._con.execute("INSERT INTO derivaciones (conversacion_id, motivo, resumen, fecha) VALUES (?, ?, ?, ?)",
                                     (conversacion_id, motivo, resumen, iso(ahora))).lastrowid

    def derivaciones(self, solo_pendientes: bool = False, conversacion_id: int | None = None) -> list[dict]:
        sql = ("SELECT d.*, c.canal, c.externo, c.cliente_nombre FROM derivaciones d JOIN conversaciones c "
               "ON c.id = d.conversacion_id WHERE 1 = 1")
        params: list[Any] = []
        if solo_pendientes:
            sql += " AND d.atendida = 0"
        if conversacion_id is not None:
            sql += " AND d.conversacion_id = ?"
            params.append(conversacion_id)
        return self._q(sql + " ORDER BY d.id DESC LIMIT 100", tuple(params))

    def cerrar_derivaciones(self, conversacion_id: int) -> None:
        with self._candado, self._con:
            self._con.execute("UPDATE derivaciones SET atendida = 1 WHERE conversacion_id = ?", (conversacion_id,))
            self._con.execute("UPDATE conversaciones SET estado = 'bot' WHERE id = ?", (conversacion_id,))

    # ---------------------------------------------------------------- widget web
    def nueva_sesion(self, token: str, conversacion_id: int, ahora: datetime) -> None:
        self._x("INSERT INTO sesiones (token, conversacion_id, creada) VALUES (?, ?, ?)",
                (token, conversacion_id, iso(ahora)))

    def sesion(self, token: str, ahora: datetime, horas: int = 24) -> int | None:
        filas = self._q("SELECT conversacion_id FROM sesiones WHERE token = ? AND creada >= ?",
                        (token, iso(ahora - timedelta(hours=horas))))
        return filas[0]["conversacion_id"] if filas else None

    # ---------------------------------------------------------------- límite de intentos (identificación)
    def intentos_fallidos(self, clave: str, desde: datetime) -> int:
        return self._q("SELECT COUNT(*) AS n FROM intentos WHERE clave = ? AND fecha >= ?", (clave, iso(desde)))[0]["n"]

    def intento_fallido(self, clave: str, ahora: datetime) -> None:
        with self._candado, self._con:
            self._con.execute("INSERT INTO intentos (clave, fecha) VALUES (?, ?)", (clave, iso(ahora)))
            # Limpieza: los intentos de hace más de un día ya no cuentan para ningún límite
            self._con.execute("DELETE FROM intentos WHERE fecha < ?", (iso(ahora - timedelta(days=1)),))
