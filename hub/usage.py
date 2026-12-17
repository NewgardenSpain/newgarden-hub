"""Informe de uso y auditoría: consultas sobre audit_events / audit_shopify_writes y pantalla /usage. Solo lectura."""
import csv, io, json, re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from . import audit
from .db import pool

TZ = 'Europe/Madrid'
CHANNELS = ('web', 'mcp', 'api', 'fondo')
FAILED = "(e.status>=400 OR e.error IS NOT NULL)"
# Cada escritura con la herramienta y el canal del evento que la originó (si ya terminó).
WRITES = ("(SELECT w.*,e.tool,e.channel,e.mcp_tool FROM audit_shopify_writes w LEFT JOIN LATERAL "
          "(SELECT tool,channel,mcp_tool FROM audit_events WHERE request_id=w.request_id ORDER BY id LIMIT 1) e ON true) x")


class Filters:
    def __init__(self, date_from=None, date_to=None, channel='', tool='', store='', actor=''):
        try:
            self.to = date.fromisoformat(date_to) if date_to else datetime.now(ZoneInfo(TZ)).date()
            self.since = date.fromisoformat(date_from) if date_from else self.to - timedelta(days=29)
        except ValueError:
            raise HTTPException(400, 'Fecha no válida (usa AAAA-MM-DD)')
        if self.since > self.to:
            raise HTTPException(400, 'La fecha inicial es posterior a la final')
        if channel and channel not in CHANNELS:
            raise HTTPException(400, 'Canal no válido')
        self.channel, self.tool, self.store, self.actor = channel, tool, store.strip().upper(), actor.strip().lower()[:120]

    def where(self, writes=False):
        a = 'x' if writes else 'e'
        sql = [f"{a}.at>=(%s::date::timestamp AT TIME ZONE '{TZ}')", f"{a}.at<((%s::date+1)::timestamp AT TIME ZONE '{TZ}')"]
        args = [self.since, self.to]
        if self.channel:
            sql.append(f'{a}.channel=%s'); args.append(self.channel)
        if self.tool:
            sql.append(f'{a}.tool=%s'); args.append(self.tool)
        if self.store:
            sql.append('x.store_code=%s' if writes else '%s=ANY(e.stores)'); args.append(self.store)
        if self.actor:
            sql.append(f'{a}.actor=%s'); args.append(self.actor)
        if not writes:
            sql.append("e.tool<>'Auditoría'")
        return ' AND '.join(sql), args

    def previous(self):
        days = (self.to - self.since).days + 1
        end = self.since - timedelta(days=1)
        return Filters((end - timedelta(days=days - 1)).isoformat(), end.isoformat(), self.channel, self.tool, self.store, self.actor)


def _dicts(c, sql, args=()):
    cur = c.execute(sql, args)
    names = [d.name for d in cur.description]
    return [{k: (v.isoformat() if isinstance(v, (date, datetime)) else v) for k, v in zip(names, row)} for row in cur.fetchall()]


def _totals(c, f):
    where, args = f.where()
    out = _dicts(c, f"""SELECT count(*) AS requests,count(*) FILTER (WHERE e.action='abrir pantalla') AS pages,
        count(*) FILTER (WHERE e.is_write) AS actions,count(*) FILTER (WHERE {FAILED}) AS failed FROM audit_events e WHERE {where}""", args)[0]
    where, args = f.where(writes=True)
    out.update(_dicts(c, f"""SELECT count(*) AS writes,count(*) FILTER (WHERE x.ok) AS writes_ok,count(*) FILTER (WHERE x.ok=false) AS writes_failed,
        count(*) FILTER (WHERE x.ok IS NULL) AS writes_unknown FROM {WRITES} WHERE {where}""", args)[0])
    return out


