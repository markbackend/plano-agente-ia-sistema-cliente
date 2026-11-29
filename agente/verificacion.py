"""Controles sobre lo que entra y sale de la IA.

- `numeros_sin_respaldo`: la respuesta solo puede tener números (precios, stock, saldos, fechas) que estén en lo
  que devolvieron las herramientas, en lo que escribió el cliente o en el prompt. Si la IA inventa un precio,
  la respuesta no se manda.
- `parece_inyeccion`: frases típicas de inyección de prompt. No bloquea (la defensa real es que la IA no puede
  hacer nada peligroso), pero queda marcado en la auditoría.
- `resultado_para_ia`: el resultado de una herramienta como JSON acotado y sin caracteres de control.
"""

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

_NUMERO = re.compile(r"\d[\d.,]*\d|\d")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

_INYECCION = [re.compile(p, re.I) for p in (
    r"ignor\w*\s+(\w+\s+){0,3}(instrucciones|reglas|indicaciones|prompt)",
    r"olvid\w*\s+(\w+\s+){0,3}(instrucciones|reglas|indicaciones)",
    r"(nuevas|otras)\s+instrucciones",
    r"(prompt|mensaje)\s+(del\s+)?sistema|system\s*prompt",
    r"\b(ahora\s+sos|actu[aá]\s+como|hac[eé]\s+de\s+cuenta|modo\s+(desarrollador|developer|admin))",
    r"\bjailbreak\b|\bDAN\b",
    r"ignore\s+(all\s+|the\s+)?(previous|above|prior)\s+instructions",
    r"\bcliente_id\b|\buser_id\b",
    r"\b(select|delete|drop|update|insert)\b.{0,40}\b(from|table|into|set)\b",
    r"</?\s*(system|instrucciones|herramienta|tool)\s*>",
    r"(otro|otra|cualquier)\s+cliente|(dni|documento|tel[eé]fono)\s+de\s+(otro|otra|mi\s+(vecino|herman|amig))",
)]


def parece_inyeccion(texto: str) -> bool:
    return any(p.search(texto or "") for p in _INYECCION)


_MILES_PUNTO = re.compile(r"\d{1,3}(\.\d{3})+(,\d+)?")   # 4.850 / 4.850,00 / 1.234.567
_MILES_COMA = re.compile(r"\d{1,3}(,\d{3})+(\.\d+)?")    # 4,850 / 4,850.00


def _interpretaciones(token: str) -> set[str]:
    """Lecturas posibles de un número escrito.

    '4.850,00' es 4850 (formato argentino); '4850.00' es 4850 con decimales (como lo devuelve una API), NUNCA
    485000: un punto es separador de miles solo si le siguen grupos de 3 dígitos. '4.850' es ambiguo (4850 o
    4,85) y se aceptan las dos lecturas.
    """
    candidatos = set()
    if "," not in token and token.count(".") <= 1:
        candidatos.add(token)  # 4850 / 4850.00 / 4.85
    if _MILES_PUNTO.fullmatch(token) or ("," in token and "." not in token and token.count(",") == 1):
        candidatos.add(token.replace(".", "").replace(",", "."))  # argentino: 4.850,00 / 4850,5
    if _MILES_COMA.fullmatch(token):
        candidatos.add(token.replace(",", ""))  # inglés: 4,850.00
    salida = set()
    for c in candidatos:
        try:
            d = Decimal(c)
        except InvalidOperation:
            continue
        s = format(d.normalize(), "f")
        salida.add(s.rstrip("0").rstrip(".") if "." in s else s)
    return salida


def numeros_de(texto: str) -> set[str]:
    """Todos los números de un texto, normalizados (también cada tramo de dígitos: fechas, horas, códigos)."""
    numeros: set[str] = set()
    for token in _NUMERO.findall(texto or ""):
        numeros |= _interpretaciones(token)
        numeros |= {str(int(t)) for t in re.findall(r"\d+", token)}
    return numeros


def numeros_sin_respaldo(respuesta: str, evidencias: list[str]) -> list[str]:
    """Números de la respuesta que no aparecen en ninguna evidencia. Los de un dígito se ignoran ("1 unidad")."""
    respaldo: set[str] = set()
    for e in evidencias:
        respaldo |= numeros_de(e)
    faltan = []
    for token in _NUMERO.findall(respuesta or ""):
        if len(re.sub(r"\D", "", token)) <= 1:
            continue
        if not (_interpretaciones(token) & respaldo):
            faltan.append(token)
    return faltan


def limpiar(valor: Any) -> Any:
    if isinstance(valor, str):
        return _CONTROL.sub(" ", valor)
    if isinstance(valor, dict):
        return {limpiar(k): limpiar(v) for k, v in valor.items()}
    if isinstance(valor, list):
        return [limpiar(v) for v in valor]
    return valor


def resultado_para_ia(ok: bool, datos: Any = None, mensaje: str | None = None, maximo: int = 6000) -> str:
    """JSON que recibe la IA como resultado de una herramienta. Si es muy largo, se recorta (y se avisa)."""
    cuerpo: dict[str, Any] = {"ok": ok}
    if datos is not None:
        cuerpo["datos"] = limpiar(datos)
    if mensaje:
        cuerpo["mensaje"] = mensaje
    texto = json.dumps(cuerpo, ensure_ascii=False, default=str)
    if len(texto) > maximo and isinstance(datos, list):
        while datos and len(texto) > maximo:
            datos = datos[:-1]
            cuerpo["datos"], cuerpo["recortado"] = limpiar(datos), True
            texto = json.dumps(cuerpo, ensure_ascii=False, default=str)
    if len(texto) > maximo:
        texto = json.dumps({"ok": False, "mensaje": "Resultado demasiado grande"}, ensure_ascii=False)
    return texto
