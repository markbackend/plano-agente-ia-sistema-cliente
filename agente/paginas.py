"""HTML del panel /admin y del chat web. Sin plantillas externas: f-strings con html.escape en TODO dato.

Sigue el tema 18 de la guía: estilo base, viewport, lang="es", nada interno a la vista (estados y nombres de
herramientas en texto), fechas dd/mm/aaaa, montos con formato argentino y el JSON solo dentro de <details>.
"""

import html
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from .estilo import ESTILO_BASE

ESTADOS_LLAMADA = {
    "ok": ("respondió", "ok"), "confirmada": ("confirmada por la persona", "ok"),
    "pendiente": ("esperando confirmación", "alerta"), "cancelada": ("cancelada", ""), "vencida": ("venció", ""),
    "rechazada": ("rechazada por el control", "alerta"), "rechazada_por_sistema": ("rechazada por el sistema", "alerta"),
    "descartada": ("respuesta descartada", "alerta"), "error": ("error del sistema", "error"),
    "incierta": ("incierta: revisar", "error"),
}
ESTADOS_CONV = {"bot": ("responde el agente", "ok"), "persona": ("atiende una persona", "alerta")}
CANALES = {"whatsapp": "WhatsApp", "web": "Web"}
ROLES = {"cliente": "Cliente", "agente": "Agente", "persona": "Persona del equipo", "sistema": "Sistema"}

ESTILO_PROPIO = """
th{white-space:nowrap}
.nav{display:flex;gap:16px;flex-wrap:wrap;margin:-4px 0 18px}
.resumen{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:0 0 20px}
.resumen div{background:#f7f8fa;border:1px solid var(--borde);border-radius:10px;padding:10px 14px}
.resumen b{display:block;font-size:1.4rem}
.linea{display:flex;flex-direction:column;gap:10px;margin:12px 0 20px}
.msj{max-width:78%;padding:9px 12px;border-radius:12px;white-space:pre-wrap}
.msj small{display:block;font-size:12px;margin-bottom:2px}
.msj.cliente{background:#eef2f7;align-self:flex-start}
.msj.agente{background:#e6f0ff;align-self:flex-end}
.msj.persona{background:#e8f5ec;align-self:flex-end}
.msj.sistema{background:transparent;align-self:center;color:var(--suave);font-size:13px;padding:2px}
.herr{border:1px dashed #c9d1db;border-radius:10px;padding:8px 12px;font-size:14px;align-self:stretch;background:#fcfcfd}
.herr ul{margin:4px 0;padding-left:18px}
.derivacion{white-space:pre-wrap}
@media (max-width:700px){.msj{max-width:92%}}
"""


def fecha_local(iso_utc: str | None, zona: ZoneInfo) -> str:
    if not iso_utc:
        return ""
    try:
        return datetime.fromisoformat(iso_utc).astimezone(zona).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return html.escape(iso_utc)


def usd(micro: int | None) -> str:
    valor = (micro or 0) / 1_000_000
    return "US$ " + f"{valor:,.4f}".replace(",", "X").replace(".", ",").replace("X", ".")


def nombre_conversacion(c: dict) -> str:
    if c["canal"] == "whatsapp":
        return f"WhatsApp · +{html.escape(c['externo'])}"
    return f"Chat web · n.º {c['id']}"


def miles(n: int | None) -> str:
    return f"{n or 0:,}".replace(",", ".")


def _monto_junto(texto_html: str) -> str:
    """'$ 4.850,00' con espacio que no corta: el $ no queda solo al final de una línea."""
    return re.sub(r"\$ (?=\d)", "$&nbsp;", texto_html)


def humano(nombre: str) -> str:
    return nombre.replace("_", " ").capitalize()


def etiqueta(texto: str, clase: str = "") -> str:
    return f"<span class='etiqueta {clase}'>{html.escape(texto)}</span>"


