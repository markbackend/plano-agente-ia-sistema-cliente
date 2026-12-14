"""Adaptador a una API REST del sistema del cliente (ERP, sistema de gestión, turnero, etc.).

Cada operación se declara en herramientas.yaml con método, ruta, parámetros de consulta y cuerpo. La URL base
sale SOLO de la configuración (nunca de la IA ni del usuario): así no hay SSRF. Los valores de la ruta se
codifican (`../` no escapa) y el cuerpo se arma con una plantilla fija.

- GET: un reintento si hay error de red, 429 o 5xx (respetando Retry-After, con tope).
- POST/PUT/PATCH (modifican): llevan `Idempotency-Key`; solo se reintenta si la conexión ni se abrió.
  Si se cortó DESPUÉS de enviar (timeout de lectura), el resultado es INCIERTO: no se reintenta a ciegas,
  se avisa para que una persona lo revise (pudo haberse creado del otro lado).
"""

import base64
import logging
import random
import re
import string
import time
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from .base import (ErrorAdaptador, ErrorConfigAdaptador, NoEncontrado, Rechazado, ResultadoIncierto, a_json,
                   filtrar_campos, obtener, verificar_dueno)

log = logging.getLogger("agente.rest")

_METODOS = {"GET", "POST", "PUT", "PATCH"}
_REINTENTABLES = {429, 500, 502, 503, 504}


def _rellenar(plantilla: Any, valores: dict[str, Any]) -> Any:
    """Reemplaza "{param}" por su valor. Si el texto es exactamente "{param}", conserva el tipo (int, bool...)."""
    if isinstance(plantilla, dict):
        return {k: _rellenar(v, valores) for k, v in plantilla.items()}
    if isinstance(plantilla, list):
        return [_rellenar(v, valores) for v in plantilla]
    if isinstance(plantilla, str):
        if plantilla.startswith("{") and plantilla.endswith("}") and plantilla[1:-1] in valores:
            return valores[plantilla[1:-1]]
        try:
            return plantilla.format_map(valores)
        except (KeyError, IndexError, ValueError) as e:
            raise ErrorAdaptador(f"Plantilla '{plantilla}' con un parámetro que no existe ({e})") from None
    return plantilla


def _es_local(url: str) -> bool:
    return url.startswith("http://") and (urlsplit(url).hostname or "") in ("localhost", "127.0.0.1", "::1")


def _segmento(valor: Any) -> str:
    texto = str(valor)
    if texto in ("", ".", ".."):
        raise ErrorAdaptador("Valor inválido para la ruta")
    return quote(texto, safe="")


