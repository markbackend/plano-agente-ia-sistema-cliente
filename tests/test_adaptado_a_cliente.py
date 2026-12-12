"""Bugs que aparecieron al adaptar el plano a un cliente (prueba del motor local, 12/12/2026).

a) El demo y el simulador leían el herramientas.yaml de la raíz: adaptado al cliente (otras vistas) corrían contra
   el sistema simulado y fallaban con "no such table: agente_clientes". Ahora usan ejemplos/herramientas_demo.yaml.
b) La API REST aceptaba http:// (el token viajaba sin cifrar) aunque el mensaje decía https.
c) Una operación con `dueno: cliente_id` en una herramienta sin `requiere_cliente: true` se aceptaba y después
   respondía siempre "no encontrado".
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agente.adaptadores.base import ErrorConfigAdaptador
from agente.adaptadores.rest import AdaptadorREST
from agente.catalogo import cargar_catalogo
from conftest import HOY, RAIZ

YAML_CLIENTE = """adaptadores:
  base:
    tipo: sql
    url: ${SISTEMA_SQL_URL:-falso}
    max_filas: 10
    vistas_permitidas: [agente_materiales, agente_clientes]
    consultas:
      stock_material:
        sql: >
          SELECT codigo, descripcion, unidad, stock, precio FROM agente_materiales
          WHERE descripcion LIKE '%' || :material || '%' ORDER BY descripcion LIMIT 5
      cliente_por_telefono:
        sql: SELECT id, razon_social AS nombre FROM agente_clientes WHERE telefono10 = :telefono LIMIT 2
  sistema:
    tipo: rest
    url_base: ${SISTEMA_API_URL:-falso}
    autenticacion: {tipo: encabezado, nombre: X-Api-Key, valor: "${SISTEMA_API_TOKEN:-token-demo-no-es-secreto}"}
    operaciones:
      ver_entrega:
        metodo: GET
        ruta: /v1/entregas/{numero}
        respuesta: resultado
        dueno: cliente_id
        campos: [numero, fecha_entrega, estado, direccion_obra]
identificacion:
  adaptador: base
  por_telefono: cliente_por_telefono
herramientas:
  - nombre: consultar_stock
    descripcion: Stock de un material.
    adaptador: base
    operacion: stock_material
    parametros:
      material: {tipo: texto, min: 2, max: 60}
  - nombre: estado_entrega
    descripcion: Estado de una entrega del cliente identificado.
    adaptador: sistema
    operacion: ver_entrega
    requiere_cliente: true
    parametros:
      numero: {tipo: entero, min: 1, max: 99999999, descripcion: "Número de remito"}
"""


@pytest.fixture
def proyecto_de_cliente(tmp_path) -> Path:
    """Copia del plano con herramientas.yaml ya adaptado a otro cliente (como queda en trabajos/<id>/)."""
    destino = tmp_path / "trabajo"
    shutil.copytree(RAIZ / "agente", destino / "agente", ignore=shutil.ignore_patterns("__pycache__"))
    if (RAIZ / "ejemplos").is_dir():
        shutil.copytree(RAIZ / "ejemplos", destino / "ejemplos")
    for archivo in ("demo.py", "prompt_sistema.md"):
        shutil.copy2(RAIZ / archivo, destino / archivo)
    (destino / "herramientas.yaml").write_text(YAML_CLIENTE, encoding="utf-8")
    return destino


def correr(carpeta: Path, *args: str, entrada: str = "") -> str:
    entorno = {k: v for k, v in os.environ.items()
               if k not in ("HERRAMIENTAS", "PROMPT_SISTEMA", "PROVEEDOR_IA") and not k.startswith(("SISTEMA_", "SHEETS_"))}
    r = subprocess.run([sys.executable, *args], cwd=carpeta, input=entrada, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120, env={**entorno, "PYTHONIOENCODING": "utf-8"})
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return r.stdout


def test_yaml_del_cliente_carga(proyecto_de_cliente, tmp_path):
    cargar_catalogo(proyecto_de_cliente / "herramientas.yaml", HOY, tmp_path, entorno={})


def test_demo_anda_con_el_yaml_adaptado_al_cliente(proyecto_de_cliente):
    salida = correr(proyecto_de_cliente, "demo.py")
    assert "hay 42 unidades" in salida and "Panel /admin -> 200" in salida
    assert "no such table" not in salida


def test_simulador_anda_con_el_yaml_adaptado_al_cliente(proyecto_de_cliente):
    salida = correr(proyecto_de_cliente, "-m", "agente.simulador", "--falsa", entrada="¿tienen café?\n/salir\n")
    assert "Café molido" in salida


def test_simulador_puede_usar_el_yaml_del_cliente_si_se_pide(proyecto_de_cliente):
    salida = correr(proyecto_de_cliente, "-m", "agente.simulador", "--falsa", "--herramientas", "herramientas.yaml",
                    entrada="/salir\n")
    assert "herramientas.yaml" in salida


# ---------------------------------------------------------------- b) https obligatorio

@pytest.mark.parametrize("url", ["http://erp.cliente.com/api", "http://192.168.1.10:8080"])
def test_api_por_http_se_rechaza_con_el_valor_exacto(url):
    with pytest.raises(ErrorConfigAdaptador) as e:
        AdaptadorREST("sistema", url, {})
    assert "Arreglo: poné SISTEMA_API_URL=" + url.replace("http://", "https://") in str(e.value)


@pytest.mark.parametrize("url", ["https://erp.cliente.com/api", "http://localhost:8000", "http://127.0.0.1:9000/api"])
def test_https_o_local_se_aceptan(url):
    AdaptadorREST("sistema", url, {})


def test_url_sin_esquema_dice_el_valor_exacto():
    with pytest.raises(ErrorConfigAdaptador) as e:
        AdaptadorREST("sistema", "erp.cliente.com/api", {})
    assert "Arreglo: poné SISTEMA_API_URL=https://erp.cliente.com/api" in str(e.value)


# ---------------------------------------------------------------- c) dueno sin requiere_cliente

def test_dueno_sin_requiere_cliente_se_rechaza_al_cargar(tmp_path):
    yaml = tmp_path / "h.yaml"
    yaml.write_text(YAML_CLIENTE.replace("    operacion: ver_entrega\n    requiere_cliente: true\n",
                                         "    operacion: ver_entrega\n"), encoding="utf-8")
    with pytest.raises(ErrorConfigAdaptador) as e:
        cargar_catalogo(yaml, HOY, tmp_path, entorno={})
    assert "Arreglo: agregá requiere_cliente: true en la herramienta estado_entrega" in str(e.value)


def test_dueno_sin_requiere_cliente_en_planilla_y_sql(tmp_path):
    texto = (RAIZ / "ejemplos" / "herramientas_demo.yaml").read_text(encoding="utf-8")
    sin = texto.replace("    operacion: saldo\n    requiere_cliente: true\n", "    operacion: saldo\n")
    assert sin != texto
    yaml = tmp_path / "h.yaml"
    yaml.write_text(sin, encoding="utf-8")
    with pytest.raises(ErrorConfigAdaptador, match="agregá requiere_cliente: true en la herramienta saldo_cuenta"):
        cargar_catalogo(yaml, HOY, tmp_path, entorno={})
