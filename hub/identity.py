"""Identidad de quien llama al hub. Se confía solo en lo que pone el perímetro (Traefik + SSO) o el MCP interno.

- Web: el SSO añade `X-Auth-Request-Email` (y `-User`); el perímetro sobrescribe lo que envíe el cliente.
- MCP: el servicio MCP valida el token personal del usuario y reenvía al hub `X-Hub-Mcp-Token` junto con el secreto
  compartido `X-Hub-Internal`. Sin ese secreto, ninguna de esas cabeceras vale: un usuario no puede suplantar a otro.
- Con HUB_REQUIRE_IDENTITY=1, toda petición sin identidad (salvo /health) se rechaza con 401.
"""
import hashlib, hmac, os, re, time

from starlette.concurrency import run_in_threadpool

from .db import pool


def _secret():
    path = os.getenv('HUB_INTERNAL_SECRET_FILE')
    if path and os.path.exists(path):
        return open(path, encoding='utf-8').read().strip()
    return os.getenv('HUB_INTERNAL_SECRET', '').strip()


INTERNAL_SECRET = _secret()
REQUIRE = os.getenv('HUB_REQUIRE_IDENTITY', '') == '1'
EMAIL = re.compile(r'^[^\s@<>]{1,64}@[^\s@<>]{1,190}$')
_cache = {}  # hash -> (expira, etiqueta|None)
TTL_OK, TTL_BAD = 60, 10


def _lookup(token):
    digest = hashlib.sha256(token.encode()).digest()
    hit = _cache.get(digest)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    with pool.connection() as c:
        row = c.execute('SELECT label FROM mcp_tokens WHERE token_hash=%s AND revoked_at IS NULL', (digest,)).fetchone()
        if row:
            c.execute('UPDATE mcp_tokens SET last_used_at=now() WHERE token_hash=%s AND (last_used_at IS NULL OR last_used_at<now()-interval \'5 minutes\')', (digest,))
    label = row[0] if row else None
    _cache[digest] = (time.monotonic() + (TTL_OK if label else TTL_BAD), label)
    return label


def new_token():
    import secrets
    return 'hubmcp_' + secrets.token_urlsafe(32)


def digest_of(token):
    return hashlib.sha256(token.encode()).digest()


async def actor_from(headers):
    """Devuelve la identidad (texto) o None. `headers` con claves en minúsculas."""
    if INTERNAL_SECRET and hmac.compare_digest(headers.get('x-hub-internal', ''), INTERNAL_SECRET):
        token = headers.get('x-hub-mcp-token', '')
        label = await run_in_threadpool(_lookup, token) if token else None
        return f'mcp:{label}' if label else None
    email = headers.get('x-auth-request-email', '').strip().lower()
    if EMAIL.match(email):
        return email
    user = headers.get('x-auth-request-preferred-username', '').strip().lower() or headers.get('x-auth-request-user', '').strip().lower()
    return user[:120] if re.match(r'^[a-z0-9._@+-]{1,120}$', user) else None


class Require:
    """ASGI: resuelve la identidad una vez (scope['hub_actor']) y, si está activado, exige que exista."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = {k.decode('latin-1').lower(): v.decode('latin-1') for k, v in scope.get('headers', [])}
        scope['hub_actor'] = await actor_from(headers)
        if REQUIRE and not scope['hub_actor'] and scope.get('path') != '/health':
            body = b'{"detail":"Identidad no reconocida"}'
            await send({'type': 'http.response.start', 'status': 401, 'headers': [(b'content-type', b'application/json'), (b'content-length', str(len(body)).encode())]})
            return await send({'type': 'http.response.body', 'body': body})
        await self.app(scope, receive, send)
