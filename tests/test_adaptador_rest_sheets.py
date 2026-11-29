"""API REST (autenticación, rutas seguras, reintentos, idempotencia, resultado incierto) y Google Sheets."""

import json

import httpx
import pytest

from agente.adaptadores import rest as modulo_rest
from agente.adaptadores import sheets as modulo_sheets
from agente.adaptadores.base import ErrorAdaptador, ErrorConfigAdaptador, NoEncontrado, Rechazado, ResultadoIncierto
from agente.adaptadores.rest import AdaptadorREST
from agente.adaptadores.sheets import AdaptadorSheets, normalizar
from agente.simulado import SALDOS, PlanillaFalsa

OPS = {
    "ver": {"metodo": "GET", "ruta": "/pedidos/{numero}", "consulta": {"cliente": "{cliente_id}"},
            "respuesta": "data", "dueno": "cliente_id", "campos": ["numero", "estado"]},
    "crear": {"metodo": "POST", "ruta": "/pedidos", "cuerpo": {"cliente_id": "{cliente_id}", "cantidad": "{cantidad}",
                                                               "nota": "pedido de {cliente_id}"}},
}


@pytest.fixture(autouse=True)
def sin_esperas(monkeypatch):
    esperas = []
    monkeypatch.setattr(modulo_rest.time, "sleep", esperas.append)
    monkeypatch.setattr(modulo_sheets.time, "sleep", esperas.append)
    return esperas


def adaptador(manejar, **kw) -> tuple[AdaptadorREST, list[httpx.Request]]:
    pedidos: list[httpx.Request] = []

    def registrar(req):
        pedidos.append(req)
        return manejar(req)
    return AdaptadorREST("erp", "https://erp.ejemplo.com/api", OPS, kw.pop("auth", {"tipo": "bearer", "token": "t0k"}),
                         http=httpx.Client(transport=httpx.MockTransport(registrar)), **kw), pedidos


def test_get_arma_url_token_y_filtra_campos_y_dueno():
    a, pedidos = adaptador(lambda r: httpx.Response(200, json={"data": {"numero": 5, "estado": "listo", "cliente_id": 7,
                                                                       "costo_interno": 99}}))
    assert a.ejecutar("ver", {"numero": 5, "cliente_id": 7}) == {"numero": 5, "estado": "listo"}
    assert str(pedidos[0].url) == "https://erp.ejemplo.com/api/pedidos/5?cliente=7"
    assert pedidos[0].headers["authorization"] == "Bearer t0k"


def test_pedido_de_otro_cliente_se_trata_como_inexistente():
    a, _ = adaptador(lambda r: httpx.Response(200, json={"data": {"numero": 5, "cliente_id": 8}}))
    with pytest.raises(NoEncontrado):
        a.ejecutar("ver", {"numero": 5, "cliente_id": 7})


@pytest.mark.parametrize("valor, esperado", [("../admin", "/api/pedidos/..%2Fadmin"), ("5?x=1", "/api/pedidos/5%3Fx%3D1")])
def test_valores_de_la_ruta_se_codifican(valor, esperado):
    a, pedidos = adaptador(lambda r: httpx.Response(404))
    with pytest.raises(NoEncontrado):
        a.ejecutar("ver", {"numero": valor, "cliente_id": 1})
    assert pedidos[0].url.raw_path.decode().startswith(esperado)


def test_punto_punto_en_la_ruta_se_rechaza():
    a, pedidos = adaptador(lambda r: httpx.Response(200, json={}))
    with pytest.raises(ErrorAdaptador):
        a.ejecutar("ver", {"numero": "..", "cliente_id": 1})
    assert pedidos == []


def test_post_con_cuerpo_tipado_e_idempotency_key():
    a, pedidos = adaptador(lambda r: httpx.Response(201, json={"numero": 9}))
    assert a.ejecutar("crear", {"cliente_id": 7, "cantidad": 3}, "clave-1") == {"numero": 9}
    assert json.loads(pedidos[0].content) == {"cliente_id": 7, "cantidad": 3, "nota": "pedido de 7"}
    assert pedidos[0].headers["idempotency-key"] == "clave-1"


