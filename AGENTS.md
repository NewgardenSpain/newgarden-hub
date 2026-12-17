# Repository Guidelines

## Project Structure & Module Organization

- `hub/app.py` contains FastAPI routes, request models, Shopify integration, and embedded HTML/CSS/JavaScript; there is no separate frontend build or asset directory.
- `hub/worker.py` handles sequential translation jobs, DeepL requests, and output validation.
- `hub/db.py` manages PostgreSQL connections and startup migrations; `hub/schema.json` describes translation output.
- `migrations/` contains ordered SQL migrations. Add the next numbered file, such as `006_descriptive_name.sql`; applied migrations are recorded and should not be rewritten.
- `scripts/` contains backup and restore utilities. `deploy/` holds the `ng-deploy` files (the old GitHub Actions deploy workflow was removed).

## Build, Test, and Development Commands

Copy `.env.example` to `.env` and configure a strong database password and DeepL credentials before starting.

- `docker compose up -d --build`: build and start PostgreSQL, the API, and the worker.
- `docker compose ps`: inspect service health.
- `curl -fsS http://127.0.0.1:8787/health`: check the API using the default bind address and port; use `curl.exe` on Windows if needed.
- `docker compose logs --since=1h app worker`: inspect application and translation failures.
- `docker compose stop`: stop services while preserving data.
- `python -m compileall hub`: check Python syntax locally.

Open `/` for the interface and `/docs` for API documentation.

## Coding Style & Naming Conventions

Target Python 3.12. Use four-space indentation, `snake_case` functions and variables, `PascalCase` request models, and uppercase environment variables. Follow nearby conventions when editing embedded UI code; keep user-facing text consistent with the existing Spanish interface. Use parameterized SQL. No formatter or linter is configured; keep changes focused and avoid unrelated reformatting.

## Testing Guidelines

No automated test framework, test directory, or coverage threshold is configured. Check syntax, service health, and affected UI/API flows. Validate translation, locale selection, and field approval changes with controlled test data. Record commands and outcomes in the PR; note which actions write to Shopify (direct publication, editor actions, MCP write tools) versus the simulated queue publication.

## Commit & Pull Request Guidelines

Recent commits use short subjects, mostly Spanish, such as `Arreglo traducción por lotes`; no Conventional Commits pattern is established. PRs should describe behavior changes, link relevant issues, list validation, and include screenshots for UI changes. Highlight migrations and configuration changes. Pushes to `main` no longer deploy anything: deploying is a manual `ng-update` (see `deploy/README.md`).

## Security & Configuration

Never commit `.env`, credentials, logs, or database dumps. Keep credentials server-side. Per management policy, the previous mandatory human approval before Shopify writes no longer applies: the process was tested and must be fast, so do not add intermediate confirmation steps for Shopify writes (direct publication and the MCP write tools act on the requested operation). Review of translated content happens in Shopify. The app has no login of its own: it is published only behind the Entra SSO of the Newgarden perimeter (private route, `deploy/`), and `HUB_REQUIRE_IDENTITY=1` makes it reject any request without that identity. Every action is attributed to the user (`audit_events.actor`, `admin_operations.operator`); MCP clients use personal tokens (`scripts/mcp_tokens.py`). Never bind the app or MCP to a host port. Deployment is `ng-deploy`/`ng-update` (see `deploy/README.md`); there is no CI deploy workflow. Back up data before migrations or destructive restores.
