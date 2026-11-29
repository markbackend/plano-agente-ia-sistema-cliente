"""Bugs encontrados en la revisión (28/11/2026). Cada prueba se escribió ANTES del arreglo y fallaba."""

import json
import sqlite3
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from agente.adaptadores.base import ErrorConfigAdaptador
from agente.adaptadores.sql import revisar_consulta
from agente.almacen import Almacen
from agente.app import crear_app
from agente.ia import ProveedorFalso
from agente.verificacion import numeros_sin_respaldo
from agente.whatsapp import ClienteConsola
from conftest import ProveedorGuion, conversacion, llamar, texto

STOCK = json.dumps({"ok": True, "datos": [{"codigo": "YER-1K", "precio": "4850.00", "stock": 42}]})


# ---------------------------------------------------------------- control de números
@pytest.mark.parametrize("respuesta", ["La yerba sale $ 485.000,00.", "Sale $ 485.000.", "El café sale $ 720.050."])
def test_precio_100_veces_mas_caro_no_pasa_el_control(respuesta):
    """'4850.00' que devuelve el sistema se leía también como 485000 (formato argentino): un precio 100 veces
    más caro pasaba el control. Un número con punto y 2 decimales es un decimal, no un separador de miles."""
    evidencia = [STOCK, json.dumps({"ok": True, "datos": [{"precio": "7200.50"}]})]
    assert numeros_sin_respaldo(respuesta, evidencia) != []


@pytest.mark.parametrize("respuesta", ["Sale $ 4.850,00.", "Sale $ 4.850.", "Sale 4850.00", "Sale $4,850.00",
                                       "Hay 42 unidades"])
def test_formatos_correctos_del_mismo_precio_siguen_pasando(respuesta):
    assert numeros_sin_respaldo(respuesta, [STOCK]) == []


def test_planilla_con_formato_argentino_sigue_respaldando():
    evidencia = [json.dumps({"ok": True, "datos": {"saldo": "$ 12.500,00"}})]
    assert numeros_sin_respaldo("Tu saldo es $ 12.500,00", evidencia) == []
    assert numeros_sin_respaldo("Tu saldo es $ 12.500", evidencia) == []
    assert numeros_sin_respaldo("Tu saldo es $ 1.250.000", evidencia) != []


def test_repetir_un_dato_que_el_agente_ya_dio_no_se_descarta(armar):
    """Antes solo contaban como respaldo los mensajes del cliente: si la persona pedía "¿me repetís el precio?",
    la IA lo repetía del historial y la respuesta se descartaba como inventada."""
    agente, _ = armar(ProveedorGuion(llamar("consultar_stock", {"producto": "yerba"}),
                                     texto("La yerba sale $ 4.850,00."),
                                     texto("Sí, la yerba sale $ 4.850,00.")))
    cid = conversacion(agente)
    assert "4.850,00" in agente.procesar(cid, "¿cuánto sale la yerba?").texto
    assert agente.procesar(cid, "¿me repetís el precio?").texto == "Sí, la yerba sale $ 4.850,00."


# ---------------------------------------------------------------- identificación
def test_telefono_compartido_por_dos_clientes_no_identifica_a_ninguno(armar, catalogo, tmp_path):
    """La consulta tenía LIMIT 1: si dos clientes del sistema tienen el mismo teléfono (familia, empresa),
    WhatsApp identificaba al primero y la otra persona veía sus pedidos y su saldo."""
    with sqlite3.connect(tmp_path / "sistema_demo.db") as con:
        con.execute("INSERT INTO clientes VALUES (9, 'Hijo de Ana', '40111222', '1155550001', '')")
    agente, _ = armar()
    cid = conversacion(agente)  # 5491155550001: Ana y su hijo
    assert agente.almacen.ver(cid)["cliente_id"] is None
    r = agente.procesar(cid, "¿cuál es mi saldo?")
    assert "12.500" not in r.texto
    # Con documento y teléfono sí se distingue
    web = agente.almacen.conversacion("web", "web-x", agente.reloj())["id"]
    assert agente.identificar_por_documento(web, "40111222", "11 5555-0001", "1.1.1.1") == "ok"
    assert agente.almacen.ver(web)["cliente_nombre"] == "Hijo de Ana"


def test_accion_pendiente_no_se_ejecuta_a_nombre_de_otro_cliente(armar, catalogo):
    """Pedido preparado como Ana, la sesión se identifica como Bruno y dice 'sí': el pedido salía a nombre de Bruno."""
    agente, _ = armar(ProveedorGuion(llamar("crear_pedido", {"codigo": "YER-1K", "cantidad": 2})))
    web = agente.almacen.conversacion("web", "web-y", agente.reloj())["id"]
    assert agente.identificar_por_documento(web, "30111222", "1155550001", "1.1.1.1") == "ok"
    assert "¿Lo confirmás?" in agente.procesar(web, "quiero 2 yerba").texto
    assert agente.identificar_por_documento(web, "28999888", "1155550002", "1.1.1.1") == "ok"
    agente.procesar(web, "sí")
    assert catalogo.api_falsa.pedidos_recibidos == []


