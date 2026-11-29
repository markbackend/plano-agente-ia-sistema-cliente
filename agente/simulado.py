"""Sistema del cliente SIMULADO: para probar todo sin internet, sin cuentas y sin tocar nada real.

- Una base SQLite de ejemplo (productos, clientes, pedidos, turnos) con vistas de solo lectura.
- Una API REST falsa sobre esa misma base (pedidos y reservas de turnos), con token, 404, 409 e idempotencia.
- Una planilla de Google Sheets falsa (cuentas corrientes) con el mismo formato que devuelve la API real.

Se activa poniendo `falso` como url en herramientas.yaml (o en el .env). En un trabajo real se borra este uso.
"""

import json
import sqlite3
import threading
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import unquote

import httpx

TOKEN_DEMO = "token-demo-no-es-secreto"

CLIENTES = [
    (1, "Ana Gómez", "30111222", "1155550001"),
    (2, "Bruno Díaz", "28999888", "1155550002"),
    (3, "Carla Núñez", "35123456", "3415550003"),
]
PRODUCTOS = [
    (1, "YER-1K", "Yerba mate suave 1 kg", 42, 485000),
    (2, "CAF-500", "Café molido 500 g", 0, 720050),
    (3, "AZU-1K", "Azúcar 1 kg", 120, 135000),
    (4, "ACE-15", "Aceite de girasol 1,5 L", 15, 399990),
    (5, "GAL-AG", "Galletitas de agua 300 g", 60, 110000),
]
SALDOS = [
    ["cliente_id", "cliente", "saldo", "vencimiento", "ultimo_pago"],
    ["1", "Ana Gómez", "$ 12.500,00", "10/12/2026", "15/11/2026"],
    ["2", "Bruno Díaz", "$ 0,00", "", "20/11/2026"],
    ["3", "Carla Núñez", "$ 48.320,75", "05/12/2026"],  # fila corta: Google omite las celdas vacías del final
]

ESQUEMA = """
CREATE TABLE clientes (id INTEGER PRIMARY KEY, nombre TEXT NOT NULL, documento TEXT NOT NULL UNIQUE,
                       telefono TEXT NOT NULL, notas_internas TEXT);
CREATE TABLE productos (id INTEGER PRIMARY KEY, codigo TEXT UNIQUE, nombre TEXT NOT NULL, stock INTEGER NOT NULL,
                        precio_centavos INTEGER NOT NULL, costo_centavos INTEGER);
CREATE TABLE pedidos (numero INTEGER PRIMARY KEY, cliente_id INTEGER NOT NULL REFERENCES clientes(id),
                      fecha TEXT NOT NULL, estado TEXT NOT NULL, producto_id INTEGER, cantidad INTEGER,
                      total_centavos INTEGER NOT NULL, envio TEXT);
CREATE TABLE turnos (id INTEGER PRIMARY KEY, fecha TEXT NOT NULL, hora TEXT NOT NULL, profesional TEXT NOT NULL,
                     cliente_id INTEGER REFERENCES clientes(id), UNIQUE (fecha, hora, profesional));
CREATE TABLE idempotencia (clave TEXT PRIMARY KEY, respuesta TEXT NOT NULL);
-- Vistas: lo ÚNICO que el agente puede leer (sin costos, notas internas ni datos de otros clientes)
CREATE VIEW v_stock AS SELECT codigo, nombre, stock, printf('%.2f', precio_centavos / 100.0) AS precio,
    lower(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(nombre,
      'á','a'),'é','e'),'í','i'),'ó','o'),'ú','u'),'ü','u'),'ñ','n'),'Á','a'),'É','e'),'Í','i'),'Ó','o'),'Ú','u'))
    AS busqueda
  FROM productos;
CREATE VIEW v_clientes AS SELECT id, nombre, documento, substr(telefono, -10) AS telefono10 FROM clientes;
CREATE VIEW v_turnos_libres AS SELECT fecha, hora, profesional FROM turnos WHERE cliente_id IS NULL;
"""


