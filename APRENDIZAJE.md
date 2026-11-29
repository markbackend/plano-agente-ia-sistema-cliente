# Aprendizaje antes de programar este plano

Fecha: 2026-11-28. Lo que leí, de dónde, y qué no pude confirmar.

## 1. Mi guía y los planos existentes

- `conocimiento/15-ia-en-backends.md`: proveedor real + falso con la misma interfaz; modelo, clave y timeout en `.env`;
  reintento acotado (429/5xx/529) respetando `retry-after`; respuesta de respaldo si la IA falla; topes de gasto;
  "la IA propone, el backend decide"; nunca acciones sensibles solo porque lo dijo la IA.
- `conocimiento/04-seguridad.md`: BOLA (`WHERE id = ? AND usuario_id = ?`, 404 al ajeno), lista blanca de campos
  (`extra="forbid"`), SQL con parámetros, rate limit con 429 y `Retry-After`, HMAC sobre el cuerpo crudo comparando
  BYTES (con texto, una firma no ASCII da 500), CSRF y CORS.
- `conocimiento/18-paginas-web.md`: estilo base, viewport, nada interno a la vista, mirar capturas en 1280 y 390,
  tocar el botón principal, lo irreversible no se pierde.
- `planos/plano-chatbot-ia-whatsapp`: copié `bot/whatsapp.py` (lectura de avisos, cliente de envío, cliente de
  consola) cambiando la comparación de firma a bytes; tomé la idea del reintento de `bot/ia.py`, el panel con clave
  Basic/Bearer y el simulador por consola. No modifiqué ese plano.
- `planos/plano-chatbot-documentos-ia`: formato de PLANO.json, ESTADO.json, PROGRESO.md y README.

## 2. Anthropic: tool use (Messages API)

Fuentes (leídas el 28/11/2026):
- https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview
- https://platform.claude.com/docs/en/agents-and-tools/tool-use/implement-tool-use (sirve "Define tools")
- https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls
- https://platform.claude.com/docs/en/agents-and-tools/tool-use/strict-tool-use
- https://platform.claude.com/docs/en/agents-and-tools/tool-use/parallel-tool-use
- https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons
- https://platform.claude.com/docs/en/about-claude/models/overview y .../pricing

Lo que aprendí y apliqué:
- `tools: [{name, description, input_schema, strict}]`. `name` cumple `^[a-zA-Z0-9_-]{1,128}$`. Con `strict: true`
  la entrada respeta el esquema (funciona en todos los modelos); igual valido todo en el backend.
- `tool_choice`: `auto` (lo que uso), `any`, `tool`, `none`. Ojo: en Opus 5.5 / Sonnet 5.5 `any` y `tool` dan 400
  ("Forced tool use not supported"): por eso uso `auto`.
- Respuesta: bloques `tool_use` `{id, name, input}` (puede venir texto antes) y `stop_reason: "tool_use"`. Otros
  `stop_reason`: `end_turn`, `max_tokens`, `stop_sequence`, `pause_turn`, `refusal`, `model_context_window_exceeded`.
- Devolver resultados: el turno del asistente tal cual, y después UN mensaje `user` con un `tool_result`
  `{tool_use_id, content, is_error}` por cada `tool_use`, y los `tool_result` PRIMERO (texto antes da 400). Si una
  llamada no se ejecuta, igual se le devuelve un `tool_result` con `is_error: true` (así lo hace el agente).
- Llamadas en paralelo activadas por defecto; todos los resultados en un solo mensaje.
- Si `stop_reason` es `max_tokens` y hay un `tool_use`, puede estar cortado: el agente NO lo ejecuta.
- Lo que devuelve una herramienta es contenido no confiable (inyección): va dentro del `tool_result`, nunca en el
  `system`. Así está hecho.
- Costo: se cobran como entrada las definiciones de herramientas, los bloques tool_use/tool_result y un prompt de
  sistema extra (~286 tokens en Haiku 5.5 con `auto`). `usage.input_tokens` / `usage.output_tokens`.
- Modelos y precios (USD por millón de tokens, entrada/salida): `claude-haiku-5-5` 0,10 / 0,50 (prompts de más de
  100k tokens: 0,50 / 2,50); `claude-sonnet-5-5` 2 / 10. Uso Haiku por defecto y dejo el precio en el `.env`.

## 3. OpenAI: function calling (Chat Completions)

Fuentes (platform.openai.com redirige a developers.openai.com):
- https://developers.openai.com/api/docs/guides/function-calling
- https://developers.openai.com/api/reference/resources/chat
- https://developers.openai.com/api/docs/models
- https://developers.openai.com/api/docs/deprecations

Lo que aprendí y apliqué:
- `tools: [{type: "function", function: {name, description, parameters, strict}}]`; `name` hasta 64 caracteres
  (por eso el catálogo exige `^[a-z][a-z0-9_]{2,63}$`, que sirve para los dos proveedores).
- `strict: true` exige `additionalProperties: false` y TODOS los campos en `required`; los opcionales se declaran
  como `["tipo", "null"]`. El proveedor convierte el esquema y saca los `null` de la respuesta.
- La respuesta trae `message.tool_calls[{id, type, function: {name, arguments}}]` con `arguments` como TEXTO JSON,
  que puede venir mal formado: si no se puede leer, la llamada se rechaza (no se adivina). `finish_reason`:
  `tool_calls`, `stop`, `length`...
