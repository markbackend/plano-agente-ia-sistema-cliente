"""Proveedores de IA con herramientas: Claude (tool use), OpenAI (function calling) y uno falso para pruebas.

Todos cumplen `Proveedor.responder(sistema, mensajes, herramientas, max_tokens) -> RespuestaIA`. Los mensajes
usan un formato neutro, y cada proveedor lo traduce al suyo:

    {"role": "user", "content": "texto"}
    {"role": "assistant", "content": "texto", "llamadas": [{"id", "nombre", "argumentos"}]}
    {"role": "herramienta", "resultados": [{"id", "contenido": "<json>", "es_error": bool}]}

Formato oficial (revisado el 28/11/2026, ver APRENDIZAJE.md):
- Anthropic: `tools=[{name, description, input_schema, strict}]`; la respuesta trae bloques `tool_use`
  {id, name, input} y `stop_reason: "tool_use"`; los resultados van TODOS en un mensaje `user` con bloques
  `tool_result` {tool_use_id, content, is_error}, antes de cualquier texto.
- OpenAI (Chat Completions): `tools=[{type: "function", function: {name, description, parameters, strict}}]`;
  la respuesta trae `message.tool_calls[{id, function: {name, arguments}}]` con `arguments` como TEXTO JSON
  (puede venir mal); los resultados van como mensajes `{role: "tool", tool_call_id, content}`.
"""

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Protocol

import httpx

log = logging.getLogger("agente.ia")

REINTENTABLES = {408, 429, 500, 502, 503, 504, 529}


class ErrorIA(RuntimeError):
    """La IA no pudo contestar (sin clave, sin conexión, error de la API, respuesta vacía...)."""


@dataclass(frozen=True)
class Llamada:
    id: str
    nombre: str
    argumentos: Any  # dict si vino bien; None + error_formato si la IA mandó JSON roto
    error_formato: str | None = None


@dataclass(frozen=True)
class RespuestaIA:
    texto: str
    llamadas: tuple[Llamada, ...] = ()
    tokens_entrada: int = 0
    tokens_salida: int = 0
    fin: str = ""


class Proveedor(Protocol):
    nombre: str
    modelo: str

    def responder(self, sistema: str, mensajes: list[dict], herramientas: list[dict],
                  max_tokens: int) -> RespuestaIA: ...


def _post_con_reintento(http: httpx.Client, url: str, cuerpo: dict, encabezados: dict, servicio: str) -> dict:
    """POST con un reintento si la API está saturada (429/5xx/529). Convierte cualquier falla en ErrorIA."""
    for intento in range(2):
        try:
            r = http.post(url, json=cuerpo, headers=encabezados)
        except httpx.HTTPError as e:
            if intento == 0:
                log.warning("%s: error de conexión (%s), reintento", servicio, type(e).__name__)
                continue
            raise ErrorIA(f"{servicio}: no se pudo conectar ({type(e).__name__})") from e
        if r.status_code < 400:
            try:
                return r.json()
            except ValueError as e:
                raise ErrorIA(f"{servicio}: respuesta que no es JSON") from e
        if r.status_code in REINTENTABLES and intento == 0:
            try:
                espera = min(float(r.headers.get("retry-after", "1") or 1), 5)
            except ValueError:
                espera = 1
            log.warning("%s respondió %s, reintento en %.0fs", servicio, r.status_code, espera)
            time.sleep(espera)
            continue
        raise ErrorIA(f"{servicio} respondió {r.status_code}: {r.text[:300]}")
    raise ErrorIA(f"{servicio}: sin respuesta")


