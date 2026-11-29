"""Base SQL de solo lectura: consultas fijas, vistas permitidas, parámetros enlazados y conexión que no escribe."""

import pytest

from agente.adaptadores.base import ErrorAdaptador, ErrorConfigAdaptador, NoEncontrado
from agente.adaptadores.sql import AdaptadorSQL, revisar_consulta
from agente.simulado import crear_base_demo
from conftest import HOY

VISTAS = {"v_stock", "v_clientes"}


@pytest.mark.parametrize("sql, motivo", [
    ("SELECT * FROM v_stock; DELETE FROM productos", "más de una sentencia"),
    ("SELECT * FROM v_stock -- comentario", "comentarios"),
    ("SELECT * FROM v_stock /* x */", "comentarios"),
    ("DELETE FROM v_stock", "no empieza con SELECT"),
    ("PRAGMA table_info(productos)", "no empieza con SELECT"),
    ("SELECT * FROM productos", "vistas_permitidas"),
    ("SELECT * FROM v_stock JOIN clientes ON 1 = 1", "vistas_permitidas"),
    ("SELECT load_extension('x') FROM v_stock", "prohibida"),
    ("WITH x AS (DELETE FROM v_stock RETURNING *) SELECT * FROM x", "prohibida"),
    ("SELECT * INTO copia FROM v_stock", "prohibida"),
])
def test_consultas_peligrosas_se_rechazan_al_arrancar(sql, motivo):
    with pytest.raises(ErrorConfigAdaptador, match=motivo):
        revisar_consulta("x", sql, VISTAS)


def test_consulta_con_cte_y_vista_permitida_pasa():
    sql = "WITH baratos AS (SELECT * FROM v_stock WHERE stock > 0) SELECT nombre FROM baratos;"
    assert revisar_consulta("x", sql, VISTAS) == sql.rstrip(";")


@pytest.fixture
def base(tmp_path):
    ruta = crear_base_demo(tmp_path / "sistema.db", HOY)
    return AdaptadorSQL("base", f"sqlite:///{ruta.as_posix()}", {
        "stock": {"sql": "SELECT codigo, nombre, stock FROM v_stock WHERE busqueda LIKE '%' || :producto || '%'"},
        "todo": "SELECT codigo FROM v_stock",
        "cliente": {"sql": "SELECT id, nombre FROM v_clientes WHERE documento = :documento", "una_fila": True},
        "con_dueno": {"sql": "SELECT id, nombre FROM v_clientes", "dueno": "id", "campos": ["nombre"]},
    }, ["v_stock", "v_clientes"], max_filas=3)


def test_lee_con_parametros_y_respeta_el_tope_de_filas(base):
    assert base.ejecutar("stock", {"producto": "yerba"})[0]["codigo"] == "YER-1K"
    assert len(base.ejecutar("todo", {})) == 3  # hay 5 productos, tope 3


def test_inyeccion_sql_en_el_parametro_no_hace_nada(base):
    with pytest.raises(NoEncontrado):
        base.ejecutar("cliente", {"documento": "x' OR '1'='1"})
    assert base.ejecutar("stock", {"producto": "' OR 1=1 --"}) == []


def test_parametros_que_la_consulta_no_usa_se_ignoran(base):
    assert base.ejecutar("todo", {"cliente_id": 1, "otro": "x"})


def test_la_conexion_no_puede_escribir(base):
    with base.motor.connect() as con:
        with pytest.raises(Exception, match="readonly|not authorized|attempt to write"):
            con.exec_driver_sql("DELETE FROM productos")


def test_el_autorizador_niega_lo_que_no_es_lectura(base):
    # Aunque una consulta peligrosa pasara la revisión, el autorizador de SQLite la frena.
    base.consultas["trampa2"] = {"sql": "ATTACH DATABASE 'otra.db' AS otra", "campos": None, "una_fila": False,
                                 "dueno": None}
    with pytest.raises(ErrorAdaptador):
        base.ejecutar("trampa2", {})


def test_dueno_filtra_filas_de_otros_y_campos_minimos(base):
    filas = base.ejecutar("con_dueno", {"cliente_id": 2})
    assert filas == [{"nombre": "Bruno Díaz"}]


def test_consulta_que_tarda_demasiado_se_corta(tmp_path):
    ruta = crear_base_demo(tmp_path / "s.db", HOY)
    lenta = AdaptadorSQL("b", f"sqlite:///{ruta.as_posix()}", {
        "lenta": "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT count(*) FROM n "
                 "JOIN v_stock ON 1 = 1"}, ["v_stock"], segundos_maximos=0.2)
    with pytest.raises(ErrorAdaptador):
        lenta.ejecutar("lenta", {})


def test_base_que_no_existe_o_sin_vistas_falla_al_arrancar(tmp_path):
    with pytest.raises(ErrorConfigAdaptador, match="no existe"):
        AdaptadorSQL("b", f"sqlite:///{(tmp_path / 'no.db').as_posix()}", {}, ["v"])
    with pytest.raises(ErrorConfigAdaptador, match="vistas_permitidas"):
        AdaptadorSQL("b", "sqlite:///x.db", {}, [])
