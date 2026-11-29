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

## Revisión (28/11/2026, otra persona que no lo hizo)

Instalación limpia (`git clone` a `salidas/revision`, venv nuevo, README al pie de la letra): 162 pasan, demo OK.
Después: lectura del código entero, servidor real (`salidas/servidor_revision.py` + `cargar_revision.py`), capturas
en 1280 y 390 px (`salidas/revision-capturas/`) y doc oficial releída (APRENDIZAJE.md, sección 5b).

Bugs encontrados, cada uno con su prueba en `tests/test_revision.py` escrita ANTES del arreglo (fallaba):

1. **Control de números dejaba pasar un precio 100 veces más caro.** "4850.00" del sistema se leía también como
   485000 (formato argentino), así que "$ 485.000" pasaba. Ahora un punto es separador de miles solo si le siguen
   grupos de 3 dígitos (`verificacion.py`).
2. **Repetir un dato ya dado se descartaba como inventado** ("¿me repetís el precio?"): solo contaban como respaldo
   los mensajes del cliente. Ahora también las respuestas anteriores del agente o de una persona.
3. **Teléfono compartido = datos ajenos.** `cliente_por_telefono` tenía `LIMIT 1`: si dos clientes comparten el número
   (familia, empresa), WhatsApp identificaba al primero. Ahora `LIMIT 2` y si hay más de uno no identifica.
4. **Acción pendiente a nombre de otro.** Pedido preparado como Ana, la sesión web se identifica como Bruno, "sí" ->
   el pedido salía a nombre de Bruno. Ahora cambiar de cliente cancela lo pendiente.
5. **Derivaba de más:** "quiero hacer un pedido para otra persona" pasaba a un humano. (También en la IA falsa.)
6. **Tabla no permitida después de una coma:** `FROM v_stock, clientes` pasaba el control de `vistas_permitidas`.
   Ahora se revisan todas las tablas del FROM, JOIN y subconsultas.
7. **413 salteable con envío "chunked"** (sin Content-Length). Nuevo middleware `LimiteCuerpo`.
8. **Detrás de un proxy (Render, Railway) los límites por IP eran globales**: el visitante 31 de la hora no podía
   abrir el chat y 5 identificaciones fallidas de cualquiera bloqueaban a todos. Nuevo `PROXIES_DELANTE`.
9. **OpenAI con gpt-6-luna no iba a usar herramientas**: la doc dice que en Chat Completions hace function calling solo
   con `reasoning_effort: "none"` (default `medium`). Se manda (`OPENAI_REASONING_EFFORT`).
10. **(servidor real) Varios hilos rompían el adaptador SQL**: "Cannot operate on a closed database" y hasta un
    "access violation" que tira el proceso. `sqlite://` usaba SingletonThreadPool; ahora QueuePool.
11. **(servidor real) Mensajes seguidos de la misma persona se procesaban en paralelo**: "¿Lo confirmás?" repetido 4
    veces y el "sí" antes que la pregunta. Ahora un candado por conversación (las distintas siguen en paralelo).
12. **(capturas) En 390 px los botones Sí/No quedaban escondidos** debajo del borde del chat; "1 mssin parámetros"
    pegado en el panel; el "$" quedaba solo al final de la línea. Estas pruebas se escribieron junto con el arreglo
    (lo encontraron las capturas, no una prueba previa).

Doc oficial: Anthropic, Meta y Google coinciden con el README. Lo nuevo: gpt-6-luna (punto 9) y que compartir la
planilla con la cuenta de servicio sí está en la doc de Google. Se deja `anthropic-version: 2023-06-01` (sigue válida).

Pruebas: 162 antes -> 194 después, 0 fallan. Sin probar: APIs reales (sin claves), PostgreSQL/MySQL, un PaaS real con
`PROXIES_DELANTE`, números de un dígito inventados.