- Resultados: el mensaje del asistente con sus `tool_calls` y después un `{role: "tool", tool_call_id, content}` por
  cada llamada. `max_completion_tokens` (`max_tokens` está deprecado). `usage.prompt_tokens` / `completion_tokens`.
- `gpt-4.1-mini` se apaga el 14/01/2027; el reemplazo recomendado es `gpt-6-luna` (0,10 / 0,50). Los modelos
  `gpt-6.2-astra` y `gpt-6.1-sol` exigen la Responses API para herramientas.

## 4. Google Sheets API v4 (values.get)

Fuentes:
- https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets.values/get
- https://developers.google.com/workspace/sheets/api/limits
- https://developers.google.com/workspace/sheets/api/guides/concepts
- https://developers.google.com/identity/protocols/oauth2/scopes#sheets

Lo que aprendí y apliqué:
- `GET https://sheets.googleapis.com/v4/spreadsheets/{id}/values/{rango}` con `majorDimension`,
  `valueRenderOption` (`FORMATTED_VALUE` | `UNFORMATTED_VALUE` | `FORMULA`) y `dateTimeRenderOption`.
- Respuesta `{range, majorDimension, values}`: las filas y celdas vacías del FINAL no vienen (filas de largo
  distinto): el adaptador completa con "".
- Hojas con espacios van entre comillas simples (`'Cuentas corrientes'!A:E`). El rango va codificado en la URL.
- Cuotas: 60 lecturas por minuto por usuario y 300 por proyecto; al pasarse, 429 y backoff exponencial con jitter.
  El adaptador guarda cada rango 30 s en memoria y reintenta una vez. Tamaño recomendado: hasta 2 MB.
- Alcance mínimo: `https://www.googleapis.com/auth/spreadsheets.readonly`.

## 5. Lo que NO pude confirmar

- Los valores por defecto de `valueRenderOption` y `dateTimeRenderOption` (salen como enlaces en la doc); por eso los
  mando siempre explícitos.
- Nada se probó contra las APIs reales (no hay claves): los formatos se probaron con transportes falsos que imitan la
  documentación.
- `SET TRANSACTION READ ONLY` en PostgreSQL/MySQL vía SQLAlchemy: está implementado pero solo se probó SQLite.

## 5b. Revisión (28/11/2026): lo que se volvió a leer en la doc oficial

- **OpenAI, gpt-6-luna** (https://developers.openai.com/api/docs/models/gpt-6-luna): "Chat Completions supports function
  calling only with `reasoning_effort` set to `none`" y el default es `medium`. El código no lo mandaba: con el modelo
  por defecto las herramientas no iban a andar. Ahora se manda `reasoning_effort: "none"` (`OPENAI_REASONING_EFFORT`).
  Resto confirmado: strict con `additionalProperties: false` y todo en `required`, `max_completion_tokens`, nombres
  de hasta 64, `gpt-4.1-mini-2025-04-14` se apaga el 14/01/2027 con reemplazo `gpt-6-luna` (0,10 / 0,50).
- **Anthropic**: todo confirmado (strict en todos los modelos, `any`/`tool` dan 400 en Opus 5.5 y Sonnet 5.5, orden
  de `tool_result`, stop_reasons, precios de Haiku 5.5 y Sonnet 5.5, 286 tokens extra). Los ejemplos de la doc ahora
  usan `anthropic-version: 2026-10-21`; la página de versiones (https://platform.claude.com/docs/en/api/versioning)
  sigue tratando `2023-06-01` como válida, sin fecha de baja, y 2026-10-21 no cambia tool use ni la respuesta (solo
  prohíbe `temperature`/`top_p`/`top_k`, que este código no manda). Se deja `2023-06-01`.
- **Meta**: v27.0 es la última (04/11/2026); botones: máximo 3, título 20, id 256, cuerpo 1024; firma
  `X-Hub-Signature-256`; respuesta `interactive.button_reply`. Todo coincide.
- **Google**: confirmado que hay que compartir la planilla con el email de la cuenta de servicio
  (https://developers.google.com/workspace/guides/create-credentials: "Direct document sharing of a file or folder
  with the service account's email address"). Cuotas 300/min por proyecto y 60/min por usuario, filas vacías del
  final omitidas, alcance `spreadsheets.readonly`: coinciden. Los defaults de render siguen sin leerse (se mandan
  explícitos).

## 6. Trampas que tuve en cuenta

- La IA puede "obedecer" una inyección y pedir datos de otro cliente: `cliente_id` no es un parámetro que la IA
  pueda mandar (el backend lo inyecta) y el dueño del recurso se verifica en la respuesta del sistema.
- La IA puede decir "listo, ya reservé" sin haber hecho nada, o "confirmar" sola: las acciones que modifican quedan
  pendientes y solo se ejecutan con un mensaje de la PERSONA ("sí" o el botón), con clave de idempotencia.
- La IA puede inventar un precio: la respuesta se controla contra los números de los resultados.
- SQLAlchemy corre un `PRAGMA` al conectar: el autorizador de SQLite se instala solo durante cada consulta
  (si no, la conexión falla con "not authorized"; lo vi al probar).