def pagina(titulo: str, cuerpo: str, nonce: str = "", script: str = "", nav: bool = True) -> str:
    menu = ("<nav class='nav'><a href='/admin'>Conversaciones</a><a href='/admin#derivaciones'>Para atender</a>"
            "<a href='/admin#uso'>Costo de IA</a></nav>") if nav else ""
    js = f"<script nonce='{nonce}'>{script}</script>" if script else ""
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(titulo)}</title>
<style>{ESTILO_PROPIO}{ESTILO_BASE}</style></head>
<body><h1>{html.escape(titulo)}</h1>{menu}{cuerpo}{js}</body></html>"""


def panel_inicio(conversaciones: list[dict], derivaciones: list[dict], uso: list[dict], gasto_hoy: int,
                 zona: ZoneInfo) -> str:
    filas = []
    for c in conversaciones:
        texto_estado, clase = ESTADOS_CONV.get(c["estado"], (c["estado"], ""))
        quien = html.escape(c["cliente_nombre"] or "sin identificar")
        aviso = f" {etiqueta('posible inyección', 'error')}" if c.get("sospechosos") else ""
        filas.append(
            f"<tr><td><a href='/admin/conversaciones/{c['id']}'>{nombre_conversacion(c)}</a></td><td>{quien}{aviso}</td>"
            f"<td>{html.escape((c['ultimo'] or '')[:70])}</td><td>{c['herramientas']}</td>"
            f"<td>{etiqueta(texto_estado, clase)}</td><td>{usd(c['micro_usd'])}</td>"
            f"<td>{fecha_local(c['actualizada'], zona)}</td></tr>")
    tabla = ("<table><thead><tr><th>Conversación</th><th>Cliente</th><th>Último mensaje</th><th>Consultas</th>"
             "<th>Estado</th><th>Costo IA</th><th>Actualizada</th></tr></thead><tbody>"
             + ("".join(filas) or "<tr><td colspan='7'>Todavía no hay conversaciones.</td></tr>") + "</tbody></table>")
    pendientes = "".join(
        f"<tr><td><a href='/admin/conversaciones/{d['conversacion_id']}'>{fecha_local(d['fecha'], zona)}</a></td>"
        f"<td>{html.escape(d['cliente_nombre'] or 'sin identificar')}</td><td>{html.escape(d['motivo'])}</td>"
        f"<td class='derivacion'>{html.escape(d['resumen'])}</td></tr>" for d in derivaciones)
    tabla_der = ("<table><thead><tr><th>Fecha</th><th>Cliente</th><th>Motivo</th><th>Resumen</th></tr></thead><tbody>"
                 + (pendientes or "<tr><td colspan='4'>No hay conversaciones esperando a una persona.</td></tr>")
                 + "</tbody></table>")
    filas_uso = "".join(
        f"<tr><td>{u['dia'][8:10]}/{u['dia'][5:7]}/{u['dia'][:4]}</td><td>{u['llamadas']}</td>"
        f"<td>{miles(u['entrada'])}</td><td>{miles(u['salida'])}</td><td>{usd(u['micro_usd'])}</td></tr>"
        for u in uso)
    tabla_uso = ("<table><thead><tr><th>Día</th><th>Llamadas a la IA</th><th>Tokens de entrada</th>"
                 "<th>Tokens de salida</th><th>Costo estimado</th></tr></thead><tbody>"
                 + (filas_uso or "<tr><td colspan='5'>Sin uso todavía.</td></tr>") + "</tbody></table>")
    total = sum(u["micro_usd"] or 0 for u in uso)
    resumen = (f"<div class='resumen'><div>Conversaciones<b>{len(conversaciones)}</b></div>"
               f"<div>Para atender<b>{len(derivaciones)}</b></div><div>Costo de IA hoy<b>{usd(gasto_hoy)}</b></div>"
               f"<div>Últimos 14 días<b>{usd(total)}</b></div></div>")
    return pagina("Panel del agente", resumen + "<h2>Conversaciones</h2>" + tabla
                  + "<h2 id='derivaciones'>Para atender (derivadas a una persona)</h2>" + tabla_der
                  + "<h2 id='uso'>Costo de IA por día</h2>" + tabla_uso
                  + "<p class='suave'>El costo es una estimación con los precios por millón de tokens del .env.</p>")


def _lista_parametros(texto_json: str | None) -> str:
    try:
        datos = json.loads(texto_json or "{}")
    except ValueError:
        return f"<code>{html.escape(texto_json or '')}</code>"
    if not isinstance(datos, dict) or not datos:
        return "<div class='suave'>sin parámetros</div>"
    return "<ul>" + "".join(f"<li>{html.escape(str(k))}: <b>{html.escape(str(v))}</b></li>"
                            for k, v in datos.items()) + "</ul>"


def panel_conversacion(conv: dict, mensajes: list[dict], llamadas: list[dict], derivaciones: list[dict],
                       zona: ZoneInfo, nonce: str) -> str:
    # Cada consulta va después del mensaje que la provocó (despues_de) y antes de la respuesta del agente.
    eventos = [(m["id"], 0, m["id"], "m", m) for m in mensajes] + \
              [(ll["despues_de"], 1, ll["id"], "h", ll) for ll in llamadas]
    partes = []
    for _, _, _, tipo, e in sorted(eventos, key=lambda x: (x[0], x[1], x[2])):
        if tipo == "m":
            marca = f" {etiqueta('posible inyección', 'error')}" if e.get("marca") == "sospechoso" else ""
            partes.append(f"<div class='msj {e['rol']}'><small>{ROLES.get(e['rol'], e['rol'])} · "
                          f"{fecha_local(e['fecha'], zona)}{marca}</small>"
                          f"{_monto_junto(html.escape(e['texto']))}</div>")
        else:
            texto_estado, clase = ESTADOS_LLAMADA.get(e["estado"], (e["estado"], ""))
            detalle = f"<div class='suave'>{html.escape(e['detalle'])}</div>" if e.get("detalle") else ""
            ms = f" · {e['ms']} ms" if e.get("ms") is not None else ""
            resultado = ""
            if e.get("resultado"):
                try:
                    bonito = json.dumps(json.loads(e["resultado"]), ensure_ascii=False, indent=2)
                except ValueError:
                    bonito = e["resultado"]
                resultado = f"<details><summary>Ver lo que devolvió el sistema</summary><pre>{html.escape(bonito)}</pre></details>"
            partes.append(f"<div class='herr'><b>Consulta: {html.escape(humano(e['herramienta']))}</b> "
                          f"{etiqueta(texto_estado, clase)}<small class='suave'>{ms}</small>"
                          f"{_lista_parametros(e['parametros'])}{detalle}{resultado}</div>")
    texto_estado, clase = ESTADOS_CONV.get(conv["estado"], (conv["estado"], ""))
    quien = html.escape(conv["cliente_nombre"] or "sin identificar")
    accion = ("<form method='post' action='/admin/conversaciones/{id}/agente'><button>Devolver al agente</button></form>"
              if conv["estado"] == "persona" else
              "<form method='post' action='/admin/conversaciones/{id}/persona'><button>Atender yo (pausar el agente)"
              "</button></form>").format(id=conv["id"])
    ders = "".join(f"<div class='aviso derivacion'><b>{html.escape(d['motivo'])}</b> · {fecha_local(d['fecha'], zona)}"
                   f"{' · atendida' if d['atendida'] else ''}\n{html.escape(d['resumen'])}</div>" for d in derivaciones[:3])
    responder = (f"<h2>Responder como persona</h2><form method='post' action='/admin/conversaciones/{conv['id']}/responder'>"
                 f"<label style='display:flex'>Mensaje<textarea name='texto' required maxlength='2000'></textarea></label>"
                 f"<button>Enviar</button></form>")
    cabecera = (f"<p><a href='/admin'>Volver</a></p><div class='resumen'><div>Canal<b>{CANALES.get(conv['canal'], conv['canal'])}</b></div>"
                f"<div>Cliente<b>{quien}</b></div><div>Costo de IA<b>{usd(conv['micro_usd'])}</b></div>"
                f"<div>Estado<b>{etiqueta(texto_estado, clase)}</b></div></div>{accion}{ders}")
    return pagina(f"Conversación {conv['id']}", cabecera + "<h2>Mensajes y consultas al sistema</h2>"
                  f"<div class='linea'>{''.join(partes) or '<p>Sin mensajes.</p>'}</div>{responder}", nonce)


CHAT_JS = r"""
const $ = s => document.querySelector(s);
let sesion = null, ultimo = 0, enviando = false;
try { sesion = sessionStorage.getItem('sesion'); } catch (e) {}
function burbuja(texto, quien) {
  const d = document.createElement('div'); d.className = 'msj ' + quien;
  d.textContent = texto.replace(/\$ (?=\d)/g, '$ ');  // "$ 4.850,00" no se corta entre el $ y el monto
  $('#log').appendChild(d); $('#log').scrollTop = $('#log').scrollHeight; return d;
}
function aviso(texto) { $('#estado').textContent = texto || ''; }
async function api(ruta, cuerpo) {
  const r = await fetch(ruta, {method: cuerpo ? 'POST' : 'GET', headers: {'Content-Type': 'application/json',
    'X-Sesion': sesion || ''}, body: cuerpo ? JSON.stringify(cuerpo) : undefined});
  let datos = {}; try { datos = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error(datos.detail || 'No se pudo conectar. Probá de nuevo.');
  return datos;
}
async function iniciar() {
  if (sesion) { try { const d = await api('/api/mensajes?desde=0'); mostrar(d); return; } catch (e) { sesion = null; } }
  const d = await api('/api/sesion', {}); sesion = d.sesion;
  try { sessionStorage.setItem('sesion', sesion); } catch (e) {}
  ultimo = d.ultimo || 0; burbuja(d.saludo, 'agente');
}
function mostrar(d) {
  for (const m of d.mensajes) { if (m.id > ultimo) { ultimo = m.id; if (m.rol !== 'sistema') burbuja(m.texto, m.rol); } }
  identificado(d.cliente);
}
function identificado(nombre) {
  if (nombre) { $('#ident').hidden = true; $('#quien').textContent = 'Identificado como ' + nombre; }
}
function botones(lista) {
  if (!lista || !lista.length) return;
  const caja = document.createElement('div'); caja.className = 'acciones';
  for (const b of lista) {
    const x = document.createElement('button'); x.type = 'button'; x.textContent = b.titulo;
    x.className = b.id === 'cancelar' ? 'secundario' : ''; x.dataset.boton = b.id;
    x.addEventListener('click', () => { caja.remove(); enviar(b.titulo, b.id); });
    caja.appendChild(x);
  }
  $('#log').appendChild(caja); $('#log').scrollTop = $('#log').scrollHeight;  // que se vean en el celular
}
async function enviar(texto, boton) {
  if (enviando || !texto.trim()) return; enviando = true; $('#enviar').disabled = true;
  burbuja(texto, 'cliente'); aviso('Escribiendo...');
  try {
    const d = await api('/api/chat', {texto, boton});
    ultimo = Math.max(ultimo, d.ultimo || 0);
    if (d.respuesta) { burbuja(d.respuesta, 'agente'); }
    botones(d.botones); aviso(d.derivada ? 'Te va a responder una persona del equipo.' : '');
  } catch (e) { aviso(e.message); }
  enviando = false; $('#enviar').disabled = false; $('#texto').focus();
}
$('#form').addEventListener('submit', ev => { ev.preventDefault(); const t = $('#texto').value; $('#texto').value = ''; enviar(t); });
$('#abrir-ident').addEventListener('click', () => { $('#form-ident').hidden = !$('#form-ident').hidden; });
$('#form-ident').addEventListener('submit', async ev => {
  ev.preventDefault();
  try {
    const d = await api('/api/identificar', {documento: $('#documento').value, telefono: $('#telefono').value});
    identificado(d.cliente); $('#form-ident').hidden = true; aviso('');
    burbuja('Listo, ' + d.cliente + '. Ya podés consultar tus pedidos, tu saldo o reservar un turno.', 'agente');
  } catch (e) { aviso(e.message); }
});
setInterval(async () => {  // mensajes de una persona del equipo
  if (!sesion || enviando || document.hidden) return;
  try { const d = await api('/api/mensajes?desde=' + ultimo); mostrar(d); } catch (e) {}
}, 5000);
iniciar().catch(e => aviso(e.message));
"""

CHAT_CSS = """
body.chat{max-width:640px}
#log{display:flex;flex-direction:column;gap:8px;min-height:300px;max-height:60vh;overflow-y:auto;padding:12px;
background:#f7f8fa;border:1px solid var(--borde);border-radius:12px;margin:12px 0}
.msj{max-width:85%;padding:9px 12px;border-radius:12px;white-space:pre-wrap;background:#fff;border:1px solid var(--borde)}
.msj.cliente{align-self:flex-end;background:#e6f0ff;border-color:#cfe0fb}
.msj.agente,.msj.persona{align-self:flex-start}
.msj.persona{background:#e8f5ec;border-color:#cde8d5}
.acciones{display:flex;gap:8px;flex-wrap:wrap}
button.secundario{background:#eef2f7;color:var(--texto)}
button.secundario:hover{background:#dde4ee}
#form{display:flex;gap:8px}#form input{flex:1;min-width:0}
.identbar{display:flex;gap:10px;align-items:center;justify-content:space-between;flex-wrap:wrap}
#estado{min-height:1.5em;color:var(--suave)}
#form-ident{margin-top:10px;padding:12px;border:1px solid var(--borde);border-radius:10px}
"""


def chat(negocio: str, nonce: str) -> str:
    cuerpo = f"""<div class='identbar'><span id='quien' class='suave'>Podés consultar stock, precios y turnos sin
identificarte.</span><span id='ident'><button type='button' id='abrir-ident' class='secundario'>Identificarme</button></span></div>
<form id='form-ident' hidden><p class='suave'>Para ver tus pedidos, tu saldo o reservar, ingresá tu documento y tu
teléfono tal como figuran en {html.escape(negocio)}.</p>
<label>Documento<input id='documento' inputmode='numeric' autocomplete='off' maxlength='12' required></label>
<label>Teléfono<input id='telefono' inputmode='tel' autocomplete='tel' maxlength='20' required placeholder='11 5555-0001'></label>
<button>Verificar</button></form>
<div id='log' aria-live='polite'></div><div id='estado'></div>
<form id='form'><input id='texto' maxlength='1000' autocomplete='off' placeholder='Escribí tu consulta' aria-label='Mensaje'>
<button id='enviar'>Enviar</button></form>
<p class='suave' style='font-size:13px'>Te responde un asistente automático que consulta el sistema de
{html.escape(negocio)}. Puede equivocarse; si necesitás, pedí hablar con una persona. Los mensajes se procesan con un
proveedor de IA externo.</p>"""
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Consultas - {html.escape(negocio)}</title>
<style>{CHAT_CSS}{ESTILO_BASE}</style></head>
<body class='chat'><h1>Consultas de {html.escape(negocio)}</h1>{cuerpo}<script nonce='{nonce}'>{CHAT_JS}</script></body></html>"""
