"""Primera conexión real con el sistema del cliente. SOLO LEE: nunca escribe ni manda un POST.

    python -m agente.primera_conexion
    python -m agente.primera_conexion --valor numero=1001        (un número real para el GET de la API)
    python -m agente.primera_conexion --valor telefono="011 15 5555-0001"   (celular de un cliente real)
    python -m agente.primera_conexion --herramientas otra.yaml

Usa el .env y herramientas.yaml del cliente y prueba, una por una:
- la base SQL: que cada vista de `vistas_permitidas` exista y se pueda leer, y que cada consulta corra;
- la API REST: un GET por cada operación GET, con la autenticación configurada; que la respuesta sea JSON y traiga
  `respuesta:`, `dueno:` y `campos:`;
- la planilla de Google: que se pueda leer cada rango y que la fila 1 tenga las columnas que se usan;
- la identificación: con --valor telefono=<celular de un cliente real>, que ese cliente se encuentre.
Por cada cosa que falla dice el PASO exacto a hacer. Devuelve 0 si todo anda, 1 si algo falla.
"""

import argparse
import difflib
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import httpx
import yaml

from . import config as cfg
from .adaptadores.base import ErrorAdaptador, ErrorConfigAdaptador, NoEncontrado, obtener
from .adaptadores.rest import AdaptadorREST, _rellenar, _segmento
from .adaptadores.sheets import URL_API, AdaptadorSheets, clave_columna, emparejar_columnas
from .adaptadores.sql import AdaptadorSQL, parametros_de
from .agente import Agente
from .catalogo import Catalogo, cargar_catalogo, sustituir_variables


@dataclass
class Resultado:
    estado: str  # ok | falla | aviso
    que: str
    detalle: str = ""
    paso: str = ""

    def texto(self) -> str:
        etiqueta = {"ok": "OK     ", "falla": "FALLA  ", "aviso": "AVISO  "}[self.estado]
        t = f"{etiqueta}{self.que}" + (f": {self.detalle}" if self.detalle else "")
        return t + (f"\n        Paso: {self.paso}" if self.paso else "")


# ---------------------------------------------------------------- base SQL

def _usuario_sql(url: str) -> str:
    try:
        from sqlalchemy.engine import make_url
        return make_url(url).username or "<usuario del agente>"
    except Exception:  # noqa: BLE001 - solo es para el texto del paso
        return "<usuario del agente>"


def _paso_sql(error: str, objeto: str, usuario: str) -> str:
    e = error.lower()
    if "no module named" in e or "can't load plugin" in e:
        return ("falta el driver de la base: agregá psycopg[binary] (PostgreSQL), pymysql (MySQL) o pyodbc (SQL "
                "Server) a requirements.txt y corré pip install -r requirements.txt")
    if "password" in e or "access denied" in e or "authentication" in e:
        return "la base rechazó usuario o clave: revisá SISTEMA_SQL_URL en el .env (usuario:clave@host:puerto/base)"
    if ("could not connect" in e or "connection refused" in e or "timed out" in e or "timeout" in e
            or "can't connect" in e or "could not translate host" in e or "unknown host" in e):
        return ("no se llega al servidor de la base: revisá host y puerto en SISTEMA_SQL_URL y que este servidor "
                "pueda llegar (VPN, IP autorizada en el firewall)")
    if "permission denied" in e or "command denied" in e or "not authorized" in e:
        return f"pedile al informático: GRANT SELECT ON {objeto} TO {usuario};"
    if "no such column" in e or ("column" in e and ("does not exist" in e or "unknown" in e)):
        columna = re.search(r"(?:no such column:|column)\s*\"?([\w.]+)", error, re.I)
        nombre = columna.group(1) if columna else "?"
        return (f"la columna {nombre} no está: corregí la consulta en herramientas.yaml con el nombre real o pedí "
                f"que la agreguen a la vista")
    if "no such table" in e or "does not exist" in e or "doesn't exist" in e or "undefined table" in e:
        return (f"la vista {objeto} no existe o el usuario no la ve: pedile al informático que la cree "
                f"(CREATE VIEW {objeto} AS SELECT ...) y GRANT SELECT ON {objeto} TO {usuario}; o corregí el nombre "
                f"en vistas_permitidas")
    return "mandale este error al informático del cliente"


def una_fila(backend: str, vista: str) -> str:
    """SQL Server no tiene LIMIT."""
    return f"SELECT TOP 1 * FROM {vista}" if backend == "mssql" else f"SELECT * FROM {vista} LIMIT 1"