def test_get_reintenta_una_vez_ante_503_respetando_retry_after(sin_esperas):
    respuestas = iter([httpx.Response(503, headers={"Retry-After": "2"}), httpx.Response(200, json={"data": {"numero": 1,
                                                                                                               "cliente_id": 1}})])
    a, pedidos = adaptador(lambda r: next(respuestas))
    assert a.ejecutar("ver", {"numero": 1, "cliente_id": 1})["numero"] == 1
    assert len(pedidos) == 2 and 2 <= sin_esperas[0] < 2.5


def test_retry_after_enorme_tiene_tope(sin_esperas):
    respuestas = iter([httpx.Response(429, headers={"Retry-After": "3600"}), httpx.Response(404)])
    a, _ = adaptador(lambda r: next(respuestas))
    with pytest.raises(NoEncontrado):
        a.ejecutar("ver", {"numero": 1, "cliente_id": 1})
    assert sin_esperas[0] < 4


def test_post_que_falla_con_5xx_es_incierto_y_no_se_reintenta():
    a, pedidos = adaptador(lambda r: httpx.Response(502))
    with pytest.raises(ResultadoIncierto):
        a.ejecutar("crear", {"cliente_id": 1, "cantidad": 1}, "k")
    assert len(pedidos) == 1


def test_post_con_timeout_de_lectura_es_incierto():
    def cortar(req):
        raise httpx.ReadTimeout("se cortó", request=req)
    a, pedidos = adaptador(cortar)
    with pytest.raises(ResultadoIncierto):
        a.ejecutar("crear", {"cliente_id": 1, "cantidad": 1}, "k")
    assert len(pedidos) == 1


def test_sin_conexion_se_reintenta_y_despues_falla():
    def caido(req):
        raise httpx.ConnectError("no conecta", request=req)
    a, pedidos = adaptador(caido)
    with pytest.raises(ErrorAdaptador, match="no se pudo conectar"):
        a.ejecutar("crear", {"cliente_id": 1, "cantidad": 1}, "k")
    assert len(pedidos) == 2  # conectar de nuevo es seguro: el pedido nunca salió


def test_409_es_rechazo_con_el_motivo_y_401_es_error_de_credenciales():
    a, _ = adaptador(lambda r: httpx.Response(409, json={"error": "Stock insuficiente"}))
    with pytest.raises(Rechazado, match="Stock insuficiente"):
        a.ejecutar("crear", {"cliente_id": 1, "cantidad": 1}, "k")
    b, _ = adaptador(lambda r: httpx.Response(401))
    with pytest.raises(ErrorAdaptador, match="credenciales"):
        b.ejecutar("ver", {"numero": 1, "cliente_id": 1})


def test_otras_autenticaciones():
    a, pedidos = adaptador(lambda r: httpx.Response(404), auth={"tipo": "encabezado", "nombre": "X-Api-Key", "valor": "k"})
    with pytest.raises(NoEncontrado):
        a.ejecutar("ver", {"numero": 1, "cliente_id": 1})
    assert pedidos[0].headers["x-api-key"] == "k"
    b, pedidos = adaptador(lambda r: httpx.Response(404), auth={"tipo": "basica", "usuario": "u", "clave": "c"})
    with pytest.raises(NoEncontrado):
        b.ejecutar("ver", {"numero": 1, "cliente_id": 1})
    assert pedidos[0].headers["authorization"] == "Basic dTpj"


