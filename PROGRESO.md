# Progreso del plano

- [x] Paso 0: carpeta vacía, se empieza de cero (2026-11-28).
- [x] Paso 1: guía leída (INDICE, 04, 15, 18); plano-chatbot-ia-whatsapp (ia.py, whatsapp.py, simulador.py, app.py),
  formato de plano-chatbot-documentos-ia. Doc oficial: Anthropic tool use, OpenAI function calling, Google Sheets
  values.get y límites. .venv creado. (APRENDIZAJE.md se escribe al final del paso 2 con lo leído.)
- [x] Paso 2 (código): agente/ config, adaptadores (sql, rest, sheets, base), simulado, catalogo, ia, verificacion,
  almacen, agente, whatsapp (copiado), paginas, estilo (copiado), app, simulador. herramientas.yaml, prompt_sistema.md.
  `python -m agente.simulador --guion` recorre todo bien.
- [x] Paso 3: 156 pruebas pasan (tests/: adaptador_sql, adaptador_rest_sheets, catalogo_verificacion, ia, agente,
  app, demo). demo.py corre en ~1 s. Bug encontrado por las pruebas: `WITH RECURSIVE n(x) AS` no se reconocía como CTE.
- [x] Paso 4: segunda vuelta
  - Instalación limpia (salidas/instalacion-limpia, venv nuevo): 156 pasan, demo OK.
  - Servidor real (uvicorn 127.0.0.1:8795): salud, chat web, identificación, compra con confirmación, pedido propio y
    ajeno, admin 401/200, webhook firma falsa 401 y firmado 200, 413, derivación. Apagado.
  - Capturas 1280/390 (admin, conversación, chat) miradas; clic real en el chat (identificarse, consultar, comprar, Sí).
    Arreglado: consultas fuera de orden en el panel, saludo duplicado por el refresco, parte del token de sesión a la
    vista, costo por día en UTC, nombres internos en el resumen, coma decimal, encabezado cortado.
  - revisar_entrega.py: valores de prueba marcados como secretos -> constantes. Solo falta README (paso 5).
  - Relectura: límite de intentos en /admin (fuerza bruta), límite por documento en la identificación, limpieza de
    intentos viejos. 162 pasan.
- [x] Paso 5: README.md, APRENDIZAJE.md, PLANO.json, ESTADO.json, LICENSE, .gitignore, .env.example, Procfile.
  revisar_entrega.py sin avisos. Instalación limpia repetida con el código final: 162 pasan, demo OK.
- [x] Paso 6: git init -b main, identidad local markbackend, commit inicial (41 archivos, sin .env/datos/salidas), remote origin. Sin push.
