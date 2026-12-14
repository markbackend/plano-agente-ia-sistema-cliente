"""Fallas silenciosas que aparecen al conectar el plano al sistema real de una pyme argentina (revisión 14/12/2026).

a) Teléfonos argentinos: "011 15 5555-0001" o "0351 15 555-1234" no coincidían con el sistema (últimos 10 dígitos
   con el 15 adentro): nadie quedaba identificado y nada lo avisaba.
b) Planilla con títulos como la gente los escribe ("Cliente ID", "Último pago"): el filtro no encontraba la columna
   y respondía siempre "no encontrado".
c) El mismo cliente con distinto formato en dos fuentes ("000123" en la base, 123 en la API o la planilla, 7.0 en
   un JSON): verificación de dueño y filtros lo trataban como otro cliente.
d) APIs con datos anidados ({"cliente": {"id": 7}}): dueno: cliente.id no se podía declarar.
e) Base MySQL o SQL Server: `||` en MySQL es OR (la búsqueda devuelve cualquier cosa), SQL Server no tiene LIMIT, y
   sin el driver instalado el programa se caía con un traceback en vez de decir qué instalar.
f) primera_conexion no probaba la identificación: el error de (a) aparecía recién en producción.
"""

import sqlite3

import httpx
import pytest

from agente import primera_conexion as pc
from agente.adaptadores.base import ErrorAdaptador, ErrorConfigAdaptador, NoEncontrado
from agente.adaptadores.rest import AdaptadorREST
from agente.adaptadores.sheets import AdaptadorSheets
from agente.adaptadores.sql import AdaptadorSQL
from agente.agente import Agente
from agente.catalogo import Catalogo


# ---------------------------------------------------------------- a) teléfonos argentinos

@pytest.mark.parametrize("escrito, esperado", [
    ("5491155550001", "1155550001"),          # WhatsApp
    ("+54 9 11 5555-0001", "1155550001"),
    ("11 5555-0001", "1155550001"),
    ("011 15 5555-0001", "1155550001"),       # con 0 y 15
    ("11 15 5555 0001", "1155550001"),
    ("54 11 15 5555 0001", "1155550001"),
    ("0351 15 555-1234", "3515551234"),       # Córdoba (área de 3)
    ("+54 9 351 555-1234", "3515551234"),
    ("0223 15 555-1234", "2235551234"),       # Mar del Plata
    ("02954 15 55-1234", "2954551234"),       # Santa Rosa (área de 4)
    ("598 99 123 456", "9899123456"),         # otro país: últimos 10, como antes
])
def test_telefono_argentino_sin_0_ni_15(escrito, esperado):
    assert Agente.telefono10(escrito) == esperado


def test_web_identifica_aunque_escriba_0_y_15(armar):
    agente, _ = armar()
    web = agente.almacen.conversacion("web", "web-tel", agente.reloj())["id"]
    assert agente.identificar_por_documento(web, "30111222", "011 15 5555-0001", "1.1.1.1") == "ok"


# ---------------------------------------------------------------- b) y c) planilla con títulos reales

def planilla(valores, ops=None):
    ops = ops or {"saldo": {"rango": "'Saldos'!A:F", "filtro": {"cliente_id": "{cliente_id}"}, "dueno": "cliente_id",
                            "campos": ["saldo", "ultimo_pago"], "una_fila": True}}
    return AdaptadorSheets("planilla", "ID", ops, lambda: "tok",
                           httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"values": valores}))))


def test_planilla_con_titulos_con_mayusculas_espacios_y_tildes():
    ad = planilla([["Cliente ID", "Saldo", "Último pago "], ["7", "$ 1.500,00", "01/12/2026"]])
    assert ad.ejecutar("saldo", {"cliente_id": 7}) == {"saldo": "$ 1.500,00", "ultimo_pago": "01/12/2026"}


def test_planilla_sin_la_columna_es_error_de_configuracion_y_no_no_encontrado():
    ad = planilla([["Nro de cliente", "Saldo"], ["7", "100"]])
    with pytest.raises(ErrorAdaptador, match="cliente_id") as e:
        ad.ejecutar("saldo", {"cliente_id": 7})
    assert not isinstance(e.value, NoEncontrado)


def test_planilla_numero_de_cliente_con_ceros_adelante():
    ad = planilla([["cliente_id", "saldo", "ultimo_pago"], ["123", "100", ""]])
    assert ad.ejecutar("saldo", {"cliente_id": "000123"})["saldo"] == "100"
    with pytest.raises(NoEncontrado):
        ad.ejecutar("saldo", {"cliente_id": "1230"})


def test_primera_conexion_dice_el_titulo_exacto_a_poner():
    ad = planilla([["Nro de cliente", "Saldo", "Ult. pago"]])
    res = pc.probar_sheets("planilla", ad)
    assert res[0].estado == "falla"
    assert "cambiá cliente_id por 'Nro de cliente'" in res[0].paso
    assert "ultimo_pago por 'Ult. pago'" in res[0].paso


def test_primera_conexion_acepta_titulos_con_mayusculas_y_tildes():
    ad = planilla([["Cliente ID", "Saldo", "Último pago"], ["7", "1", ""]])
    assert pc.probar_sheets("planilla", ad)[0].estado == "ok"


# ---------------------------------------------------------------- c) y d) API con ids de otro tipo y datos anidados

def rest(respuesta, ops):
    return AdaptadorREST("erp", "https://erp.ejemplo.com", ops, {"tipo": "bearer", "token": "t"},
                         http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=respuesta))))


OP_ANIDADA = {"ver": {"metodo": "GET", "ruta": "/pedidos/{numero}", "respuesta": "data.pedido",
                      "dueno": "cliente.id", "campos": ["numero", "estado", "cliente.nombre"]}}