def probar_sql(nombre: str, ad: AdaptadorSQL) -> list[Resultado]:
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    usuario = _usuario_sql(getattr(ad, "url", ""))
    res: list[Resultado] = []

    def correr(sql: str, parametros: dict) -> list[dict]:
        with ad.motor.connect() as con:
            return [dict(f) for f in con.execute(text(sql), parametros).mappings().fetchmany(1)]

    for vista in ad.vistas:
        if not re.fullmatch(r"[A-Za-z_][\w.]*", vista):
            res.append(Resultado("falla", f"{nombre}: vista '{vista}'", "nombre inválido",
                                 "dejá solo letras, números, _ y . en vistas_permitidas"))
            continue
        try:
            with ad.motor.connect() as con:
                r = con.execute(text(una_fila(getattr(ad, "backend", ""), vista)))
                columnas, filas = list(r.keys()), r.fetchall()
        except SQLAlchemyError as e:
            error = str(e.__cause__ or e).splitlines()[0][:200]
            res.append(Resultado("falla", f"{nombre}: vista {vista}", error, _paso_sql(error, vista, usuario)))
            continue
        except Exception as e:  # noqa: BLE001 - driver que falta, DNS, etc.
            error = f"{type(e).__name__}: {str(e)[:200]}"
            res.append(Resultado("falla", f"{nombre}: vista {vista}", error, _paso_sql(error, vista, usuario)))
            continue
        vacia = "" if filas else " (está vacía: confirmá con el cliente que es la vista correcta)"
        res.append(Resultado("ok" if filas else "aviso", f"{nombre}: vista {vista}",
                             f"se lee; columnas: {', '.join(columnas)}{vacia}"))
    if any(r.estado == "falla" for r in res):
        return res  # si no se ven las vistas, las consultas van a fallar igual
    for op, decl in ad.consultas.items():
        try:  # con parámetros NULL: no trae filas, pero falla si una columna o vista no existe
            correr(decl["sql"], {p: None for p in parametros_de(decl["sql"])})
            res.append(Resultado("ok", f"{nombre}: consulta {op}", "corre"))
        except Exception as e:  # noqa: BLE001
            error = str(getattr(e, "__cause__", None) or e).splitlines()[0][:200]
            res.append(Resultado("falla", f"{nombre}: consulta {op}", error, _paso_sql(error, "?", usuario)))
    return res


# ---------------------------------------------------------------- API REST

_FALTA = object()


def _claves(datos: Any) -> list[str]:
    if isinstance(datos, dict):
        return sorted(datos)
    if isinstance(datos, list) and datos and isinstance(datos[0], dict):
        return sorted(datos[0])
    return []