# ---------------------------------------------------------------- derivación
@pytest.mark.parametrize("mensaje", ["Quiero hacer un pedido para otra persona",
                                     "quiero reservar un turno para una persona mayor"])
def test_mencionar_otra_persona_no_deriva(armar, mensaje):
    """'quiero ... persona' en 30 caracteres derivaba a un humano aunque la consulta fuera para un tercero."""
    agente, avisos = armar(ProveedorGuion(texto("Para eso necesito el producto.")))
    cid = conversacion(agente)
    r = agente.procesar(cid, mensaje)
    assert not r.derivada and avisos == []


def test_panel_sin_parametros_no_queda_pegado_a_los_ms(armar):
    """Captura del panel: decía '1 mssin parámetros'."""
    from zoneinfo import ZoneInfo

    from agente.paginas import panel_conversacion
    agente, _ = armar(ProveedorGuion(llamar("saldo_cuenta"), texto("Tu saldo es $ 12.500,00.")))
    cid = conversacion(agente)
    agente.procesar(cid, "¿cuánto debo?")
    pagina = panel_conversacion(agente.almacen.ver(cid), agente.almacen.mensajes(cid), agente.almacen.llamadas(cid),
                                [], ZoneInfo("America/Argentina/Buenos_Aires"), "")
    assert "ms</small><div class='suave'>sin parámetros</div>" in pagina


def test_botones_de_confirmar_quedan_a_la_vista_en_el_celular():
    """Captura en 390 px: 'Sí, confirmar' quedaba debajo del borde del chat porque no se bajaba el scroll."""
    from agente.paginas import CHAT_JS
    funcion = CHAT_JS.split("function botones", 1)[1].split("async function enviar", 1)[0]
    assert "scrollTop" in funcion


@pytest.mark.parametrize("mensaje", ["quiero hablar con una persona", "pasame con un asesor", "persona",
                                     "Quiero una persona, no un bot"])
def test_pedir_una_persona_sigue_derivando(armar, mensaje):
    agente, _ = armar(ProveedorGuion(texto("x")))
    assert agente.procesar(conversacion(agente), mensaje).derivada


# ---------------------------------------------------------------- SQL: solo vistas permitidas
@pytest.mark.parametrize("sql", ["SELECT * FROM v_stock, clientes",
                                 "SELECT * FROM v_stock s, clientes AS c WHERE s.codigo = c.id",
                                 "SELECT * FROM v_stock JOIN v_clientes ON 1=1, clientes"])
def test_tabla_no_permitida_despues_de_una_coma_se_rechaza(sql):
    """El control solo miraba la primera tabla después de FROM/JOIN: 'FROM v_stock, clientes' pasaba."""
    with pytest.raises(ErrorConfigAdaptador, match="clientes"):
        revisar_consulta("x", sql, {"v_stock", "v_clientes"})


def test_consultas_validas_con_coma_y_subconsulta_siguen_pasando():
    vistas = {"v_stock", "v_clientes"}
    revisar_consulta("a", "SELECT * FROM v_stock s, v_clientes c WHERE s.codigo = c.id", vistas)
    revisar_consulta("b", "SELECT count(*) FROM (SELECT codigo FROM v_stock) t", vistas)
    revisar_consulta("c", "SELECT substr(nombre, 1, 3), nombre FROM v_stock WHERE stock > 0", vistas)


# ---------------------------------------------------------------- mensajes simultáneos (visto con el servidor real)
def test_base_sql_con_muchos_hilos_a_la_vez(catalogo):
    """Con varios mensajes simultáneos de WhatsApp (cada uno en un hilo) la consulta fallaba con
    "Cannot operate on a closed database": el pool de SQLAlchemy para 'sqlite://' cierra las conexiones de
    otros hilos cuando hay más de 5."""
    from concurrent.futures import ThreadPoolExecutor
    base = catalogo.adaptadores["base"]

    def consultar(i):
        return base.ejecutar("stock_producto", {"producto": "yerba" if i % 2 else "azucar"})

    with ThreadPoolExecutor(12) as hilos:
        resultados = list(hilos.map(consultar, range(120)))
    assert all(len(r) == 1 for r in resultados)


class IALenta:
    """IA que tarda: cuenta cuántos turnos de la misma conversación corren a la vez."""
    nombre = modelo = "lenta"

    def __init__(self):
        import threading
        self.activos, self.maximo, self.candado = 0, 0, threading.Lock()

    def responder(self, sistema, mensajes, herramientas, max_tokens):
        import time

        from agente.ia import RespuestaIA
        with self.candado:
            self.activos += 1
            self.maximo = max(self.maximo, self.activos)
        time.sleep(0.15)
        with self.candado:
            self.activos -= 1
        return RespuestaIA("Listo.", (), 10, 5)