def _history(c, f, started):
    """Actividad anterior a la captura, reconstruida de las tablas de cada herramienta. Parcial."""
    if f.channel:
        return []
    rows = []
    sources = (
        ('Administración', 'operaciones', 'admin_operations o', 'o.created_at',
         'EXISTS(SELECT 1 FROM admin_operation_items i WHERE i.op_id=o.id AND i.store_code=%s)'),
        ('Administración', 'elementos cambiados', "admin_operation_items i JOIN admin_operations o ON o.id=i.op_id AND i.status='OK'", 'o.created_at', 'i.store_code=%s'),
        ('Traducción en lote', 'lotes', 'translation_batches b', 'b.created_at',
         'EXISTS(SELECT 1 FROM translation_batch_items i WHERE i.batch_id=b.id AND i.store_code=%s)'),
        ('Campañas', 'campañas', 'translation_campaigns t', 't.created_at', None),
        ('Galería de variantes', 'trabajos', 'gallery_jobs g', 'g.created_at', '%s=ANY(g.stores)'),
        ('Control de stock', 'reaprovisionamientos programados', 'stock_schedules s', 's.created_at', 's.store_code=%s'),
        ('Administración', 'categorías vinculadas', 'category_links l', 'l.linked_at', 'l.store_code=%s'),
    )
    for tool, unit, table, column, by_store in sources:
        if (f.tool and f.tool != tool) or (f.store and not by_store):
            continue
        sql = f"SELECT count(*),min({column}),max({column}) FROM {table} WHERE {column}>=(%s::date::timestamp AT TIME ZONE '{TZ}') AND {column}<((%s::date+1)::timestamp AT TIME ZONE '{TZ}')"
        args = [f.since, f.to]
        if started:
            sql += f' AND {column}<%s'; args.append(started)
        if f.store:
            sql += f' AND {by_store}'; args.append(f.store)
        count, first, last = c.execute(sql, args).fetchone()
        if count:
            rows.append({'tool': tool, 'unit': unit, 'count': count, 'first': first.isoformat(), 'last': last.isoformat()})
    return rows


