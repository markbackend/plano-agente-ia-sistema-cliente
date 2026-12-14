"""Adaptador a una planilla de Google Sheets (solo lectura), muy común en pymes: saldos, listas de precios, turnos.

Usa `GET https://sheets.googleapis.com/v4/spreadsheets/{id}/values/{rango}` con una cuenta de servicio y el
alcance `spreadsheets.readonly`. La primera fila del rango son los títulos de columna. Cada operación filtra
filas por igualdad (sin distinguir mayúsculas ni espacios) y devuelve solo los campos declarados.

Límites de Google (doc oficial): 60 lecturas por minuto por usuario y 300 por proyecto; 429 si se pasa.
Por eso cada rango se guarda en memoria unos segundos (`cache_segundos`) y se reintenta una vez con espera.
"""

import logging
import random
import re
import threading
import time
import unicodedata
from typing import Any, Callable
from urllib.parse import quote

import httpx

from .base import ErrorAdaptador, ErrorConfigAdaptador, NoEncontrado, filtrar_campos, mismo_valor, verificar_dueno
from .rest import _rellenar

log = logging.getLogger("agente.sheets")

ALCANCE = "https://www.googleapis.com/auth/spreadsheets.readonly"
URL_API = "https://sheets.googleapis.com/v4/spreadsheets"