class AdaptadorREST:
    def __init__(self, nombre: str, url_base: str, operaciones: dict, autenticacion: dict | None = None,
                 timeout: float = 10, http: httpx.Client | None = None, max_espera_reintento: float = 3):
        if not url_base:
            raise ErrorConfigAdaptador(f"Adaptador '{nombre}': falta url_base")
        if not url_base.startswith("https://") and not _es_local(url_base):
            # Con http:// el token viaja sin cifrar. Solo se acepta para un servidor de pruebas en la misma PC.
            arreglo = "https://" + re.sub(r"^[a-zA-Z]+://", "", url_base)
            raise ErrorConfigAdaptador(f"Adaptador '{nombre}': url_base tiene que empezar con https:// (vale "
                                       f"'{url_base}'). Arreglo: poné SISTEMA_API_URL={arreglo} en el .env (o "
                                       f"url_base: {arreglo} en herramientas.yaml)")
        self.nombre = nombre
        self.url_base = url_base.rstrip("/")
        self.http = http or httpx.Client(timeout=timeout, follow_redirects=False)
        self.max_espera = max_espera_reintento
        self.encabezados = {"Accept": "application/json", "User-Agent": "agente-ia/1.0"}
        self.encabezados.update(self._autenticacion(autenticacion or {"tipo": "ninguna"}))
        self.tipo_autenticacion = str((autenticacion or {}).get("tipo", "ninguna")).lower()
        self.timeout = timeout
        self.ops: dict[str, dict] = {}
        for op, d in (operaciones or {}).items():
            metodo = str(d.get("metodo", "GET")).upper()
            if metodo not in _METODOS:
                raise ErrorConfigAdaptador(f"Operación '{op}': método {metodo} no permitido")
            ruta = str(d.get("ruta", ""))
            if not ruta.startswith("/"):
                raise ErrorConfigAdaptador(f"Operación '{op}': la ruta tiene que empezar con /")
            self.ops[op] = {"metodo": metodo, "ruta": ruta, "consulta": d.get("consulta") or {},
                            "cuerpo": d.get("cuerpo"), "campos": d.get("campos"), "respuesta": d.get("respuesta"),
                            "dueno": d.get("dueno")}

    def _autenticacion(self, auth: dict) -> dict[str, str]:
        tipo = str(auth.get("tipo", "ninguna")).lower()
        if tipo == "ninguna":
            return {}
        if tipo == "bearer":
            if not auth.get("token"):
                raise ErrorConfigAdaptador(f"Adaptador '{self.nombre}': falta el token (bearer)")
            return {"Authorization": f"Bearer {auth['token']}"}
        if tipo == "encabezado":
            if not auth.get("nombre") or not auth.get("valor"):
                raise ErrorConfigAdaptador(f"Adaptador '{self.nombre}': falta nombre o valor del encabezado")
            return {str(auth["nombre"]): str(auth["valor"])}
        if tipo == "basica":
            par = f"{auth.get('usuario', '')}:{auth.get('clave', '')}".encode()
            return {"Authorization": "Basic " + base64.b64encode(par).decode()}
        raise ErrorConfigAdaptador(f"Adaptador '{self.nombre}': autenticación '{tipo}' desconocida")

    def operaciones(self) -> set[str]:
        return set(self.ops)

    def parametros_de(self, operacion: str) -> set[str]:
        d = self.ops[operacion]
        nombres: set[str] = set()

        def juntar(x: Any) -> None:
            if isinstance(x, dict):
                for v in x.values():
                    juntar(v)
            elif isinstance(x, list):
                for v in x:
                    juntar(v)
            elif isinstance(x, str):
                nombres.update(campo for _, campo, _, _ in string.Formatter().parse(x) if campo)

        juntar([d["ruta"], d["consulta"], d["cuerpo"]])
        return nombres

    def dueno_de(self, operacion: str) -> str | None:
        """Campo `dueno:` de la operación (si lo tiene, la herramienta necesita cliente identificado)."""
        return self.ops[operacion].get("dueno") or None

    def es_escritura(self, operacion: str) -> bool:
        return self.ops[operacion]["metodo"] != "GET"

    def ejecutar(self, operacion: str, parametros: dict[str, Any], clave_idempotencia: str | None = None) -> Any:
        d = self.ops.get(operacion)
        if d is None:
            raise ErrorAdaptador(f"Operación desconocida: {operacion}")
        en_ruta = {k: _segmento(v) for k, v in parametros.items()}
        url = self.url_base + _rellenar(d["ruta"], en_ruta)
        consulta = {k: v for k, v in _rellenar(d["consulta"], parametros).items() if v not in (None, "")}
        cuerpo = _rellenar(d["cuerpo"], parametros) if d["cuerpo"] is not None else None
        encabezados = dict(self.encabezados)
        escribe = d["metodo"] != "GET"
        if escribe and clave_idempotencia:
            encabezados["Idempotency-Key"] = clave_idempotencia

        respuesta = None
        for intento in range(2):
            try:
                respuesta = self.http.request(d["metodo"], url, params=consulta, json=cuerpo, headers=encabezados)
            except httpx.ConnectError as e:  # ni se conectó: reintentar es seguro siempre
                if intento == 0:
                    log.warning("%s %s: no conecta (%s), reintento", self.nombre, operacion, e)
                    time.sleep(0.2 + random.random() * 0.3)
                    continue
                raise ErrorAdaptador(f"{self.nombre}: no se pudo conectar") from e
            except httpx.HTTPError as e:
                if escribe:
                    raise ResultadoIncierto(f"{self.nombre} {operacion}: se cortó después de enviar ({type(e).__name__})") from e
                if intento == 0:
                    log.warning("%s %s: %s, reintento", self.nombre, operacion, type(e).__name__)
                    continue
                raise ErrorAdaptador(f"{self.nombre}: sin respuesta ({type(e).__name__})") from e
            reintentable = respuesta.status_code == 429 or (respuesta.status_code in _REINTENTABLES and not escribe)
            if reintentable and intento == 0:
                try:
                    espera = float(respuesta.headers.get("retry-after", "1"))
                except ValueError:
                    espera = 1.0
                time.sleep(min(max(espera, 0), self.max_espera) + random.random() * 0.2)
                continue
            break
        return self._leer(operacion, d, respuesta, escribe, parametros)

    def _leer(self, operacion: str, d: dict, r: httpx.Response, escribe: bool, parametros: dict) -> Any:
        codigo = r.status_code
        if codigo == 404:
            raise NoEncontrado(f"{operacion}: no encontrado")
        if codigo in (400, 409, 422):
            raise Rechazado(self._detalle(r))
        if codigo in (401, 403):
            raise ErrorAdaptador(f"{self.nombre} rechazó las credenciales ({codigo}): revisar el token del .env")
        if codigo >= 500 and escribe:
            raise ResultadoIncierto(f"{self.nombre} {operacion}: respondió {codigo} al modificar")
        if codigo >= 400:
            raise ErrorAdaptador(f"{self.nombre} {operacion}: respondió {codigo}")
        if not r.content:
            datos: Any = {"ok": True}
        else:
            try:
                datos = r.json()
            except ValueError as e:
                raise ErrorAdaptador(f"{self.nombre} {operacion}: la respuesta no es JSON") from e
        if d["respuesta"] and isinstance(datos, dict):
            datos = obtener(datos, d["respuesta"])  # "data" o anidado: "data.pedido"
        datos = verificar_dueno(a_json(datos), d["dueno"], parametros.get("cliente_id"))
        return filtrar_campos(datos, d["campos"])

    @staticmethod
    def _detalle(r: httpx.Response) -> str:
        try:
            j = r.json()
            texto = j.get("detail") or j.get("mensaje") or j.get("message") or j.get("error") or ""
        except (ValueError, AttributeError):
            texto = ""
        return str(texto)[:200] or "El sistema rechazó el pedido"