def summary(f):
    where, args = f.where()
    wwhere, wargs = f.where(writes=True)
    with pool.connection() as c:
        started = c.execute('SELECT min(at) FROM audit_events').fetchone()[0]
        tools = _dicts(c, f"""SELECT e.tool,count(*) AS requests,count(*) FILTER (WHERE e.action='abrir pantalla') AS pages,
            count(*) FILTER (WHERE NOT e.is_write AND e.action<>'abrir pantalla') AS reads,count(*) FILTER (WHERE e.is_write) AS actions,
            count(*) FILTER (WHERE {FAILED}) AS failed,count(DISTINCT (e.at AT TIME ZONE '{TZ}')::date) AS days,
            round(percentile_cont(0.5) WITHIN GROUP (ORDER BY e.duration_ms)) AS p50,round(percentile_cont(0.95) WITHIN GROUP (ORDER BY e.duration_ms)) AS p95,
            max(e.at) AS last FROM audit_events e WHERE {where} GROUP BY e.tool ORDER BY requests DESC,e.tool""", args)
        data = {
            'from': f.since.isoformat(), 'to': f.to.isoformat(), 'capture_started': started.isoformat() if started else None,
            'totals': _totals(c, f), 'tools': tools,
            'channels': _dicts(c, f"SELECT e.channel,count(*) AS requests,count(*) FILTER (WHERE e.is_write) AS actions,count(*) FILTER (WHERE {FAILED}) AS failed FROM audit_events e WHERE {where} GROUP BY 1 ORDER BY 2 DESC", args),
            'actors': _dicts(c, f"SELECT COALESCE(e.actor,'(sin identificar)') AS actor,count(*) AS requests,count(*) FILTER (WHERE e.is_write) AS actions,count(*) FILTER (WHERE {FAILED}) AS failed,max(e.at) AS last FROM audit_events e WHERE {where} GROUP BY 1 ORDER BY 3 DESC,2 DESC LIMIT 100", args),
            'mcp_tools': _dicts(c, f"SELECT e.mcp_tool AS name,count(*) AS requests,count(*) FILTER (WHERE {FAILED}) AS failed FROM audit_events e WHERE {where} AND e.mcp_tool IS NOT NULL GROUP BY 1 ORDER BY 2 DESC", args),
            'daily': _dicts(c, f"SELECT (e.at AT TIME ZONE '{TZ}')::date AS day,count(*) AS requests,count(*) FILTER (WHERE e.is_write) AS actions,count(*) FILTER (WHERE {FAILED}) AS failed FROM audit_events e WHERE {where} GROUP BY 1 ORDER BY 1 DESC", args),
            'changes': _dicts(c, f"""SELECT x.store_code AS store,COALESCE(x.tool,'(sin terminar)') AS tool,x.mutation,count(*) AS total,count(*) FILTER (WHERE x.ok) AS ok,
                count(*) FILTER (WHERE x.ok=false) AS failed,count(*) FILTER (WHERE x.ok IS NULL) AS unknown FROM {WRITES} WHERE {wwhere} GROUP BY 1,2,3 ORDER BY total DESC LIMIT 200""", wargs),
            'errors': _dicts(c, f"SELECT e.tool,left(e.error,240) AS error,count(*) AS total,max(e.at) AS last FROM audit_events e WHERE {where} AND e.error IS NOT NULL GROUP BY 1,2 ORDER BY 3 DESC,4 DESC LIMIT 20", args),
            'history': _history(c, f, started),
            'lost': _dicts(c, "SELECT COALESCE(sum((detail->>'events')::int),0) AS events,COALESCE(sum((detail->>'writes')::int),0) AS writes FROM audit_events WHERE tool='Auditoría' AND at>=%s::date AND at<%s::date+1", (f.since, f.to))[0],
            'stores': [r[0] for r in c.execute('SELECT code FROM stores WHERE active ORDER BY code').fetchall()],
        }
        previous = f.previous()
        # Solo se compara con un periodo cubierto entero por la captura.
        data['previous'] = _totals(c, previous) if started and started.astimezone(ZoneInfo(TZ)).date() < previous.since else None
    catalog = sorted((set(audit.PAGES.values()) | {name for _, name in audit.PREFIXES}) - {'Uso y auditoría', 'Documentación API'})
    data['catalog'] = catalog
    used = {t['tool'] for t in tools}
    data['unused'] = [] if f.tool else [t for t in catalog if t not in used]
    return data


def _search(q, extra):
    """Condición de búsqueda sobre las escrituras: GID, número, texto o los GID resueltos de un SKU."""
    like = '%' + q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
    if q.startswith('gid://'):
        return 'x.resource_gids && %s::text[]', [[q, *extra]]
    if q.isdigit():
        return "EXISTS(SELECT 1 FROM unnest(x.resource_gids) g WHERE g LIKE %s)", ['%/' + q]
    return "(x.resource_gids && %s::text[] OR x.variables::text ILIKE %s OR x.document ILIKE %s)", [list(extra), like, like]


def writes(f, q='', extra=(), limit=100):
    where, args = f.where(writes=True)
    q = q.strip()[:200]
    if q:
        sql, more = _search(q, extra)
        where += ' AND ' + sql; args += more
    with pool.connection() as c:
        return _dicts(c, f"""SELECT x.at,x.actor,x.store_code AS store,x.tool,x.channel,x.mcp_tool,x.mutation,x.ok,x.errors,x.resource_gids AS resources,x.variables,x.document,x.duration_ms
            FROM {WRITES} WHERE {where} ORDER BY x.id DESC LIMIT %s""", args + [limit])


