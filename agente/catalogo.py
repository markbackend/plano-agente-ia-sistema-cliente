"""Catálogo de herramientas: lee herramientas.yaml, arma los adaptadores y valida TODO lo que pide la IA.

Lista blanca: la IA solo puede pedir herramientas declaradas, con los parámetros declarados (ni uno más) y con
valores que pasan la validación (tipo, largo, rango, formato). `cliente_id` nunca viene de la IA: lo pone el
backend con el cliente identificado.
"""

import os
import re
import string
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import yaml

from .adaptadores.base import ErrorConfigAdaptador
from .adaptadores.rest import AdaptadorREST
from .adaptadores.sheets import AdaptadorSheets, TokenCuentaServicio
from .adaptadores.sql import AdaptadorSQL
from .config import RAIZ

NOMBRE_VALIDO = re.compile(r"^[a-z][a-z0-9_]{2,63}$")  # sirve para Anthropic (128) y OpenAI (64)
RESERVADOS = {"cliente_id", "derivar_a_persona"}
_VARIABLE = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class ErrorParametros(ValueError):
    """La IA pidió una herramienta con parámetros inválidos. El mensaje se le devuelve a la IA para que corrija."""


def sustituir_variables(valor: Any, entorno: dict[str, str] | None = None) -> Any:
    """Reemplaza ${VAR} y ${VAR:-defecto} con variables de entorno, recorriendo dicts y listas."""
    entorno = os.environ if entorno is None else entorno
    if isinstance(valor, dict):
        return {k: sustituir_variables(v, entorno) for k, v in valor.items()}
    if isinstance(valor, list):
        return [sustituir_variables(v, entorno) for v in valor]
    if isinstance(valor, str):
        return _VARIABLE.sub(lambda m: entorno.get(m.group(1), "").strip() or (m.group(2) or ""), valor)
    return valor


