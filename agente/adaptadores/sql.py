"""Adaptador a una base SQL del cliente, de SOLO LECTURA y limitado a consultas declaradas.

La IA nunca escribe SQL: elige una herramienta y el backend corre una consulta fija de herramientas.yaml con
parámetros enlazados (`:producto`). Defensas en capas:

1. Al arrancar se revisa cada consulta: una sola sentencia, empieza con SELECT/WITH, sin comentarios ni palabras
   de escritura, y solo lee de las vistas de `vistas_permitidas`.
2. La conexión es de solo lectura: en SQLite se abre con `mode=ro`, `PRAGMA query_only` y un autorizador que solo
   deja leer; en PostgreSQL/MySQL se abre cada transacción como READ ONLY. Igual, lo correcto es que el cliente
   cree un usuario de base con permiso SELECT solo sobre esas vistas (ver README).
3. Tope de filas y tiempo máximo por consulta.
"""

import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import QueuePool

from ..config import RAIZ
from .base import ErrorAdaptador, ErrorConfigAdaptador, NoEncontrado, a_json, filtrar_campos, verificar_dueno

_PROHIBIDAS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|replace|grant|revoke|truncate|exec|execute|"
    r"call|merge|into|vacuum|reindex|load_extension|copy|lock|set|begin|commit|rollback|savepoint)\b", re.I)
_FIN_FROM = re.compile(r"\b(where|group|order|limit|having|union|intersect|except|window|offset)\b", re.I)
_SEPARA_TABLAS = re.compile(r",|\b(?:(?:natural|left|right|full|inner|cross|outer)\s+)*join\b", re.I)
_IDENT = re.compile(r"\s*([A-Za-z_][\w.]*)")


def _tablas_de(sql: str) -> list[str]:
    """Tablas que lee una consulta: todas las de cada FROM (también las separadas por coma) y cada JOIN.

    Lo que está entre paréntesis (subconsultas, funciones, CTE) se revisa aparte y se reemplaza por "()".
    """
    tablas: list[str] = []
    plano, profundidad, interior = "", 0, ""
    for c in sql:
        if c == "(":
            if profundidad:
                interior += c
            profundidad += 1
        elif c == ")" and profundidad:
            profundidad -= 1
            if profundidad:
                interior += c
            else:
                tablas += _tablas_de(interior)
                plano, interior = plano + " () ", ""
        elif profundidad:
            interior += c
        else:
            plano += c
    for m in re.finditer(r"\bfrom\b", plano, re.I):
        resto = plano[m.end():]
        fin = _FIN_FROM.search(resto)
        clausula = resto[:fin.start()] if fin else resto
        for parte in _SEPARA_TABLAS.split(clausula):  # "a, b JOIN c ON ..., d" -> a | b | c ON ... | d
            if parte.strip().startswith("()"):
                continue  # subconsulta: ya revisada
            if t := _IDENT.match(parte):
                tablas.append(t.group(1))
    return tablas
_CTE = re.compile(r"(?:\bwith\b(?:\s+recursive)?|,)\s*([A-Za-z_]\w*)\s*(?:\([^)]*\))?\s*as\s*\(", re.I)
_PARAMETRO = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")

# Códigos del autorizador de SQLite que se permiten (todo lo demás se niega): leer y funciones.
_SQLITE_PERMITIDOS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
                      getattr(sqlite3, "SQLITE_RECURSIVE", 33)}


def parametros_de(sql: str) -> set[str]:
    """Nombres de los parámetros `:nombre` que usa una consulta."""
    return set(_PARAMETRO.findall(sql))


def revisar_consulta(nombre: str, sql: str, vistas_permitidas: set[str]) -> str:
    """Valida una consulta declarada. Devuelve la consulta limpia o lanza ErrorConfigAdaptador."""
    limpia = sql.strip().rstrip(";").strip()
    problema = None
    if not limpia:
        problema = "está vacía"
    elif ";" in limpia:
        problema = "tiene más de una sentencia (;)"
    elif "--" in limpia or "/*" in limpia:
        problema = "tiene comentarios"
    elif not re.match(r"^(select|with)\b", limpia, re.I):
        problema = "no empieza con SELECT o WITH"
    elif m := _PROHIBIDAS.search(limpia):
        problema = f"usa la palabra prohibida '{m.group(1)}'"
    else:
        ctes = {c.lower() for c in _CTE.findall(limpia)}
        for tabla in _tablas_de(limpia):
            if tabla.lower() not in ctes and tabla.lower() not in vistas_permitidas:
                problema = f"lee de '{tabla}', que no está en vistas_permitidas"
                break
    if problema:
        raise ErrorConfigAdaptador(f"La consulta '{nombre}' {problema}")
    return limpia


