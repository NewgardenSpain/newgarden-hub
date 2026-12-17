#!/usr/bin/env python3
"""Carga en Platform las credenciales de Shopify que hoy guarda `stores.config` del hub.

Por defecto es una simulación (no escribe nada ni imprime valores). Con --apply ejecuta, por cada tienda,
`shop:add` y `credentials:set` en el contenedor de Platform; el valor viaja por stdin, nunca por argumentos.

  DATABASE_URL=postgres://… python3 scripts/export_to_platform.py --org newgarden [--apply]
Variables de credenciales_env (`<PREFIJO>_CLIENT_ID`/`_CLIENT_SECRET`) se leen del entorno del proceso.
"""
import argparse
import os
import re
import subprocess
import sys

import psycopg

NAMES = ('client_id', 'client_secret', 'admin_token')


def credentials_of(config):
    config = config or {}
    found = {k: config[k] for k in NAMES if config.get(k)}
    prefix = config.get('credentials_env')
    if prefix and 'client_id' not in found:
        cid, secret = os.getenv(f'{prefix}_CLIENT_ID', '').strip(), os.getenv(f'{prefix}_CLIENT_SECRET', '').strip()
        if cid and secret:
            found.update(client_id=cid, client_secret=secret)
    return found


def run(container, args, stdin=None):
    result = subprocess.run(['docker', 'exec', '-i', container, 'node', 'dist/cli.js', *args],
                            input=stdin, text=True, capture_output=True)
    if result.returncode:
        # Solo el mensaje de error del CLI; el valor nunca se imprime.
        raise SystemExit(f'Falló `{" ".join(args)}`: {result.stderr.strip()[:300]}')
    return result.stdout.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--org', required=True, help='slug de la organización en Platform')
    parser.add_argument('--container', default='platform-api-1')
    parser.add_argument('--apply', action='store_true')
    opts = parser.parse_args()
    if not os.getenv('DATABASE_URL'):
        sys.exit('Falta DATABASE_URL (base de datos del hub)')

    with psycopg.connect(os.environ['DATABASE_URL']) as conn:
        rows = conn.execute("SELECT code,domain,config FROM stores WHERE active AND domain IS NOT NULL ORDER BY code").fetchall()

    known = run(opts.container, ['shop:list', opts.org]) if opts.apply else ''
    total = 0
    for code, domain, config in rows:
        domain = domain.lower()
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]*\.myshopify\.com', domain):
            print(f'{code}: dominio no válido, se omite')
            continue
        creds = credentials_of(config)
        if not creds:
            print(f'{code} ({domain}): sin credenciales, se omite')
            continue
        print(f'{code} ({domain}): {", ".join(sorted(creds))}')
        if not opts.apply:
            continue
        if domain not in known:
            run(opts.container, ['shop:add', opts.org, domain, code, code])
        for name, value in creds.items():
            run(opts.container, ['credentials:set', opts.org, 'shopify', name, '--shop', domain], stdin=value)
            total += 1
    print(f'{total} credenciales cargadas' if opts.apply else 'Simulación: no se ha escrito nada (usa --apply)')


if __name__ == '__main__':
    main()