class ProveedorAnthropic:
    nombre = "anthropic"

    def __init__(self, api_key: str, modelo: str = "claude-haiku-5-5", url: str = "https://api.anthropic.com",
                 http: httpx.Client | None = None, timeout: float = 25):
        if not api_key:
            raise ErrorIA("Falta ANTHROPIC_API_KEY")
        self.modelo = modelo
        self.url = url.rstrip("/") + "/v1/messages"
        self.http = http or httpx.Client(timeout=timeout)
        self.encabezados = {"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}

    @staticmethod
    def convertir(mensajes: list[dict]) -> list[dict]:
        salida: list[dict] = []
        for m in mensajes:
            if m["role"] == "user":
                bloque = [{"type": "text", "text": m["content"]}]
                if salida and salida[-1]["role"] == "user":  # dos mensajes seguidos del cliente: se juntan
                    salida[-1]["content"].extend(bloque)
                else:
                    salida.append({"role": "user", "content": bloque})
            elif m["role"] == "assistant":
                bloques: list[dict] = []
                if m.get("content"):
                    bloques.append({"type": "text", "text": m["content"]})
                for ll in m.get("llamadas") or []:
                    bloques.append({"type": "tool_use", "id": ll["id"], "name": ll["nombre"],
                                    "input": ll["argumentos"] if isinstance(ll["argumentos"], dict) else {}})
                if bloques:
                    salida.append({"role": "assistant", "content": bloques})
            elif m["role"] == "herramienta":
                # Todos los resultados juntos, en un solo mensaje "user", y antes de cualquier texto.
                salida.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": r["id"], "content": r["contenido"],
                     **({"is_error": True} if r.get("es_error") else {})} for r in m["resultados"]]})
        while salida and salida[0]["role"] != "user":
            salida.pop(0)
        return salida

    def responder(self, sistema, mensajes, herramientas, max_tokens) -> RespuestaIA:
        cuerpo: dict[str, Any] = {"model": self.modelo, "max_tokens": max_tokens, "system": sistema,
                                  "messages": self.convertir(mensajes)}
        if herramientas:
            cuerpo["tools"] = [{"name": h["nombre"], "description": h["descripcion"], "input_schema": h["esquema"],
                                "strict": True} for h in herramientas]
            cuerpo["tool_choice"] = {"type": "auto"}
        datos = _post_con_reintento(self.http, self.url, cuerpo, self.encabezados, "Anthropic")
        texto, llamadas = [], []
        for b in datos.get("content") or []:
            if b.get("type") == "text":
                texto.append(b.get("text", ""))
            elif b.get("type") == "tool_use":
                entrada = b.get("input")
                llamadas.append(Llamada(str(b.get("id")), str(b.get("name")), entrada if isinstance(entrada, dict) else None,
                                        None if isinstance(entrada, dict) else "input no es un objeto"))
        fin = datos.get("stop_reason") or ""
        if fin == "max_tokens" and llamadas:  # la última llamada pudo quedar cortada: no se ejecuta nada
            raise ErrorIA("Anthropic cortó la respuesta en medio de una llamada (max_tokens)")
        if not texto and not llamadas:
            raise ErrorIA(f"Anthropic devolvió una respuesta vacía (stop_reason={fin})")
        uso = datos.get("usage") or {}
        return RespuestaIA("".join(texto).strip(), tuple(llamadas), int(uso.get("input_tokens", 0)),
                           int(uso.get("output_tokens", 0)), fin)


def _esquema_estricto_openai(esquema: dict) -> dict:
    """Modo strict de OpenAI: todos los campos en 'required'; los opcionales aceptan null."""
    props = {}
    for nombre, e in esquema.get("properties", {}).items():
        e = dict(e)
        if nombre not in esquema.get("required", []):
            e["type"] = [e["type"], "null"]
            if "enum" in e:
                e["enum"] = [*e["enum"], None]
        props[nombre] = e
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