def history_trace(f, resources, limit=100):
    """Cambios de Administración anteriores a la captura sobre esos recursos."""
    if not resources or f.channel or (f.tool and f.tool != 'Administración'):
        return []
    sql = f"""SELECT o.created_at AS at,i.store_code AS store,o.kind,i.status,i.entity_gid AS resource,i.before,i.after,i.error
        FROM admin_operation_items i JOIN admin_operations o ON o.id=i.op_id WHERE i.entity_gid=ANY(%s) AND o.request_id IS NULL
        AND o.created_at>=(%s::date::timestamp AT TIME ZONE '{TZ}') AND o.created_at<((%s::date+1)::timestamp AT TIME ZONE '{TZ}')"""
    args = [list(resources), f.since, f.to]
    if f.store:
        sql += ' AND i.store_code=%s'; args.append(f.store)
    with pool.connection() as c:
        return _dicts(c, sql + ' ORDER BY o.id DESC LIMIT %s', args + [limit])


CSV_LIMIT = 50000


def to_csv(rows, columns):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns)
    for row in rows:
        cells = []
        for name in columns:
            value = row.get(name)
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            if isinstance(value, str) and value[:1] in ('=', '+', '-', '@', '\t', '\r'):
                value = "'" + value  # evita que una hoja de cálculo lo ejecute como fórmula
            cells.append('' if value is None else value)
        writer.writerow(cells)
    return '﻿' + out.getvalue()


EVENT_COLUMNS = ['at', 'actor', 'channel', 'tool', 'action', 'mcp_tool', 'is_write', 'status', 'duration_ms', 'stores', 'error', 'detail', 'request_id']
WRITE_COLUMNS = ['at', 'actor', 'store', 'tool', 'channel', 'mcp_tool', 'mutation', 'ok', 'resources', 'errors', 'variables', 'document', 'duration_ms']


def events(f, limit=CSV_LIMIT):
    where, args = f.where()
    with pool.connection() as c:
        rows = _dicts(c, f'SELECT {",".join("e." + n for n in EVENT_COLUMNS)} FROM audit_events e WHERE {where} ORDER BY e.id DESC LIMIT %s', args + [limit])
    for row in rows:
        row['request_id'] = str(row['request_id'])
    return rows


