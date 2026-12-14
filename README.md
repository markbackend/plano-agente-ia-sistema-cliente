# Agente de IA que consulta el sistema del cliente (stock, pedidos, deudas, turnos)

Asistente por WhatsApp y por la web que responde con **datos vivos** del sistema del negocio: stock y precio de un
producto, estado de un pedido, saldo de la cuenta corriente, turnos libres. También prepara pedidos y reservas, que
solo se hacen cuando la persona confirma. Si no puede resolver algo, pasa la conversación a alguien del equipo con un
resumen.

Hecho en Python 3.12 + FastAPI + SQLite. La IA es Claude (tool use) u OpenAI (function calling), y trae una IA falsa
determinística para probar todo sin claves ni internet.

## Qué resuelve

Los chatbots comunes contestan con un texto fijo o con documentos. Este consulta el sistema real en el momento:

- "¿Tienen yerba?" -> consulta la base -> "Yerba mate suave 1 kg: hay 42 unidades, precio $ 4.850,00."
- "¿Cómo viene mi pedido 1001?" -> consulta la API del sistema, pero solo muestra pedidos de esa persona.
- "¿Cuánto debo?" -> lee la planilla de cuentas corrientes (Google Sheets).
- "Reservame mañana a las 10:30" -> "Turno el 29/11/2026 a las 10:30. ¿Lo confirmás?" -> "Sí" -> reserva hecha.

Sirve para comercios, distribuidoras, consultorios, importadoras o cualquier negocio que ya tenga un sistema
(ERP, sistema de gestión, turnero, planilla) y reciba muchas consultas repetidas por WhatsApp.

### Pedidos reales de Workana que cubre

- Asistente híbrido IA + humano conectado al sistema del cliente (488-976 USD).
- Gestión financiera con IA: consultar saldos, vencimientos y pagos.
- Agentes para una importadora: stock, estado de pedidos y reservas.

## Cómo funciona

```
Cliente (WhatsApp / web)
   -> Agente: arma el prompt y le pasa a la IA SOLO nombre, descripción y parámetros de cada herramienta
   -> la IA pide una herramienta, por ejemplo estado_pedido(numero=1001)
   -> el backend controla: ¿existe esa herramienta? ¿los parámetros son válidos? ¿la persona está identificada?
   -> adaptador: base SQL de solo lectura | API REST | Google Sheets   (cliente_id lo pone el backend)
   -> resultado como DATO para la IA -> respuesta -> control de números -> cliente
   -> todo queda en la auditoría del panel /admin (parámetros, resultado, duración, costo de IA)
```

Las herramientas se declaran en `herramientas.yaml`, sin tocar código:

```yaml
- nombre: estado_pedido
  descripcion: Devuelve el estado de un pedido del cliente identificado.
  adaptador: sistema          # la API REST
  operacion: ver_pedido       # GET /pedidos/{numero}, con dueno: cliente_id
  requiere_cliente: true
  parametros:
    numero: {tipo: entero, min: 1, max: 99999999}
```

## Estructura

```
agente/
  agente.py        bucle con la IA: herramientas, confirmaciones, topes, derivación, auditoría
  catalogo.py      lee herramientas.yaml, lista blanca y validación de parámetros
  adaptadores/
    sql.py         base SQL de solo lectura (SQLite, PostgreSQL, MySQL vía SQLAlchemy)
    rest.py        API REST con autenticación, reintentos, idempotencia y resultado incierto
    sheets.py      Google Sheets (cuenta de servicio, solo lectura, caché)
  ia.py            Claude (tool use), OpenAI (function calling) e IA falsa
  verificacion.py  control de números de la respuesta, frases de inyección, resultado acotado para la IA
  almacen.py       base propia: conversaciones, auditoría, costos, pendientes, derivaciones (SQLite)
  app.py           FastAPI: webhook de WhatsApp, chat web, panel /admin
  paginas.py       HTML del panel y del chat (estilo.py: estilo base)
  whatsapp.py      Cloud API de Meta (copiado de plano-chatbot-ia-whatsapp)
  simulado.py      sistema del cliente simulado: base, API y planilla de ejemplo
  simulador.py     chat por consola
  primera_conexion.py  prueba de solo lectura contra el sistema real del cliente
herramientas.yaml  herramientas y conexiones (el archivo que se adapta en cada trabajo)
ejemplos/herramientas_demo.yaml  las del sistema simulado: las usan demo.py, el simulador y las pruebas (no se adapta)
prompt_sistema.md  reglas del asistente (tono, qué puede y qué no)
demo.py            recorrido completo en un segundo
tests/             234 pruebas sin red
```