class ProveedorOpenAI:
    nombre = "openai"

    def __init__(self, api_key: str, modelo: str = "gpt-6-luna", url: str = "https://api.openai.com",
                 http: httpx.Client | None = None, timeout: float = 25, reasoning_effort: str = "none"):
        if not api_key:
            raise ErrorIA("Falta OPENAI_API_KEY")
        self.modelo = modelo
        # gpt-6-luna hace function calling por Chat Completions SOLO con reasoning_effort "none" (el default es
        # "medium"). Vacío = no se manda (APIs compatibles que no conocen el parámetro).
        self.reasoning_effort = reasoning_effort
        self.url = url.rstrip("/") + "/v1/chat/completions"
        self.http = http or httpx.Client(timeout=timeout)
        self.encabezados = {"Authorization": f"Bearer {api_key}", "content-type": "application/json"}

    @staticmethod
    def convertir(sistema: str, mensajes: list[dict]) -> list[dict]:
        salida: list[dict] = [{"role": "system", "content": sistema}]
        for m in mensajes:
            if m["role"] == "user":
                salida.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                msj: dict[str, Any] = {"role": "assistant", "content": m.get("content") or None}
                if m.get("llamadas"):
                    msj["tool_calls"] = [{"id": ll["id"], "type": "function", "function": {
                        "name": ll["nombre"], "arguments": json.dumps(ll["argumentos"] or {}, ensure_ascii=False)}}
                        for ll in m["llamadas"]]
                salida.append(msj)
            elif m["role"] == "herramienta":
                salida.extend({"role": "tool", "tool_call_id": r["id"], "content": r["contenido"]}
                              for r in m["resultados"])
        return salida

    def responder(self, sistema, mensajes, herramientas, max_tokens) -> RespuestaIA:
        cuerpo: dict[str, Any] = {"model": self.modelo, "max_completion_tokens": max_tokens,
                                  "messages": self.convertir(sistema, mensajes)}
        if self.reasoning_effort:
            cuerpo["reasoning_effort"] = self.reasoning_effort
        if herramientas:
            cuerpo["tools"] = [{"type": "function", "function": {
                "name": h["nombre"], "description": h["descripcion"],
                "parameters": _esquema_estricto_openai(h["esquema"]), "strict": True}} for h in herramientas]
            cuerpo["tool_choice"] = "auto"
        datos = _post_con_reintento(self.http, self.url, cuerpo, self.encabezados, "OpenAI")
        try:
            eleccion = datos["choices"][0]
            mensaje = eleccion["message"]
        except (KeyError, IndexError, TypeError) as e:
            raise ErrorIA("OpenAI devolvió un formato inesperado") from e
        llamadas = []
        for tc in mensaje.get("tool_calls") or []:
            fn = tc.get("function") or {}
            try:
                argumentos = json.loads(fn.get("arguments") or "{}")
                error = None if isinstance(argumentos, dict) else "los argumentos no son un objeto"
            except ValueError:
                argumentos, error = None, "los argumentos no son JSON válido"
            # strict: los opcionales llegan como null -> se sacan (para el backend "no vino")
            if isinstance(argumentos, dict):
                argumentos = {k: v for k, v in argumentos.items() if v is not None}
            llamadas.append(Llamada(str(tc.get("id")), str(fn.get("name")), argumentos if not error else None, error))
        texto = (mensaje.get("content") or "").strip()
        fin = eleccion.get("finish_reason") or ""
        if fin == "length" and llamadas:
            raise ErrorIA("OpenAI cortó la respuesta en medio de una llamada (length)")
        if not texto and not llamadas:
            raise ErrorIA(f"OpenAI devolvió una respuesta vacía (finish_reason={fin})")
        uso = datos.get("usage") or {}
        return RespuestaIA(texto, tuple(llamadas), int(uso.get("prompt_tokens", 0)),
                           int(uso.get("completion_tokens", 0)), fin)


# --- IA falsa determinística (pruebas y demo) ------------------------------------------------------

_VACIAS = set("""a al algo como con cual cuando cuanto cuánto cuesta cuestan de del el en es esta este estan están hay
hola la las lo los me mi para por que qué quiero sale salen se son su sus tenes tenés tienen tu un una unas unos y yo
vale valen precio precios saber stock queda quedan tienen disponible disponibles busco necesito ustedes
""".split())

_COMPRA = re.compile(r"\b(?:quiero|comprar|encargar|pedir|haceme un pedido de)\s+(\d{1,3})\s+(.+)")

_MESES = {m: i for i, m in enumerate(["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
                                     "septiembre", "octubre", "noviembre", "diciembre"], start=1)}


def _fecha_en(texto: str, hoy: date) -> str | None:
    t = texto.lower()
    if "pasado mañana" in t:
        return (hoy + timedelta(days=2)).isoformat()
    if "mañana" in t or "manana" in t:
        return (hoy + timedelta(days=1)).isoformat()
    if re.search(r"\bhoy\b", t):
        return hoy.isoformat()
    if m := re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t):
        return m.group(0)
    if m := re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", t):
        dia, mes = int(m.group(1)), int(m.group(2))
        anio = int(m.group(3)) if m.group(3) else hoy.year
        anio = anio + 2000 if anio < 100 else anio
        try:
            f = date(anio, mes, dia)
        except ValueError:
            return None
        if not m.group(3) and f < hoy:
            f = date(anio + 1, mes, dia)
        return f.isoformat()
    for nombre, mes in _MESES.items():
        if m := re.search(rf"\b(\d{{1,2}}) de {nombre}\b", t):
            try:
                f = date(hoy.year, mes, int(m.group(1)))
            except ValueError:
                return None
            return (f if f >= hoy else date(hoy.year + 1, mes, int(m.group(1)))).isoformat()
    return None


def _hora_en(texto: str) -> str | None:
    if m := re.search(r"\b(\d{1,2})[:.](\d{2})\b", texto):
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    if m := re.search(r"\ba las (\d{1,2})\b", texto.lower()):
        return f"{int(m.group(1)):02d}:00"
    return None


