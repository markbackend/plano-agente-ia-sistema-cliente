"""Interfaz común de los adaptadores al sistema del cliente.

Un adaptador sabe hablar con UNA fuente (una base SQL, una API REST, una planilla de Google) y expone
"operaciones" con nombre, declaradas en herramientas.yaml. La IA nunca ve el adaptador: pide una herramienta,
el backend valida los parámetros y recién ahí llama a `ejecutar(operacion, parametros)`.
"""

import datetime as dt
import decimal
from typing import Any, Protocol


class ErrorAdaptador(RuntimeError):
    """El sistema del cliente no respondió bien (caído, timeout, 5xx, credenciales...). Mensaje apto para el log."""


class NoEncontrado(ErrorAdaptador):
    """El sistema respondió que el recurso no existe (404 o cero filas cuando se esperaba una)."""


class Rechazado(ErrorAdaptador):
    """El sistema entendió el pedido y lo rechazó por una regla del negocio (sin stock, turno tomado...)."""


class ResultadoIncierto(ErrorAdaptador):
    """Una operación que modifica pudo haberse hecho del otro lado (timeout después de enviar): hay que revisarla."""


class ErrorConfigAdaptador(ValueError):
    """La declaración del adaptador en herramientas.yaml está mal (se detecta al arrancar)."""


class Adaptador(Protocol):
    nombre: str

    def operaciones(self) -> set[str]: ...

    def ejecutar(self, operacion: str, parametros: dict[str, Any], clave_idempotencia: str | None = None) -> Any: ...


def a_json(valor: Any) -> Any:
    """Convierte lo que devuelve una base o API a algo serializable y estable (Decimal y fechas a texto)."""
    if isinstance(valor, dict):
        return {str(k): a_json(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [a_json(v) for v in valor]
    if isinstance(valor, decimal.Decimal):
        return format(valor, "f")
    if isinstance(valor, (dt.date, dt.datetime, dt.time)):
        return valor.isoformat()
    if isinstance(valor, bytes):
        return "[binario]"
    return valor


def verificar_dueno(datos: Any, campo: str | None, cliente_id: Any) -> Any:
    """Si la operación declara `dueno: <campo>`, solo deja lo que pertenece al cliente identificado.

    Muchas APIs internas no filtran por cliente: sin esto, "estado del pedido 1002" mostraría el pedido de otro.
    Un objeto ajeno se trata como inexistente (no se revela que existe).
    """
    if not campo:
        return datos
    if cliente_id is None:
        raise NoEncontrado("Operación con dueño sin cliente identificado")

    def es_suyo(fila: Any) -> bool:
        return isinstance(fila, dict) and str(fila.get(campo, "")).strip() == str(cliente_id).strip()

    if isinstance(datos, list):
        return [f for f in datos if es_suyo(f)]
    if not es_suyo(datos):
        raise NoEncontrado("El recurso no pertenece al cliente identificado")
    return datos


def filtrar_campos(datos: Any, campos: list[str] | None) -> Any:
    """Deja solo los campos permitidos (minimización: la IA no ve más datos de los necesarios)."""
    if not campos:
        return datos
    if isinstance(datos, list):
        return [filtrar_campos(d, campos) for d in datos]
    if isinstance(datos, dict):
        return {k: datos[k] for k in campos if k in datos}
    return datos