PAGE = r'''<main class="wrap"><h1>Uso y auditoría</h1><p class="lede">Qué herramientas del hub se usan, qué cambios se envían a Shopify y qué falla. Cada acción queda atribuida al usuario del SSO (o a su token personal del MCP); no se registran IPs ni equipos.</p>
<section class="card"><form id="u-form"><div class="grid"><div class="field"><label for="u-from">Desde</label><input type="date" id="u-from"></div><div class="field"><label for="u-to">Hasta</label><input type="date" id="u-to"></div><div class="field"><label for="u-tool">Herramienta</label><select id="u-tool"><option value="">Todas</option></select></div><div class="field"><label for="u-channel">Canal</label><select id="u-channel"><option value="">Todos</option><option value="web">Web</option><option value="mcp">MCP</option><option value="api">API (otras apps)</option><option value="fondo">Procesos de fondo</option></select></div><div class="field"><label for="u-store">Tienda</label><select id="u-store"><option value="">Todas</option></select></div><div class="field"><label for="u-actor">Usuario</label><input id="u-actor" maxlength="120" autocomplete="off" placeholder="correo o mcp:etiqueta"></div></div>
<div class="actions"><button class="primary">Consultar</button><a class="button secondary" id="u-csv-events" href="#">CSV de uso</a><a class="button secondary" id="u-csv-writes" href="#">CSV de cambios</a></div></form><p class="muted" id="u-status" role="status" aria-live="polite"></p></section>
<div id="u-report"></div>
<section class="card"><h2>Buscar cambios sobre un producto</h2><form id="u-search"><div class="field"><label for="u-q">SKU, GID, número de recurso o texto enviado</label><input id="u-q" maxlength="200" autocomplete="off"></div><div class="actions"><button class="primary">Buscar</button></div></form><p class="muted">Usa los filtros de arriba. Sin texto, muestra los últimos cambios.</p><div id="u-trace" aria-live="polite"></div></section></main>
<script>
(()=>{const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const when=s=>s?new Date(s).toLocaleString('es-ES',{timeZone:'Europe/Madrid',dateStyle:'short',timeStyle:'short'}):'—';
const CH={web:'Web',mcp:'MCP',api:'API',fondo:'Fondo'};
async function get(url){const r=await fetch(url);let d={};try{d=await r.json()}catch{}if(!r.ok)throw new Error(typeof d.detail==='string'?d.detail:'No se pudo consultar');return d}
const params=()=>{const p=new URLSearchParams();for(const [k,id] of [['from','u-from'],['to','u-to'],['tool','u-tool'],['channel','u-channel'],['store','u-store'],['actor','u-actor']]){const v=$('#'+id).value;if(v)p.set(k,v)}return p};
const table=(heads,rows,empty)=>rows.length?'<div class="table-wrap"><table><thead><tr>'+heads.map(h=>'<th scope="col">'+esc(h)+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.map(c=>'<td>'+c+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>':'<p class="muted">'+esc(empty)+'</p>';
const card=(title,body)=>'<section class="card"><h2>'+esc(title)+'</h2>'+body+'</section>';
function options(select,values){const current=select.value;while(select.options.length>1)select.remove(1);for(const v of values)select.add(new Option(v,v));select.value=current}
function render(d){const t=d.totals,p=d.previous;
const stat=(label,key)=>'<div><strong>'+esc(t[key])+'</strong><span>'+esc(label)+(p?' · antes '+esc(p[key]):'')+'</span></div>';
let h=card('Resumen','<div class="batch-summary">'+stat('peticiones','requests')+stat('pantallas abiertas','pages')+stat('acciones de escritura','actions')+stat('peticiones con fallo','failed')+stat('cambios enviados a Shopify','writes')+stat('cambios correctos','writes_ok')+stat('cambios fallidos','writes_failed')+stat('resultado desconocido','writes_unknown')+'</div><p class="muted">'+(d.capture_started?'Captura activa desde el '+esc(when(d.capture_started))+'.':'Todavía no hay registros.')+(p?'':' Aún no hay un periodo anterior completo con el que comparar.')+'</p>');
h+=card('Uso por herramienta',table(['Herramienta','Pantallas','Consultas','Escrituras','Fallos','Días con uso','Mediana / p95 (ms)','Último uso'],d.tools.map(x=>[esc(x.tool),esc(x.pages),esc(x.reads),esc(x.actions),esc(x.failed),esc(x.days),esc(x.p50??'—')+' / '+esc(x.p95??'—'),esc(when(x.last))]),'Sin uso registrado con estos filtros.')+(d.unused.length?'<h3>Sin uso con estos filtros</h3><p>'+d.unused.map(x=>'<span class="badge">'+esc(x)+'</span>').join(' ')+'</p>':''));
h+=card('Canales',table(['Canal','Peticiones','Escrituras','Fallos'],d.channels.map(x=>[esc(CH[x.channel]),esc(x.requests),esc(x.actions),esc(x.failed)]),'Sin datos.')+(d.mcp_tools.length?'<h3>Herramientas MCP</h3>'+table(['Herramienta','Llamadas','Fallos'],d.mcp_tools.map(x=>['<code>'+esc(x.name)+'</code>',esc(x.requests),esc(x.failed)]),''):''));
h+=card('Actividad por usuario',table(['Usuario','Peticiones','Escrituras','Fallos','Última'],d.actors.map(x=>[esc(x.actor),esc(x.requests),esc(x.actions),esc(x.failed),esc(when(x.last))]),'Sin datos.'));
h+=card('Cambios en Shopify',table(['Tienda','Herramienta','Operación','Total','Correctos','Fallidos','Desconocidos'],d.changes.map(x=>[esc(x.store),esc(x.tool),'<code>'+esc(x.mutation)+'</code>',esc(x.total),esc(x.ok),esc(x.failed),esc(x.unknown)]),'Ningún cambio registrado con estos filtros.'));
h+=card('Errores más repetidos',table(['Herramienta','Error','Veces','Último'],d.errors.map(x=>[esc(x.tool),esc(x.error),esc(x.total),esc(when(x.last))]),'Sin errores.'));
h+=card('Evolución diaria',table(['Día','Peticiones','Escrituras','Fallos'],d.daily.map(x=>[esc(x.day),esc(x.requests),esc(x.actions),esc(x.failed)]),'Sin datos.'));
if(d.history.length)h+=card('Histórico anterior a la captura (parcial)','<p class="muted">Reconstruido de las tablas de cada herramienta. No incluye consultas, etiquetado, stock inmediato, colecciones ni GraphQL.</p>'+table(['Herramienta','Qué','Cantidad','Primero','Último'],d.history.map(x=>[esc(x.tool),esc(x.unit),esc(x.count),esc(when(x.first)),esc(when(x.last))]),''));
if(d.lost.events||d.lost.writes)h+=card('Cobertura','<p class="batch-error">Registros perdidos por fallos de la auditoría: '+esc(d.lost.events)+' de uso y '+esc(d.lost.writes)+' cambios.</p>');
$('#u-report').innerHTML=h}
const json=v=>'<pre style="white-space:pre-wrap;max-height:320px;overflow:auto">'+esc(JSON.stringify(v,null,2))+'</pre>';
async function load(){const p=params();$('#u-status').textContent='Consultando…';try{const d=await get('/api/usage/summary?'+p);$('#u-from').value=d.from;$('#u-to').value=d.to;options($('#u-tool'),d.catalog);options($('#u-store'),d.stores);render(d);$('#u-status').textContent='';const q=params();$('#u-csv-events').href='/api/usage/events.csv?'+q;$('#u-csv-writes').href='/api/usage/writes.csv?'+q}catch(e){$('#u-status').textContent=e.message;$('#u-report').innerHTML=''}}
async function search(){const p=params(),q=$('#u-q').value.trim();if(q)p.set('q',q);const box=$('#u-trace');box.textContent='Buscando…';try{const d=await get('/api/usage/writes?'+p);
let h=d.notice?'<p class="muted">'+esc(d.notice)+'</p>':'';
h+=table(['Fecha','Usuario','Tienda','Origen','Operación','Resultado','Detalle'],d.writes.map(x=>[esc(when(x.at)),esc(x.actor||'—'),esc(x.store),esc(x.tool||'(sin terminar)')+'<br><span class="muted">'+esc(CH[x.channel]||'')+(x.mcp_tool?' · '+esc(x.mcp_tool):'')+'</span>','<code>'+esc(x.mutation)+'</code>',x.ok===true?'<span class="badge">CORRECTO</span>':x.ok===false?'<span class="badge">FALLIDO</span>':'<span class="badge">DESCONOCIDO</span>','<details><summary>Ver</summary>'+json({recursos:x.resources,variables:x.variables,errores:x.errors,mutacion:x.document})+'</details>']),'No hay cambios capturados que coincidan.');
if(d.history.length)h+='<h3>Cambios de Administración anteriores a la captura</h3>'+table(['Fecha','Tienda','Operación','Resultado','Detalle'],d.history.map(x=>[esc(when(x.at)),esc(x.store),'<code>'+esc(x.kind)+'</code>',esc(x.status),'<details><summary>Ver</summary>'+json({recurso:x.resource,antes:x.before,despues:x.after,error:x.error})+'</details>']),'');
box.innerHTML=h}catch(e){box.textContent=e.message}}
$('#u-form').addEventListener('submit',e=>{e.preventDefault();load();if($('#u-trace').innerHTML)search()});
$('#u-search').addEventListener('submit',e=>{e.preventDefault();search()});
load()})();
</script>'''
