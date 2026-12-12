"""Configuración: todo sale del .env (ver .env.example). Nada de claves en el código."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
# Herramientas del sistema SIMULADO (demo, simulador y pruebas). El herramientas.yaml de la raíz es el del cliente:
# si el demo usara ese, al adaptarlo correría contra la base simulada y fallaría ("no such table").
HERRAMIENTAS_DEMO = RAIZ / "ejemplos" / "herramientas_demo.yaml"


class ErrorConfig(ValueError):
    """Falta o está mal un valor del .env."""


def _texto(nombre: str, defecto: str = "") -> str:
    return os.environ.get(nombre, defecto).strip()


def _entero(nombre: str, defecto: int, minimo: int = 0) -> int:
    valor = _texto(nombre, str(defecto))
    try:
        numero = int(valor)
    except ValueError:
        raise ErrorConfig(f"{nombre} tiene que ser un número entero (vale '{valor}')") from None
    if numero < minimo:
        raise ErrorConfig(f"{nombre} tiene que ser >= {minimo}")
    return numero


def _decimal(nombre: str, defecto: str) -> float:
    valor = _texto(nombre, defecto).replace(",", ".")
    try:
        numero = float(valor)
    except ValueError:
        raise ErrorConfig(f"{nombre} tiene que ser un número (vale '{valor}')") from None
    if numero < 0:
        raise ErrorConfig(f"{nombre} no puede ser negativo")
    return numero


def _ruta(nombre: str, defecto: str) -> Path:
    p = Path(_texto(nombre, defecto) or defecto)
    return p if p.is_absolute() else RAIZ / p


@dataclass(frozen=True)
class Config:
    # IA
    proveedor_ia: str = "falso"
    anthropic_api_key: str = ""
    anthropic_modelo: str = "claude-haiku-5-5"
    anthropic_url: str = "https://api.anthropic.com"
    openai_api_key: str = ""
    openai_modelo: str = "gpt-6-luna"
    openai_url: str = "https://api.openai.com"
    openai_reasoning_effort: str = "none"
    timeout_ia: float = 25
    max_tokens_respuesta: int = 400
    # Precio del modelo en USD por millón de tokens (para estimar el costo y frenar el gasto)
    precio_entrada_mtok: float = 0.10
    precio_salida_mtok: float = 0.50
    tope_costo_dia_usd: float = 5.0
    tope_costo_conversacion_usd: float = 0.20
    # Agente
    herramientas: Path = RAIZ / "herramientas.yaml"
    prompt_sistema: Path = RAIZ / "prompt_sistema.md"
    nombre_negocio: str = "el negocio"
    max_rondas_ia: int = 4
    max_herramientas_turno: int = 6
    max_mensajes_hora: int = 30
    largo_maximo_mensaje: int = 1000
    historial_mensajes: int = 12
    minutos_confirmacion: int = 10
    zona_horaria: str = "America/Argentina/Buenos_Aires"
    # Datos propios (conversaciones, auditoría)
    base_datos: Path = RAIZ / "datos" / "agente.db"
    # WhatsApp (Cloud API de Meta)
    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_api_version: str = "v27.0"
    dueno_telefono: str = ""
    # Panel y widget
    admin_clave: str = ""
    widget_activo: bool = True
    max_intentos_identificacion: int = 5
    # Sitios que pueden mostrar el chat dentro de un iframe (CSP frame-ancestors), separados por espacio
    widget_origenes: str = "'self'"
    # Proxies delante del servidor (Render, Railway, Fly, nginx: 1). Con 0 se ignora X-Forwarded-For
    proxies_delante: int = 0

    @property
    def whatsapp_configurado(self) -> bool:
        return bool(self.whatsapp_token and self.whatsapp_phone_number_id)


def cargar(archivo_env: Path | None = None) -> Config:
    """Lee el .env (si existe) y arma la configuración. Las variables del sistema tienen prioridad."""
    load_dotenv(archivo_env or RAIZ / ".env", override=False)
    proveedor = _texto("PROVEEDOR_IA", "falso").lower()
    if proveedor not in ("anthropic", "openai", "falso"):
        raise ErrorConfig("PROVEEDOR_IA tiene que ser anthropic, openai o falso")
    return Config(
        proveedor_ia=proveedor,
        anthropic_api_key=_texto("ANTHROPIC_API_KEY"),
        anthropic_modelo=_texto("ANTHROPIC_MODELO", "claude-haiku-5-5"),
        anthropic_url=_texto("ANTHROPIC_URL", "https://api.anthropic.com"),
        openai_api_key=_texto("OPENAI_API_KEY"),
        openai_modelo=_texto("OPENAI_MODELO", "gpt-6-luna"),
        openai_url=_texto("OPENAI_URL", "https://api.openai.com"),
        openai_reasoning_effort=_texto("OPENAI_REASONING_EFFORT", "none"),
        timeout_ia=_entero("TIMEOUT_IA", 25, 1),
        max_tokens_respuesta=_entero("MAX_TOKENS_RESPUESTA", 400, 50),
        precio_entrada_mtok=_decimal("PRECIO_ENTRADA_USD_MTOK", "0.10"),
        precio_salida_mtok=_decimal("PRECIO_SALIDA_USD_MTOK", "0.50"),
        tope_costo_dia_usd=_decimal("TOPE_COSTO_DIA_USD", "5"),
        tope_costo_conversacion_usd=_decimal("TOPE_COSTO_CONVERSACION_USD", "0.20"),
        herramientas=_ruta("HERRAMIENTAS", "herramientas.yaml"),
        prompt_sistema=_ruta("PROMPT_SISTEMA", "prompt_sistema.md"),
        nombre_negocio=_texto("NOMBRE_NEGOCIO", "el negocio") or "el negocio",
        max_rondas_ia=_entero("MAX_RONDAS_IA", 4, 1),
        max_herramientas_turno=_entero("MAX_HERRAMIENTAS_TURNO", 6, 1),
        max_mensajes_hora=_entero("MAX_MENSAJES_HORA", 30),
        largo_maximo_mensaje=_entero("LARGO_MAXIMO_MENSAJE", 1000, 20),
        historial_mensajes=_entero("HISTORIAL_MENSAJES", 12, 1),
        minutos_confirmacion=_entero("MINUTOS_CONFIRMACION", 10, 1),
        zona_horaria=_texto("ZONA_HORARIA", "America/Argentina/Buenos_Aires"),
        base_datos=_ruta("BASE_DATOS", "datos/agente.db"),
        whatsapp_token=_texto("WHATSAPP_TOKEN"),
        whatsapp_phone_number_id=_texto("WHATSAPP_PHONE_NUMBER_ID"),
        whatsapp_verify_token=_texto("WHATSAPP_VERIFY_TOKEN"),
        whatsapp_app_secret=_texto("WHATSAPP_APP_SECRET"),
        whatsapp_api_version=_texto("WHATSAPP_API_VERSION", "v27.0"),
        dueno_telefono=_texto("DUENO_TELEFONO").lstrip("+"),
        admin_clave=_texto("ADMIN_CLAVE"),
        widget_activo=_texto("WIDGET_ACTIVO", "1") == "1",
        max_intentos_identificacion=_entero("MAX_INTENTOS_IDENTIFICACION", 5, 1),
        widget_origenes=_texto("WIDGET_ORIGENES", "self") or "self",
        proxies_delante=_entero("PROXIES_DELANTE", 0),
    )
