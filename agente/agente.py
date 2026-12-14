"""El agente: recibe un mensaje, deja que la IA pida herramientas, las ejecuta con controles y responde.

"La IA propone, el backend decide":
- Solo herramientas de la lista blanca, con parámetros validados. `cliente_id` lo pone el backend.
- Las acciones que modifican (pedidos, reservas) NO se ejecutan cuando la IA las pide: se guardan como pendientes
  y el sistema le pregunta a la persona con un texto fijo. Recién con un "sí" explícito de la persona se ejecutan
  (con clave de idempotencia). Nada de lo que escriba la IA o devuelva una herramienta puede confirmar.
- Topes: rondas de IA y herramientas por mensaje, mensajes por hora, gasto por día y por conversación.
- La respuesta no puede tener números que no estén en los resultados (si la IA inventa un precio, no se manda).
- Todo queda auditado: cada llamada con sus parámetros, resultado, duración y estado; y el costo de la IA.
"""

import json
import logging
import re
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .adaptadores.base import ErrorAdaptador, NoEncontrado, Rechazado, ResultadoIncierto
from .almacen import Almacen
from .catalogo import Catalogo, ErrorParametros, rellenar_texto
from .config import Config
from .ia import ErrorIA, Llamada, Proveedor
from .verificacion import numeros_sin_respaldo, parece_inyeccion, resultado_para_ia

log = logging.getLogger("agente")

# Códigos de área argentinos de 3 dígitos (el 11 es el único de 2; el resto, de 4). Sirven para sacar el 15.
_AREAS_3 = {"220", "221", "223", "230", "236", "237", "249", "260", "261", "263", "264", "266", "280", "291", "294",
            "297", "298", "299", "336", "341", "342", "343", "345", "348", "351", "353", "358", "362", "364", "370",
            "376", "379", "380", "381", "383", "385", "387", "388"}
DERIVAR = "derivar_a_persona"
DEF_DERIVAR = {"nombre": DERIVAR,
               "descripcion": "Pasa la conversación a una persona del equipo, con un motivo corto. Usala si la persona "
                              "lo pide, tiene un reclamo o no podés resolverlo con las otras herramientas.",
               "esquema": {"type": "object", "properties": {"motivo": {"type": "string", "description": "Motivo corto"}},
                           "required": ["motivo"], "additionalProperties": False}}
BOTONES_CONFIRMAR = (("confirmar", "Sí, confirmar"), ("cancelar", "No"))
_SI = {"si", "si confirmo", "confirmo", "confirmar", "si confirmar", "dale", "ok", "okay", "de acuerdo", "si dale",
       "si por favor", "confirmado", "acepto"}
_NO = {"no", "cancelar", "cancela", "no gracias", "mejor no", "no confirmo"}
# "quiero hablar con una persona" deriva; "quiero un pedido para otra persona" no (por eso no puede haber "para"
# entre el verbo y la palabra persona).
_PIDE_PERSONA = re.compile(r"\b(hablar|comunicar\w*|pasame|pasar\w*|quiero)\b(?:(?!\bpara\b).){0,30}\b(persona|humano|"
                           r"alguien|asesor|operador|vendedor)\b|^\s*(persona|humano|asesor|operador)\s*$", re.I)
_DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_DINERO = {"total", "precio", "saldo", "monto", "importe", "deuda"}
_ESTADO_RESUMEN = {"ok": "respondió", "rechazada": "rechazada", "rechazada_por_sistema": "rechazada por el sistema",
                   "error": "error del sistema", "pendiente": "esperando confirmación", "confirmada": "confirmada",
                   "cancelada": "cancelada", "vencida": "venció", "incierta": "INCIERTA, revisar",
                   "descartada": "respuesta descartada"}

TEXTO_RESPALDO = "Ahora no puedo responder. Te paso con una persona del equipo, que te contesta por acá."
TEXTO_DERIVADO = "Te paso con una persona del equipo. Ya le dejé el resumen de tu consulta y te contesta por acá."
TEXTO_SIN_RESPALDO = ("No pude confirmar ese dato en el sistema. ¿Querés que te pase con una persona del equipo?")
TEXTO_LIMITE = "Recibimos muchos mensajes seguidos. Esperá un rato y volvé a escribir, por favor."