def probar_rest(nombre: str, ad: AdaptadorREST, valores: dict[str, str]) -> list[Resultado]:
    res: list[Resultado] = []
    host = urlsplit(ad.url_base).hostname or ad.url_base
    for op, d in ad.ops.items():
        que = f"{nombre}: {d['metodo']} {d['ruta']} ({op})"
        if d["metodo"] != "GET":
            res.append(Resultado("aviso", que, "no se prueba: modifica datos (se prueba con el cliente, con un "
                                               "pedido de prueba que él pueda anular)"))
            continue
        usados = ad.parametros_de(op)
        propios = {p: valores.get(p, "1") for p in usados}
        de_prueba = sorted(p for p in usados if p not in valores)
        try:
            url = ad.url_base + _rellenar(d["ruta"], {k: _segmento(v) for k, v in propios.items()})
            consulta = {k: v for k, v in _rellenar(d["consulta"], propios).items() if v not in (None, "")}
            r = ad.http.request("GET", url, params=consulta, headers=dict(ad.encabezados))
        except httpx.ConnectError as e:
            if "certificate" in str(e).lower() or "ssl" in str(e).lower():
                res.append(Resultado("falla", que, "el certificado HTTPS no es válido",
                                     "pedile al cliente un certificado válido (Let's Encrypt sirve); no desactives "
                                     "la verificación"))
            else:
                res.append(Resultado("falla", que, f"no conecta con {host}",
                                     "revisá SISTEMA_API_URL en el .env y que este servidor llegue al sistema (VPN, "
                                     "IP autorizada, firewall)"))
            continue
        except httpx.TimeoutException:
            res.append(Resultado("falla", que, f"{host} no respondió a tiempo",
                                 "confirmá con el cliente que el sistema está prendido y accesible desde afuera; si "
                                 "es lento, subí timeout: en el adaptador"))
            continue
        except httpx.HTTPError as e:
            res.append(Resultado("falla", que, type(e).__name__, "revisá SISTEMA_API_URL en el .env"))
            continue
        codigo = r.status_code
        if codigo in (401, 403):
            res.append(Resultado("falla", que, f"el sistema rechazó la autenticación ({codigo})",
                                 f"revisá SISTEMA_API_TOKEN en el .env y que autenticacion.tipo (ahora "
                                 f"'{ad.tipo_autenticacion}') sea el que pide la API: bearer, encabezado (con su "
                                 f"nombre, ej. X-Api-Key) o basica"))
            continue
        if codigo == 404:
            if de_prueba:
                res.append(Resultado("aviso", que, f"conecta y la autenticación pasa; con {', '.join(de_prueba)}=1 "
                                                   f"responde 404 (normal si no existe)",
                                     f"probá con un dato real: --valor {de_prueba[0]}=<uno que exista>"))
            else:
                res.append(Resultado("falla", que, "responde 404 con el valor que pasaste",
                                     "revisá la ruta en herramientas.yaml contra la documentación de la API y "
                                     "SISTEMA_API_URL (¿le falta /api o /v1?)"))
            continue
        if codigo >= 500:
            res.append(Resultado("falla", que, f"el sistema respondió {codigo}",
                                 "avisale al cliente: su sistema da error del lado de ellos"))
            continue
        if codigo >= 400:
            res.append(Resultado("falla", que, f"el sistema rechazó el pedido de prueba ({codigo})",
                                 f"probá con un dato real: --valor {(de_prueba or sorted(usados) or ['x'])[0]}=..."))
            continue
        if codigo >= 300:
            res.append(Resultado("falla", que, f"redirige ({codigo}) a {r.headers.get('location', '?')}",
                                 "poné en SISTEMA_API_URL la dirección final (con https://)"))
            continue
        try:
            datos = r.json() if r.content else {}
        except ValueError:
            res.append(Resultado("falla", que, "la respuesta no es JSON",
                                 "SISTEMA_API_URL apunta a una página web y no a la API: pedí la URL de la API"))
            continue
        if d["respuesta"]:
            if not isinstance(datos, dict) or obtener(datos, d["respuesta"], _FALTA) is _FALTA:
                vinieron = _claves(datos)
                res.append(Resultado("falla", que, f"la respuesta no trae '{d['respuesta']}' (trae: "
                                                   f"{', '.join(vinieron) or 'una lista'})",
                                     f"en la operación {op} cambiá respuesta: {d['respuesta']} por la clave que "
                                     f"envuelve los datos, o borrala si no envuelve"))
                continue
            datos = obtener(datos, d["respuesta"])
        claves = _claves(datos)
        muestra = datos[0] if isinstance(datos, list) and datos else datos
        faltan = [c for c in [d["dueno"], *(d["campos"] or [])]
                  if c and claves and obtener(muestra, c, _FALTA) is _FALTA]
        if faltan:
            res.append(Resultado("falla", que, f"no vienen {', '.join(faltan)} (vienen: {', '.join(claves)})",
                                 f"en la operación {op} usá los nombres reales en campos: y dueno: (si vienen "
                                 f"adentro de otro objeto, con punto: cliente.id)"))
            continue
        res.append(Resultado("ok", que, f"responde {codigo}" + (f"; campos: {', '.join(claves)}" if claves else "")))
    return res


# ---------------------------------------------------------------- Google Sheets

def _email_cuenta(ad: AdaptadorSheets) -> str:
    cred = getattr(ad.token, "_cred", None)
    return getattr(cred, "service_account_email", "") or "el email de la cuenta de servicio (client_email del JSON)"


