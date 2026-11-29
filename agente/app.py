"""Servidor: webhook de WhatsApp, chat web (widget), panel /admin y /salud.

    uvicorn agente.app:crear_app_por_defecto --factory --port 8000
"""

import base64
import json
import logging
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import BackgroundTasks, Depends, FastAPI, Form, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from . import config as cfg
from . import paginas
from .adaptadores.base import ErrorConfigAdaptador
from .agente import Agente
from .almacen import Almacen
from .catalogo import Catalogo, cargar_catalogo
from .ia import ErrorIA, Proveedor, crear_proveedor
from .whatsapp import ClienteConsola, ClienteWhatsApp, Entrante, Salida, firma_valida, leer_mensajes

log = logging.getLogger("agente.app")
MAX_CUERPO = 1_000_000
SALUDO = ("Hola, soy el asistente de {negocio}. Puedo consultar stock y precios, turnos libres, y si te "
          "identificás, tus pedidos y tu saldo. ¿En qué te ayudo?")


class Entrada(BaseModel):
    model_config = ConfigDict(extra="forbid")
    texto: str = Field(default="", max_length=2000)
    boton: str | None = Field(default=None, max_length=20)


class Identificacion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    documento: str = Field(min_length=1, max_length=20)
    telefono: str = Field(min_length=1, max_length=30)


class LimiteCuerpo:
    """Corta en 413 cualquier cuerpo de más de `maximo` bytes, venga o no con Content-Length.

    Mirar solo Content-Length no alcanza: un envío "chunked" no lo trae y pasaba entero. Lee el cuerpo (hasta el
    tope) antes de llamar a la app y después se lo entrega igual que llegó.
    """

    def __init__(self, app, maximo: int):
        self.app, self.maximo = app, maximo

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        partes, total = [], 0
        while True:
            mensaje = await receive()
            if mensaje["type"] == "http.disconnect":
                return
            trozo = mensaje.get("body", b"")
            total += len(trozo)
            if total > self.maximo:
                await JSONResponse({"detail": "El pedido es demasiado grande"}, status_code=413)(scope, receive, send)
                return
            partes.append(trozo)
            if not mensaje.get("more_body"):
                break
        cuerpo, entregado = b"".join(partes), False

        async def repetir():
            nonlocal entregado
            if not entregado:
                entregado = True
                return {"type": "http.request", "body": cuerpo, "more_body": False}
            return await receive()

        await self.app(scope, repetir, send)


def _origenes_widget(valor: str) -> str:
    """Solo 'self' u orígenes https://dominio: lo demás se descarta (va dentro de un encabezado CSP)."""
    validos = ["'self'" if o.strip("'") == "self" else o for o in valor.split()]
    validos = [o for o in validos if o == "'self'" or re.fullmatch(r"https://[a-z0-9.-]+(:\d{1,5})?", o)]
    return " ".join(validos) or "'self'"