def _pesos(valor: Any) -> str:
    """'4850.00' -> '$ 4.850,00' (formato argentino)."""
    try:
        numero = float(str(valor).replace(",", "."))
    except ValueError:
        return str(valor)
    texto = f"{numero:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"$ {texto}"


def _fecha_ar(iso: Any) -> str:
    try:
        return date.fromisoformat(str(iso)[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return str(iso)


class ProveedorFalso:
    """IA de mentira, determinística: no usa internet ni claves.

    Entiende frases típicas (stock, precio, pedido N, saldo, turnos para mañana, reservar, comprar, persona),
    llama a la herramienta que corresponde y, con el resultado, arma la respuesta. Sirve para pruebas y para la
    demo; la IA real entiende mucho más y redacta mejor.
    """

    nombre = "falso"
    modelo = "falso"

    def __init__(self, hoy=None, falla: bool = False):
        self.hoy = hoy or date.today
        self.falla = falla
        self.llamadas: list[dict] = []

    def responder(self, sistema, mensajes, herramientas, max_tokens) -> RespuestaIA:
        self.llamadas.append({"sistema": sistema, "mensajes": mensajes, "herramientas": herramientas})
        if self.falla:
            raise ErrorIA("IA falsa configurada para fallar")
        nombres = {h["nombre"] for h in herramientas}
        ultimo = mensajes[-1] if mensajes else {"role": "user", "content": ""}
        tokens = len(sistema) // 4 + sum(len(json.dumps(m, ensure_ascii=False)) for m in mensajes) // 4
        if ultimo["role"] == "herramienta":
            siguiente = self._seguir_compra(mensajes, nombres)
            if siguiente:  # consultó el stock para poder armar el pedido: ahora pide crear_pedido
                return RespuestaIA("", (Llamada(f"falsa-{len(self.llamadas)}", *siguiente),), tokens, 20, "tool_use")
            texto = self._redactar(mensajes)
            return RespuestaIA(texto, (), tokens, len(texto) // 4, "end_turn")
        pregunta = ultimo.get("content", "")
        llamada = self._elegir(pregunta, nombres, mensajes)
        if llamada:
            return RespuestaIA("", (Llamada(f"falsa-{len(self.llamadas)}", *llamada),), tokens, 20, "tool_use")
        texto = ("No tengo ese dato en el sistema. Puedo consultarte stock y precios, el estado de un pedido, "
                 "tu saldo o turnos libres. Si preferís, te paso con una persona.")
        return RespuestaIA(texto, (), tokens, len(texto) // 4, "end_turn")

    def _elegir(self, pregunta: str, nombres: set[str], mensajes: list[dict]) -> tuple[str, dict] | None:
        t = pregunta.lower()
        hoy = self.hoy()
        if re.search(r"\b(persona|humano|asesor|operador|reclamo)\b", t) and "derivar_a_persona" in nombres \
                and not re.search(r"\bpara\s+(otra|una|un|mi)\s+persona\b", t):
            return "derivar_a_persona", {"motivo": "El cliente pidió hablar con una persona"}
        if "pedido" in t and (m := re.search(r"\b(\d{3,8})\b", t)) and "estado_pedido" in nombres \
                and not re.search(r"\b(quiero|comprar|encargar|haceme|hacer)\b", t):
            return "estado_pedido", {"numero": int(m.group(1))}
        if re.search(r"\b(saldo|deuda|debo|cuenta corriente|vencimiento)\b", t) and "saldo_cuenta" in nombres:
            return "saldo_cuenta", {}
        if re.search(r"\b(reserv\w*|agend\w*|sacame|anotame)\b", t) and "reservar_turno" in nombres:
            fecha, hora = _fecha_en(t, hoy), _hora_en(t)
            if fecha and hora:
                return "reservar_turno", {"fecha": fecha, "hora": hora}
        if "turno" in t and "turnos_libres" in nombres:
            return "turnos_libres", {"fecha": _fecha_en(t, hoy) or hoy.isoformat()}
        if (m := _COMPRA.search(t)) and "crear_pedido" in nombres and "consultar_stock" in nombres:
            palabras = [p for p in re.findall(r"[a-záéíóúñü]+", m.group(2)) if p not in _VACIAS and len(p) > 2]
            if palabras:  # primero busca el código del producto, como haría la IA real
                return "consultar_stock", {"producto": palabras[0]}
        palabras = [p for p in re.findall(r"[a-záéíóúñü]+", t) if p not in _VACIAS and len(p) > 2]
        if palabras and "consultar_stock" in nombres and re.search(
                r"\b(hay|stock|precio|cuesta|cuestan|sale|salen|vale|tienen|tenés|tenes|queda|quedan)\b", t):
            return "consultar_stock", {"producto": palabras[0]}
        return None

    @staticmethod
    def _seguir_compra(mensajes: list[dict], nombres: set[str]) -> tuple[str, dict] | None:
        """Si el cliente pidió comprar y la última consulta fue el stock, arma la llamada a crear_pedido."""
        pregunta = next((m["content"] for m in reversed(mensajes) if m["role"] == "user"), "").lower()
        m = _COMPRA.search(pregunta)
        if not m or "crear_pedido" not in nombres:
            return None
        if any(ll["nombre"] == "crear_pedido" for x in mensajes for ll in x.get("llamadas") or []):
            return None
        for r in mensajes[-1].get("resultados") or []:
            try:
                datos = json.loads(r["contenido"]).get("datos")
            except (ValueError, AttributeError):
                continue
            filas = [f for f in datos if isinstance(f, dict) and "codigo" in f] if isinstance(datos, list) else []
            if len(filas) == 1 and int(filas[0].get("stock", 0)) > 0:
                return "crear_pedido", {"codigo": filas[0]["codigo"], "cantidad": int(m.group(1))}
        return None

    @staticmethod
    def _redactar(mensajes: list[dict]) -> str:
        nombre_por_id = {ll["id"]: ll["nombre"] for m in mensajes for ll in m.get("llamadas") or []}
        partes = []
        for r in mensajes[-1]["resultados"]:
            herramienta = nombre_por_id.get(r["id"], "")
            try:
                res = json.loads(r["contenido"])
            except ValueError:
                res = {}
            if not res.get("ok"):
                mensaje = res.get("mensaje") or ""
                if "no está identificada" in mensaje and "WhatsApp" in mensaje:
                    partes.append("Tu número no figura en el sistema, así que no puedo ver datos de tu cuenta. "
                                  "Si querés, te paso con una persona.")
                elif "no está identificada" in mensaje:
                    partes.append("Para eso necesito que te identifiques con el botón 'Identificarme' "
                                  "(documento y teléfono).")
                elif mensaje.startswith("El sistema lo rechazó:"):
                    partes.append("No se pudo: " + mensaje.split(":", 1)[1].strip() + ".")
                else:
                    partes.append("No pude consultar eso en el sistema ahora. Si querés, te paso con una persona.")
                continue
            datos = res.get("datos")
            if datos is None:
                partes.append(res.get("mensaje") or "No encontré datos en el sistema.")
                continue
            if herramienta == "consultar_stock":
                if not datos:
                    partes.append("No encontré ese producto en el sistema.")
                for p in datos or []:
                    hay = f"hay {p['stock']} unidades" if int(p["stock"]) > 0 else "no hay stock por ahora"
                    partes.append(f"{p['nombre']} (código {p['codigo']}): {hay}, precio {_pesos(p['precio'])}.")
            elif herramienta == "turnos_libres":
                if not datos:
                    partes.append("Para ese día no quedan turnos libres.")
                else:
                    horas = ", ".join(t["hora"] for t in datos)
                    partes.append(f"Turnos libres el {_fecha_ar(datos[0]['fecha'])} con {datos[0]['profesional']}: {horas}.")
            elif herramienta == "estado_pedido" and isinstance(datos, dict):
                partes.append(f"Tu pedido {datos.get('numero')} del {_fecha_ar(datos.get('fecha'))}: "
                              f"{datos.get('estado')}. Total {_pesos(datos.get('total'))}. Envío: {datos.get('envio')}.")
            elif herramienta == "saldo_cuenta" and isinstance(datos, dict):
                texto = f"Tu saldo es {datos.get('saldo')}"
                if datos.get("vencimiento"):
                    texto += f", con vencimiento el {datos['vencimiento']}"
                partes.append(texto + ".")
            else:
                partes.append(json.dumps(datos, ensure_ascii=False))
        return " ".join(partes) or "No encontré datos en el sistema."


def crear_proveedor(config, hoy=None, http: httpx.Client | None = None) -> Proveedor:
    """Arma el proveedor según PROVEEDOR_IA del .env."""
    if config.proveedor_ia == "falso":
        return ProveedorFalso(hoy=hoy)
    if config.proveedor_ia == "openai":
        return ProveedorOpenAI(config.openai_api_key, config.openai_modelo, config.openai_url, http, config.timeout_ia,
                               config.openai_reasoning_effort)
    return ProveedorAnthropic(config.anthropic_api_key, config.anthropic_modelo, config.anthropic_url, http,
                              config.timeout_ia)
