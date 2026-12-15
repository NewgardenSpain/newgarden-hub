"""Editor de conexiones del hub. Las claves nunca se devuelven al cliente."""
import os
import re
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.concurrency import run_in_threadpool
from psycopg.types.json import Jsonb


def parse_connection(body):
    if not isinstance(body, dict) or type(body.get('edit')) is not bool:
        raise HTTPException(400, 'Solicitud no válida')
    def field(name):
        value = body.get(name)
        return value.strip() if isinstance(value, str) else ''

    code = field('code').upper()
    domain = field('domain').lower().removeprefix('https://').rstrip('/')
    if not re.fullmatch(r'[A-Z0-9_-]{2,12}', code):
        raise HTTPException(400, 'El código debe tener entre 2 y 12 letras, números, guiones o guiones bajos.')
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.myshopify\.com', domain):
        raise HTTPException(400, 'Usa el dominio original de la tienda, por ejemplo tienda.myshopify.com.')
    if body.get('method') == 'token':
        config = {'admin_token': field('token')}
    elif body.get('method') == 'client':
        config = {'client_id': field('client_id'), 'client_secret': field('client_secret')}
    else:
        raise HTTPException(400, 'Selecciona un método de conexión.')
    if not all(re.fullmatch(r'[!-~]{1,2048}', value) for value in config.values()):
        raise HTTPException(400, 'Completa las credenciales sin espacios.')
    return code, domain, body['edit'], config


def save_connection(body, pool, store_token, graphql):
    code, domain, edit, config = parse_connection(body)
    try:
        token = store_token(domain, config, verify=True)
        if not token or graphql(domain, token, '{ shop { myshopifyDomain } }')['shop']['myshopifyDomain'].lower() != domain:
            raise ValueError()
    except Exception:
        raise HTTPException(422, 'No se pudo verificar la conexión. Revisa el dominio, las claves y la instalación de la app.') from None

    with pool.connection() as conn:
        conn.execute('LOCK TABLE stores IN SHARE ROW EXCLUSIVE MODE')
        row = conn.execute('SELECT domain,config,active FROM stores WHERE code=%s', (code,)).fetchone()
        if edit:
            if not row or not row[2] or (row[0] or '').lower() != domain:
                raise HTTPException(409, 'La tienda ha cambiado. Actualiza la lista.')
            prior = dict(row[1])
            for key in ('credentials_env', 'admin_token', 'client_id', 'client_secret'):
                prior.pop(key, None)
            conn.execute('UPDATE stores SET config=%s WHERE code=%s', (Jsonb({**prior, **config}), code))
        else:
            if row or conn.execute('SELECT 1 FROM stores WHERE lower(domain)=%s', (domain,)).fetchone():
                raise HTTPException(409, 'Ya existe ese código o dominio en el hub. Edita la conexión existente.')
            conn.execute('INSERT INTO stores(code,domain,active,config) VALUES(%s,%s,true,%s)', (code, domain, Jsonb(config)))
    return {'code': code}


def install_connections(app, pool, store_token, graphql):
    @app.get('/store-connection', include_in_schema=False)
    def editor(request: Request):
        origin = os.getenv('GARDENPEDIA_ORIGIN') or f'{request.url.scheme}://{request.url.hostname}:8790'
        if 'GARDENPEDIA_ORIGIN' not in os.environ and request.url.hostname in ('localhost', '127.0.0.1'):
            origin = f'{request.url.scheme}://localhost:8790 {request.url.scheme}://127.0.0.1:8790'
        return FileResponse(Path(__file__).with_name('connection.html'), headers={
            'Cache-Control': 'no-store',
            'Content-Security-Policy': f"frame-ancestors 'self' {origin}; connect-src 'self'; form-action 'none'",
        })

    @app.post('/api/store-connection')
    async def connect(request: Request):
        if request.headers.get('x-hub-editor') != '1' or request.headers.get('content-type') != 'application/json':
            raise HTTPException(400, 'Usa el editor del hub.')
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, 'Solicitud no válida') from None
        return await run_in_threadpool(save_connection, body, pool, store_token, graphql)