def probar_sheets(nombre: str, ad: AdaptadorSheets) -> list[Resultado]:
    res: list[Resultado] = []
    try:
        token = ad.token()
    except Exception as e:  # noqa: BLE001 - credenciales vencidas, archivo malo, sin red
        return [Resultado("falla", f"{nombre}: token de Google", type(e).__name__,
                          "revisá GOOGLE_CREDENCIALES (ruta al JSON de la cuenta de servicio) y que la cuenta exista "
                          "y tenga habilitada la Google Sheets API")]
    for op, d in ad.ops.items():
        que = f"{nombre}: rango {d['rango']} ({op})"
        url = f"{URL_API}/{quote(ad.planilla_id, safe='')}/values/{quote(d['rango'], safe='')}"
        try:
            r = ad.http.get(url, params={"majorDimension": "ROWS"}, headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as e:
            res.append(Resultado("falla", que, f"Google no responde ({type(e).__name__})",
                                 "revisá que este servidor tenga salida a internet (sheets.googleapis.com)"))
            continue
        if r.status_code == 403:
            res.append(Resultado("falla", que, "sin permiso (403)",
                                 f"compartí la planilla como Lector con {_email_cuenta(ad)} (botón Compartir) y "
                                 f"habilitá la Google Sheets API en el proyecto"))
            continue
        if r.status_code == 404:
            res.append(Resultado("falla", que, "la planilla no existe (404)",
                                 "copiá en SHEETS_PLANILLA_ID el id de la URL: docs.google.com/spreadsheets/d/<id>/edit"))
            continue
        if r.status_code == 400:
            hoja = d["rango"].split("!")[0]
            res.append(Resultado("falla", que, "el rango no existe (400)",
                                 f"revisá el nombre de la pestaña {hoja} (igual que en la planilla, entre comillas "
                                 f"simples si tiene espacios, ej. \"'Cuentas corrientes'!A:E\")"))
            continue
        if r.status_code >= 400:
            res.append(Resultado("falla", que, f"Google respondió {r.status_code}", "probá de nuevo en unos minutos"))
            continue
        valores = (r.json() or {}).get("values") or []
        if not valores:
            res.append(Resultado("falla", que, "el rango está vacío",
                                 "la fila 1 del rango tiene que tener los títulos: revisá las columnas (ej. A:F)"))
            continue
        titulos = [str(t).strip() for t in valores[0]]
        _, faltan = emparejar_columnas(titulos, [*d["filtro"], d["dueno"], *(d["campos"] or [])])
        if faltan:
            res.append(Resultado("falla", que, f"faltan las columnas {', '.join(faltan)} en la fila 1 (hay: "
                                               f"{', '.join(titulos)})", _paso_columnas(op, faltan, titulos)))
            continue
        res.append(Resultado("ok", que, f"se lee; {len(valores) - 1} filas; columnas: {', '.join(titulos)}"))
    return res


def _paso_columnas(op: str, faltan: list[str], titulos: list[str]) -> str:
    """El cambio exacto en herramientas.yaml: 'cambiá cliente_id por 'Nro de cliente''."""
    claves = {clave_columna(t): t for t in reversed(titulos) if t}
    cambios, sin_par = [], []
    for c in faltan:
        parecida = difflib.get_close_matches(clave_columna(c), list(claves), n=1, cutoff=0.5)
        (cambios.append(f"{c} por '{claves[parecida[0]]}'") if parecida else sin_par.append(c))
    paso = f"en la operación {op} (filtro:, dueno: y campos:) cambiá " + ", ".join(cambios) if cambios else ""
    if sin_par:
        paso += ("; " if paso else "") + (f"{', '.join(sin_par)} no se parece a ningún título: poné uno de "
                                          f"{', '.join(repr(t) for t in titulos if t)} o ampliá el rango")
    return paso


# ---------------------------------------------------------------- identificación

def probar_identificacion(catalogo: Catalogo, valores: dict[str, str]) -> list[Resultado]:
    """Busca un cliente real por su celular, como lo hace el agente cuando escribe por WhatsApp."""
    ident = catalogo.identificacion or {}
    if not ident.get("por_telefono"):
        return []
    que = f"identificación por teléfono ({ident['por_telefono']})"
    if not valores.get("telefono"):
        return [Resultado("aviso", que, "no se probó",
                          'probá con el celular de un cliente real: --valor telefono="011 15 5555-0001"')]
    tel = Agente.telefono10(valores["telefono"])
    try:
        filas = catalogo.adaptadores[ident["adaptador"]].ejecutar(ident["por_telefono"], {"telefono": tel})
    except NoEncontrado:
        filas = []
    except ErrorAdaptador as e:
        return [Resultado("falla", que, str(e)[:200], "arreglá primero las fallas de arriba")]
    filas = filas if isinstance(filas, list) else [filas]
    if not filas:
        return [Resultado("falla", que, f"no aparece ningún cliente con telefono = {tel}",
                          f"el agente busca los 10 dígitos {tel} (código de área + número, sin 0, sin 15 y sin 54 9). "
                          f"Mirá cómo está cargado ese teléfono en el sistema; si está con 0 o 15 (ej. 011 15 ...), la "
                          f"vista tiene que devolver {tel} en la columna que compara la consulta {ident['por_telefono']}")]
    if len(filas) > 1:
        return [Resultado("aviso", que, f"{len(filas)} clientes tienen el teléfono {tel}: no se identifica a ninguno",
                          "normal si es un teléfono compartido; probá con otro cliente")]
    if not isinstance(filas[0], dict) or filas[0].get("id") is None:
        return [Resultado("falla", que, f"la consulta no devuelve la columna id (devuelve: {', '.join(_claves(filas))})",
                          f"en la consulta {ident['por_telefono']} poné SELECT <columna del id> AS id, <nombre> AS nombre")]
    return [Resultado("ok", que, f"{tel} identifica a {filas[0].get('nombre') or filas[0]['id']}")]


# ---------------------------------------------------------------- todo junto

def simulados(ruta: Path, entorno: dict[str, str] | None = None) -> set[str]:
    """Adaptadores que todavía apuntan al sistema simulado ("falso")."""
    try:
        crudo = sustituir_variables(yaml.safe_load(Path(ruta).read_text(encoding="utf-8")) or {}, entorno)
    except (OSError, yaml.YAMLError):
        return set()
    return {n for n, d in (crudo.get("adaptadores") or {}).items()
            if "falso" in (str((d or {}).get(k, "")) for k in ("url", "url_base", "planilla_id"))}


def probar_adaptadores(adaptadores: dict[str, Any], valores: dict[str, str] | None = None,
                       falsos: set[str] = frozenset()) -> list[Resultado]:
    res: list[Resultado] = []
    for nombre, ad in adaptadores.items():
        if nombre in falsos:
            res.append(Resultado("aviso", f"{nombre}: usa el sistema SIMULADO (url 'falso')",
                                 paso="completá la conexión real en el .env para probarla"))
        if isinstance(ad, AdaptadorSQL):
            res += probar_sql(nombre, ad)
        elif isinstance(ad, AdaptadorREST):
            res += probar_rest(nombre, ad, valores or {})
        elif isinstance(ad, AdaptadorSheets):
            res += probar_sheets(nombre, ad)
    return res


def _valores(lista: list[str]) -> dict[str, str]:
    salida = {}
    for item in lista:
        if "=" not in item:
            raise SystemExit(f"--valor tiene que ser nombre=valor (vino '{item}'), ej: --valor numero=1001")
        k, v = item.split("=", 1)
        salida[k.strip()] = v.strip()
    return salida


def main(argv: list[str] | None = None, escribir: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(description="Prueba de SOLO LECTURA de la conexión con el sistema del cliente")
    parser.add_argument("--herramientas", type=Path, help="herramientas.yaml (por defecto, HERRAMIENTAS del .env)")
    parser.add_argument("--valor", action="append", default=[], help="dato real para los GET, ej: numero=1001")
    args = parser.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    try:
        config = cfg.cargar()
    except cfg.ErrorConfig as e:
        escribir(f"FALLA  .env: {e}")
        return 1
    ruta = args.herramientas or config.herramientas
    hoy = datetime.now(timezone.utc).astimezone(ZoneInfo(config.zona_horaria)).date()
    escribir(f"Primera conexión (solo lectura) con {ruta.name}\n")
    try:
        catalogo = cargar_catalogo(ruta, hoy, Path(tempfile.mkdtemp(prefix="agente-conexion-")))
    except ErrorConfigAdaptador as e:
        escribir(Resultado("falla", f"{ruta.name} no carga", " ".join(str(e).split()),
                           "corregí herramientas.yaml (el mensaje dice qué) y volvé a correr esto").texto())
        return 1
    valores = _valores(args.valor)
    resultados = probar_adaptadores(catalogo.adaptadores, valores, simulados(ruta))
    resultados += probar_identificacion(catalogo, valores)
    for r in resultados:
        escribir(r.texto())
    fallas = sum(r.estado == "falla" for r in resultados)
    avisos = sum(r.estado == "aviso" for r in resultados)
    escribir(f"\n{len(resultados) - fallas - avisos} OK, {avisos} avisos, {fallas} fallas. "
             + ("Arreglá las fallas en orden (la primera suele causar las demás) y volvé a correr."
                if fallas else "Se puede seguir con el paso 9 del README (probar con IA real)."))
    return 1 if fallas else 0


if __name__ == "__main__":
    sys.exit(main())
