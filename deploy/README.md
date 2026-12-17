# Despliegue de content-hub con ng-deploy

Sustituye al workflow de GitHub Actions (runner `newgarden-vm`), retirado: un `push` a `main` ya no despliega nada.

## Secretos (root, 0400, `/etc/newgarden/apps/content-hub/`)
| Fichero | Contenido |
|---|---|
| `postgres_password` | contraseña de Postgres (`openssl rand -hex 32`) |
| `app.env` | `DATABASE_URL=postgresql://contenthub:<postgres_password>@db:5432/contenthub`, `PLATFORM_URL=https://cloud-platform-api.newgarden.es`, `PLATFORM_TOKEN=ngs_…`, `HUB_INTERNAL_SECRET=<openssl rand -hex 32>` |
| `mcp.env` | `HUB_INTERNAL_SECRET=<el mismo valor que en app.env>` |

La clave de DeepL, la de galería y los tokens de Shopify se piden a Platform; no van en estos ficheros.

## Alta
```bash
docker build -t newgarden-content-hub:1.0.0 .
sudo ng-deploy content-hub --compose deploy/compose.yml --routes deploy/routes.json --local --dry-run
sudo ng-deploy content-hub --compose deploy/compose.yml --routes deploy/routes.json --local
```
La ruta del MCP necesita antes la entrada de `deploy/compose-policy.content-hub.json` en `/etc/newgarden/compose-policy.json` (root).

## Acceso
- Web: `https://cloud-content-hub.newgarden.es`, privado con SSO de Entra. El hub atribuye cada acción al correo del usuario (`X-Auth-Request-Email`) y rechaza con 401 lo que llegue sin identidad (`HUB_REQUIRE_IDENTITY=1`).
- MCP: `https://cloud-content-hub-mcp.newgarden.es/mcp` con `Authorization: Bearer hubmcp_…` (token personal).
  ```bash
  docker exec -i content-hub-app-1 python -m scripts.mcp_tokens add <usuario>   # una sola vez; list / revoke <id>
  claude mcp add --transport http newgarden-content-hub https://cloud-content-hub-mcp.newgarden.es/mcp --header "Authorization: Bearer hubmcp_…"
  ```

## Actualizar
```bash
docker build -t newgarden-content-hub:1.0.1 .   # y subir la etiqueta en deploy/compose.yml
sudo ng-update content-hub --compose deploy/compose.yml --routes deploy/routes.json --local --data-external
```
Las migraciones SQL se aplican solas al arrancar y no se revierten con el rollback de imagen.
