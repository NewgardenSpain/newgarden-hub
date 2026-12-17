"""Auditoría de uso del hub: qué herramientas se usan y qué se envía a escribir, y quién (identidad del SSO o `mcp:<etiqueta>`).

No registra IPs ni identificadores de equipo.
Ningún fallo de este módulo puede detener o alterar la operación auditada.
"""
import contextvars, json, logging, os, queue, re, threading, time, uuid
from concurrent.futures import ThreadPoolExecutor as _Executor
from contextlib import contextmanager
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import identity

log = logging.getLogger('hub.audit')

# --- Base de datos -------------------------------------------------------------------
# Pool propio y con plazos cortos: la auditoría no compite por las conexiones de la
# aplicación ni la deja esperando si la tabla está bloqueada o la base no responde.
_pool = None
_pool_lock = threading.Lock()
_down_until = 0.0
RETRY_AFTER = 30


def _database():
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ConnectionPool(os.environ['DATABASE_URL'], min_size=0, max_size=3, timeout=2, open=True,
                                   kwargs={'connect_timeout': 2, 'options': '-c statement_timeout=2000 -c lock_timeout=1000'})
    return _pool


def _run(fn):
    """Ejecuta fn(conexión). Devuelve (True, resultado) o (False, None); tras un fallo no reintenta en RETRY_AFTER s."""
    global _down_until
    if time.monotonic() < _down_until:
        return False, None
    try:
        with _database().connection() as c:
            return True, fn(c)
    except Exception as exc:  # noqa: BLE001 - la auditoría nunca rompe la operación
        _down_until = time.monotonic() + RETRY_AFTER
        log.error('Auditoría no disponible: %s: %s', type(exc).__name__, str(exc)[:200])
        return False, None


# --- Contexto de la operación en curso -------------------------------------------------
class Context:
    def __init__(self, channel, request_id=None, actor=None):
        self.request_id = request_id or uuid.uuid4()
        self.channel = channel
        self.actor = actor
        self.stores = set()
        self.writes = 0
        self.error = None
        self.worked = False


_current = contextvars.ContextVar('hub_audit', default=None)


def request_id():
    ctx = _current.get()
    return ctx.request_id if ctx else None


def actor():
    """Quién origina la operación en curso (None si no hay contexto o identidad)."""
    ctx = _current.get()
    return ctx.actor if ctx else None


def note_error(message):
    ctx = _current.get()
    if ctx and message:
        ctx.error = str(message)[:500]


class ThreadPoolExecutor(_Executor):
    """ThreadPoolExecutor que conserva el contexto de auditoría en cada tarea (map usa submit)."""
    def submit(self, fn, /, *args, **kwargs):
        return super().submit(contextvars.copy_context().run, fn, *args, **kwargs)


# --- Enmascarado y recorte -------------------------------------------------------------
MAX_JSON = 20000
MAX_DOCUMENT = 5000
_SECRET_KEY = re.compile(r'token|secret|password|authorization|api_?key', re.I)
_PERSONAL_KEY = re.compile(r'^customer|e-?mail|phone$|^(first|last)_?name$|address(es|[12])?$|^zip$', re.I)
_EMAIL = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')
_SHOPIFY_TOKEN = re.compile(r'\bshp[a-z]{2}_[A-Za-z0-9]+')
_STRING = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"')
_GID = re.compile(r'gid://shopify/[A-Za-z]+/\d+')
_SENSITIVE_MUTATION = re.compile(r'^(customer|order|draftOrder|checkout|company|giftCard|staff|fulfillment|refund|return|abandon)|Customer')


def clean_text(value):
    return _SHOPIFY_TOKEN.sub('***', _EMAIL.sub('***@***', str(value))).replace('\x00', '')


def mask(value, sensitive=False):
    """Copia sin secretos ni datos personales. `sensitive`: oculta todo texto que no sea un GID."""
    if isinstance(value, dict):
        return {str(k): '***' if _SECRET_KEY.search(str(k)) or _PERSONAL_KEY.search(str(k)) else mask(v, sensitive)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask(v, sensitive) for v in value]
    if isinstance(value, str):
        if sensitive and not value.startswith('gid://'):
            return '***'
        return clean_text(value)
    return value


