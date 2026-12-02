-- Auditoría de uso: qué herramientas se usan y qué se envía a escribir. No guarda personas, IPs ni equipos.
CREATE TABLE IF NOT EXISTS audit_events (
    id bigserial PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    request_id uuid NOT NULL,
    channel text NOT NULL CHECK (channel IN ('web','mcp','api','fondo')),
    tool text NOT NULL,
    action text NOT NULL,
    mcp_tool text,
    is_write boolean NOT NULL,
    status integer,
    duration_ms integer,
    stores text[] NOT NULL DEFAULT '{}',
    detail jsonb NOT NULL DEFAULT '{}'::jsonb,
    error text
);
CREATE INDEX IF NOT EXISTS audit_events_at_idx ON audit_events (at);
CREATE INDEX IF NOT EXISTS audit_events_tool_idx ON audit_events (tool, at);
CREATE INDEX IF NOT EXISTS audit_events_request_idx ON audit_events (request_id);

CREATE TABLE IF NOT EXISTS audit_shopify_writes (
    id bigserial PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    request_id uuid NOT NULL,
    store_code text NOT NULL,
    mutation text NOT NULL,
    resource_gids text[] NOT NULL DEFAULT '{}',
    document text,
    variables jsonb,
    ok boolean,              -- NULL: sin respuesta, resultado desconocido
    errors jsonb,
    duration_ms integer
);
CREATE INDEX IF NOT EXISTS audit_shopify_writes_at_idx ON audit_shopify_writes (at);
CREATE INDEX IF NOT EXISTS audit_shopify_writes_request_idx ON audit_shopify_writes (request_id);
CREATE INDEX IF NOT EXISTS audit_shopify_writes_gids_idx ON audit_shopify_writes USING gin (resource_gids);

ALTER TABLE admin_operations ADD COLUMN IF NOT EXISTS request_id uuid;