def sin_tildes(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


@dataclass(frozen=True)
class Parametro:
    nombre: str
    tipo: str  # texto | entero | fecha | hora | opcion
    descripcion: str = ""
    opcional: bool = False
    minimo: int | None = None
    maximo: int | None = None
    patron: str | None = None
    valores: tuple[str, ...] = ()
    normalizar: bool = False
    dias_maximos: int = 90

    def esquema(self) -> dict:
        tipos = {"texto": "string", "entero": "integer", "fecha": "string", "hora": "string", "opcion": "string"}
        e: dict[str, Any] = {"type": tipos[self.tipo], "description": self.descripcion}
        if self.tipo == "opcion":
            e["enum"] = list(self.valores)
        if self.tipo == "fecha":
            e["description"] = (self.descripcion or "Fecha") + " (AAAA-MM-DD)"
        if self.tipo == "hora":
            e["description"] = (self.descripcion or "Hora") + " (HH:MM)"
        return e

    def validar(self, valor: Any, hoy: date) -> Any:
        n = self.nombre
        if self.tipo == "entero":
            if isinstance(valor, bool) or not isinstance(valor, (int, str)):
                raise ErrorParametros(f"'{n}' tiene que ser un número entero")
            if isinstance(valor, str):
                if not re.fullmatch(r"\s*-?\d{1,12}\s*", valor):
                    raise ErrorParametros(f"'{n}' tiene que ser un número entero")
                valor = int(valor)
            if self.minimo is not None and valor < self.minimo:
                raise ErrorParametros(f"'{n}' tiene que ser al menos {self.minimo}")
            if self.maximo is not None and valor > self.maximo:
                raise ErrorParametros(f"'{n}' no puede pasar de {self.maximo}")
            return valor
        if not isinstance(valor, str):
            raise ErrorParametros(f"'{n}' tiene que ser texto")
        valor = _CONTROL.sub("", valor).strip()
        if self.tipo == "texto":
            minimo, maximo = self.minimo or 1, self.maximo or 100
            if not minimo <= len(valor) <= maximo:
                raise ErrorParametros(f"'{n}' tiene que tener entre {minimo} y {maximo} caracteres")
            if "%" in valor or "\\" in valor:
                raise ErrorParametros(f"'{n}' tiene caracteres no permitidos")
            if self.patron and not re.fullmatch(self.patron, valor):
                raise ErrorParametros(f"'{n}' no tiene el formato esperado")
            return sin_tildes(valor) if self.normalizar else valor
        if self.tipo == "opcion":
            if valor not in self.valores:
                raise ErrorParametros(f"'{n}' tiene que ser uno de: {', '.join(self.valores)}")
            return valor
        if self.tipo == "fecha":
            try:
                fecha = date.fromisoformat(valor)
            except ValueError:
                raise ErrorParametros(f"'{n}' tiene que ser una fecha AAAA-MM-DD") from None
            if fecha < hoy:
                raise ErrorParametros(f"'{n}' no puede ser una fecha pasada (hoy es {hoy.isoformat()})")
            if fecha > hoy + timedelta(days=self.dias_maximos):
                raise ErrorParametros(f"'{n}' no puede estar a más de {self.dias_maximos} días")
            return fecha.isoformat()
        if self.tipo == "hora":
            try:
                return datetime.strptime(valor, "%H:%M").strftime("%H:%M")
            except ValueError:
                raise ErrorParametros(f"'{n}' tiene que ser una hora HH:MM") from None
        raise ErrorParametros(f"'{n}': tipo desconocido")  # no debería pasar: se valida al cargar


@dataclass(frozen=True)
class Herramienta:
    nombre: str
    descripcion: str
    adaptador: str
    operacion: str
    parametros: tuple[Parametro, ...] = ()
    requiere_cliente: bool = False
    modifica: bool = False
    confirmacion: str = ""
    respuesta_ok: str = ""
    # Antes de pedir la confirmación se consulta otra herramienta de SOLO LECTURA (ej. el producto por código)
    # para que la persona confirme viendo nombre y precio, y para no preparar nada con un código que no existe.
    vista_previa: tuple[str, tuple[tuple[str, str], ...]] | None = None

    def esquema(self) -> dict:
        """JSON Schema de los parámetros (lo que ve la IA). additionalProperties=false: nada de campos extra."""
        return {"type": "object",
                "properties": {p.nombre: p.esquema() for p in self.parametros},
                "required": [p.nombre for p in self.parametros if not p.opcional],
                "additionalProperties": False}

    def validar(self, argumentos: Any, hoy: date) -> dict[str, Any]:
        if argumentos is None:
            argumentos = {}
        if not isinstance(argumentos, dict):
            raise ErrorParametros("Los parámetros tienen que ser un objeto JSON")
        conocidos = {p.nombre for p in self.parametros}
        sobrantes = set(argumentos) - conocidos
        if sobrantes:
            raise ErrorParametros(f"Parámetros no permitidos: {', '.join(sorted(sobrantes))}")
        limpios: dict[str, Any] = {}
        for p in self.parametros:
            valor = argumentos.get(p.nombre)
            if valor is None or valor == "":
                if not p.opcional:
                    raise ErrorParametros(f"Falta el parámetro '{p.nombre}'")
                continue
            limpios[p.nombre] = p.validar(valor, hoy)
        return limpios

    def texto_confirmacion(self, valores: dict[str, Any]) -> str:
        return rellenar_texto(self.confirmacion, valores)


def _vista_previa(nombre: str, d: dict) -> tuple[str, tuple[tuple[str, str], ...]] | None:
    vp = d.get("vista_previa")
    if not vp:
        return None
    if not isinstance(vp, dict) or not vp.get("herramienta") or not isinstance(vp.get("parametros", {}), dict):
        raise ErrorConfigAdaptador(f"Herramienta '{nombre}': vista_previa necesita herramienta y parametros")
    return str(vp["herramienta"]), tuple((str(k), str(v)) for k, v in (vp.get("parametros") or {}).items())


def rellenar_texto(plantilla: str, valores: Any) -> str:
    """Completa "{campo}" con valores; lo que falta queda vacío (nunca lanza error)."""
    valores = valores if isinstance(valores, dict) else {}
    try:
        return plantilla.format_map({k: valores.get(k, "") for k in _campos_de(plantilla)})
    except (ValueError, IndexError, AttributeError):
        return plantilla


def _campos_de(plantilla: str) -> set[str]:
    return {c for _, c, _, _ in string.Formatter().parse(plantilla) if c}


@dataclass
class Catalogo:
    herramientas: dict[str, Herramienta]
    adaptadores: dict[str, Any]
    identificacion: dict[str, str] = field(default_factory=dict)
    api_falsa: Any = None      # el sistema simulado, si se usa (para pruebas y demo)
    planilla_falsa: Any = None

    def definiciones(self) -> list[dict]:
        """Lo que se le manda a la IA: nombre, descripción y esquema de cada herramienta."""
        return [{"nombre": h.nombre, "descripcion": " ".join(h.descripcion.split()), "esquema": h.esquema()}
                for h in self.herramientas.values()]


def _parametro(nombre: str, d: dict) -> Parametro:
    if not NOMBRE_VALIDO.match(nombre) and not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", nombre):
        raise ErrorConfigAdaptador(f"Nombre de parámetro inválido: {nombre}")
    if nombre in RESERVADOS:
        raise ErrorConfigAdaptador(f"'{nombre}' es un nombre reservado: lo completa el backend")
    tipo = str(d.get("tipo", "texto"))
    if tipo not in ("texto", "entero", "fecha", "hora", "opcion"):
        raise ErrorConfigAdaptador(f"Parámetro '{nombre}': tipo '{tipo}' desconocido")
    if tipo == "opcion" and not d.get("valores"):
        raise ErrorConfigAdaptador(f"Parámetro '{nombre}': faltan los valores de la opción")
    if d.get("patron"):
        re.compile(d["patron"])
    return Parametro(nombre=nombre, tipo=tipo, descripcion=str(d.get("descripcion", "")),
                     opcional=bool(d.get("opcional", False)), minimo=d.get("min"), maximo=d.get("max"),
                     patron=d.get("patron"), valores=tuple(str(v) for v in d.get("valores") or ()),
                     normalizar=bool(d.get("normalizar", False)), dias_maximos=int(d.get("dias_maximos", 90)))


def _base_demo(catalogo: dict, datos: Path, hoy: date) -> Path:
    """La base simulada se crea una sola vez por catálogo (la comparten el adaptador SQL y la API falsa)."""
    if "_base_demo" not in catalogo:
        from .simulado import crear_base_demo
        catalogo["_base_demo"] = crear_base_demo(datos / "sistema_demo.db", hoy)
    return catalogo["_base_demo"]


def _crear_adaptador(nombre: str, d: dict, hoy: date, datos: Path, catalogo: dict) -> Any:
    tipo = d.get("tipo")
    if tipo == "sql":
        url = d.get("url", "")
        if url == "falso":
            url = f"sqlite:///{_base_demo(catalogo, datos, hoy).as_posix()}"
        return AdaptadorSQL(nombre, url, d.get("consultas") or {}, d.get("vistas_permitidas") or [],
                            int(d.get("max_filas", 20)), float(d.get("segundos_maximos", 5)))
    if tipo == "rest":
        url, http = d.get("url_base", ""), None
        if url == "falso":
            from .simulado import ApiFalsa
            catalogo["_api_falsa"] = api = ApiFalsa(_base_demo(catalogo, datos, hoy))
            url, http = "https://sistema-simulado.local", httpx.Client(transport=httpx.MockTransport(api.manejar))
        return AdaptadorREST(nombre, url, d.get("operaciones") or {}, d.get("autenticacion"),
                             float(d.get("timeout", 10)), http)
    if tipo == "sheets":
        planilla, http = d.get("planilla_id", ""), None
        if planilla == "falso":
            from .simulado import PlanillaFalsa
            catalogo["_planilla_falsa"] = falsa = PlanillaFalsa()
            http, token = httpx.Client(transport=httpx.MockTransport(falsa.manejar)), (lambda: "token-falso")
        else:
            if not d.get("credenciales"):
                raise ErrorConfigAdaptador(f"Adaptador '{nombre}': falta GOOGLE_CREDENCIALES (JSON de la cuenta de servicio)")
            cred = Path(d["credenciales"])
            token = TokenCuentaServicio(str(cred if cred.is_absolute() else RAIZ / cred))
        return AdaptadorSheets(nombre, planilla, d.get("operaciones") or {}, token, http,
                               float(d.get("cache_segundos", 30)), render=d.get("render", "FORMATTED_VALUE"))
    raise ErrorConfigAdaptador(f"Adaptador '{nombre}': tipo '{tipo}' desconocido (sql, rest o sheets)")


def cargar_catalogo(ruta: Path, hoy: date, carpeta_datos: Path | None = None,
                    entorno: dict[str, str] | None = None) -> Catalogo:
    """Lee y valida herramientas.yaml. Cualquier error se informa al arrancar, no en medio de una charla."""
    try:
        crudo = yaml.safe_load(Path(ruta).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        raise ErrorConfigAdaptador(f"No se pudo leer {ruta}: {e}") from e
    crudo = sustituir_variables(crudo, entorno)
    datos = carpeta_datos or RAIZ / "datos"
    extra: dict[str, Any] = {}
    adaptadores = {n: _crear_adaptador(n, d or {}, hoy, datos, extra) for n, d in (crudo.get("adaptadores") or {}).items()}

    herramientas: dict[str, Herramienta] = {}
    for d in crudo.get("herramientas") or []:
        nombre = str(d.get("nombre", ""))
        if not NOMBRE_VALIDO.match(nombre) or nombre in RESERVADOS:
            raise ErrorConfigAdaptador(f"Nombre de herramienta inválido o reservado: '{nombre}'")
        if nombre in herramientas:
            raise ErrorConfigAdaptador(f"Herramienta repetida: {nombre}")
        adaptador = adaptadores.get(d.get("adaptador"))
        if adaptador is None:
            raise ErrorConfigAdaptador(f"Herramienta '{nombre}': el adaptador '{d.get('adaptador')}' no existe")
        operacion = d.get("operacion")
        if operacion not in adaptador.operaciones():
            raise ErrorConfigAdaptador(f"Herramienta '{nombre}': la operación '{operacion}' no existe en '{d.get('adaptador')}'")
        params = tuple(_parametro(n, p or {}) for n, p in (d.get("parametros") or {}).items())
        h = Herramienta(nombre=nombre, descripcion=str(d.get("descripcion", "")).strip(), adaptador=d["adaptador"],
                        operacion=operacion, parametros=params, requiere_cliente=bool(d.get("requiere_cliente")),
                        modifica=bool(d.get("modifica")), confirmacion=str(d.get("confirmacion", "")),
                        respuesta_ok=str(d.get("respuesta_ok", "")), vista_previa=_vista_previa(nombre, d))
        usados = adaptador.parametros_de(operacion)
        faltan = usados - {p.nombre for p in params} - {"cliente_id"}
        if faltan:
            raise ErrorConfigAdaptador(f"Herramienta '{nombre}': la operación usa {sorted(faltan)} y no están declarados")
        if "cliente_id" in usados and not h.requiere_cliente:
            raise ErrorConfigAdaptador(f"Herramienta '{nombre}': la operación '{operacion}' usa cliente_id. "
                                       f"Arreglo: agregá requiere_cliente: true en la herramienta {nombre}")
        # dueno: sin cliente identificado todo se descarta y la herramienta respondería siempre "no encontrado"
        dueno = getattr(adaptador, "dueno_de", lambda _: None)(operacion)
        if dueno and not h.requiere_cliente:
            raise ErrorConfigAdaptador(f"Herramienta '{nombre}': la operación '{operacion}' tiene dueno: {dueno} y sin "
                                       f"cliente identificado respondería siempre 'no encontrado'. "
                                       f"Arreglo: agregá requiere_cliente: true en la herramienta {nombre}")
        if getattr(adaptador, "es_escritura", lambda _: False)(operacion) and not h.modifica:
            raise ErrorConfigAdaptador(f"Herramienta '{nombre}': la operación modifica datos, tiene que tener modifica: true")
        if h.modifica and not h.confirmacion:
            raise ErrorConfigAdaptador(f"Herramienta '{nombre}': falta el texto de confirmacion")
        herramientas[nombre] = h
    for h in herramientas.values():  # la vista previa tiene que ser una herramienta existente y de solo lectura
        if h.vista_previa:
            otra = herramientas.get(h.vista_previa[0])
            if otra is None or otra.modifica:
                raise ErrorConfigAdaptador(f"Herramienta '{h.nombre}': vista_previa tiene que ser una herramienta de "
                                           "solo lectura que exista")

    ident = crudo.get("identificacion") or {}
    if ident:
        ad = adaptadores.get(ident.get("adaptador"))
        if ad is None:
            raise ErrorConfigAdaptador("identificacion: el adaptador no existe")
        for clave in ("por_telefono", "por_documento"):
            if ident.get(clave) and ident[clave] not in ad.operaciones():
                raise ErrorConfigAdaptador(f"identificacion.{clave}: la operación '{ident[clave]}' no existe")
    return Catalogo(herramientas, adaptadores, ident, extra.get("_api_falsa"), extra.get("_planilla_falsa"))