ANIDADO = {"data": {"pedido": {"numero": 5, "estado": "listo", "costo": 9, "cliente": {"id": 7, "nombre": "Ana"}}}}


def test_api_con_dueno_y_campos_anidados():
    a = rest(ANIDADO, OP_ANIDADA)
    assert a.ejecutar("ver", {"numero": 5, "cliente_id": 7}) == {"numero": 5, "estado": "listo", "cliente.nombre": "Ana"}
    with pytest.raises(NoEncontrado):
        a.ejecutar("ver", {"numero": 5, "cliente_id": 8})


@pytest.mark.parametrize("en_api, identificado", [("000123", 123), (123.0, "123"), (" 123 ", "000123")])
def test_mismo_cliente_con_otro_formato_de_numero(en_api, identificado):
    ops = {"ver": {"metodo": "GET", "ruta": "/p/{numero}", "dueno": "cliente_id", "campos": ["numero"]}}
    assert rest({"numero": 5, "cliente_id": en_api}, ops).ejecutar("ver", {"numero": 5, "cliente_id": identificado}) \
        == {"numero": 5}


def test_primera_conexion_reconoce_campos_anidados():
    res = pc.probar_rest("erp", rest(ANIDADO, OP_ANIDADA), {"numero": "5"})
    assert res[0].estado == "ok", res[0].texto()


# ---------------------------------------------------------------- e) MySQL, SQL Server y drivers

CONSULTA = {"stock": {"sql": "SELECT codigo, nombre FROM agente_stock WHERE nombre LIKE '%' || :producto || '%' "
                             "ORDER BY nombre LIMIT 5"}}


def test_mysql_con_doble_barra_dice_la_consulta_corregida():
    with pytest.raises(ErrorConfigAdaptador) as e:
        AdaptadorSQL("base", "mysql+pymysql://lector:x@host/erp", CONSULTA, ["agente_stock"])
    assert "CONCAT('%', :producto, '%')" in str(e.value)
    assert "Arreglo:" in str(e.value)


def test_sql_server_sin_limit_ni_doble_barra():
    with pytest.raises(ErrorConfigAdaptador) as e:
        AdaptadorSQL("base", "mssql+pyodbc://lector:x@host/erp?driver=ODBC+Driver+18+for+SQL+Server", CONSULTA,
                     ["agente_stock"])
    texto = str(e.value)
    assert "SELECT TOP 5 codigo, nombre FROM agente_stock WHERE nombre LIKE '%' + :producto + '%' ORDER BY nombre" \
        in texto
    assert "LIMIT" not in texto.split("Arreglo:")[1]


@pytest.mark.parametrize("url, instalar", [
    ("postgresql+psycopg://lector:x@host/erp", "psycopg[binary]"),
    ("postgresql://lector:x@host/erp", "psycopg[binary]"),
    ("mysql+pymysql://lector:x@host/erp", "pymysql"),
    ("mysql://lector:x@host/erp", "pymysql"),
    ("mssql+pyodbc://lector:x@host/erp?driver=ODBC+Driver+18+for+SQL+Server", "pyodbc"),
])
def test_sin_driver_dice_que_instalar(url, instalar):
    ok = {"stock": {"sql": "SELECT codigo FROM agente_stock WHERE codigo = :codigo"}}
    with pytest.raises(ErrorConfigAdaptador) as e:
        AdaptadorSQL("base", url, ok, ["agente_stock"])
    assert f"pip install {instalar}" in str(e.value)


def test_primera_conexion_lee_una_fila_segun_la_base():
    assert pc.una_fila("mssql", "agente_stock") == "SELECT TOP 1 * FROM agente_stock"
    assert pc.una_fila("postgresql", "agente_stock") == "SELECT * FROM agente_stock LIMIT 1"


# ---------------------------------------------------------------- f) primera_conexion prueba la identificación

@pytest.fixture
def con_clientes(tmp_path):
    ruta = tmp_path / "erp.db"
    con = sqlite3.connect(ruta)
    con.executescript("""
        CREATE TABLE clientes (id INT, nombre TEXT, telefono TEXT);
        INSERT INTO clientes VALUES (1, 'Ana', '1155550001'), (2, 'Bruno', '11 15 5555-0002'),
                                    (3, 'Carla', '1155550003'), (4, 'Hijo de Carla', '1155550003');
        CREATE VIEW agente_clientes AS SELECT id, nombre, substr(telefono, -10) AS telefono10 FROM clientes;
    """)
    con.commit()
    con.close()
    ad = AdaptadorSQL("base", f"sqlite:///{ruta.as_posix()}",
                      {"cliente_por_telefono": "SELECT id, nombre FROM agente_clientes WHERE telefono10 = :telefono LIMIT 2"},
                      ["agente_clientes"])
    return Catalogo({}, {"base": ad}, {"adaptador": "base", "por_telefono": "cliente_por_telefono"})


def test_identificacion_ok(con_clientes):
    r = pc.probar_identificacion(con_clientes, {"telefono": "+54 9 11 5555-0001"})
    assert r[0].estado == "ok" and "Ana" in r[0].detalle


def test_identificacion_que_no_encuentra_dice_que_10_digitos_buscar(con_clientes):
    r = pc.probar_identificacion(con_clientes, {"telefono": "011 15 5555-0002"})
    assert r[0].estado == "falla"
    assert "1155550002" in r[0].paso and "15" in r[0].paso


def test_identificacion_compartida_y_sin_telefono(con_clientes):
    assert pc.probar_identificacion(con_clientes, {"telefono": "1155550003"})[0].estado == "aviso"
    r = pc.probar_identificacion(con_clientes, {})
    assert r[0].estado == "aviso" and "--valor telefono=" in r[0].paso