def crear_base_demo(ruta: Path, hoy: date) -> Path:
    """Crea (o recrea) la base de ejemplo. Los turnos arrancan desde `hoy` para que siempre haya libres."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    if ruta.exists():
        ruta.unlink()
    con = sqlite3.connect(ruta)
    try:
        con.executescript(ESQUEMA)
        con.executemany("INSERT INTO clientes VALUES (?, ?, ?, ?, 'no mostrar')", CLIENTES)
        con.executemany("INSERT INTO productos VALUES (?, ?, ?, ?, ?, 1)", PRODUCTOS)
        con.executemany("INSERT INTO pedidos VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
            (1001, 1, (hoy - timedelta(days=3)).isoformat(), "en camino", 1, 2, 970000, "Correo, llega en 48 h"),
            (1002, 2, (hoy - timedelta(days=1)).isoformat(), "preparando", 3, 10, 1350000, "Retira en local"),
            (1003, 1, (hoy - timedelta(days=20)).isoformat(), "entregado", 4, 1, 399990, "Moto"),
        ])
        turnos = []
        for d in range(0, 8):
            dia = hoy + timedelta(days=d)
            for hora in ("09:00", "09:30", "10:00", "10:30", "11:00", "11:30"):
                turnos.append((dia.isoformat(), hora, "Lic. Paz", 2 if hora == "09:00" else None))
        con.executemany("INSERT INTO turnos (fecha, hora, profesional, cliente_id) VALUES (?, ?, ?, ?)", turnos)
        con.commit()
    finally:
        con.close()
    return ruta


class ApiFalsa:
    """Imita la API REST del sistema del cliente. Se usa con httpx.MockTransport(api.manejar)."""

    def __init__(self, ruta_base: Path, token: str = TOKEN_DEMO):
        self.ruta = ruta_base
        self.token = token
        self.caida = False          # True: responde 503 a todo
        self.cortar_escrituras = False  # True: simula un timeout DESPUÉS de recibir un POST
        self.pedidos_recibidos: list[dict] = []
        self._candado = threading.Lock()

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.ruta)
        con.row_factory = sqlite3.Row
        return con

    @staticmethod
    def _json(codigo: int, datos) -> httpx.Response:
        return httpx.Response(codigo, json=datos)

    def manejar(self, pedido: httpx.Request) -> httpx.Response:
        if self.caida:
            return self._json(503, {"error": "mantenimiento"})
        if pedido.headers.get("authorization") != f"Bearer {self.token}":
            return self._json(401, {"error": "token inválido"})
        partes = [unquote(p) for p in pedido.url.path.strip("/").split("/")]
        with self._candado:
            if pedido.method == "GET" and len(partes) == 2 and partes[0] == "pedidos":
                return self._ver_pedido(partes[1])
            if pedido.method == "POST" and partes == ["pedidos"]:
                return self._idempotente(pedido, self._crear_pedido)
            if pedido.method == "POST" and partes == ["turnos", "reservas"]:
                return self._idempotente(pedido, self._reservar_turno)
        return self._json(404, {"error": "ruta inexistente"})

    def _ver_pedido(self, numero: str) -> httpx.Response:
        # A propósito NO filtra por cliente (como muchas APIs internas): el agente tiene que verificar el dueño.
        if not numero.isdigit():
            return self._json(404, {"error": "no existe"})
        with self._con() as con:
            p = con.execute("SELECT p.*, pr.nombre AS producto FROM pedidos p LEFT JOIN productos pr "
                            "ON pr.id = p.producto_id WHERE numero = ?", (int(numero),)).fetchone()
        if not p:
            return self._json(404, {"error": "no existe"})
        return self._json(200, {"data": {
            "numero": p["numero"], "cliente_id": p["cliente_id"], "fecha": p["fecha"], "estado": p["estado"],
            "producto": p["producto"], "cantidad": p["cantidad"], "total": f"{p['total_centavos'] / 100:.2f}",
            "envio": p["envio"], "costo_interno": 123}})

    def _idempotente(self, pedido: httpx.Request, accion) -> httpx.Response:
        clave = pedido.headers.get("idempotency-key")
        if clave:
            with self._con() as con:
                previo = con.execute("SELECT respuesta FROM idempotencia WHERE clave = ?", (clave,)).fetchone()
            if previo:
                codigo, datos = json.loads(previo["respuesta"])
                return self._json(codigo, datos)
        try:
            cuerpo = json.loads(pedido.content or b"{}")
        except ValueError:
            return self._json(400, {"error": "JSON inválido"})
        self.pedidos_recibidos.append({"ruta": pedido.url.path, "cuerpo": cuerpo, "clave": clave})
        codigo, datos = accion(cuerpo)
        if clave and codigo < 500:
            with self._con() as con:
                con.execute("INSERT INTO idempotencia VALUES (?, ?)", (clave, json.dumps([codigo, datos])))
        if self.cortar_escrituras:
            raise httpx.ReadTimeout("simulado: se cortó después de procesar", request=pedido)
        return self._json(codigo, datos)

    def _crear_pedido(self, c: dict) -> tuple[int, dict]:
        try:
            cliente_id, codigo, cantidad = int(c["cliente_id"]), str(c["codigo"]), int(c["cantidad"])
        except (KeyError, ValueError, TypeError):
            return 422, {"error": "faltan datos del pedido"}
        with self._con() as con:
            prod = con.execute("SELECT * FROM productos WHERE codigo = ?", (codigo,)).fetchone()
            if not prod:
                return 422, {"error": f"No existe el producto {codigo}"}
            if prod["stock"] < cantidad:
                return 409, {"error": f"Stock insuficiente: quedan {prod['stock']}"}
            # Descuento atómico: solo si sigue habiendo stock (dos pedidos a la vez no dejan stock negativo)
            cambio = con.execute("UPDATE productos SET stock = stock - ? WHERE id = ? AND stock >= ?",
                                 (cantidad, prod["id"], cantidad))
            if cambio.rowcount != 1:
                return 409, {"error": "Stock insuficiente"}
            total = prod["precio_centavos"] * cantidad
            cur = con.execute("INSERT INTO pedidos (cliente_id, fecha, estado, producto_id, cantidad, total_centavos, "
                              "envio) VALUES (?, date('now'), 'recibido', ?, ?, ?, 'a coordinar')",
                              (cliente_id, prod["id"], cantidad, total))
            return 201, {"numero": cur.lastrowid, "estado": "recibido", "total": f"{total / 100:.2f}"}

    def _reservar_turno(self, c: dict) -> tuple[int, dict]:
        try:
            cliente_id, fecha, hora = int(c["cliente_id"]), str(c["fecha"]), str(c["hora"])
        except (KeyError, ValueError, TypeError):
            return 422, {"error": "faltan datos del turno"}
        with self._con() as con:
            # UPDATE condicional: si otro lo tomó un segundo antes, no se pisa
            cambio = con.execute("UPDATE turnos SET cliente_id = ? WHERE id = (SELECT id FROM turnos WHERE fecha = ? "
                                 "AND hora = ? AND cliente_id IS NULL LIMIT 1)", (cliente_id, fecha, hora))
            if cambio.rowcount != 1:
                return 409, {"error": "Ese turno ya no está disponible"}
            t = con.execute("SELECT id, profesional FROM turnos WHERE fecha = ? AND hora = ? AND cliente_id = ?",
                            (fecha, hora, cliente_id)).fetchone()
        return 201, {"reserva": t["id"], "fecha": fecha, "hora": hora, "profesional": t["profesional"]}


class PlanillaFalsa:
    """Imita `spreadsheets.values.get` de Google Sheets. Se usa con httpx.MockTransport(planilla.manejar)."""

    def __init__(self, hojas: dict[str, list[list[str]]] | None = None):
        self.hojas = hojas or {"Cuentas corrientes": SALDOS}
        self.lecturas = 0
        self.responder_429 = 0  # cuántas veces seguidas responder 429

    def manejar(self, pedido: httpx.Request) -> httpx.Response:
        self.lecturas += 1
        if self.responder_429 > 0:
            self.responder_429 -= 1
            return httpx.Response(429, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}})
        if not pedido.headers.get("authorization", "").startswith("Bearer "):
            return httpx.Response(401, json={"error": {"code": 401}})
        rango = unquote(pedido.url.path.split("/values/", 1)[-1])
        hoja = rango.split("!")[0].strip("'")
        if hoja not in self.hojas:
            return httpx.Response(400, json={"error": {"code": 400, "message": f"Unable to parse range: {rango}"}})
        return httpx.Response(200, json={"range": rango, "majorDimension": "ROWS", "values": self.hojas[hoja]})
