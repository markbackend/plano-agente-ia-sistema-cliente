"""Problemas que se vieron recién al MIRAR las páginas con el servidor real (segunda vuelta, 28/11/2026)."""

from dataclasses import replace
from datetime import timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from agente.almacen import Almacen
from agente.app import crear_app
from agente.ia import ProveedorFalso
from agente.whatsapp import ClienteConsola
from conftest import ProveedorGuion, conversacion, llamar, texto

ADMIN = ("admin", "clave-de-prueba")


def cliente(config, catalogo, reloj, ia=None):
    app = crear_app(config, ia or ProveedorFalso(hoy=lambda: reloj().date()), Almacen(config.base_datos), catalogo,
                    ClienteConsola(), reloj)
    return TestClient(app)


def test_las_consultas_quedan_entre_el_mensaje_y_la_respuesta(armar):
    """Antes se ordenaba por fecha (al segundo) y todas las consultas aparecían al final de la conversación."""
    agente, _ = armar(ProveedorGuion(llamar("consultar_stock", {"producto": "yerba"}), texto("Hay 42."),
                                     llamar("consultar_stock", {"producto": "cafe"}), texto("No hay café.")))
    cid = conversacion(agente)
    agente.procesar(cid, "¿hay yerba?")
    agente.procesar(cid, "¿y café?")
    from agente.paginas import panel_conversacion
    pagina = panel_conversacion(agente.almacen.ver(cid), agente.almacen.mensajes(cid), agente.almacen.llamadas(cid),
                                [], ZoneInfo("America/Argentina/Buenos_Aires"), "")
    orden = [pagina.index(x) for x in ("¿hay yerba?", "producto: <b>yerba", "Hay 42.", "¿y café?",
                                       "producto: <b>cafe", "No hay café.")]
    assert orden == sorted(orden)


def test_el_saludo_del_chat_no_se_repite_con_el_refresco(config, catalogo, reloj):
    """La sesión nueva devuelve el id del saludo: el refresco de cada 5 s pide solo lo posterior."""
    c = cliente(config, catalogo, reloj)
    datos = c.post("/api/sesion").json()
    nuevos = c.get(f"/api/mensajes?desde={datos['ultimo']}", headers={"X-Sesion": datos["sesion"]}).json()["mensajes"]
    assert datos["ultimo"] > 0 and nuevos == []


def test_el_panel_no_muestra_parte_del_token_de_sesion(config, catalogo, reloj):
    c = cliente(config, catalogo, reloj)
    token = c.post("/api/sesion").json()["sesion"]
    panel = c.get("/admin", auth=ADMIN).text
    assert token[:6] not in panel and "Chat web · n.º 1" in panel


def test_panel_frena_la_fuerza_bruta_de_la_clave(config, catalogo, reloj):
    c = cliente(config, catalogo, reloj)
    assert c.get("/admin").status_code == 401  # sin clave no cuenta
    codigos = [c.get("/admin", auth=("a", f"mala{i}")).status_code for i in range(11)]
    assert codigos == [401] * 10 + [429]
    assert c.get("/admin", auth=ADMIN).status_code == 429  # ni con la buena, hasta que pase el tiempo
    reloj.avanzar(minutes=16)
    assert c.get("/admin", auth=ADMIN).status_code == 200


def test_identificacion_limitada_por_documento_aunque_cambie_la_ip(armar):
    agente, _ = armar()
    for i in range(5):
        cid = agente.almacen.conversacion("web", f"web-{i}", agente.reloj())["id"]
        assert agente.identificar_por_documento(cid, "30111222", f"11000000{i:02d}", f"10.0.0.{i}") == "no"
    cid = agente.almacen.conversacion("web", "web-9", agente.reloj())["id"]
    assert agente.identificar_por_documento(cid, "30111222", "1155550001", "10.0.0.9") == "bloqueado"


def test_costo_por_dia_en_hora_argentina(config, catalogo, reloj):
    """21:30 del 28/11 en Argentina es 00:30 del 29/11 en UTC: tiene que figurar el 28/11."""
    reloj.ahora = reloj.ahora.replace(hour=0, minute=30) + timedelta(days=1)  # 29/11 00:30 UTC
    c = cliente(replace(config), catalogo, reloj)
    s = {"X-Sesion": c.post("/api/sesion").json()["sesion"]}
    c.post("/api/chat", json={"texto": "¿hay yerba?"}, headers=s)
    panel = c.get("/admin", auth=ADMIN).text
    assert "<tr><td>28/11/2026</td>" in panel and "29/11/2026</td><td>" not in panel