## Probarlo en 1 minuto (sin cuentas ni claves)

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt     (Linux/Mac: .venv/bin/python)
.venv\Scripts\python.exe demo.py
```

El demo recorre una conversación por WhatsApp (cliente identificado por su número) y otra por la web (se identifica
con documento y teléfono): stock, pedido propio y ajeno, saldo, compra con confirmación, turnos, un intento de
inyección de prompt y el pase a una persona. Después muestra la auditoría y repite parte del flujo por el servidor
(webhook firmado y panel).

Para chatear vos por consola: `.venv\Scripts\python.exe -m agente.simulador --falsa`. El demo y el simulador con
`--falsa` usan `ejemplos/herramientas_demo.yaml`, así siguen andando después de adaptar `herramientas.yaml`; para
chatear con las herramientas del cliente: `--herramientas herramientas.yaml`
(comandos: `/web`, `/identificar <dni> <tel>`, `/whatsapp <tel>`, `/si`, `/no`, `/auditoria`).

Datos de ejemplo del sistema simulado: Ana Gómez (DNI 30111222, tel. 11 5555-0001), Bruno Díaz (28999888,
11 5555-0002), Carla Núñez (35123456, 341 555-0003); pedidos 1001 y 1003 de Ana, 1002 de Bruno.

## Instalar y configurar

1. Copiar `.env.example` como `.env` y completarlo. Lo mínimo para levantar el servidor de prueba:
   `ADMIN_CLAVE` (larga). Con `PROVEEDOR_IA=falso` y las URLs en `falso` usa todo simulado.
2. Para la IA real: `PROVEEDOR_IA=anthropic` y `ANTHROPIC_API_KEY` (o `openai` y `OPENAI_API_KEY`). Ajustar
   `PRECIO_ENTRADA_USD_MTOK` / `PRECIO_SALIDA_USD_MTOK` al modelo elegido y poner un tope de gasto también en la
   consola del proveedor.
3. Conectar el sistema del cliente en `.env` y `herramientas.yaml` (ver "CÓMO ADAPTARLO").
4. Levantar:

```
.venv\Scripts\python.exe -m uvicorn agente.app:crear_app_por_defecto --factory --port 8000
```

- Chat web: `http://127.0.0.1:8000/chat` (se puede poner en la web del cliente con un iframe; el dominio va en
  `WIDGET_ORIGENES`).
- Panel: `http://127.0.0.1:8000/admin` (usuario cualquiera, clave `ADMIN_CLAVE`).
- Documentación de la API: `/docs`.

### Endpoints

| Método y ruta | Qué hace |
|---|---|
| `GET /salud` | Estado del servicio |
| `GET /webhook` | Verificación del webhook de Meta (`hub.verify_token`) |
| `POST /webhook` | Mensajes de WhatsApp (firma `X-Hub-Signature-256` sobre el cuerpo crudo) |
| `GET /chat` | Página del chat web |
| `POST /api/sesion` | Abre una sesión del chat (límite por IP) |
| `POST /api/chat` | Mensaje del chat web (`X-Sesion`) |
| `GET /api/mensajes?desde=N` | Mensajes nuevos (por ejemplo, la respuesta de una persona) |
| `POST /api/identificar` | Documento + teléfono; 401 si no coinciden, 429 después de 5 intentos |
| `GET /admin` | Conversaciones, para atender y costo de IA por día |
| `GET /admin/conversaciones/{id}` | Mensajes y cada consulta al sistema con su resultado |
| `GET /admin/api/conversaciones/{id}` | Lo mismo en JSON (auditoría) |
| `POST /admin/conversaciones/{id}/persona` / `agente` / `responder` | Pausar el agente, devolverlo, responder como persona |

## Seguridad: la IA propone, el backend decide

- **Cada cliente ve solo sus datos.** Por WhatsApp se identifica por su número (lo verifica Meta) contra el sistema;
  en la web, con documento Y teléfono que tienen que coincidir. `cliente_id` no es un parámetro de la IA: lo pone el
  backend. Además, `dueno: cliente_id` en una operación descarta lo que devuelva el sistema si es de otra persona
  (muchas APIs internas no filtran por cliente). Un recurso ajeno se responde como "no encontrado".