_OPERANDO = r"(?:'(?:[^']|'')*'|:\w+|[\w.]+(?:\([^()]*\))?)"
_CADENA = re.compile(rf"({_OPERANDO})((?:\s*\|\|\s*{_OPERANDO})+)")


def _unir_textos(sql: str, backend: str) -> str:
    """'%' || :producto || '%'  ->  CONCAT('%', :producto, '%') en MySQL, '%' + :producto + '%' en SQL Server."""
    def cambiar(m: re.Match) -> str:
        partes = [m.group(1)] + re.findall(_OPERANDO, m.group(2))
        return f"CONCAT({', '.join(partes)})" if backend != "mssql" else " + ".join(partes)
    return _CADENA.sub(cambiar, sql)


def revisar_dialecto(nombre: str, sql: str, backend: str) -> None:
    """Lo que en SQLite/PostgreSQL anda y en MySQL o SQL Server falla o, peor, devuelve otra cosa sin avisar."""
    arreglada, motivos = sql, []
    if backend in ("mysql", "mariadb", "mssql") and "||" in sql:
        arreglada = _unir_textos(arreglada, backend)
        motivos.append("usa || (en MySQL es OR y la búsqueda trae cualquier fila)" if backend != "mssql"
                       else "usa || (SQL Server une textos con +)")
    if backend == "mssql" and re.search(r"\blimit\b", sql, re.I):
        m = re.search(r"\s+limit\s+(\d+)\s*$", arreglada, re.I)
        if not m or not re.match(r"select\s", arreglada, re.I):
            raise ErrorConfigAdaptador(f"La consulta '{nombre}' usa LIMIT y SQL Server no lo tiene. Arreglo: sacá "
                                       f"LIMIT n y poné SELECT TOP n al principio del SELECT")
        arreglada = re.sub(r"^select\s+(distinct\s+)?", lambda x: f"SELECT {(x.group(1) or '').upper()}TOP {m.group(1)} ",
                           arreglada[:m.start()], count=1, flags=re.I)
        motivos.append("usa LIMIT (SQL Server usa SELECT TOP n)")
    if arreglada != sql:
        raise ErrorConfigAdaptador(f"La consulta '{nombre}' {' y '.join(motivos)}. Arreglo: poné en la consulta "
                                   f"{nombre}, sql: {arreglada}")


_DRIVERS = {  # drivername de la URL -> (drivername que conviene, paquete a instalar)
    "postgresql": ("postgresql+psycopg", "psycopg[binary]"), "postgresql+psycopg2": ("postgresql+psycopg", "psycopg[binary]"),
    "postgresql+psycopg": ("postgresql+psycopg", "psycopg[binary]"),
    "mysql": ("mysql+pymysql", "pymysql"), "mysql+mysqldb": ("mysql+pymysql", "pymysql"),
    "mysql+pymysql": ("mysql+pymysql", "pymysql"), "mariadb": ("mysql+pymysql", "pymysql"),
    "mssql": ("mssql+pyodbc", "pyodbc"), "mssql+pyodbc": ("mssql+pyodbc", "pyodbc"),
}


def _falta_driver(nombre: str, url: str, error: ImportError) -> str:
    u = make_url(url)
    conviene, paquete = _DRIVERS.get(u.drivername, (u.drivername, error.name or "el driver"))
    texto = (f"Adaptador '{nombre}': falta el driver de la base ({error}). Arreglo: corré "
             f".venv\\Scripts\\python.exe -m pip install {paquete} y agregá {paquete} a requirements.txt")
    if conviene != u.drivername:
        texto += (f"; y en SISTEMA_SQL_URL cambiá el principio {u.drivername}:// por {conviene}:// "
                  f"(queda {u.set(drivername=conviene).render_as_string(hide_password=True)})")
    if paquete == "pyodbc":
        texto += "; además instalá el 'ODBC Driver 18 for SQL Server' de Microsoft en el servidor"
    return texto


def _ruta_sqlite(url: str) -> Path | None:
    if not url.startswith("sqlite:///"):
        return None
    ruta = Path(url.removeprefix("sqlite:///"))
    return ruta if ruta.is_absolute() else RAIZ / ruta


def _autorizador(accion, *_):
    return sqlite3.SQLITE_OK if accion in _SQLITE_PERMITIDOS else sqlite3.SQLITE_DENY


