"""Cliente de la API de credenciales de Platform (única fuente de credenciales).

Se activa con PLATFORM_URL (p. ej. https://cloud-platform.newgarden.es) y PLATFORM_TOKEN (`ngs_…`).
Sin esas variables `enabled()` es False y el hub sigue con sus credenciales locales (respaldo temporal).
Nada de lo que devuelve Platform se registra en logs.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

_LOCK = threading.Lock()
_CACHE = {}  # dominio -> (token, expira_en_epoch)


class PlatformError(Exception):
    pass


def enabled():
    return bool(os.getenv('PLATFORM_URL', '').strip() and os.getenv('PLATFORM_TOKEN', '').strip())


def _post(path, body, timeout=20):
    base = os.environ['PLATFORM_URL'].strip().rstrip('/')
    request = urllib.request.Request(
        f'{base}/v1/credentials/{path}', data=json.dumps(body).encode(), method='POST',
        headers={'Content-Type': 'application/json', 'User-Agent': 'content-hub/1.0', 'Authorization': 'Bearer ' + os.environ['PLATFORM_TOKEN'].strip()})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise PlatformError(f'HTTP {exc.code}') from None
    except Exception as exc:
        raise PlatformError(type(exc).__name__) from None


def shopify_token(domain):
    """Token de Admin API de la tienda. Platform hace el intercambio; el hub solo lo cachea en memoria."""
    domain = domain.lower()
    with _LOCK:
        cached = _CACHE.get(domain)
        if cached and cached[1] > time.time():
            return cached[0]
    data = _post('shopify/token', {'shop': domain})
    token = data['access_token']
    expires_at = data.get('expires_at')
    if expires_at:
        # Platform garantiza al menos 10 min de vida; se renueva 2 min antes.
        ttl = datetime.fromisoformat(expires_at.replace('Z', '+00:00')).timestamp() - time.time() - 120
    else:
        ttl = 300  # token estático: se vuelve a pedir pronto para que una rotación surta efecto
    with _LOCK:
        _CACHE[domain] = (token, time.time() + max(ttl, 30))
    return token


def read(org, service, name, shop=None):
    """Valor en claro, solo para lo que no admite token (DeepL, claves de galería…). Requiere permiso `read`."""
    body = {'org': org, 'service': service, 'name': name}
    if shop:
        body['shop'] = shop.lower()
    return _post('read', body)['value']


_SECRETS = {}  # nombre -> (valor, expira_en_epoch)


def secret(name, env_name):
    """Clave de servicio (servicio `other`) pedida a Platform, con caché de 5 min para que una rotación surta efecto.
    Si Platform no está activado o no responde, se usa la variable de entorno como respaldo temporal."""
    fallback = os.getenv(env_name, '').strip()
    if not enabled():
        return fallback
    with _LOCK:
        cached = _SECRETS.get(name)
        if cached and cached[1] > time.time():
            return cached[0]
    try:
        value = read(os.getenv('PLATFORM_ORG', 'newgarden'), 'other', name).strip()
    except Exception:
        return fallback
    with _LOCK:
        _SECRETS[name] = (value, time.time() + 300)
    return value or fallback
