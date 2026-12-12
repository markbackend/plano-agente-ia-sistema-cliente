"""python -m agente.primera_conexion: prueba de SOLO LECTURA contra el sistema del cliente, con el paso exacto a hacer.

Todo con sistemas falsos: una base SQLite con vistas, una API con httpx.MockTransport y una planilla falsa.
"""

import sqlite3

import httpx
import pytest

from agente import primera_conexion as pc
from agente.adaptadores.rest import AdaptadorREST
from agente.adaptadores.sheets import AdaptadorSheets
from agente.adaptadores.sql import AdaptadorSQL
from agente.config import HERRAMIENTAS_DEMO


@pytest.fixture
def base(tmp_path):
    ruta = tmp_path / "erp.db"
    con = sqlite3.connect(ruta)
    con.executescript("""
        CREATE TABLE productos (codigo TEXT, nombre TEXT, stock INT, precio REAL, costo REAL);
        INSERT INTO productos VALUES ('YM1', 'Yerba', 42, 4850, 3000);
        CREATE VIEW agente_stock AS SELECT codigo, nombre, stock, precio FROM productos;
        CREATE VIEW agente_vacia AS SELECT codigo FROM productos WHERE 0;
    """)
    con.commit()
    con.close()
    return ruta


def sql(ruta, vistas, consultas=None):
    return AdaptadorSQL("base", f"sqlite:///{ruta.as_posix()}", consultas or {}, vistas)


def textos(resultados):
    return "\n".join(r.texto() for r in resultados)


def test_sql_vistas_que_se_leen_y_consultas_que_corren(base):
    ad = sql(base, ["agente_stock"], {"stock": {"sql": "SELECT nombre, stock FROM agente_stock WHERE codigo = :codigo"}})
    res = pc.probar_sql("base", ad)
    assert [r.estado for r in res] == ["ok", "ok"]
    assert "codigo, nombre, stock, precio" in res[0].detalle


def test_sql_vista_que_no_existe_dice_que_pedirle_al_informatico(base):
    res = pc.probar_sql("base", sql(base, ["agente_stock", "agente_clientes"]))
    falla = [r for r in res if r.estado == "falla"]
    assert len(falla) == 1 and "agente_clientes" in falla[0].que
    assert "CREATE VIEW agente_clientes" in falla[0].paso and "GRANT SELECT ON agente_clientes" in falla[0].paso


def test_sql_columna_que_no_existe(base):
    ad = sql(base, ["agente_stock"], {"stock": {"sql": "SELECT descripcion FROM agente_stock WHERE codigo = :codigo"}})
    falla = [r for r in pc.probar_sql("base", ad) if r.estado == "falla"]
    assert len(falla) == 1 and "la columna descripcion no está" in falla[0].paso


def test_sql_vista_vacia_es_aviso(base):
    res = pc.probar_sql("base", sql(base, ["agente_vacia"]))
    assert res[0].estado == "aviso" and "vacía" in res[0].detalle


def test_sql_no_escribe(base):
    ad = sql(base, ["agente_stock"])
    pc.probar_sql("base", ad)
    con = sqlite3.connect(base)
    assert con.execute("SELECT count(*) FROM productos").fetchone()[0] == 1


@pytest.mark.parametrize("error, esperado", [
    ('(psycopg.OperationalError) connection failed: FATAL: password authentication failed for user "lector"',
     "SISTEMA_SQL_URL"),
    ("(psycopg.errors.InsufficientPrivilege) permission denied for view agente_stock", "GRANT SELECT ON agente_stock TO"),
    ("could not connect to server: Connection refused", "VPN"),
    ("No module named 'psycopg'", "psycopg[binary]"),
    ('relation "agente_stock" does not exist', "CREATE VIEW agente_stock"),
])
def test_sql_errores_de_postgres_y_mysql_dan_el_paso(error, esperado):
    assert esperado in pc._paso_sql(error, "agente_stock", "lector")


# ---------------------------------------------------------------- API REST

class ApiFake:
    def __init__(self, respuesta):
        self.respuesta = respuesta
        self.pedidos: list[httpx.Request] = []

    def __call__(self, pedido):
        self.pedidos.append(pedido)
        r = self.respuesta
        if isinstance(r, Exception):
            raise r
        return r(pedido) if callable(r) else r


OPS = {"ver_pedido": {"metodo": "GET", "ruta": "/pedidos/{numero}", "respuesta": "data", "dueno": "cliente_id",
                      "campos": ["numero", "estado"]},
       "crear_pedido": {"metodo": "POST", "ruta": "/pedidos", "cuerpo": {"codigo": "{codigo}"}}}


def rest(api, auth=None):
    return AdaptadorREST("sistema", "https://erp.ejemplo.com/api", OPS, auth or {"tipo": "bearer", "token": "t0k"},
                         http=httpx.Client(transport=httpx.MockTransport(api)))


def test_rest_ok_solo_hace_get_con_la_autenticacion():
    api = ApiFake(httpx.Response(200, json={"data": {"numero": 1001, "estado": "enviado", "cliente_id": 1}}))
    res = pc.probar_rest("sistema", rest(api), {"numero": "1001"})
    assert [r.estado for r in res] == ["ok", "aviso"]  # el POST no se prueba
    assert [p.method for p in api.pedidos] == ["GET"]
    assert str(api.pedidos[0].url) == "https://erp.ejemplo.com/api/pedidos/1001"
    assert api.pedidos[0].headers["authorization"] == "Bearer t0k"