def test_mensajes_seguidos_de_la_misma_persona_se_procesan_de_a_uno(armar):
    """Con el servidor real, 'quiero comprar 2 yerba' + 'sí' mandados seguidos por WhatsApp se procesaban en
    paralelo: el agente preguntaba '¿Lo confirmás?' varias veces y el 'sí' llegaba antes que la pregunta."""
    from concurrent.futures import ThreadPoolExecutor
    ia = IALenta()
    agente, _ = armar(ia)
    cid = conversacion(agente)
    with ThreadPoolExecutor(4) as hilos:
        list(hilos.map(lambda i: agente.procesar(cid, f"consulta {i}", externo_id=f"w{i}"), range(4)))
    assert ia.maximo == 1
    roles = [m["rol"] for m in agente.almacen.mensajes(cid)]
    assert roles == ["cliente", "agente"] * 4  # cada pregunta con su respuesta, sin mezclarse


def test_conversaciones_distintas_siguen_en_paralelo(armar):
    from concurrent.futures import ThreadPoolExecutor
    ia = IALenta()
    agente, _ = armar(ia)
    ids = [conversacion(agente, externo=f"54911555500{i:02d}", identificar=False) for i in range(4)]
    with ThreadPoolExecutor(4) as hilos:
        list(hilos.map(lambda c: agente.procesar(c, "hola"), ids))
    assert ia.maximo > 1


# ---------------------------------------------------------------- OpenAI
def _openai(enviados, **kw):
    import httpx

    from agente.ia import ProveedorOpenAI

    def manejar(req):
        enviados.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": "Hola"}}]})
    return ProveedorOpenAI("k", "gpt-6-luna", http=httpx.Client(transport=httpx.MockTransport(manejar)), **kw)


def test_openai_manda_reasoning_effort_none_para_poder_usar_herramientas():
    """Doc oficial de gpt-6-luna (28/11/2026): "Chat Completions supports function calling only with
    reasoning_effort set to none" y el valor por defecto es "medium". Sin mandarlo, las herramientas no andan."""
    enviados = []
    _openai(enviados).responder("s", [{"role": "user", "content": "hola"}], [
        {"nombre": "x_y", "descripcion": "d", "esquema": {"type": "object", "properties": {}}}], 100)
    assert enviados[0]["reasoning_effort"] == "none"


def test_openai_reasoning_effort_vacio_no_se_manda():
    """Para APIs compatibles con OpenAI (OpenRouter, servidor local) que no conocen el parámetro."""
    enviados = []
    _openai(enviados, reasoning_effort="").responder("s", [{"role": "user", "content": "hola"}], [], 100)
    assert "reasoning_effort" not in enviados[0]


# ---------------------------------------------------------------- servidor
def test_detras_de_un_proxy_cada_visitante_tiene_su_propio_limite(config, catalogo, reloj):
    """En Render/Railway todos los pedidos llegan desde la IP del proxy: el límite de 30 sesiones por hora y por IP
    se volvía un límite para TODO el sitio (el visitante 31 de la hora no podía usar el chat)."""
    app = crear_app(replace(config, proxies_delante=1), ProveedorFalso(hoy=lambda: reloj().date()),
                    Almacen(config.base_datos), catalogo, ClienteConsola(), reloj)
    c = TestClient(app)
    for i in range(30):
        assert c.post("/api/sesion", headers={"X-Forwarded-For": f"200.0.0.{i}"}).status_code == 200
    assert c.post("/api/sesion", headers={"X-Forwarded-For": "200.0.1.1"}).status_code == 200
    # El mismo visitante sí queda limitado, aunque invente una IP adelante (el proxy agrega la real al final)
    for i in range(29):
        c.post("/api/sesion", headers={"X-Forwarded-For": "200.0.0.7"})
    assert c.post("/api/sesion", headers={"X-Forwarded-For": "1.2.3.4, 200.0.0.7"}).status_code == 429


def test_sin_proxy_se_ignora_x_forwarded_for(config, catalogo, reloj):
    """Sin PROXIES_DELANTE el encabezado lo puede inventar cualquiera: no se usa."""
    app = crear_app(config, ProveedorFalso(hoy=lambda: reloj().date()), Almacen(config.base_datos), catalogo,
                    ClienteConsola(), reloj)
    c = TestClient(app)
    codigos = [c.post("/api/sesion", headers={"X-Forwarded-For": f"9.9.9.{i}"}).status_code for i in range(31)]
    assert codigos[-1] == 429


def test_cuerpo_grande_sin_content_length_tambien_da_413(config, catalogo, reloj):
    """El tope de 1 MB solo miraba Content-Length: un envío 'chunked' sin ese encabezado pasaba entero."""
    app = crear_app(config, ProveedorFalso(hoy=lambda: reloj().date()), Almacen(config.base_datos), catalogo,
                    ClienteConsola(), reloj)
    c = TestClient(app)

    def trozos():
        for _ in range(20):
            yield b"x" * 100_000

    assert c.post("/webhook", content=trozos()).status_code == 413
    sesion = {"X-Sesion": c.post("/api/sesion").json()["sesion"]}
    assert c.post("/api/chat", json={"texto": "¿hay yerba?"}, headers=sesion).status_code == 200
