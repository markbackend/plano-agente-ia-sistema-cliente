"""Confirmación con vista previa (revisión de páginas, 28/11/2026).

Antes la persona confirmaba "Pedido de 2 unidad(es) del producto YER-1K": el código interno, sin nombre ni total.
Ahora el agente consulta el producto (solo lectura) antes de pedir el SÍ, y si el código no existe no prepara nada.
"""

from conftest import ProveedorGuion, conversacion, llamar


def test_confirmacion_muestra_nombre_precio_y_total(armar, catalogo):
    agente, _ = armar()
    cid = conversacion(agente)
    r = agente.procesar(cid, "Quiero comprar 2 yerba")
    assert "¿Lo confirmás?" in r.texto
    assert "Yerba mate" in r.texto and "YER-1K" not in r.texto
    assert "$ 4.850,00" in r.texto and "$ 9.700,00" in r.texto  # precio unitario y total
    assert catalogo.api_falsa.pedidos_recibidos == []


def test_codigo_inexistente_no_prepara_nada(armar, catalogo):
    agente, _ = armar(ProveedorGuion(llamar("crear_pedido", {"codigo": "NO-EXISTE", "cantidad": 1})))
    cid = conversacion(agente)
    r = agente.procesar(cid, "quiero 1 de lo que sea")
    assert "¿Lo confirmás?" not in (r.texto or "")
    agente.procesar(cid, "sí")
    assert catalogo.api_falsa.pedidos_recibidos == []
