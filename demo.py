"""Demo de 1 minuto, sin internet ni claves: IA falsa + sistema del cliente simulado.

    python demo.py

1. Una conversación por WhatsApp (cliente identificado por su número) y otra por la web (se identifica con
   documento y teléfono): stock, pedido propio y ajeno, saldo, compra con confirmación, turnos, inyección de prompt
   y pase a una persona. Al final, la auditoría de cada consulta al sistema.
2. Lo mismo pasando por el servidor real (FastAPI en memoria): webhook de WhatsApp firmado con HMAC y el panel /admin.
"""

import hashlib
import hmac
import json
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from agente import simulador
from agente.almacen import Almacen
from agente.app import crear_app
from agente.catalogo import cargar_catalogo
from agente.config import HERRAMIENTAS_DEMO, Config
from agente.ia import ProveedorFalso
from agente.whatsapp import ClienteConsola

SECRETO_DEMO = "secreto-demo"  # valor de ejemplo, no es un secreto real


def servidor(escribir=print) -> None:
    carpeta = Path(tempfile.mkdtemp(prefix="agente-demo-"))
    config = replace(Config(), base_datos=carpeta / "agente.db", admin_clave="demo", whatsapp_app_secret=SECRETO_DEMO,
                     nombre_negocio="Almacén Demo", dueno_telefono="5491199999999")
    hoy = datetime.now(timezone.utc).astimezone(ZoneInfo(config.zona_horaria)).date()
    catalogo = cargar_catalogo(HERRAMIENTAS_DEMO, hoy, carpeta, entorno={})
    wa = ClienteConsola()
    app = crear_app(config, ProveedorFalso(), Almacen(config.base_datos), catalogo, wa)
    c = TestClient(app)

    def whatsapp(texto: str, id_: str) -> None:
        cuerpo = json.dumps({"entry": [{"changes": [{"value": {"messages": [{
            "from": "5491155550002", "id": id_, "timestamp": "1764342000", "type": "text", "text": {"body": texto}}]}}]}]
        }).encode()
        firma = "sha256=" + hmac.new(SECRETO_DEMO.encode(), cuerpo, hashlib.sha256).hexdigest()
        r = c.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": firma, "Content-Type": "application/json"})
        escribir(f"+5491155550002: {texto}\n   webhook -> {r.status_code} | AGENTE: {wa.enviados[-1].texto}")

    whatsapp("¿Cómo viene mi pedido 1002?", "wamid.demo1")
    whatsapp("¿Tienen azúcar?", "wamid.demo2")
    falsa = c.post("/webhook", content=b'{"entry": []}', headers={"X-Hub-Signature-256": "sha256=falsa"})
    escribir(f"Aviso con firma falsa -> {falsa.status_code}")
    panel = c.get("/admin", auth=("admin", "demo"))
    escribir(f"Panel /admin -> {panel.status_code}, conversaciones: {panel.text.count('/admin/conversaciones/')}")
    auditoria = c.get("/admin/api/conversaciones/1", auth=("admin", "demo")).json()["llamadas"]
    for ll in auditoria:
        escribir(f"   auditoría: {ll['herramienta']} {ll['parametros']} -> {ll['estado']} ({ll['ms']} ms)")


def main() -> int:
    inicio = time.perf_counter()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    print("=" * 70 + "\n1) Conversaciones de ejemplo (IA falsa, sistema simulado)\n" + "=" * 70)
    codigo = simulador.main(["--guion"])
    print("\n" + "=" * 70 + "\n2) Por el servidor: webhook de WhatsApp firmado y panel /admin\n" + "=" * 70)
    servidor()
    print(f"\nDemo terminada en {time.perf_counter() - inicio:.1f} s. Para chatear vos: python -m agente.simulador --falsa")
    return codigo


if __name__ == "__main__":
    sys.exit(main())