def crear_app(config: cfg.Config | None = None, ia: Proveedor | None = None, almacen: Almacen | None = None,
              catalogo: Catalogo | None = None, whatsapp=None, reloj: Callable[[], datetime] | None = None) -> FastAPI:
    config = config or cfg.cargar()
    reloj = reloj or (lambda: datetime.now(timezone.utc))
    zona = ZoneInfo(config.zona_horaria)
    hoy = reloj().astimezone(zona).date()
    catalogo = catalogo or cargar_catalogo(config.herramientas, hoy, config.base_datos.parent)
    almacen = almacen or Almacen(config.base_datos)
    ia = ia or crear_proveedor(config, hoy=lambda: reloj().astimezone(zona).date())
    if whatsapp is None:
        if config.whatsapp_configurado:
            whatsapp = ClienteWhatsApp(config.whatsapp_token, config.whatsapp_phone_number_id, config.whatsapp_api_version)
        else:
            log.warning("Sin WHATSAPP_TOKEN/WHATSAPP_PHONE_NUMBER_ID: los mensajes de WhatsApp NO se envían, solo se registran")
            whatsapp = ClienteConsola()

    def avisar_dueno(texto: str) -> None:
        if config.dueno_telefono:
            whatsapp.enviar(Salida(config.dueno_telefono, texto[:4000]))

    agente = Agente(config, catalogo, ia, almacen, reloj, avisar_dueno)
    app = FastAPI(title="Agente de IA conectado al sistema del cliente", version="1.0.0",
                  description="Consulta stock, pedidos, saldos y turnos con herramientas controladas por el backend.")
    app.state.agente, app.state.almacen, app.state.catalogo, app.state.whatsapp = agente, almacen, catalogo, whatsapp

    # ------------------------------------------------------------------ middlewares
    @app.middleware("http")
    async def seguridad(request: Request, siguiente):
        pedido_id = uuid.uuid4().hex[:12]
        largo = request.headers.get("content-length", "0")
        if not largo.isdigit() or int(largo) > MAX_CUERPO:
            return JSONResponse({"detail": "El pedido es demasiado grande"}, status_code=413)
        try:
            respuesta = await siguiente(request)
        except Exception:  # noqa: BLE001 - nunca se muestra el detalle interno
            log.exception("Error no controlado [%s] %s %s", pedido_id, request.method, request.url.path)
            respuesta = JSONResponse({"detail": "Error interno. Si se repite, avisá este código.", "codigo": pedido_id},
                                     status_code=500)
        respuesta.headers["X-Content-Type-Options"] = "nosniff"
        respuesta.headers["Referrer-Policy"] = "same-origin"
        respuesta.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        respuesta.headers["X-Pedido-Id"] = pedido_id
        return respuesta

    app.add_middleware(LimiteCuerpo, maximo=MAX_CUERPO)  # la más externa: corta antes de leer de más

    def html(contenido: str, nonce: str = "", marcos: str = "'none'") -> HTMLResponse:
        script = f"'nonce-{nonce}'" if nonce else "'none'"
        csp = (f"default-src 'none'; style-src 'unsafe-inline'; script-src {script}; connect-src 'self'; "
               f"form-action 'self'; base-uri 'none'; frame-ancestors {marcos}")
        return HTMLResponse(contenido, headers={"Content-Security-Policy": csp, "Cache-Control": "no-store"})

    @app.get("/salud")
    def salud():
        return {"estado": "ok", "ia": ia.nombre, "herramientas": len(catalogo.herramientas)}

    # ------------------------------------------------------------------ WhatsApp
    def procesar_whatsapp(mensajes: list[Entrante]) -> None:
        for m in mensajes:
            try:
                conv = almacen.conversacion("whatsapp", m.telefono, reloj())
                if not conv["cliente_id"]:
                    agente.identificar_por_telefono(conv["id"], m.telefono)
                texto = m.texto if m.tipo in ("text", "interactive", "button") else ""
                if not texto:
                    texto = "(mandó un mensaje que no es texto)"
                r = agente.procesar(conv["id"], texto, externo_id=m.id, boton=m.boton_id)
                if r.texto:
                    whatsapp.enviar(Salida(m.telefono, r.texto, r.botones))
            except Exception:  # noqa: BLE001 - un mensaje con error no frena a los demás
                log.exception("Error procesando el mensaje %s", m.id)

    @app.get("/webhook", response_class=PlainTextResponse)
    def verificar(modo: str = Query(alias="hub.mode", default=""), token: str = Query(alias="hub.verify_token", default=""),
                  desafio: str = Query(alias="hub.challenge", default="")):
        if modo == "subscribe" and config.whatsapp_verify_token and \
                secrets.compare_digest(token.encode(), config.whatsapp_verify_token.encode()):
            return desafio
        raise HTTPException(403, "Token de verificación incorrecto")

    @app.post("/webhook")
    async def recibir(request: Request, tareas: BackgroundTasks,
                      firma: str | None = Header(default=None, alias="X-Hub-Signature-256")):
        cuerpo = await request.body()
        if not firma_valida(cuerpo, firma, config.whatsapp_app_secret):
            raise HTTPException(401, "Firma inválida")
        try:
            aviso = json.loads(cuerpo)
        except ValueError:
            raise HTTPException(400, "JSON inválido") from None
        mensajes = leer_mensajes(aviso)
        if mensajes:
            tareas.add_task(procesar_whatsapp, mensajes)  # Meta quiere un 200 rápido
        return {"ok": True, "recibidos": len(mensajes)}

    # ------------------------------------------------------------------ chat web (widget)
    def ip_de(request: Request) -> str:
        """IP del visitante, para los límites de intentos.

        Detrás de un proxy (PaaS, nginx) la conexión viene del proxy: todos compartirían el mismo límite. Cada
        proxy AGREGA la IP que lo llamó al final de X-Forwarded-For, así que con N proxies la del visitante es la
        N-ésima desde el final (lo de adelante lo puede inventar el visitante y no se usa).
        """
        if config.proxies_delante:
            ips = [x.strip() for x in request.headers.get("x-forwarded-for", "").split(",") if x.strip()]
            if len(ips) >= config.proxies_delante:
                return ips[-config.proxies_delante][:64]
        return request.client.host if request.client else "desconocida"

    def conversacion_web(x_sesion: str | None = Header(default=None)) -> int:
        if not config.widget_activo:
            raise HTTPException(404, "No disponible")
        conv_id = almacen.sesion(x_sesion, reloj()) if x_sesion and len(x_sesion) <= 64 else None
        if conv_id is None:
            raise HTTPException(401, "La sesión venció. Recargá la página.")
        return conv_id

    @app.get("/chat", response_class=HTMLResponse)
    def pagina_chat():
        if not config.widget_activo:
            raise HTTPException(404, "No disponible")
        nonce = secrets.token_urlsafe(16)
        return html(paginas.chat(config.nombre_negocio, nonce), nonce, _origenes_widget(config.widget_origenes))

    @app.post("/api/sesion")
    def nueva_sesion(request: Request):
        if not config.widget_activo:
            raise HTTPException(404, "No disponible")
        ahora, clave = reloj(), f"sesion:{ip_de(request)}"
        if almacen.intentos_fallidos(clave, ahora - timedelta(hours=1)) >= 30:
            raise HTTPException(429, "Demasiadas sesiones nuevas. Probá en un rato.", headers={"Retry-After": "600"})
        almacen.intento_fallido(clave, ahora)  # cuenta sesiones por IP
        token = secrets.token_urlsafe(24)
        conv = almacen.conversacion("web", f"web-{secrets.token_hex(8)}", ahora)  # nada del token a la vista
        almacen.nueva_sesion(token, conv["id"], ahora)
        saludo = SALUDO.format(negocio=config.nombre_negocio)
        almacen.mensaje(conv["id"], "agente", saludo, ahora)
        return {"sesion": token, "saludo": saludo, "ultimo": almacen.mensajes(conv["id"], 1)[-1]["id"]}

    @app.post("/api/chat")
    def chat(entrada: Entrada, conv_id: int = Depends(conversacion_web)):
        r = agente.procesar(conv_id, entrada.texto, boton=entrada.boton)
        ultimos = almacen.mensajes(conv_id, 1)
        return {"respuesta": r.texto, "botones": [{"id": i, "titulo": t} for i, t in r.botones],
                "derivada": r.derivada, "ultimo": ultimos[-1]["id"] if ultimos else 0}

    @app.get("/api/mensajes")
    def mensajes_web(desde: int = Query(default=0, ge=0), conv_id: int = Depends(conversacion_web)):
        conv = almacen.ver(conv_id)
        filas = almacen.mensajes(conv_id, 100, desde)
        return {"mensajes": [{"id": m["id"], "rol": m["rol"], "texto": m["texto"]} for m in filas if m["rol"] != "sistema"],
                "cliente": conv["cliente_nombre"], "estado": conv["estado"]}

    @app.post("/api/identificar")
    def identificar(datos: Identificacion, request: Request, conv_id: int = Depends(conversacion_web)):
        resultado = agente.identificar_por_documento(conv_id, datos.documento, datos.telefono, ip_de(request))
        if resultado == "bloqueado":
            raise HTTPException(429, "Demasiados intentos. Probá en 15 minutos.", headers={"Retry-After": "900"})
        if resultado == "error":
            raise HTTPException(503, "No pudimos verificar tus datos ahora. Probá en un rato.")
        if resultado != "ok":
            raise HTTPException(401, "Los datos no coinciden con un cliente. Revisá el documento y el teléfono.")
        return {"cliente": almacen.ver(conv_id)["cliente_nombre"]}

    # ------------------------------------------------------------------ panel /admin
    def autorizado(request: Request, authorization: str | None = Header(default=None)) -> None:
        """Usuario/clave del navegador (Basic, cualquier usuario) o 'Bearer <clave>' para scripts."""
        if not config.admin_clave:
            raise HTTPException(503, "Panel deshabilitado: falta ADMIN_CLAVE en el .env")
        clave = ""
        if authorization and authorization.startswith("Bearer "):
            clave = authorization.removeprefix("Bearer ")
        elif authorization and authorization.startswith("Basic "):
            try:
                clave = base64.b64decode(authorization.removeprefix("Basic ")).decode().split(":", 1)[1]
            except (ValueError, IndexError, UnicodeDecodeError):
                clave = ""
        ahora, limite = reloj(), f"admin:{ip_de(request)}"
        if almacen.intentos_fallidos(limite, ahora - timedelta(minutes=15)) >= 10:
            raise HTTPException(429, "Demasiados intentos con clave incorrecta. Probá en 15 minutos.",
                                headers={"Retry-After": "900"})
        if not clave or not secrets.compare_digest(clave.encode(), config.admin_clave.encode()):
            if authorization:  # el primer pedido del navegador viene sin clave: no cuenta como intento
                almacen.intento_fallido(limite, ahora)
            raise HTTPException(401, "No autorizado", headers={"WWW-Authenticate": 'Basic realm="admin", charset="UTF-8"'})
        if request.method == "POST":  # CSRF: el navegador manda la clave Basic solo; se exige el mismo origen
            origen = request.headers.get("origin") or request.headers.get("referer") or ""
            if urlsplit(origen).netloc != request.headers.get("host", ""):
                raise HTTPException(403, "Origen no permitido")

    def conversacion_o_404(conv_id: int) -> dict:
        conv = almacen.ver(conv_id)
        if not conv:
            raise HTTPException(404, "No existe esa conversación")
        return conv

    @app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(autorizado)])
    def panel():
        ahora = reloj()
        inicio = ahora.astimezone(zona).replace(hour=0, minute=0, second=0, microsecond=0)
        return html(paginas.panel_inicio(almacen.conversaciones(), almacen.derivaciones(solo_pendientes=True),
                                         almacen.uso_por_dia(zona, ahora), almacen.gasto_desde(inicio), zona))

    @app.get("/admin/conversaciones/{conv_id}", response_class=HTMLResponse, dependencies=[Depends(autorizado)])
    def panel_conversacion(conv_id: int):
        conv = conversacion_o_404(conv_id)
        return html(paginas.panel_conversacion(conv, almacen.mensajes(conv_id), almacen.llamadas(conv_id),
                                               almacen.derivaciones(conversacion_id=conv_id), zona, ""))

    @app.get("/admin/api/conversaciones/{conv_id}", dependencies=[Depends(autorizado)])
    def api_conversacion(conv_id: int):
        conv = conversacion_o_404(conv_id)
        llamadas = [{**ll, "parametros": json.loads(ll["parametros"]),
                     "resultado": json.loads(ll["resultado"]) if ll["resultado"] else None}
                    for ll in almacen.llamadas(conv_id)]
        return {"conversacion": conv, "mensajes": almacen.mensajes(conv_id), "llamadas": llamadas}

    @app.post("/admin/conversaciones/{conv_id}/persona", dependencies=[Depends(autorizado)])
    def tomar(conv_id: int):
        conversacion_o_404(conv_id)
        almacen.cambiar_estado(conv_id, "persona")
        almacen.mensaje(conv_id, "sistema", "Una persona del equipo tomó la conversación", reloj())
        return RedirectResponse(f"/admin/conversaciones/{conv_id}", status_code=303)

    @app.post("/admin/conversaciones/{conv_id}/agente", dependencies=[Depends(autorizado)])
    def devolver(conv_id: int):
        conversacion_o_404(conv_id)
        almacen.cerrar_derivaciones(conv_id)
        almacen.mensaje(conv_id, "sistema", "La conversación volvió al agente", reloj())
        return RedirectResponse(f"/admin/conversaciones/{conv_id}", status_code=303)

    @app.post("/admin/conversaciones/{conv_id}/responder", dependencies=[Depends(autorizado)])
    def responder(conv_id: int, texto: str = Form(..., max_length=2000)):
        conv = conversacion_o_404(conv_id)
        texto = texto.strip()
        if not texto:
            raise HTTPException(422, "El mensaje está vacío")
        if conv["canal"] == "whatsapp":
            try:
                whatsapp.enviar(Salida(conv["externo"], texto))
            except Exception as e:  # noqa: BLE001
                log.exception("No se pudo enviar la respuesta manual a %s", conv["externo"])
                raise HTTPException(502, "No se pudo enviar por WhatsApp. Probá de nuevo.") from e
        almacen.cambiar_estado(conv_id, "persona")  # mientras responde una persona, el agente no contesta
        almacen.mensaje(conv_id, "persona", texto, reloj())
        return RedirectResponse(f"/admin/conversaciones/{conv_id}", status_code=303)

    return app


def crear_app_por_defecto() -> FastAPI:
    """Punto de entrada para uvicorn (--factory)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        return crear_app()
    except (ErrorIA, ErrorConfigAdaptador, cfg.ErrorConfig) as error:
        log.error("No se pudo arrancar: %s. Revisá el .env y herramientas.yaml (PROVEEDOR_IA=falso para probar sin "
                  "clave).", error)
        raise SystemExit(1) from None