class AdaptadorSQL:
    def __init__(self, nombre: str, url: str, consultas: dict, vistas_permitidas: list[str],
                 max_filas: int = 20, segundos_maximos: float = 5):
        if not url:
            raise ErrorConfigAdaptador(f"Adaptador '{nombre}': falta la url de la base")
        if not vistas_permitidas:
            raise ErrorConfigAdaptador(f"Adaptador '{nombre}': falta vistas_permitidas")
        self.nombre = nombre
        self.max_filas = max_filas
        self.segundos_maximos = segundos_maximos
        vistas = {v.lower() for v in vistas_permitidas}
        self.vistas = [str(v) for v in vistas_permitidas]  # para la prueba de primera conexión
        self.url = url
        try:
            self.backend = make_url(url).get_backend_name()  # sqlite, postgresql, mysql, mssql
        except Exception:  # noqa: BLE001 - URL rara: create_engine da el error de verdad
            self.backend = ""
        self.consultas: dict[str, dict] = {}
        for op, decl in (consultas or {}).items():
            decl = decl if isinstance(decl, dict) else {"sql": decl}
            limpia = revisar_consulta(op, decl.get("sql", ""), vistas)
            revisar_dialecto(op, limpia, self.backend)
            self.consultas[op] = {"sql": limpia,
                                  "campos": decl.get("campos"), "una_fila": bool(decl.get("una_fila", False)),
                                  "dueno": decl.get("dueno")}
        ruta = _ruta_sqlite(url)
        if ruta is not None:
            if not ruta.exists():
                raise ErrorConfigAdaptador(f"Adaptador '{nombre}': no existe la base {ruta}")
            uri = ruta.resolve().as_uri() + "?mode=ro"
            # QueuePool explícito: con "sqlite://" SQLAlchemy elige SingletonThreadPool, que cierra conexiones de
            # otros hilos cuando hay más de 5 a la vez ("closed database" y hasta un access violation).
            self.motor = create_engine("sqlite://", creator=lambda: self._conectar_sqlite(uri), poolclass=QueuePool,
                                       pool_size=5, max_overflow=10, pool_timeout=self.segundos_maximos)
        else:
            try:
                self.motor = create_engine(url, pool_pre_ping=True, pool_recycle=1800)
            except ImportError as e:
                raise ErrorConfigAdaptador(_falta_driver(nombre, url, e)) from e

            if self.backend != "mssql":  # SQL Server no tiene SET TRANSACTION READ ONLY: lo protege el usuario lector
                @event.listens_for(self.motor, "begin")
                def _solo_lectura(conexion):  # PostgreSQL y MySQL aceptan esta sentencia
                    conexion.exec_driver_sql("SET TRANSACTION READ ONLY")

    def _conectar_sqlite(self, uri: str) -> sqlite3.Connection:
        con = sqlite3.connect(uri, uri=True, check_same_thread=False)
        con.execute("PRAGMA query_only = ON")
        return con

    def dueno_de(self, operacion: str) -> str | None:
        """Campo `dueno:` de la operación (si lo tiene, la herramienta necesita cliente identificado)."""
        return self.consultas[operacion].get("dueno") or None

    def operaciones(self) -> set[str]:
        return set(self.consultas)

    def parametros_de(self, operacion: str) -> set[str]:
        return parametros_de(self.consultas[operacion]["sql"])

    def ejecutar(self, operacion: str, parametros: dict[str, Any], clave_idempotencia: str | None = None) -> Any:
        decl = self.consultas.get(operacion)
        if decl is None:
            raise ErrorAdaptador(f"Operación desconocida: {operacion}")
        sql = decl["sql"]
        usados = {k: v for k, v in parametros.items() if k in parametros_de(sql)}
        limite = time.monotonic() + self.segundos_maximos
        try:
            with self.motor.connect() as con:
                crudo = con.connection.dbapi_connection
                es_sqlite = isinstance(crudo, sqlite3.Connection)
                if es_sqlite:
                    # Solo durante la consulta: autorizador que niega todo lo que no sea leer, y corte por tiempo.
                    crudo.set_authorizer(_autorizador)
                    crudo.set_progress_handler(lambda: int(time.monotonic() > limite), 10_000)
                try:
                    filas = [dict(f) for f in con.execute(text(sql), usados).mappings().fetchmany(self.max_filas)]
                finally:
                    if es_sqlite:
                        crudo.set_authorizer(None)
                        crudo.set_progress_handler(None, 0)
        except SQLAlchemyError as e:
            raise ErrorAdaptador(f"Base '{self.nombre}', consulta '{operacion}': {type(e.__cause__ or e).__name__}: "
                                 f"{str(e.__cause__ or e)[:200]}") from e
        filas = verificar_dueno(a_json(filas), decl["dueno"], parametros.get("cliente_id"))
        filas = filtrar_campos(filas, decl["campos"])
        if decl["una_fila"]:
            if not filas:
                raise NoEncontrado(f"Sin resultados en '{operacion}'")
            return filas[0]
        return filas
