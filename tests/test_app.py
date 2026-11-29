"""Servidor: webhook de WhatsApp con firma, chat web, panel /admin (clave, CSRF, auditoría) y encabezados."""

import hashlib
import hmac
import json
import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from agente.almacen import Almacen
from agente.app import crear_app
from agente.ia import ProveedorFalso
from agente.whatsapp import ClienteConsola
from conftest import ProveedorGuion, llamar, texto

ADMIN = ("admin", "clave-de-prueba")
MISMO_ORIGEN = {"Origin": "http://testserver"}


@pytest.fixture
def armar_app(config, catalogo, reloj):
    def _armar(ia=None, **cambios):
        wa = ClienteConsola()
        app = crear_app(replace(config, **cambios), ia or ProveedorFalso(hoy=lambda: reloj().date()),
                        Almacen(config.base_datos), catalogo, wa, reloj)
        return TestClient(app), wa
    return _armar


def aviso_whatsapp(texto_msj: str, de="5491155550001", id_="wamid.1", boton=None) -> bytes:
    if boton:
        mensaje = {"from": de, "id": id_, "timestamp": "1764342000", "type": "interactive",
                   "interactive": {"type": "button_reply", "button_reply": {"id": boton, "title": texto_msj}}}
    else:
        mensaje = {"from": de, "id": id_, "timestamp": "1764342000", "type": "text", "text": {"body": texto_msj}}
    return json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": de, "profile": {"name": "Ana"}}], "messages": [mensaje]}}]}]}).encode()


def firmar(cuerpo: bytes, secreto="secreto-app") -> dict:
    return {"X-Hub-Signature-256": "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest(),
            "Content-Type": "application/json"}


# ---------------------------------------------------------------- WhatsApp

def test_verificacion_del_webhook(armar_app):
    c, _ = armar_app()
    ok = c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "verificar", "hub.challenge": "123"})
    assert ok.status_code == 200 and ok.text == "123"
    assert c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "otro", "hub.challenge": "1"}).status_code == 403


@pytest.mark.parametrize("firma", [None, "sha256=abc", "sha256=ñññ".encode("latin-1"), "md5=xx"])
def test_firma_invalida_da_401_nunca_500(armar_app, firma):
    c, wa = armar_app()
    cuerpo = aviso_whatsapp("hola")
    headers = {"Content-Type": "application/json"} | ({"X-Hub-Signature-256": firma} if firma else {})
    assert c.post("/webhook", content=cuerpo, headers=headers).status_code == 401
    assert wa.enviados == []


def test_mensaje_de_whatsapp_responde_con_datos_y_botones(armar_app):
    c, wa = armar_app()
    cuerpo = aviso_whatsapp("Quiero comprar 2 yerba")
    assert c.post("/webhook", content=cuerpo, headers=firmar(cuerpo)).json() == {"ok": True, "recibidos": 1}
    assert wa.enviados[0].para == "5491155550001" and "¿Lo confirmás?" in wa.enviados[0].texto
    assert wa.enviados[0].botones[0] == ("confirmar", "Sí, confirmar")
    boton = aviso_whatsapp("Sí, confirmar", id_="wamid.2", boton="confirmar")
    c.post("/webhook", content=boton, headers=firmar(boton))
    assert "número 1004" in wa.enviados[1].texto


def test_aviso_repetido_de_meta_no_responde_dos_veces(armar_app):
    c, wa = armar_app()
    cuerpo = aviso_whatsapp("¿tienen yerba?")
    c.post("/webhook", content=cuerpo, headers=firmar(cuerpo))
    c.post("/webhook", content=cuerpo, headers=firmar(cuerpo))
    assert len(wa.enviados) == 1


def test_derivacion_avisa_al_dueno_por_whatsapp(armar_app):
    c, wa = armar_app()
    cuerpo = aviso_whatsapp("quiero hablar con una persona")
    c.post("/webhook", content=cuerpo, headers=firmar(cuerpo))
    destinos = {s.para for s in wa.enviados}
    assert destinos == {"5491155550001", "5491199999999"}


def test_cuerpo_demasiado_grande(armar_app):
    c, _ = armar_app()
    assert c.post("/webhook", content=b"x" * 1_000_001).status_code == 413


# ---------------------------------------------------------------- chat web

def nueva_sesion(c) -> dict:
    r = c.post("/api/sesion")
    assert r.status_code == 200
    return {"X-Sesion": r.json()["sesion"]}


def test_chat_web_sin_identificar_y_despues_identificado(armar_app):
    c, _ = armar_app()
    s = nueva_sesion(c)
    assert "4.850,00" in c.post("/api/chat", json={"texto": "¿hay yerba?"}, headers=s).json()["respuesta"]
    assert "Identificarme" in c.post("/api/chat", json={"texto": "¿cuál es mi saldo?"}, headers=s).json()["respuesta"]
    mal = c.post("/api/identificar", json={"documento": "35123456", "telefono": "1100000000"}, headers=s)
    assert mal.status_code == 401
    ok = c.post("/api/identificar", json={"documento": "35123456", "telefono": "341 555-0003"}, headers=s)
    assert ok.json() == {"cliente": "Carla Núñez"}
    assert "48.320,75" in c.post("/api/chat", json={"texto": "¿cuál es mi saldo?"}, headers=s).json()["respuesta"]


def test_chat_web_sin_sesion_o_con_campos_extra(armar_app):
    c, _ = armar_app()
    assert c.post("/api/chat", json={"texto": "hola"}).status_code == 401
    assert c.post("/api/chat", json={"texto": "hola"}, headers={"X-Sesion": "inventada"}).status_code == 401
    s = nueva_sesion(c)
    assert c.post("/api/chat", json={"texto": "hola", "cliente_id": 2}, headers=s).status_code == 422
    assert c.post("/api/chat", json={"texto": "x" * 2001}, headers=s).status_code == 422


