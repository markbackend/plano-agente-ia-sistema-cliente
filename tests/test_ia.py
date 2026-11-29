"""Proveedores de IA con herramientas: formato de pedido y respuesta de Anthropic y OpenAI (con transporte falso)."""

import json

import httpx
import pytest

from agente import ia as modulo_ia
from agente.ia import ErrorIA, ProveedorAnthropic, ProveedorFalso, ProveedorOpenAI, _fecha_en

HERRAMIENTAS = [{"nombre": "estado_pedido", "descripcion": "Estado de un pedido",
                 "esquema": {"type": "object", "properties": {"numero": {"type": "integer"},
                                                              "nota": {"type": "string"}},
                             "required": ["numero"], "additionalProperties": False}}]
MENSAJES = [
    {"role": "user", "content": "¿Cómo va el pedido 5?"},
    {"role": "assistant", "content": "Lo consulto.", "llamadas": [{"id": "a1", "nombre": "estado_pedido",
                                                                  "argumentos": {"numero": 5}}]},
    {"role": "herramienta", "resultados": [{"id": "a1", "contenido": '{"ok": true}', "es_error": False}]},
]


@pytest.fixture(autouse=True)
def sin_esperas(monkeypatch):
    monkeypatch.setattr(modulo_ia.time, "sleep", lambda s: None)


def cliente(respuestas: list, enviados: list) -> httpx.Client:
    def manejar(req):
        enviados.append(json.loads(req.content))
        r = respuestas.pop(0)
        return r if isinstance(r, httpx.Response) else httpx.Response(200, json=r)
    return httpx.Client(transport=httpx.MockTransport(manejar))


def test_anthropic_pedido_con_tools_estrictas_y_resultados_al_principio():
    enviados = []
    p = ProveedorAnthropic("k", "claude-haiku-5-5", http=cliente([{
        "content": [{"type": "text", "text": "Consulto."},
                    {"type": "tool_use", "id": "toolu_1", "name": "estado_pedido", "input": {"numero": 7}}],
        "stop_reason": "tool_use", "usage": {"input_tokens": 300, "output_tokens": 40}}], enviados))
    r = p.responder("sistema", MENSAJES, HERRAMIENTAS, 300)
    cuerpo = enviados[0]
    assert cuerpo["system"] == "sistema" and cuerpo["model"] == "claude-haiku-5-5"
    assert cuerpo["tools"][0] == {"name": "estado_pedido", "description": "Estado de un pedido",
                                  "input_schema": HERRAMIENTAS[0]["esquema"], "strict": True}
    assert cuerpo["tool_choice"] == {"type": "auto"}
    asistente, resultados = cuerpo["messages"][1], cuerpo["messages"][2]
    assert asistente["content"][1] == {"type": "tool_use", "id": "a1", "name": "estado_pedido", "input": {"numero": 5}}
    assert resultados["role"] == "user" and resultados["content"][0]["type"] == "tool_result"
    assert resultados["content"][0]["tool_use_id"] == "a1" and "is_error" not in resultados["content"][0]
    assert r.llamadas[0].nombre == "estado_pedido" and r.llamadas[0].argumentos == {"numero": 7}
    assert (r.tokens_entrada, r.tokens_salida, r.fin) == (300, 40, "tool_use")


def test_anthropic_resultado_con_error_lleva_is_error():
    msjs = MENSAJES[:2] + [{"role": "herramienta", "resultados": [{"id": "a1", "contenido": "{}", "es_error": True}]}]
    assert ProveedorAnthropic.convertir(msjs)[2]["content"][0]["is_error"] is True


def test_anthropic_llamada_cortada_por_max_tokens_no_se_ejecuta():
    p = ProveedorAnthropic("k", http=cliente([{"content": [{"type": "tool_use", "id": "t", "name": "x", "input": {}}],
                                              "stop_reason": "max_tokens"}], []))
    with pytest.raises(ErrorIA, match="max_tokens"):
        p.responder("s", MENSAJES[:1], HERRAMIENTAS, 50)


def test_anthropic_reintenta_ante_529_y_falla_con_400():
    enviados = []
    p = ProveedorAnthropic("k", http=cliente([httpx.Response(529, headers={"retry-after": "1"}),
                                             {"content": [{"type": "text", "text": "Hola"}], "stop_reason": "end_turn"}],
                                            enviados))
    assert p.responder("s", MENSAJES[:1], [], 50).texto == "Hola" and len(enviados) == 2
    q = ProveedorAnthropic("k", http=cliente([httpx.Response(400, json={"error": "mal"})], []))
    with pytest.raises(ErrorIA, match="400"):
        q.responder("s", MENSAJES[:1], [], 50)


def test_sin_clave_no_arranca():
    with pytest.raises(ErrorIA):
        ProveedorAnthropic("")
    with pytest.raises(ErrorIA):
        ProveedorOpenAI("")


def test_openai_formato_strict_y_argumentos_como_texto():
    enviados = []
    p = ProveedorOpenAI("k", "gpt-6-luna", http=cliente([{
        "choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "estado_pedido",
                                                              "arguments": '{"numero": 9, "nota": null}'}}]}}],
        "usage": {"prompt_tokens": 200, "completion_tokens": 30}}], enviados))
    r = p.responder("sistema", MENSAJES, HERRAMIENTAS, 300)
    cuerpo = enviados[0]
    assert cuerpo["max_completion_tokens"] == 300 and cuerpo["messages"][0] == {"role": "system", "content": "sistema"}
    fn = cuerpo["tools"][0]["function"]
    assert fn["strict"] is True and fn["parameters"]["required"] == ["numero", "nota"]
    assert fn["parameters"]["properties"]["nota"]["type"] == ["string", "null"]
    assistant = cuerpo["messages"][2]
    assert assistant["tool_calls"][0]["function"]["arguments"] == '{"numero": 5}'
    assert cuerpo["messages"][3] == {"role": "tool", "tool_call_id": "a1", "content": '{"ok": true}'}
    assert r.llamadas[0].argumentos == {"numero": 9}  # el null del opcional se saca
    assert (r.tokens_entrada, r.tokens_salida) == (200, 30)


def test_openai_argumentos_rotos_quedan_marcados_no_se_inventan():
    p = ProveedorOpenAI("k", http=cliente([{"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
        {"id": "c", "function": {"name": "estado_pedido", "arguments": '{"numero": 9'}}]}}]}], []))
    r = p.responder("s", MENSAJES[:1], HERRAMIENTAS, 50)
    assert r.llamadas[0].argumentos is None and "JSON" in r.llamadas[0].error_formato


def test_openai_formato_inesperado_o_vacio():
    with pytest.raises(ErrorIA, match="inesperado"):
        ProveedorOpenAI("k", http=cliente([{"x": 1}], [])).responder("s", MENSAJES[:1], [], 50)
    with pytest.raises(ErrorIA, match="vacía"):
        ProveedorOpenAI("k", http=cliente([{"choices": [{"message": {"content": ""}}]}], [])).responder(
            "s", MENSAJES[:1], [], 50)


def test_ia_falsa_entiende_fechas():
    from datetime import date
    hoy = date(2026, 11, 28)
    assert _fecha_en("turnos para mañana", hoy) == "2026-11-29"
    assert _fecha_en("el 3/12", hoy) == "2026-12-03"
    assert _fecha_en("el 2 de enero", hoy) == "2027-01-02"
    assert _fecha_en("el 31/02", hoy) is None


def test_ia_falsa_falla_a_pedido():
    with pytest.raises(ErrorIA):
        ProveedorFalso(falla=True).responder("s", MENSAJES[:1], [], 10)