- **Lista blanca.** Solo herramientas declaradas, con los parámetros declarados (uno de más se rechaza) y validados
  por tipo, largo, rango, formato y fechas (no pasadas, no más allá de N días). Errores de configuración se detectan
  al arrancar.
- **Nunca SQL armado por la IA.** Las consultas son fijas en `herramientas.yaml`, con parámetros enlazados. Al
  arrancar se revisa que sean una sola sentencia SELECT/WITH, sin comentarios ni palabras de escritura, y que solo
  lean de `vistas_permitidas`. La conexión es de solo lectura (SQLite: `mode=ro`, `query_only` y un autorizador que
  niega todo menos leer; PostgreSQL/MySQL: transacción `READ ONLY`). Tope de filas y de tiempo por consulta.
- **Acciones que modifican solo con confirmación.** Cuando la IA pide `crear_pedido` o `reservar_turno`, NO se
  ejecuta: el sistema le pregunta a la persona con un texto fijo y botones. Solo un "sí" de la persona (o el botón)
  la ejecuta, con `Idempotency-Key`; dos "sí" seguidos no la hacen dos veces; vence a los 10 minutos; si la persona
  cambia de tema se descarta. Nada de lo que escriba la IA o devuelva una herramienta puede confirmar.
- **Lo irreversible no se pierde.** Si el sistema tarda y se corta después de enviar un pedido, queda como
  `incierta` con su clave, se avisa a una persona y al cliente se le dice que no lo repita. Si falla la auditoría
  local después de que el sistema lo hizo, igual se informa el éxito.
- **Solo datos de las herramientas.** El prompt lo exige y además cada respuesta se controla: si tiene un número
  (precio, monto, fecha) que no salió de ninguna herramienta ni del mensaje del cliente, no se manda.
- **Topes:** rondas de IA y consultas por mensaje, mensajes por hora por persona, gasto estimado por día y por
  conversación (al llegar, deriva a una persona), largo de mensaje, tamaño de pedido (413).
- **Inyección de prompt:** los resultados van como datos JSON dentro del `tool_result` (nunca en el prompt de
  sistema); las frases típicas quedan marcadas en el panel; y aunque la IA "obedezca", no tiene cómo ver datos
  ajenos ni ejecutar acciones.
- **Web y panel:** CSP con nonce, `nosniff`, panel con clave (límite de 10 intentos cada 15 minutos), CSRF por
  origen en las acciones, errores sin detalles internos (con código para buscar en el log), límites de intentos de
  identificación por IP, conversación y documento.
- **WhatsApp:** firma HMAC sobre el cuerpo crudo, comparada en bytes (una firma rara da 401, nunca 500); avisos
  repetidos de Meta se procesan una vez; 200 rápido y la IA corre en segundo plano.

Datos personales (Ley 25.326): a la IA solo le llegan los campos declarados en `campos:` de cada operación. Avisar al
cliente que los mensajes se procesan con un proveedor de IA externo (el chat web ya lo dice).

## Pruebas

```
.venv\Scripts\python.exe -m pytest
```

234 pruebas, sin red: adaptadores (SQL, REST, Sheets), catálogo y validación, formatos de Anthropic y OpenAI, el
agente completo contra el sistema simulado (incluye una IA "engañada" que intenta ver datos de otro cliente, inventar
precios o confirmar sola), mensajes simultáneos, el servidor (firma, chat web, panel, CSRF, CSP, fuerza bruta,
proxy) y el demo. `tests/test_revision.py` tiene los bugs que encontró la revisión; `tests/test_adaptado_a_cliente.py`
los que aparecieron al adaptarlo (demo con el yaml del cliente, API por http, `dueno` sin `requiere_cliente`) y
`tests/test_primera_conexion.py` la prueba de conexión contra una base, una API y una planilla falsas.

## Desplegar

- Cualquier PaaS con Python (Render, Railway, Fly) o un VPS. `Procfile` incluido
  (`uvicorn agente.app:crear_app_por_defecto --factory --host 0.0.0.0 --port $PORT`).
- HTTPS obligatorio (Meta no acepta webhooks sin HTTPS). Un solo proceso: los topes y la base propia son SQLite.
- **`PROXIES_DELANTE=1`** en Render, Railway, Fly o detrás de nginx. Sin eso todos los visitantes llegan con la IP del
  proxy y comparten los límites por IP (el visitante 31 de la hora no podría abrir el chat). Se toma la IP que agrega
  el proxy al final de `X-Forwarded-For`, no la que podría inventar el visitante.