def normalizar(valor: Any) -> str:
    """Para comparar celdas: sin tildes, sin mayúsculas y sin espacios de más ("  Pérez " == "perez")."""
    texto = unicodedata.normalize("NFKD", str(valor if valor is not None else ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return " ".join(texto.casefold().split())


def clave_columna(titulo: Any) -> str:
    """'Último pago ', 'ULTIMO PAGO' y 'ultimo_pago' dan 'ultimo_pago'."""
    return re.sub(r"[^a-z0-9]+", "_", normalizar(titulo)).strip("_")


def emparejar_columnas(titulos: list[str], usadas: list[str]) -> tuple[dict[str, str], list[str]]:
    """Empareja las columnas de herramientas.yaml con los títulos de la fila 1 sin mirar mayúsculas, tildes ni
    espacios. Devuelve {título real: nombre del yaml} y las columnas que no están."""
    por_clave: dict[str, str] = {}
    for t in titulos:
        por_clave.setdefault(clave_columna(t), t)
    renombrar, faltan = {}, []
    for u in dict.fromkeys(c for c in usadas if c):
        if u in titulos:
            continue
        real = por_clave.get(clave_columna(u))
        if real is None:
            faltan.append(u)
        else:
            renombrar[real] = u
    return renombrar, faltan


class TokenCuentaServicio:
    """Saca un token de acceso de una cuenta de servicio de Google (archivo JSON). Lo renueva cuando vence.

    La planilla tiene que estar COMPARTIDA (como lector) con el email de la cuenta de servicio.
    """

    def __init__(self, archivo_credenciales: str):
        try:
            from google.auth.transport.requests import Request
            from google.oauth2 import service_account
        except ImportError as e:  # pragma: no cover - google-auth está en requirements.txt
            raise ErrorConfigAdaptador("Falta instalar google-auth (pip install -r requirements.txt)") from e
        try:
            self._cred = service_account.Credentials.from_service_account_file(archivo_credenciales, scopes=[ALCANCE])
        except (OSError, ValueError) as e:
            raise ErrorConfigAdaptador(f"No se pudo leer el archivo de credenciales de Google: {e}") from e
        self._pedido = Request()
        self._candado = threading.Lock()

    def __call__(self) -> str:
        with self._candado:
            if not self._cred.valid:
                self._cred.refresh(self._pedido)
            return self._cred.token


class AdaptadorSheets:
    def __init__(self, nombre: str, planilla_id: str, operaciones: dict, token: Callable[[], str],
                 http: httpx.Client | None = None, cache_segundos: float = 30, reloj=time.monotonic,
                 render: str = "FORMATTED_VALUE"):
        if not planilla_id:
            raise ErrorConfigAdaptador(f"Adaptador '{nombre}': falta planilla_id")
        if render not in ("FORMATTED_VALUE", "UNFORMATTED_VALUE"):
            raise ErrorConfigAdaptador(f"Adaptador '{nombre}': render tiene que ser FORMATTED_VALUE o UNFORMATTED_VALUE")
        self.nombre = nombre
        self.planilla_id = planilla_id
        self.token = token
        self.http = http or httpx.Client(timeout=15)
        self.cache_segundos = cache_segundos
        self.reloj = reloj
        self.render = render
        self._cache: dict[str, tuple[float, list[list[Any]]]] = {}
        self.ops: dict[str, dict] = {}
        for op, d in (operaciones or {}).items():
            if not d.get("rango"):
                raise ErrorConfigAdaptador(f"Operación '{op}': falta el rango (ej: 'Saldos'!A:F)")
            self.ops[op] = {"rango": d["rango"], "filtro": d.get("filtro") or {}, "campos": d.get("campos"),
                            "una_fila": bool(d.get("una_fila", False)), "dueno": d.get("dueno"),
                            "max_filas": int(d.get("max_filas", 20))}

    def dueno_de(self, operacion: str) -> str | None:
        """Campo `dueno:` de la operación (si lo tiene, la herramienta necesita cliente identificado)."""
        return self.ops[operacion].get("dueno") or None

    def operaciones(self) -> set[str]:
        return set(self.ops)

    def parametros_de(self, operacion: str) -> set[str]:
        return {str(v)[1:-1] for v in self.ops[operacion]["filtro"].values()
                if isinstance(v, str) and v.startswith("{") and v.endswith("}")}

    def _leer_rango(self, rango: str) -> list[list[Any]]:
        ahora = self.reloj()
        guardado = self._cache.get(rango)
        if guardado and ahora - guardado[0] < self.cache_segundos:
            return guardado[1]
        url = f"{URL_API}/{quote(self.planilla_id, safe='')}/values/{quote(rango, safe='')}"
        params = {"majorDimension": "ROWS", "valueRenderOption": self.render,
                  "dateTimeRenderOption": "FORMATTED_STRING"}
        r = None
        for intento in range(2):
            try:
                r = self.http.get(url, params=params, headers={"Authorization": f"Bearer {self.token()}"})
            except httpx.HTTPError as e:
                if intento == 0:
                    continue
                raise ErrorAdaptador(f"Google Sheets no responde ({type(e).__name__})") from e
            except Exception as e:  # noqa: BLE001 - error al sacar el token (credenciales vencidas, sin red)
                raise ErrorAdaptador(f"No se pudo obtener el token de Google: {type(e).__name__}") from e
            if r.status_code in (429, 500, 502, 503) and intento == 0:
                time.sleep(1 + random.random())  # backoff con jitter, como pide la doc de Google
                continue
            break
        if r is None or r.status_code >= 400:
            codigo = r.status_code if r is not None else "sin respuesta"
            pista = " (¿la planilla está compartida con la cuenta de servicio?)" if codigo in (403, 404) else ""
            raise ErrorAdaptador(f"Google Sheets respondió {codigo}{pista}")
        valores = (r.json() or {}).get("values") or []
        self._cache[rango] = (ahora, valores)
        return valores

    def ejecutar(self, operacion: str, parametros: dict[str, Any], clave_idempotencia: str | None = None) -> Any:
        d = self.ops.get(operacion)
        if d is None:
            raise ErrorAdaptador(f"Operación desconocida: {operacion}")
        valores = self._leer_rango(d["rango"])
        if not valores:
            filas: list[dict] = []
        else:
            titulos = [str(t).strip() for t in valores[0]]
            renombrar, faltan = emparejar_columnas(titulos, [*d["filtro"], d["dueno"], *(d["campos"] or [])])
            if faltan:  # no es "no encontrado": la operación está mal declarada y respondería eso siempre
                raise ErrorAdaptador(f"La planilla no tiene la columna {', '.join(faltan)} en la fila 1 de {d['rango']} "
                                     f"(hay: {', '.join(titulos)}). Correr python -m agente.primera_conexion")
            titulos = [renombrar.get(t, t) for t in titulos]
            # Google omite las celdas vacías del final de cada fila: se completan con "".
            filas = [dict(zip(titulos, list(f) + [""] * (len(titulos) - len(f)))) for f in valores[1:]]
        filtro = {col: normalizar(_rellenar(v, parametros)) for col, v in d["filtro"].items()}
        elegidas = [f for f in filas if all(mismo_valor(normalizar(f.get(col)), v) for col, v in filtro.items())]
        elegidas = verificar_dueno(elegidas[: d["max_filas"]], d["dueno"], parametros.get("cliente_id"))
        elegidas = filtrar_campos(elegidas, d["campos"])
        if d["una_fila"]:
            if not elegidas:
                raise NoEncontrado(f"Sin filas en '{operacion}'")
            return elegidas[0]
        return elegidas