def test_rest_token_rechazado():
    res = pc.probar_rest("sistema", rest(ApiFake(httpx.Response(401))), {})
    assert res[0].estado == "falla" and "SISTEMA_API_TOKEN" in res[0].paso and "'bearer'" in res[0].paso


def test_rest_no_conecta():
    res = pc.probar_rest("sistema", rest(ApiFake(httpx.ConnectError("refused"))), {})
    assert res[0].estado == "falla" and "SISTEMA_API_URL" in res[0].paso and "VPN" in res[0].paso


def test_rest_404_con_valor_de_prueba_pide_un_dato_real():
    res = pc.probar_rest("sistema", rest(ApiFake(httpx.Response(404))), {})
    assert res[0].estado == "aviso" and "--valor numero=" in res[0].paso


def test_rest_404_con_valor_real_es_la_ruta():
    res = pc.probar_rest("sistema", rest(ApiFake(httpx.Response(404))), {"numero": "1001"})
    assert res[0].estado == "falla" and "ruta" in res[0].paso


def test_rest_respuesta_html():
    res = pc.probar_rest("sistema", rest(ApiFake(httpx.Response(200, text="<html>login</html>"))), {})
    assert res[0].estado == "falla" and "página web" in res[0].paso


def test_rest_respuesta_con_otra_envoltura():
    api = ApiFake(httpx.Response(200, json={"resultado": {"numero": 1, "estado": "x", "cliente_id": 1}}))
    res = pc.probar_rest("sistema", rest(api), {})
    assert res[0].estado == "falla" and "respuesta: data" in res[0].paso and "resultado" in res[0].detalle


def test_rest_campos_con_otro_nombre():
    api = ApiFake(httpx.Response(200, json={"data": {"nro": 1, "estado": "x", "id_cliente": 1}}))
    res = pc.probar_rest("sistema", rest(api), {})
    assert res[0].estado == "falla" and "cliente_id" in res[0].detalle and "numero" in res[0].detalle
    assert "id_cliente" in res[0].detalle


# ---------------------------------------------------------------- Google Sheets

def planilla(respuesta, token=lambda: "tok"):
    ops = {"saldo": {"rango": "'Saldos'!A:F", "filtro": {"cliente_id": "{cliente_id}"}, "dueno": "cliente_id",
                     "campos": ["saldo", "vencimiento"]}}
    return AdaptadorSheets("planilla", "ID123", ops, token, httpx.Client(transport=httpx.MockTransport(respuesta)))


def test_sheets_ok():
    ad = planilla(lambda r: httpx.Response(200, json={"values": [["cliente_id", "saldo", "vencimiento"], ["1", "0", ""]]}))
    res = pc.probar_sheets("planilla", ad)
    assert res[0].estado == "ok" and "1 filas" in res[0].detalle


def test_sheets_sin_compartir_dice_con_que_email():
    class Cred:
        service_account_email = "agente@proyecto.iam.gserviceaccount.com"

    class Token:
        _cred = Cred()

        def __call__(self):
            return "tok"

    res = pc.probar_sheets("planilla", planilla(lambda r: httpx.Response(403), Token()))
    assert res[0].estado == "falla" and "agente@proyecto.iam.gserviceaccount.com" in res[0].paso


def test_sheets_hoja_que_no_existe():
    res = pc.probar_sheets("planilla", planilla(lambda r: httpx.Response(400)))
    assert res[0].estado == "falla" and "'Saldos'" in res[0].paso


def test_sheets_planilla_que_no_existe():
    res = pc.probar_sheets("planilla", planilla(lambda r: httpx.Response(404)))
    assert "SHEETS_PLANILLA_ID" in res[0].paso


def test_sheets_columnas_que_faltan():
    ad = planilla(lambda r: httpx.Response(200, json={"values": [["cliente", "saldo"]]}))
    res = pc.probar_sheets("planilla", ad)
    assert res[0].estado == "falla" and "cliente_id" in res[0].detalle and "vencimiento" in res[0].detalle


def test_sheets_token_que_falla():
    def token():
        raise RuntimeError("invalid_grant")
    res = pc.probar_sheets("planilla", planilla(lambda r: httpx.Response(200), token))
    assert res[0].estado == "falla" and "GOOGLE_CREDENCIALES" in res[0].paso


# ---------------------------------------------------------------- comando completo

def test_comando_con_el_sistema_simulado(monkeypatch):
    for nombre in ("SISTEMA_SQL_URL", "SISTEMA_API_URL", "SHEETS_PLANILLA_ID", "SISTEMA_API_TOKEN"):
        monkeypatch.delenv(nombre, raising=False)
    salida: list[str] = []
    codigo = pc.main(["--herramientas", str(HERRAMIENTAS_DEMO), "--valor", "numero=1001"], escribir=salida.append)
    texto = "\n".join(salida)
    assert codigo == 0, texto
    assert "FALLA" not in texto and "sistema SIMULADO" in texto
    assert "vista v_stock" in texto and "GET /pedidos/{numero}" in texto and "'Cuentas corrientes'!A:E" in texto


def test_comando_con_yaml_que_no_carga(tmp_path):
    malo = tmp_path / "h.yaml"
    malo.write_text("adaptadores:\n  base: {tipo: nada}\n", encoding="utf-8")
    salida: list[str] = []
    assert pc.main(["--herramientas", str(malo)], escribir=salida.append) == 1
    assert "no carga" in "\n".join(salida)