def _shorten(value, limit):
    if isinstance(value, dict):
        return {k: _shorten(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_shorten(v, limit) for v in value]
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + '…'
    return value


def clip(value):
    text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= MAX_JSON:
        return value
    value = _shorten(value, 500)
    text = json.dumps(value, ensure_ascii=False, default=str)
    return value if len(text) <= MAX_JSON else {'_recortado': True, 'inicio': text[:MAX_JSON]}


def gids(*values):
    found = {}
    for value in values:
        if value:
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
            found.update(dict.fromkeys(_GID.findall(text)))
    return list(found)[:500]


# --- Análisis de documentos GraphQL ----------------------------------------------------
def mutation_fields(query, operation_name=None):
    """Campos raíz de la mutación que se va a ejecutar; lista vacía si es una consulta."""
    text = re.sub(r'#[^\n]*', '', _STRING.sub('""', query or ''))
    tokens = re.findall(r'\.\.\.|[A-Za-z_]\w*|\S', text)
    found, i, n = [], 0, len(tokens)
    while i < n:
        kind, name = 'query', None
        if tokens[i] in ('query', 'mutation', 'subscription', 'fragment'):
            kind = tokens[i]; i += 1
            if i < n and re.match(r'[A-Za-z_]', tokens[i]):
                name = tokens[i]
        parens = 0
        while i < n and not (tokens[i] == '{' and not parens):
            parens += {'(': 1, ')': -1}.get(tokens[i], 0); i += 1
        wanted = kind == 'mutation' and (not operation_name or name == operation_name)
        depth, roots = 0, []
        while i < n:
            tok = tokens[i]
            if tok in '{(':
                depth += 1
            elif tok in '})':
                depth -= 1
                if not depth:
                    i += 1; break
            elif wanted and depth == 1:
                if tok == '@':
                    i += 1
                elif tok == '...':
                    i += 2 if i + 1 < n and tokens[i + 1] == 'on' else 1
                elif re.match(r'[A-Za-z_]', tok) and not (i + 1 < n and tokens[i + 1] == ':'):
                    roots.append(tok)
            i += 1
        if wanted:
            found += roots or ['mutation']
    return list(dict.fromkeys(found))


# --- Cambios enviados a Shopify ----------------------------------------------------------
_store_codes = {}
_lost = {'events': 0, 'writes': 0}


def store_code(domain):
    if domain not in _store_codes:
        ok, row = _run(lambda c: c.execute('SELECT code FROM stores WHERE domain=%s ORDER BY active DESC,code LIMIT 1', (domain,)).fetchone())
        if not ok:
            return domain
        _store_codes[domain] = row[0] if row else domain
    return _store_codes[domain]


def _begin_write(code, mutation, resources, document, variables):
    """Anota el intento ANTES de enviarlo: si el proceso muere, queda con resultado desconocido."""
    ctx = _current.get()
    if ctx:
        ctx.writes += 1
        ctx.stores.add(code)
    ok, row = _run(lambda c: c.execute(
        'INSERT INTO audit_shopify_writes(request_id,store_code,mutation,resource_gids,document,variables,actor) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING id',
        (ctx.request_id if ctx else uuid.uuid4(), code, mutation, resources, document, Jsonb(variables), ctx.actor if ctx else None)).fetchone())
    if not ok:
        _lost['writes'] += 1
        log.error('Escritura sin auditar: %s %s %s', code, mutation, resources[:5])
        return None
    return row[0]


def _end_write(write_id, ok, errors, started, resources=()):
    if write_id is None:
        return
    _run(lambda c: c.execute(
        'UPDATE audit_shopify_writes SET ok=%s,errors=%s,duration_ms=%s,resource_gids=(SELECT COALESCE(array_agg(DISTINCT g),\'{}\') FROM unnest(resource_gids||%s::text[]) g) WHERE id=%s',
        (ok, Jsonb(clip(mask(errors))) if errors else None, int((time.monotonic() - started) * 1000), list(resources), write_id)))


def _user_errors(value):
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower().endswith('usererrors') and isinstance(item, list):
                found += item
            else:
                found += _user_errors(item)
    elif isinstance(value, list):
        for item in value:
            found += _user_errors(item)
    return found


def _outcome_of_exception(exc):
    """False si el destino rechazó la petición; None si no se sabe si llegó a aplicarse."""
    detail = str(getattr(exc, 'detail', ''))
    rejected = re.search(r'HTTP 4\d\d|rechazó el token|galería 4\d\d', detail)
    return False if rejected else None


def graphql_call(send, domain, token, query, variables=None, operation_name=None):
    """Envuelve toda llamada GraphQL a Shopify; solo las mutaciones dejan registro de escritura."""
    write_id = None
    try:
        fields = mutation_fields(query, operation_name)
        if not fields:
            ctx = _current.get()
            if ctx:
                ctx.stores.add(store_code(domain))
        else:
            sensitive = any(_SENSITIVE_MUTATION.search(f) for f in fields)
            document = clean_text(_STRING.sub('"***"', query) if sensitive else query)[:MAX_DOCUMENT]
            write_id = _begin_write(store_code(domain), ','.join(fields)[:300], gids(variables, query), document,
                                    clip(mask(variables or {}, sensitive)))
    except Exception:  # noqa: BLE001
        fields = []
        log.exception('No se pudo preparar la auditoría de la llamada a Shopify')
    started = time.monotonic()
    try:
        payload = send(domain, token, query, variables, operation_name)
    except BaseException as exc:
        _end_write(write_id, _outcome_of_exception(exc), [{'message': str(getattr(exc, 'detail', type(exc).__name__))[:500]}], started)
        raise
    if write_id is not None:
        try:
            errors = list(payload.get('errors') or []) + _user_errors(payload.get('data'))
            _end_write(write_id, not errors, errors, started, gids(payload.get('data')))
        except Exception:  # noqa: BLE001
            log.exception('No se pudo cerrar la auditoría de la escritura %s', write_id)
    return payload


def gallery_call(send, code, body):
    """Envuelve la escritura de minigalerías a través de la app «galería de variantes»."""
    write_id = None
    try:
        write_id = _begin_write(code or 'desconocida', 'galeria.guardar', gids(body), None, clip(mask(body or {})))
    except Exception:  # noqa: BLE001
        log.exception('No se pudo preparar la auditoría de la galería')
    started = time.monotonic()
    try:
        result = send()
    except BaseException as exc:
        _end_write(write_id, _outcome_of_exception(exc), [{'message': str(getattr(exc, 'detail', type(exc).__name__))[:500]}], started)
        raise
    if write_id is not None:
        try:
            bad = [r for r in result.get('results', []) if not r.get('ok')]
            _end_write(write_id, not bad, bad, started)
        except Exception:  # noqa: BLE001
            log.exception('No se pudo cerrar la auditoría de la galería')
    return result


# --- Eventos de uso ----------------------------------------------------------------------
_events = queue.Queue(maxsize=10000)
_writer_lock = threading.Lock()
_writer = None
_flush_lock = threading.Lock()
_pending = []
EVENT_SQL = ('INSERT INTO audit_events(at,request_id,channel,tool,action,mcp_tool,is_write,status,duration_ms,stores,detail,error,actor) '
             'VALUES(to_timestamp(%s),%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)')


def record(ctx, tool, action, is_write, status=None, duration_ms=None, mcp_tool=None, detail=None, error=None):
    global _writer
    try:
        _events.put_nowait((time.time(), ctx.request_id, ctx.channel, tool, action, mcp_tool, is_write, status, duration_ms,
                            sorted(ctx.stores), Jsonb(detail or {}), clean_text(error)[:500] if error else None, ctx.actor))
    except queue.Full:
        _lost['events'] += 1
        return
    with _writer_lock:
        if _writer is None:
            _writer = threading.Thread(target=_write_loop, name='audit-writer', daemon=True)
            _writer.start()


def flush():
    """Vuelca los eventos pendientes. Si la base no responde se conservan para el siguiente intento."""
    with _flush_lock:
        while True:
            while len(_pending) < 200:
                try:
                    _pending.append(_events.get_nowait())
                except queue.Empty:
                    break
            lost = dict(_lost)
            if not _pending and not any(lost.values()):
                return True

            def save(c):
                if _pending:
                    c.cursor().executemany(EVENT_SQL, _pending)
                if any(lost.values()):
                    c.execute("INSERT INTO audit_events(request_id,channel,tool,action,is_write,detail) VALUES(%s,'fondo','Auditoría','registros perdidos',false,%s)",
                              (uuid.uuid4(), Jsonb(lost)))
            if not _run(save)[0]:
                return False
            _pending.clear()
            for key, count in lost.items():
                _lost[key] -= count


def _write_loop():
    while True:
        time.sleep(1)
        try:
            flush()
        except Exception:  # noqa: BLE001
            log.exception('Error volcando la auditoría')


@contextmanager
def background(tool, action):
    """Trabajo de fondo. Solo deja evento si hizo algo (job.worked, escrituras o excepción)."""
    ctx = Context('fondo', actor='sistema')
    token = _current.set(ctx)
    started = time.monotonic()
    try:
        yield ctx
    except BaseException as exc:
        ctx.worked = True
        ctx.error = ctx.error or f'{type(exc).__name__}: {exc}'
        raise
    finally:
        _current.reset(token)
        if ctx.worked or ctx.writes:
            record(ctx, tool, action, ctx.writes > 0, duration_ms=int((time.monotonic() - started) * 1000), error=ctx.error)


# --- Catálogo de herramientas ------------------------------------------------------------
UNCLASSIFIED = 'sin_clasificar'
PAGES = {'/': 'Resumen', '/admin': 'Administración', '/products': 'Gestión de productos', '/gallery': 'Galería de variantes',
         '/products/batch': 'Traducción en lote', '/translation-campaigns': 'Campañas', '/translation-batches': 'Revisión de lotes',
         '/stock': 'Control de stock', '/tags': 'Etiquetado masivo', '/collections': 'Traducir colecciones', '/glossary': 'Glosario',
         '/glossary/review': 'Glosario', '/sku-links': 'Emparejar SKU', '/stores': 'Tiendas', '/api-docs': 'Documentación API',
         '/docs': 'Documentación API', '/usage': 'Uso y auditoría'}
PREFIXES = (
    ('/api/shopify/graphql', 'GraphQL Admin'), ('/api/shopify/', 'Gestión de productos'), ('/api/translate-cell', 'Gestión de productos'),
    ('/api/usage', 'Uso y auditoría'), ('/api/translation-context', 'Contexto de traducción'), ('/api/translation-batches', 'Traducción en lote'),
    ('/api/translation-campaigns', 'Campañas'), ('/api/translation-profiles', 'Tiendas'), ('/api/stores', 'Tiendas'),
    ('/api/glossary', 'Glosario'), ('/api/sku-candidates', 'Emparejar SKU'), ('/api/sku-links', 'Emparejar SKU'),
    ('/api/stock', 'Control de stock'), ('/api/tags', 'Etiquetado masivo'), ('/api/collections', 'Traducir colecciones'),
    ('/api/admin', 'Administración'), ('/api/gallery', 'Galería de variantes'), ('/api/jobs', 'Cola de traducción'),
    ('/api/process', 'Cola de traducción'), ('/api/products', 'Cola de traducción'),
)
# POST que solo consultan o previsualizan.
READ_POSTS = {'/api/admin/global/preview', '/api/admin/global/sku-check', '/api/admin/global/find', '/api/admin/duplicates/search',
              '/api/admin/grid/search', '/api/admin/prices/find', '/api/admin/prices/search', '/api/admin/categories/edit/preview',
              '/api/translation-batches/resolve', '/api/translation-batches/parse-skus', '/api/translate-cell', '/api/shopify/graphql'}
# Refrescos automáticos de pantalla: si van bien y no vienen del MCP, no son un uso.
POLLS = {'/api/process', '/api/jobs', '/api/sku-candidates/recompute-status', '/api/gallery/jobs', '/api/gallery/jobs/{job_id}',
         '/api/translation-campaigns', '/api/translation-campaigns/{campaign_id}'}


def classify(method, path):
    """(herramienta, acción, es_escritura) de una ruta declarada (con sus {parámetros})."""
    if method in ('GET', 'HEAD') and path in PAGES:
        return PAGES[path], 'abrir pantalla', False
    tool = next((name for prefix, name in PREFIXES if path.startswith(prefix)), UNCLASSIFIED)
    return tool, f'{method} {path}', method not in ('GET', 'HEAD', 'OPTIONS') and path not in READ_POSTS


# --- Middleware --------------------------------------------------------------------------
UI_COOKIE = 'hub_ui'
MAX_BODY = 200_000


def _channel(method, path, headers):
    if headers.get('x-hub-channel') == 'mcp':
        return 'mcp'
    if path in PAGES and 'text/html' in headers.get('accept', ''):
        return 'web'
    if UI_COOKIE in SimpleCookie(headers.get('cookie', '')):
        return 'web'
    referer = headers.get('referer')
    if referer and urlsplit(referer).netloc == headers.get('host'):
        return 'web'
    return 'api'


def _error_detail(body):
    try:
        detail = json.loads(body).get('detail')
        return detail if isinstance(detail, str) else json.dumps(mask(detail), ensure_ascii=False)
    except Exception:  # noqa: BLE001
        return body.decode('utf-8', 'replace')


class Middleware:
    """Un evento de uso por petición a la API y por pantalla abierta (ASGI puro: no toca los cuerpos)."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get('path', '')
        # Consultar el propio informe no infla las cifras: solo cuenta abrir su pantalla.
        if scope['type'] != 'http' or not (path.startswith('/api/') or path in PAGES) or path.startswith('/api/usage/') or path == '/api/whoami':
            return await self.app(scope, receive, send)
        try:
            headers = {k.decode('latin-1').lower(): v.decode('latin-1') for k, v in scope.get('headers', [])}
            ctx = Context(_channel(scope['method'], path, headers), actor=scope.get('hub_actor'))
            if ctx.channel == 'mcp' and identity.REQUIRE and not (ctx.actor or '').startswith('mcp:'):
                ctx.channel = 'api'  # la cabecera X-Hub-Channel la puede enviar cualquiera; solo el MCP con token es canal mcp
        except Exception:  # noqa: BLE001
            log.exception('No se pudo iniciar la auditoría de la petición')
            return await self.app(scope, receive, send)
        body, reply, status = bytearray(), bytearray(), [500]
        keep_body = path.rstrip('/') != '/api/store-connection' and scope['method'] not in ('GET', 'HEAD') and headers.get('content-type', '').startswith('application/json')

        async def audited_receive():
            message = await receive()
            if keep_body and message['type'] == 'http.request' and len(body) <= MAX_BODY:
                body.extend(message.get('body', b''))
            return message

        async def audited_send(message):
            if message['type'] == 'http.response.start':
                status[0] = message['status']
                kind = next((v for k, v in message.get('headers', []) if k.lower() == b'content-type'), b'')
                if kind.startswith(b'text/html'):
                    cookie = f'{UI_COOKIE}=1; Path=/; Max-Age=31536000; SameSite=Lax'.encode()
                    message = {**message, 'headers': [*message.get('headers', []), (b'set-cookie', cookie)]}
            elif message['type'] == 'http.response.body' and status[0] >= 400 and len(reply) < 4000:
                reply.extend(message.get('body', b'')[:4000])
            await send(message)

        token = _current.set(ctx)
        started = time.monotonic()
        try:
            await self.app(scope, audited_receive, audited_send)
        except BaseException as exc:
            status[0] = 500
            ctx.error = f'{type(exc).__name__}: {exc}'
            raise
        finally:
            _current.reset(token)
            try:
                self._finish(scope, headers, ctx, status[0], bytes(body), bytes(reply), started)
            except Exception:  # noqa: BLE001
                log.exception('No se pudo registrar el evento de uso')

    def _finish(self, scope, headers, ctx, status, body, reply, started):
        route = getattr(scope.get('route'), 'path', None)
        if not route:  # URL inexistente: no es el uso de ninguna herramienta
            return
        method = scope['method']
        tool, action, is_write = classify(method, route)
        query = {k: v[0] for k, v in parse_qs(scope.get('query_string', b'').decode('latin-1')).items()}
        if method == 'POST' and route == '/api/gallery/jobs':
            is_write = query.get('mode') == 'publish'
        if method == 'GET' and route in POLLS and status < 400 and ctx.channel != 'mcp':
            return
        is_write = is_write or ctx.writes > 0
        detail = {}
        # Solo las escrituras guardan contenido. El GraphQL genérico ya queda en audit_shopify_writes.
        if is_write and route != '/api/shopify/graphql':
            params = {**{k: str(v) for k, v in (scope.get('path_params') or {}).items()}, **query}
            if params:
                detail['parametros'] = mask(params)
            if body:
                try:
                    detail['cuerpo'] = mask(json.loads(body))
                except ValueError:
                    detail['cuerpo'] = {'_no_legible': len(body)}
            detail = clip(detail)
        error = ctx.error or (_error_detail(reply) if status >= 400 else None)
        record(ctx, tool, action, is_write, status, int((time.monotonic() - started) * 1000),
               headers.get('x-hub-mcp-tool', '')[:80] or None if ctx.channel == 'mcp' else None, detail, error)