@pytest.mark.parametrize("url, ops, auth, mensaje", [
    ("ftp://x", {}, None, "https"),
    ("https://x", {"o": {"metodo": "DELETE", "ruta": "/x"}}, None, "no permitido"),
    ("https://x", {"o": {"ruta": "x"}}, None, "empezar con /"),
    ("https://x", {}, {"tipo": "bearer", "token": ""}, "token"),
])
def test_configuracion_rest_invalida(url, ops, auth, mensaje):
    with pytest.raises(ErrorConfigAdaptador, match=mensaje):
        AdaptadorREST("x", url, ops, auth)


# ---------------------------------------------------------------- Google Sheets

def planilla(falsa=None, **kw):
    falsa = falsa or PlanillaFalsa()
    ops = {"saldo": {"rango": "'Cuentas corrientes'!A:E", "filtro": {"cliente": "{nombre}"}, "campos": ["saldo"],
                     "una_fila": True},
           "por_id": {"rango": "'Cuentas corrientes'!A:E", "filtro": {"cliente_id": "{cliente_id}"},
                      "dueno": "cliente_id", "campos": ["saldo", "ultimo_pago"], "una_fila": True}}
    return AdaptadorSheets("p", "id-planilla", ops, lambda: "tok",
                           httpx.Client(transport=httpx.MockTransport(falsa.manejar)), **kw), falsa


def test_filtro_sin_tildes_ni_mayusculas_y_fila_corta_completada():
    a, _ = planilla()
    assert a.ejecutar("saldo", {"nombre": "  carla nunez "}) == {"saldo": "$ 48.320,75"}
    assert a.ejecutar("por_id", {"cliente_id": 3}) == {"saldo": "$ 48.320,75", "ultimo_pago": ""}
    assert normalizar("Núñez  Carla") == "nunez carla"


def test_cache_evita_leer_la_planilla_en_cada_mensaje():
    reloj = iter([0, 5, 100]).__next__
    a, falsa = planilla(reloj=reloj, cache_segundos=30)
    a.ejecutar("por_id", {"cliente_id": 1})
    a.ejecutar("por_id", {"cliente_id": 2})
    assert falsa.lecturas == 1
    a.ejecutar("por_id", {"cliente_id": 1})
    assert falsa.lecturas == 2


def test_429_de_google_se_reintenta_una_vez(sin_esperas):
    falsa = PlanillaFalsa()
    falsa.responder_429 = 1
    a, _ = planilla(falsa)
    assert a.ejecutar("por_id", {"cliente_id": 1})["saldo"] == "$ 12.500,00"
    assert falsa.lecturas == 2 and len(sin_esperas) == 1


def test_sin_fila_es_no_encontrado_y_403_da_una_pista():
    a, _ = planilla()
    with pytest.raises(NoEncontrado):
        a.ejecutar("por_id", {"cliente_id": 99})
    b = AdaptadorSheets("p", "id", {"x": {"rango": "A:B"}}, lambda: "t",
                        httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403))))
    with pytest.raises(ErrorAdaptador, match="compartida"):
        b.ejecutar("x", {})


def test_rango_con_comillas_y_espacios_va_codificado():
    pedidos = []

    def manejar(req):
        pedidos.append(req)
        return httpx.Response(200, json={"values": SALDOS})
    a = AdaptadorSheets("p", "abc", {"x": {"rango": "'Cuentas corrientes'!A:E"}}, lambda: "t",
                        httpx.Client(transport=httpx.MockTransport(manejar)))
    a.ejecutar("x", {})
    assert "/values/%27Cuentas%20corrientes%27%21A%3AE" in pedidos[0].url.raw_path.decode()
    assert pedidos[0].url.params["valueRenderOption"] == "FORMATTED_VALUE"
    assert pedidos[0].headers["authorization"] == "Bearer t"


def test_token_que_falla_se_informa_como_error_del_sistema():
    def sin_token():
        raise RuntimeError("credenciales vencidas")
    a = AdaptadorSheets("p", "abc", {"x": {"rango": "A:B"}}, sin_token,
                        httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))))
    with pytest.raises(ErrorAdaptador, match="token"):
        a.ejecutar("x", {})
