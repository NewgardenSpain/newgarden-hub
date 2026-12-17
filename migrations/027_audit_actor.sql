-- Auditoría por usuario: quién hizo cada acción. La identidad llega del SSO (cabecera X-Auth-Request-Email que pone
-- el perímetro) o, para el MCP, del token personal (`mcp:<etiqueta>`). Los procesos de fondo se anotan como `sistema`.
ALTER TABLE audit_events ADD COLUMN IF NOT EXISTS actor text;
ALTER TABLE audit_shopify_writes ADD COLUMN IF NOT EXISTS actor text;
CREATE INDEX IF NOT EXISTS audit_events_actor_idx ON audit_events (actor, at);
CREATE INDEX IF NOT EXISTS audit_shopify_writes_actor_idx ON audit_shopify_writes (actor, at);

-- Tokens personales del MCP. Solo se guarda el hash SHA-256; el token se muestra una vez al emitirlo.
CREATE TABLE IF NOT EXISTS mcp_tokens (
    id bigserial PRIMARY KEY,
    label text NOT NULL CHECK (label ~ '^[a-z0-9._-]{2,60}$'),
    token_hash bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    last_used_at timestamptz
);