def test_identificacion_web_bloquea_despues_de_varios_intentos(armar_app):
    c, _ = armar_app()
    s = nueva_sesion(c)
    codigos = [c.post("/api/identificar", json={"documento": str(30000000 + i), "telefono": "1155550001"},
                      headers=s).status_code for i in range(6)]
    assert codigos == [401] * 5 + [429]


def test_respuesta_de_una_persona_llega_al_chat_web(armar_app):
    c, _ = armar_app()
    s = nueva_sesion(c)
    c.post("/api/chat", json={"texto": "quiero hablar con una persona"}, headers=s)
    conv_id = c.get("/admin", auth=ADMIN).text.count("/admin/conversaciones/")  # hay una sola
    assert conv_id >= 1
    r = c.post("/admin/conversaciones/1/responder", data={"texto": "Hola, soy Laura"}, auth=ADMIN, headers=MISMO_ORIGEN,
               follow_redirects=False)
    assert r.status_code == 303
    mensajes = c.get("/api/mensajes?desde=0", headers=s).json()["mensajes"]
    assert mensajes[-1] == {"id": mensajes[-1]["id"], "rol": "persona", "texto": "Hola, soy Laura"}


def test_pagina_del_chat_con_csp_y_nonce(armar_app):
    c, _ = armar_app(widget_origenes="https://tienda.com javascript:alert(1)")
    r = c.get("/chat")
    csp = r.headers["content-security-policy"]
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    assert f"<script nonce='{nonce}'>" in r.text
    assert "frame-ancestors https://tienda.com" in csp and "javascript" not in csp
    assert '<html lang="es">' in r.text and 'name="viewport"' in r.text


def test_widget_desactivado(armar_app):
    c, _ = armar_app(widget_activo=False)
    assert c.get("/chat").status_code == 404 and c.post("/api/sesion").status_code == 404


# ---------------------------------------------------------------- panel /admin

def test_panel_pide_clave(armar_app):
    c, _ = armar_app()
    assert c.get("/admin").status_code == 401
    assert c.get("/admin", auth=("admin", "mala")).status_code == 401
    assert c.get("/admin", headers={"Authorization": "Bearer clave-de-prueba"}).status_code == 200
    sin, _ = armar_app(admin_clave="")
    assert sin.get("/admin", auth=ADMIN).status_code == 503


def test_panel_muestra_conversacion_auditoria_y_costo_escapando_html(armar_app):
    ia = ProveedorGuion(llamar("consultar_stock", {"producto": "yerba"}), texto("Hay 42 unidades."))
    c, _ = armar_app(ia)
    cuerpo = aviso_whatsapp("<script>alert(1)</script> ¿hay yerba?")
    c.post("/webhook", content=cuerpo, headers=firmar(cuerpo))
    inicio = c.get("/admin", auth=ADMIN).text
    assert "Ana Gómez" in inicio and "US$ 0,0000" in inicio and "<script>alert" not in inicio
    detalle = c.get("/admin/conversaciones/1", auth=ADMIN).text
    assert "Consulta: Consultar stock" in detalle and "respondió" in detalle and "YER-1K" in detalle
    assert "&lt;script&gt;" in detalle and "<script>alert" not in detalle
    datos = c.get("/admin/api/conversaciones/1", auth=ADMIN).json()
    assert datos["llamadas"][0]["resultado"][0]["stock"] == 42


def test_acciones_del_panel_exigen_mismo_origen(armar_app):
    c, _ = armar_app()
    nueva_sesion(c)
    assert c.post("/admin/conversaciones/1/persona", auth=ADMIN).status_code == 403
    assert c.post("/admin/conversaciones/1/persona", auth=ADMIN, headers={"Origin": "https://malo.com"}).status_code == 403
    r = c.post("/admin/conversaciones/1/persona", auth=ADMIN, headers=MISMO_ORIGEN, follow_redirects=False)
    assert r.status_code == 303
    assert c.post("/admin/conversaciones/99/agente", auth=ADMIN, headers=MISMO_ORIGEN).status_code == 404


def test_devolver_al_agente_cierra_la_derivacion(armar_app):
    c, wa = armar_app()
    cuerpo = aviso_whatsapp("quiero hablar con una persona")
    c.post("/webhook", content=cuerpo, headers=firmar(cuerpo))
    assert "Para atender" in c.get("/admin", auth=ADMIN).text
    c.post("/admin/conversaciones/1/agente", auth=ADMIN, headers=MISMO_ORIGEN)
    otro = aviso_whatsapp("¿tienen café?", id_="wamid.9")
    c.post("/webhook", content=otro, headers=firmar(otro))
    assert "Café molido" in wa.enviados[-1].texto


def test_errores_internos_no_muestran_detalles(armar_app, monkeypatch):
    c, _ = armar_app()
    s = nueva_sesion(c)
    monkeypatch.setattr(c.app.state.agente, "procesar", lambda *a, **k: 1 / 0)
    r = c.post("/api/chat", json={"texto": "hola"}, headers=s)
    assert r.status_code == 500 and "ZeroDivision" not in r.text and r.json()["codigo"]


def test_salud_y_encabezados(armar_app):
    c, _ = armar_app()
    r = c.get("/salud")
    assert r.json() == {"estado": "ok", "ia": "falso", "herramientas": 6}
    assert r.headers["x-content-type-options"] == "nosniff"