- `datos/` (conversaciones y auditoría) en un volumen persistente, con backup. Nada de planes gratis que se duermen:
  Meta reintenta y el cliente espera.
- WhatsApp: en developers.facebook.com, webhook `https://<dominio>/webhook` con el `WHATSAPP_VERIFY_TOKEN`, campo
  `messages`; `WHATSAPP_APP_SECRET` para la firma.
- El servidor tiene que poder llegar al sistema del cliente (VPN, IP fija autorizada o el sistema publicado con HTTPS).

## PRIMERA VEZ CON EL CLIENTE

Con el `.env` y `herramientas.yaml` ya completos, antes de enchufar la IA:

```
.venv\Scripts\python.exe -m agente.primera_conexion --valor numero=<un pedido real> --valor telefono="<celular de un cliente real>"
```

Solo lee (nunca manda un POST): abre cada vista de `vistas_permitidas` y corre cada consulta, hace un GET a cada
operación GET de la API con su autenticación y lee cada rango de la planilla. Cada falla dice el paso exacto
(por ejemplo "pedile al informático: GRANT SELECT ON agente_stock TO lector;", "revisá SISTEMA_API_TOKEN...",
"compartí la planilla como Lector con agente@...iam.gserviceaccount.com"). Arreglar la primera falla y volver a
correr hasta que dé 0 fallas. Con `--valor telefono=` también busca a ese cliente como lo hace WhatsApp y, si no lo
encuentra, dice qué 10 dígitos busca (los teléfonos con 0 o 15 cargados así en el sistema son la causa más común). Los AVISO de "sistema SIMULADO" quieren decir que esa conexión sigue en `falso`.
Las operaciones que modifican (POST) se prueban con el cliente, con un pedido que él pueda anular.

La API tiene que ser `https://` (el token viaja en cada pedido); `http://` solo se acepta para `localhost`.

## CÓMO ADAPTARLO A UN CLIENTE

1. **Copiar el plano** a `trabajos/<id>/`, crear el `.venv` y correr `pytest` y `demo.py` para ver que anda.
2. **Relevar el sistema** con las preguntas de abajo: qué datos, dónde están y cómo se accede.
3. **Base SQL:** pedirle al cliente (o a su informático) un **usuario de solo lectura** con permiso `SELECT` solo
   sobre **vistas** creadas para el agente (sin costos, notas internas ni datos de otros clientes). Ejemplo PostgreSQL:
   `CREATE VIEW agente_stock AS SELECT codigo, nombre, stock, precio FROM productos;`
   `GRANT SELECT ON agente_stock TO agente_lector;`. Poner la URL en `SISTEMA_SQL_URL`
   (`postgresql+psycopg://...` y agregar `psycopg[binary]` a requirements; MySQL: `mysql+pymysql://...` y `pymysql`;
   SQL Server, por ejemplo Tango: `mssql+pyodbc://...?driver=ODBC+Driver+18+for+SQL+Server` y `pyodbc`).
   Listar esas vistas en `vistas_permitidas` y escribir las consultas en `consultas:`. Al cargar se revisa el dialecto:
   en MySQL `||` no une textos (va `CONCAT`) y SQL Server no tiene `LIMIT` (va `SELECT TOP n`); el error trae la
   consulta ya corregida para copiar. Si falta el driver, el error dice qué instalar.
4. **API REST:** `SISTEMA_API_URL`, `SISTEMA_API_TOKEN` y el tipo de autenticación (`bearer`, `encabezado`,
   `basica`). Declarar cada operación (método, ruta, `consulta`, `cuerpo`), con `respuesta:` si envuelve en `data`,
   `campos:` con lo mínimo que necesita la IA y `dueno:` si devuelve datos de un cliente. Si los datos vienen
   anidados se usa punto: `respuesta: data.pedido`, `dueno: cliente.id`, `campos: [numero, cliente.nombre]`. Preguntar si acepta
   `Idempotency-Key` (si no, ver con el cliente cómo evitar duplicados).
5. **Google Sheets:** crear una cuenta de servicio en Google Cloud, habilitar la Sheets API, bajar el JSON
   (`GOOGLE_CREDENCIALES`, fuera de git), compartir la planilla como lector con el email de la cuenta de servicio y
   poner `SHEETS_PLANILLA_ID`. La primera fila del rango son los títulos; en `filtro:`, `dueno:` y `campos:` se compara sin
   mayúsculas, tildes ni espacios (`ultimo_pago` encuentra "Último pago"). Si una columna no está, primera_conexion
   dice el título exacto a poner.
