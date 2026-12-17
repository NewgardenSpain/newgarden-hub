"""Stateless Streamable HTTP transport for the Content Hub MCP tools.

Cada petición lleva el token personal del usuario (`Authorization: Bearer hubmcp_...`). El servicio no guarda tokens: se
los pregunta al hub (que los valida contra su base y atribuye las acciones a `mcp:<etiqueta>`).
"""
import json, os, time

import urllib.error
import urllib.request

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from scripts.content_hub_mcp import BASE_URL, IDENTITY, handle


def _secret():
    path = os.getenv("HUB_INTERNAL_SECRET_FILE")
    if path and os.path.exists(path):
        return open(path, encoding="utf-8").read().strip()
    return os.getenv("HUB_INTERNAL_SECRET", "").strip()


INTERNAL_SECRET = _secret()
ALLOWED_HOSTS = {h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "192.168.1.202,localhost,127.0.0.1").split(",") if h.strip()}
REQUIRE_TOKEN = os.getenv("MCP_REQUIRE_TOKEN", "") == "1"
_cache = {}  # token -> (expira, actor|None)

app = FastAPI(title="Newgarden Content Hub MCP", docs_url=None, redoc_url=None)


@app.get("/health", include_in_schema=False)
@app.get("/mcp/health", include_in_schema=False)  # la ruta publicada conserva el prefijo /mcp
def health():
    return {"status": "ok"}


def _validate(token):
    """Pregunta al hub quién es el dueño del token. Devuelve el actor o None."""
    hit = _cache.get(token)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    actor = None
    try:
        req = urllib.request.Request(BASE_URL + "/api/whoami", headers={"X-Hub-Internal": INTERNAL_SECRET, "X-Hub-Mcp-Token": token})
        with urllib.request.urlopen(req, timeout=5) as response:
            actor = json.loads(response.read()).get("actor")
    except urllib.error.HTTPError:
        actor = None
    except Exception:  # noqa: BLE001 - hub inaccesible: no se cachea
        return None
    _cache[token] = (time.monotonic() + (60 if actor else 10), actor)
    return actor


@app.api_route("/mcp", methods=["GET", "DELETE"], include_in_schema=False)
def unsupported_transport_method():
    return Response(status_code=405, headers={"Allow": "POST"})


@app.post("/mcp", include_in_schema=False)
async def mcp(request: Request):
    host = request.url.hostname
    if host not in ALLOWED_HOSTS:
        return JSONResponse({"error": "Invalid Host header"}, status_code=400)

    if REQUIRE_TOKEN:
        auth = request.headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not token or not INTERNAL_SECRET or not await run_in_threadpool(_validate, token):
            return JSONResponse({"error": "Token del MCP no válido"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
        IDENTITY.set({"X-Hub-Internal": INTERNAL_SECRET, "X-Hub-Mcp-Token": token})

    try:
        message = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse({
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32700, "message": "Parse error"},
        }, status_code=400)

    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return JSONResponse({
            "jsonrpc": "2.0",
            "id": message.get("id") if isinstance(message, dict) else None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }, status_code=400)

    result = await run_in_threadpool(handle, message)
    if "id" not in message:
        return Response(status_code=202)
    if result is None:
        return Response(status_code=202)
    if "error" in result:
        payload = {"jsonrpc": "2.0", "id": message["id"], **result}
    else:
        payload = {"jsonrpc": "2.0", "id": message["id"], "result": result}
    return JSONResponse(payload)