@dataclass(frozen=True)
class Respuesta:
    texto: str | None
    botones: tuple[tuple[str, str], ...] = ()
    derivada: bool = False


def _normal(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w\s]", " ", t).split())


def pesos(valor: Any) -> str:
    """'9700.00' -> '$ 9.700,00'."""
    try:
        d = Decimal(str(valor))
    except Exception:  # noqa: BLE001
        return str(valor)
    texto = f"{d:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"$ {texto}"


def para_mostrar(valores: Any) -> dict:
    """Fechas ISO a dd/mm/aaaa y montos a $ 1.234,50, para los textos fijos que ve la persona."""
    salida = {}
    for k, v in (valores if isinstance(valores, dict) else {}).items():
        if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            v = date.fromisoformat(v).strftime("%d/%m/%Y")
        elif k in _DINERO and isinstance(v, (str, int, float)) and re.fullmatch(r"-?\d+(\.\d+)?", str(v)):
            v = pesos(v)
        salida[k] = v
    return salida


class Agente:
    def __init__(self, config: Config, catalogo: Catalogo, ia: Proveedor, almacen: Almacen,
                 reloj: Callable[[], datetime] | None = None, avisar: Callable[[str], None] | None = None):
        self.config = config
        self.catalogo = catalogo
        self.ia = ia
        self.almacen = almacen
        self.zona = ZoneInfo(config.zona_horaria)
        self.reloj = reloj or (lambda: datetime.now(timezone.utc))
        self.avisar = avisar
        self.prompt_base = Path(config.prompt_sistema).read_text(encoding="utf-8")
        self._candados = [threading.Lock() for _ in range(64)]  # uno por conversación (id % 64), sin crecer

    # ------------------------------------------------------------------ identificación
    def hoy(self) -> date:
        return self.reloj().astimezone(self.zona).date()

    def _op_identidad(self, clave: str, parametros: dict) -> dict | None:
        ident = self.catalogo.identificacion
        if not ident.get(clave):
            return None
        try:
            fila = self.catalogo.adaptadores[ident["adaptador"]].ejecutar(ident[clave], parametros)
        except NoEncontrado:
            return None
        if isinstance(fila, list):
            # Dos clientes con el mismo teléfono (familia, empresa): no se elige uno al azar, que vería los datos
            # del otro. Queda sin identificar (en la web puede usar documento y teléfono).
            if len(fila) > 1:
                log.warning("Identificación ambigua (%s): %s clientes coinciden", clave, len(fila))
            fila = fila[0] if len(fila) == 1 else None
        return fila if isinstance(fila, dict) and fila.get("id") is not None else None

    @staticmethod
    def telefono10(telefono: str) -> str:
        """Los 10 dígitos de un celular argentino (área + número, sin 54, 9, 0 ni 15).

        '5491155550001' (WhatsApp), '11 5555-0001' y '011 15 5555-0001' dan '1155550001';
        '0351 15 555-1234' da '3515551234'. De otro país: los últimos 10 dígitos.
        """
        d = re.sub(r"\D", "", telefono or "")
        if d.startswith("00"):
            d = d[2:]
        if d.startswith("54") and len(d) >= 12:
            d = d[2:]
            if d.startswith("9") and len(d) in (11, 13):
                d = d[1:]
        d = d.removeprefix("0")
        if len(d) == 12:  # con el 15 después del código de área
            area = 2 if d.startswith("11") else 3 if d[:3] in _AREAS_3 else 4
            if d[area:area + 2] == "15":
                d = d[:area] + d[area + 2:]
        return d[-10:]

    def identificar_por_telefono(self, conversacion_id: int, telefono: str) -> bool:
        """WhatsApp: el número lo verifica Meta, así que alcanza con buscarlo en el sistema."""
        tel = self.telefono10(telefono)
        if len(tel) < 8:
            return False
        try:
            fila = self._op_identidad("por_telefono", {"telefono": tel})
        except ErrorAdaptador:
            log.exception("No se pudo identificar por teléfono")
            return False
        if fila:
            self.almacen.identificar(conversacion_id, fila["id"], str(fila.get("nombre") or ""))
        return bool(fila)

    def identificar_por_documento(self, conversacion_id: int, documento: str, telefono: str, clave_limite: str) -> str:
        """Web: documento Y teléfono tienen que coincidir. Devuelve 'ok', 'no' o 'bloqueado' (muchos intentos)."""
        with self._candados[conversacion_id % len(self._candados)]:  # no se cruza con un "sí" que llega a la vez
            return self._identificar_por_documento(conversacion_id, documento, telefono, clave_limite)

    def _identificar_por_documento(self, conversacion_id: int, documento: str, telefono: str, clave_limite: str) -> str:
        ahora = self.reloj()
        desde = ahora - timedelta(minutes=15)
        doc, tel = re.sub(r"\D", "", documento or ""), self.telefono10(telefono)
        # Límite por IP, por conversación y por documento (cambiar de IP no sirve para probar teléfonos de un DNI)
        claves = (f"ip:{clave_limite}", f"conv:{conversacion_id}", f"doc:{doc}")
        if any(self.almacen.intentos_fallidos(c, desde) >= self.config.max_intentos_identificacion for c in claves):
            return "bloqueado"
        fila = None
        if 6 <= len(doc) <= 9 and len(tel) == 10:
            try:
                fila = self._op_identidad("por_documento", {"documento": doc, "telefono": tel})
            except ErrorAdaptador:
                log.exception("No se pudo identificar por documento")
                return "error"
        if not fila:
            for c in claves:
                self.almacen.intento_fallido(c, ahora)
            return "no"
        anterior = (self.almacen.ver(conversacion_id) or {}).get("cliente_id")
        if anterior is not None and str(anterior) != str(fila["id"]):
            # Cambió de cliente: lo que quedó preparado a nombre del anterior no se puede confirmar con el nuevo.
            pendiente = self.almacen.pendiente(conversacion_id)
            if pendiente and self.almacen.tomar_pendiente(conversacion_id):
                self.almacen.actualizar_llamada(pendiente["llamada_id"], "cancelada", detalle="se identificó otro cliente")
        self.almacen.identificar(conversacion_id, fila["id"], str(fila.get("nombre") or ""))
        self.almacen.mensaje(conversacion_id, "sistema", f"Identificado como {fila.get('nombre')} (documento y teléfono)", ahora)
        return "ok"

    # ------------------------------------------------------------------ mensaje entrante
    def procesar(self, conversacion_id: int, texto: str, externo_id: str | None = None,
                 boton: str | None = None) -> Respuesta:
        """Procesa un mensaje. Los de una misma conversación van DE A UNO (si alguien manda "quiero 2 yerba" y "sí"
        seguidos, cada uno ve la respuesta del anterior); conversaciones distintas siguen en paralelo."""
        with self._candados[conversacion_id % len(self._candados)]:
            return self._procesar(conversacion_id, texto, externo_id, boton)

    def _procesar(self, conversacion_id: int, texto: str, externo_id: str | None, boton: str | None) -> Respuesta:
        ahora = self.reloj()
        texto = (texto or "").strip()[: self.config.largo_maximo_mensaje]
        marca = "sospechoso" if parece_inyeccion(texto) else None
        if marca:
            log.warning("Posible inyección de prompt en la conversación %s", conversacion_id)
        if not self.almacen.mensaje(conversacion_id, "cliente", texto or "(vacío)", ahora, externo_id, marca):
            return Respuesta(None)  # aviso repetido: ya se procesó
        conv = self.almacen.ver(conversacion_id)
        if conv["estado"] == "persona":
            return Respuesta(None)  # atiende una persona desde el panel
        if self.config.max_mensajes_hora:
            n = self.almacen.mensajes_cliente_desde(conversacion_id, ahora - timedelta(hours=1))
            if n > self.config.max_mensajes_hora:
                return self._decir(conv, TEXTO_LIMITE, ahora) if n == self.config.max_mensajes_hora + 1 else Respuesta(None)
        if not texto:
            return self._decir(conv, "No recibí texto. ¿Me escribís tu consulta?", ahora)

        pendiente = self.almacen.pendiente(conversacion_id)
        if pendiente:
            corto = _normal(texto)
            if pendiente["vence"] < ahora:
                if self.almacen.tomar_pendiente(conversacion_id):
                    self.almacen.actualizar_llamada(pendiente["llamada_id"], "vencida")
                if boton == "confirmar" or corto in _SI:
                    return self._decir(conv, "Pasó mucho tiempo y la confirmación venció, así que no hice nada. "
                                             "Si querés, lo preparamos de nuevo.", ahora)
            elif boton == "confirmar" or corto in _SI:
                return self._confirmar(conv, pendiente, ahora)
            elif boton == "cancelar" or corto in _NO:
                if self.almacen.tomar_pendiente(conversacion_id):
                    self.almacen.actualizar_llamada(pendiente["llamada_id"], "cancelada", detalle="la persona dijo que no")
                return self._decir(conv, "Listo, no hice nada. ¿Te ayudo con otra cosa?", ahora)
            else:  # cambió de tema: la acción pendiente se descarta
                if self.almacen.tomar_pendiente(conversacion_id):
                    self.almacen.actualizar_llamada(pendiente["llamada_id"], "cancelada", detalle="la persona cambió de tema")

        if _PIDE_PERSONA.search(texto) or boton == "persona":
            return self._derivar(conv, "La persona pidió hablar con alguien del equipo", ahora)
        if self._gasto_excedido(conv, ahora):
            log.warning("Tope de gasto de IA alcanzado (conversación %s)", conversacion_id)
            return self._derivar(conv, "Se alcanzó el tope de gasto de IA", ahora, TEXTO_RESPALDO)
        return self._turno(conv, ahora)

    # ------------------------------------------------------------------ bucle con la IA
    def _turno(self, conv: dict, ahora: datetime) -> Respuesta:
        sistema = self._sistema(conv, ahora)
        historial = self._historial(conv["id"])
        # Respaldo de números: el prompt, lo que escribió el cliente y lo que ya se le respondió (las respuestas
        # anteriores pasaron este mismo control o las escribió una persona del equipo), más los resultados de hoy.
        evidencias = [sistema] + [m["content"] for m in historial if m["role"] in ("user", "assistant")]
        definiciones = self.catalogo.definiciones() + [DEF_DERIVAR]
        usadas = 0
        for _ in range(self.config.max_rondas_ia):
            if self._gasto_excedido(self.almacen.ver(conv["id"]), ahora):
                return self._derivar(conv, "Se alcanzó el tope de gasto de IA", ahora, TEXTO_RESPALDO)
            try:
                r = self.ia.responder(sistema, historial, definiciones, self.config.max_tokens_respuesta)
            except ErrorIA as e:
                log.error("La IA no respondió (conversación %s): %s", conv["id"], e)
                return self._derivar(conv, "La IA no respondió", ahora, TEXTO_RESPALDO)
            self._registrar_uso(conv["id"], r.tokens_entrada, r.tokens_salida, ahora)
            if not r.llamadas:
                return self._responder_texto(conv, r.texto, evidencias, ahora)

            historial.append({"role": "assistant", "content": r.texto,
                              "llamadas": [{"id": ll.id, "nombre": ll.nombre, "argumentos": ll.argumentos}
                                           for ll in r.llamadas]})
            resultados, confirmar = [], None
            for ll in r.llamadas:
                if ll.nombre == DERIVAR:
                    motivo = str((ll.argumentos or {}).get("motivo") or "La IA pidió derivar")[:200]
                    self.almacen.llamada(conv["id"], DERIVAR, ll.argumentos or {}, None, "ok", None, 0, ahora)
                    return self._derivar(conv, motivo, ahora)
                usadas += 1
                if usadas > self.config.max_herramientas_turno:
                    self.almacen.llamada(conv["id"], ll.nombre, ll.argumentos, None, "rechazada",
                                         "tope de herramientas por mensaje", None, ahora)
                    contenido, es_error, texto_conf = resultado_para_ia(False, mensaje="Límite de consultas para "
                                                                        "este mensaje. Respondé con lo que tenés."), True, None
                elif confirmar and (h := self.catalogo.herramientas.get(ll.nombre)) and h.modifica:
                    self.almacen.llamada(conv["id"], ll.nombre, ll.argumentos, None, "rechazada",
                                         "una acción por vez", None, ahora)
                    contenido, es_error, texto_conf = resultado_para_ia(False, mensaje="Solo se puede preparar "
                                                                        "una acción por vez."), True, None
                else:
                    contenido, es_error, texto_conf = self._ejecutar(conv, ll, ahora)
                confirmar = confirmar or texto_conf
                evidencias.append(contenido)
                resultados.append({"id": ll.id, "contenido": contenido, "es_error": es_error})
            if confirmar:
                return self._decir(conv, f"{confirmar}. ¿Lo confirmás? Respondé SÍ para confirmar o NO para cancelar.",
                                   ahora, BOTONES_CONFIRMAR)
            historial.append({"role": "herramienta", "resultados": resultados})
        return self._derivar(conv, "La IA no llegó a una respuesta (demasiadas consultas)", ahora, TEXTO_RESPALDO)

    def _responder_texto(self, conv: dict, texto: str, evidencias: list[str], ahora: datetime) -> Respuesta:
        if not texto:
            return self._derivar(conv, "La IA devolvió una respuesta vacía", ahora, TEXTO_RESPALDO)
        faltan = numeros_sin_respaldo(texto, evidencias)
        if faltan:
            log.warning("Respuesta descartada en la conversación %s: números sin respaldo %s", conv["id"], faltan)
            self.almacen.llamada(conv["id"], "control_de_respuesta", {"respuesta_de_la_ia": texto}, None, "descartada",
                                 f"números que no salen de ninguna herramienta: {', '.join(faltan[:5])}", None, ahora)
            return self._decir(conv, TEXTO_SIN_RESPALDO, ahora)
        return self._decir(conv, texto, ahora)

    # ------------------------------------------------------------------ herramientas
    def _vista_previa(self, h, llamar: dict) -> dict | None:
        """Consulta (solo lectura) lo que la persona va a confirmar. None si no existe."""
        otra = self.catalogo.herramientas[h.vista_previa[0]]
        mapeo = dict(h.vista_previa[1])
        parametros = {destino: llamar.get(origen) for destino, origen in mapeo.items()}
        if otra.requiere_cliente:
            parametros["cliente_id"] = llamar.get("cliente_id")
        try:
            datos = self.catalogo.adaptadores[otra.adaptador].ejecutar(otra.operacion, parametros)
        except NoEncontrado:
            return None
        filas = datos if isinstance(datos, list) else [datos] if isinstance(datos, dict) else []
        # Si la consulta devuelve varias filas (búsqueda), se toma la que coincide exacto con el valor pedido.
        for fila in filas:
            if isinstance(fila, dict) and any(str(fila.get(origen, "")).upper() == str(llamar.get(origen, "")).upper()
                                              for origen in mapeo.values()):
                return fila
        return None

    def _ejecutar(self, conv: dict, ll: Llamada, ahora: datetime) -> tuple[str, bool, str | None]:
        """Valida y ejecuta una llamada. Devuelve (resultado para la IA, es_error, texto de confirmación o None)."""
        cid = conv["id"]
        h = self.catalogo.herramientas.get(ll.nombre)
        if h is None:
            self.almacen.llamada(cid, ll.nombre[:64], ll.argumentos, None, "rechazada", "herramienta no permitida", None, ahora)
            return resultado_para_ia(False, mensaje="Esa herramienta no existe."), True, None
        if ll.error_formato:
            self.almacen.llamada(cid, h.nombre, ll.argumentos, None, "rechazada", ll.error_formato, None, ahora)
            return resultado_para_ia(False, mensaje="Parámetros mal formados: mandá un objeto JSON válido."), True, None
        try:
            params = h.validar(ll.argumentos, self.hoy())
        except ErrorParametros as e:
            self.almacen.llamada(cid, h.nombre, ll.argumentos, None, "rechazada", str(e), None, ahora)
            return resultado_para_ia(False, mensaje=f"Parámetro inválido: {e}"), True, None
        if h.requiere_cliente and not conv.get("cliente_id"):
            self.almacen.llamada(cid, h.nombre, params, None, "rechazada", "persona sin identificar", None, ahora)
            como = ("tocando 'Identificarme' arriba del chat (documento y teléfono)" if conv["canal"] == "web" else
                    "pero su número de WhatsApp no está registrado: ofrecé pasarla con una persona")
            return resultado_para_ia(False, mensaje=f"La persona no está identificada. Para esto tiene que "
                                                    f"identificarse {como}."), True, None
        llamar = dict(params)
        if h.requiere_cliente:
            cid_sistema = conv["cliente_id"]
            llamar["cliente_id"] = int(cid_sistema) if str(cid_sistema).isdigit() else cid_sistema

        if h.modifica:  # no se ejecuta: se prepara y se pide confirmación a la persona
            valores = dict(params)
            if h.vista_previa:
                previa = self._vista_previa(h, llamar)
                if previa is None:
                    self.almacen.llamada(cid, h.nombre, params, None, "rechazada", "no existe (vista previa)", None, ahora)
                    return resultado_para_ia(False, mensaje="No existe en el sistema (revisá el código con la consulta "
                                                            "correspondiente). No se preparó nada."), True, None
                valores = {**previa, **params}
                if "precio" in previa and "cantidad" in params:
                    try:
                        valores["total"] = str(Decimal(str(previa["precio"])) * int(params["cantidad"]))
                    except Exception:  # noqa: BLE001 - sin total si el precio no es un número
                        pass
            texto = rellenar_texto(h.confirmacion, para_mostrar(valores))
            lid = self.almacen.llamada(cid, h.nombre, params, None, "pendiente", "esperando confirmación", None, ahora)
            self.almacen.guardar_pendiente(cid, h.nombre, params, uuid.uuid4().hex, texto,
                                           ahora + timedelta(minutes=self.config.minutos_confirmacion), lid)
            return (resultado_para_ia(True, mensaje="Preparado. El sistema le pide confirmación a la persona; "
                                                    "todavía NO está hecho."), False, texto)

        adaptador = self.catalogo.adaptadores[h.adaptador]
        inicio = time.perf_counter()
        try:
            datos = adaptador.ejecutar(h.operacion, llamar)
        except NoEncontrado:
            self._auditar(cid, h.nombre, params, None, "ok", "no encontrado", inicio, ahora)
            return resultado_para_ia(True, mensaje="No se encontró en el sistema."), False, None
        except Rechazado as e:
            self._auditar(cid, h.nombre, params, None, "rechazada_por_sistema", str(e), inicio, ahora)
            return resultado_para_ia(False, mensaje=f"El sistema lo rechazó: {e}"), True, None
        except ErrorAdaptador as e:
            log.error("Herramienta %s falló: %s", h.nombre, e)
            self._auditar(cid, h.nombre, params, None, "error", str(e)[:300], inicio, ahora)
            return resultado_para_ia(False, mensaje="El sistema no respondió. Decile que no pudiste consultarlo y "
                                                    "ofrecé pasarla con una persona."), True, None
        self._auditar(cid, h.nombre, params, datos, "ok", None, inicio, ahora)
        return resultado_para_ia(True, datos), False, None

    def _auditar(self, cid, nombre, params, datos, estado, detalle, inicio, ahora) -> None:
        self.almacen.llamada(cid, nombre, params, datos, estado, detalle, int((time.perf_counter() - inicio) * 1000), ahora)

    def _confirmar(self, conv: dict, pendiente: dict, ahora: datetime) -> Respuesta:
        cid = conv["id"]
        if not self.almacen.tomar_pendiente(cid):
            return Respuesta(None)  # otro "sí" ya la tomó
        h = self.catalogo.herramientas.get(pendiente["herramienta"])
        if h is None or not conv.get("cliente_id"):
            return self._decir(conv, "No pude hacerlo. Te paso con una persona.", ahora)
        llamar = dict(pendiente["parametros"])
        llamar["cliente_id"] = int(conv["cliente_id"]) if str(conv["cliente_id"]).isdigit() else conv["cliente_id"]
        lid = pendiente["llamada_id"]
        inicio = time.perf_counter()
        try:
            datos = self.catalogo.adaptadores[h.adaptador].ejecutar(h.operacion, llamar, pendiente["clave"])
        except Rechazado as e:
            self.almacen.actualizar_llamada(lid, "rechazada_por_sistema", detalle=str(e), ms=self._ms(inicio))
            return self._decir(conv, f"No se pudo hacer: {e}. ¿Querés probar con otra opción?", ahora)
        except ResultadoIncierto as e:
            # Lo irreversible no se pierde: pudo haberse hecho del otro lado. Se marca y lo revisa una persona.
            log.error("Resultado INCIERTO en la conversación %s: %s", cid, e)
            self.almacen.actualizar_llamada(lid, "incierta", detalle=f"{e} (clave {pendiente['clave']})", ms=self._ms(inicio))
            self._derivar(conv, f"Revisar en el sistema si se hizo: {pendiente['texto']} (clave {pendiente['clave']})",
                          ahora, mensaje=False)
            return self._decir(conv, "El sistema tardó en contestar y no tengo la confirmación. No lo pidas de nuevo: "
                                     "una persona del equipo revisa si quedó hecho y te avisa por acá.", ahora)
        except ErrorAdaptador as e:
            log.error("No se pudo ejecutar %s: %s", h.nombre, e)
            self.almacen.actualizar_llamada(lid, "error", detalle=str(e)[:300], ms=self._ms(inicio))
            return self._decir(conv, "El sistema no respondió y no se hizo nada. Probá en un rato o pedí hablar con "
                                     "una persona.", ahora)
        try:
            self.almacen.actualizar_llamada(lid, "confirmada", resultado=datos, detalle="",
                                            ms=self._ms(inicio))
        except Exception:  # noqa: BLE001 - el sistema YA lo hizo: aunque falle la auditoría, se informa el éxito
            log.critical("La acción se hizo pero no se pudo guardar la auditoría: %s %s -> %s",
                         h.nombre, pendiente["parametros"], json.dumps(datos, default=str))
        valores = {**pendiente["parametros"], **(datos if isinstance(datos, dict) else {})}
        texto = (rellenar_texto(h.respuesta_ok, para_mostrar(valores)) if h.respuesta_ok
                 else f"Listo, quedó hecho: {pendiente['texto']}.")
        return self._decir(conv, texto, ahora)

    @staticmethod
    def _ms(inicio: float) -> int:
        return int((time.perf_counter() - inicio) * 1000)

    # ------------------------------------------------------------------ derivación a una persona
    def resumen(self, conversacion_id: int) -> str:
        conv = self.almacen.ver(conversacion_id)
        quien = (f"{conv['cliente_nombre']} (cliente {conv['cliente_id']})" if conv.get("cliente_id")
                 else "sin identificar")
        canal = f"WhatsApp +{conv['externo']}" if conv["canal"] == "whatsapp" else "chat web"
        lineas = [f"Canal: {canal}. Persona: {quien}."]
        pedidos = [m["texto"] for m in self.almacen.mensajes(conversacion_id, 6) if m["rol"] == "cliente"]
        if pedidos:
            lineas.append("Últimos mensajes: " + " | ".join(t[:120] for t in pedidos[-3:]))
        consultas = [f"{ll['herramienta'].replace('_', ' ')} ({_ESTADO_RESUMEN.get(ll['estado'], ll['estado'])})"
                     for ll in self.almacen.llamadas(conversacion_id)[-5:]]
        if consultas:
            lineas.append("Consultas al sistema: " + ", ".join(consultas))
        return "\n".join(lineas)

    def _derivar(self, conv: dict, motivo: str, ahora: datetime, texto: str = TEXTO_DERIVADO,
                 mensaje: bool = True) -> Respuesta:
        resumen = self.resumen(conv["id"])
        self.almacen.derivar(conv["id"], motivo, resumen, ahora)
        self.almacen.mensaje(conv["id"], "sistema", f"Derivada a una persona: {motivo}", ahora)
        if self.avisar:
            try:
                self.avisar(f"Conversación para atender ({motivo}).\n{resumen}")
            except Exception:  # noqa: BLE001 - un aviso que falla no corta la respuesta al cliente
                log.exception("No se pudo avisar al dueño")
        if not mensaje:
            return Respuesta(None, derivada=True)
        self.almacen.mensaje(conv["id"], "agente", texto, ahora)
        return Respuesta(texto, derivada=True)

    # ------------------------------------------------------------------ auxiliares
    def _decir(self, conv: dict, texto: str, ahora: datetime, botones=()) -> Respuesta:
        self.almacen.mensaje(conv["id"], "agente", texto, ahora)
        return Respuesta(texto, tuple(botones))

    def _sistema(self, conv: dict, ahora: datetime) -> str:
        local = ahora.astimezone(self.zona)
        if conv.get("cliente_id"):
            cliente = f"La persona está identificada en el sistema como {conv['cliente_nombre']}."
        elif conv["canal"] == "web":
            cliente = ("La persona NO está identificada. Puede consultar stock, precios y turnos libres. Para pedidos, "
                       "saldo o reservas tiene que tocar 'Identificarme' (documento y teléfono).")
        else:
            cliente = ("La persona NO está identificada (su número no está registrado). Puede consultar stock, precios "
                       "y turnos libres. Para pedidos, saldo o reservas, ofrecé pasarla con una persona.")
        return (self.prompt_base.replace("{negocio}", self.config.nombre_negocio)
                .replace("{hoy}", local.strftime("%d/%m/%Y") + f" ({local.date().isoformat()})")
                .replace("{dia_semana}", _DIAS[local.weekday()])
                .replace("{canal}", "WhatsApp" if conv["canal"] == "whatsapp" else "chat de la web")
                .replace("{cliente}", cliente))

    def _historial(self, conversacion_id: int) -> list[dict]:
        salida: list[dict] = []
        for m in self.almacen.mensajes(conversacion_id, self.config.historial_mensajes):
            if m["rol"] == "cliente":
                rol, texto = "user", m["texto"]
            elif m["rol"] in ("agente", "persona"):
                rol, texto = "assistant", m["texto"] if m["rol"] == "agente" else f"(Respondió una persona) {m['texto']}"
            else:
                continue
            if salida and salida[-1]["role"] == rol:
                salida[-1]["content"] += "\n" + texto
            else:
                salida.append({"role": rol, "content": texto})
        while salida and salida[0]["role"] != "user":
            salida.pop(0)
        return salida

    def _registrar_uso(self, conversacion_id: int, entrada: int, salida: int, ahora: datetime) -> None:
        micro = int(Decimal(entrada) * Decimal(str(self.config.precio_entrada_mtok))
                    + Decimal(salida) * Decimal(str(self.config.precio_salida_mtok)))
        self.almacen.uso(conversacion_id, self.ia.nombre, getattr(self.ia, "modelo", ""), entrada, salida, micro, ahora)

    def _gasto_excedido(self, conv: dict, ahora: datetime) -> bool:
        inicio_dia = ahora.astimezone(self.zona).replace(hour=0, minute=0, second=0, microsecond=0)
        tope_dia = int(Decimal(str(self.config.tope_costo_dia_usd)) * 1_000_000)
        tope_conv = int(Decimal(str(self.config.tope_costo_conversacion_usd)) * 1_000_000)
        if tope_dia and self.almacen.gasto_desde(inicio_dia) >= tope_dia:
            return True
        return bool(tope_conv and conv["micro_usd"] >= tope_conv)
