"""Piezas comunes de las pruebas: reloj fijo, configuración temporal, sistema simulado e IA con guion.

Ninguna prueba usa internet ni claves: la IA es falsa (o con guion) y el sistema del cliente es el simulado.
"""

import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from agente.agente import Agente  # noqa: E402
from agente.almacen import Almacen  # noqa: E402
from agente.catalogo import cargar_catalogo  # noqa: E402
from agente.config import HERRAMIENTAS_DEMO, Config  # noqa: E402
from agente.ia import Llamada, ProveedorFalso, RespuestaIA  # noqa: E402

INICIO = datetime(2026, 11, 28, 15, 0, tzinfo=timezone.utc)  # sábado 28/11/2026, 12:00 en Argentina
HOY = INICIO.date()
# Valores de prueba (no son secretos reales)
SECRETO_APP_PRUEBA = "secreto-app"
VERIFICACION_PRUEBA = "verificar"


class Reloj:
    def __init__(self, ahora: datetime = INICIO):
        self.ahora = ahora

    def __call__(self) -> datetime:
        return self.ahora

    def avanzar(self, **kw) -> None:
        self.ahora += timedelta(**kw)


class ProveedorGuion:
    """IA de prueba que devuelve respuestas fijas, en orden. Sirve para simular una IA 'engañada' (inyección)."""

    nombre = "guion"
    modelo = "guion"

    def __init__(self, *respuestas):
        self.respuestas = list(respuestas)
        self.pedidos: list[dict] = []

    def responder(self, sistema, mensajes, herramientas, max_tokens):
        self.pedidos.append({"sistema": sistema, "mensajes": [dict(m) for m in mensajes], "herramientas": herramientas})
        if not self.respuestas:
            return RespuestaIA("Listo.", (), 10, 5)
        r = self.respuestas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def llamar(nombre: str, argumentos=None, id_: str = "t1") -> RespuestaIA:
    return RespuestaIA("", (Llamada(id_, nombre, argumentos if argumentos is not None else {}),), 100, 20, "tool_use")


def texto(t: str) -> RespuestaIA:
    return RespuestaIA(t, (), 100, 20, "end_turn")


@pytest.fixture
def config(tmp_path) -> Config:
    return replace(Config(), base_datos=tmp_path / "agente.db", admin_clave="clave-de-prueba",
                   herramientas=HERRAMIENTAS_DEMO, prompt_sistema=RAIZ / "prompt_sistema.md",
                   nombre_negocio="Almacén Demo", whatsapp_app_secret=SECRETO_APP_PRUEBA, whatsapp_verify_token=VERIFICACION_PRUEBA,
                   dueno_telefono="5491199999999")


@pytest.fixture
def reloj() -> Reloj:
    return Reloj()


@pytest.fixture
def catalogo(tmp_path):
    return cargar_catalogo(HERRAMIENTAS_DEMO, HOY, tmp_path, entorno={})


@pytest.fixture
def armar(config, catalogo, reloj, tmp_path):
    """armar(ia=None, **cambios_config) -> (agente, avisos). Por defecto, la IA falsa."""
    def _armar(ia=None, **cambios):
        avisos: list[str] = []
        cfg = replace(config, **cambios)
        agente = Agente(cfg, catalogo, ia or ProveedorFalso(hoy=lambda: reloj().date()), Almacen(cfg.base_datos),
                        reloj, avisos.append)
        return agente, avisos
    return _armar


def conversacion(agente, canal="whatsapp", externo="5491155550001", identificar=True) -> int:
    conv = agente.almacen.conversacion(canal, externo, agente.reloj())
    if identificar and canal == "whatsapp":
        agente.identificar_por_telefono(conv["id"], externo)
    return conv["id"]
