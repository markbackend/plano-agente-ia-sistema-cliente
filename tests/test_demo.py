"""El demo y el simulador corren solos, sin internet, y muestran lo importante."""

import time

import demo
from agente import simulador


def test_demo_completo_en_menos_de_un_minuto(capsys):
    inicio = time.perf_counter()
    assert demo.main() == 0
    salida = capsys.readouterr().out
    assert time.perf_counter() - inicio < 60
    for esperado in ("hay 42 unidades", "No se encontró", "¿Lo confirmás?", "quedó registrado con el número 1004",
                     "Turnos libres", "no hice nada", "identificado como Carla Núñez", "Derivada a una persona",
                     "webhook -> 200", "Aviso con firma falsa -> 401", "Panel /admin -> 200"):
        assert esperado in salida, esperado


def test_simulador_interactivo():
    entradas = iter(["¿tienen café?", "/web", "¿cuál es mi saldo?", "/identificar 28999888 1155550002",
                     "¿cuál es mi saldo?", "/auditoria", "/salir"])
    salida: list[str] = []
    assert simulador.main(["--falsa"], leer=lambda _: next(entradas), escribir=salida.append) == 0
    texto = "\n".join(salida)
    assert "Café molido" in texto and "Identificarme" in texto and "$ 0,00" in texto and "saldo_cuenta" in texto