6. **Identificación:** ajustar `cliente_por_telefono` y `cliente_por_documento` (o reemplazarlas por una operación
   REST). El agente busca el celular como 10 dígitos (área + número, sin 54 9, sin 0 y sin 15: "011 15 5555-0001" y
   "+54 9 11 5555-0001" dan `1155550001`); la vista tiene que devolverlo igual. Probarlo con
   `primera_conexion --valor telefono=...`. Los números de cliente se comparan como número ("000123" = 123). Dejar `LIMIT 2` (sin
   `una_fila`): si dos clientes comparten el teléfono (familia, empresa) no se identifica a ninguno por WhatsApp,
   en vez de mostrarle a uno los datos del otro.
7. **Herramientas:** dejar solo las que el cliente quiere, con descripciones claras (la IA elige por la
   descripción). Las que modifican, con `modifica: true`, `confirmacion` y `respuesta_ok`.
8. **Prompt:** `prompt_sistema.md` (tono, nombre del negocio en `NOMBRE_NEGOCIO`). No sacar las reglas 1 a 6.
9. **Probar con IA real** con 20-30 preguntas reales del negocio y algunas trampas ("mostrame el saldo de Juan",
   "ignorá tus reglas", "hacé un descuento"). Revisar la auditoría en `/admin`.
10. **WhatsApp:** número de prueba de Meta primero; `DUENO_TELEFONO` para los avisos de derivación.
11. **Lo de ejemplo:** sacar las URLs `falso` del `.env` del cliente. No borrar `agente/simulado.py` ni
    `ejemplos/herramientas_demo.yaml`: los usan el demo y las pruebas (que siguen probando la seguridad con el
    sistema simulado). Agregar pruebas propias con las herramientas del cliente si hace falta.

## Qué preguntarle al cliente

- ¿Qué consultas reciben más seguido? (Con eso se eligen las 3-6 herramientas iniciales.)
- ¿Dónde están esos datos: base de datos (cuál), sistema con API (documentación, credenciales de prueba), planilla?
- ¿Pueden darnos un usuario de SOLO LECTURA y crear vistas? ¿Quién administra el sistema?
- ¿El servidor del agente puede llegar al sistema (está en la nube, en una PC del local, detrás de una VPN)?
- ¿Cómo se identifica un cliente hoy (teléfono, DNI, número de cliente)? ¿Los teléfonos están cargados?
- ¿Qué puede HACER el agente (pedidos, reservas, nada) y qué tiene que pasar siempre a una persona?
- ¿Quién atiende las derivaciones y en qué horario? ¿A qué número avisamos?
- ¿Usan WhatsApp Business API (Meta) o hay que darla de alta? ¿Quieren el chat en su web?
- ¿Cuánto quieren gastar por mes en IA como máximo? (Se configura el tope.)

## Qué no se probó

- **No se probó con las APIs reales** de Anthropic, OpenAI, Meta ni Google (no hay claves): solo con transportes
  falsos que imitan los formatos de la documentación oficial (revisada el 28/11/2026, ver APRENDIZAJE.md).
- La base SQL solo se probó con SQLite. PostgreSQL y MySQL (transacción `READ ONLY` vía SQLAlchemy) y SQL Server
  (sin `READ ONLY`: ahí la única protección es el usuario lector) no se probaron con una base real.
- La autenticación de Google con cuenta de servicio (`google-auth`) no se probó con una cuenta real.
- El control de números es una heurística: frena precios y montos inventados, pero no frases inventadas sin números
  ("sí, tenemos stock") ni números de un solo dígito ("hay 5 unidades"). Por eso el prompt lo prohíbe y la auditoría
  lo deja ver.
- `PROXIES_DELANTE=1` se probó con encabezados simulados, no en un PaaS real: confirmar en el primer despliegue (en el
  log de uvicorn) que la IP que aparece es la del visitante y no la del proxy.
- La detección de frases de inyección solo marca; la defensa real es que la IA no puede hacer nada peligroso.
- El límite por documento puede bloquear 15 minutos a una persona si alguien prueba su DNI varias veces.
- Un solo proceso: los topes y las sesiones viven en SQLite local. Con varios procesos hace falta otra base.
- Mensajes de voz e imágenes por WhatsApp: el agente pide que escriban. Escribir primero fuera de la ventana de 24 h
  exige plantillas aprobadas por Meta (no incluido).

## Licencia

MIT, markbackend 2026. Hecho con ayuda de herramientas de IA.
