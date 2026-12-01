-- Galería de variantes: trabajos de subida de zip (producto/SKU/fotos) que se comprueban o se publican en Shopify.
CREATE TABLE IF NOT EXISTS gallery_jobs (
    id bigserial PRIMARY KEY,
    mode text NOT NULL CHECK (mode IN ('check','publish')),
    state text NOT NULL DEFAULT 'PENDING' CHECK (state IN ('PENDING','RUNNING','DONE','DONE_WITH_ERRORS','ERROR','CANCELLED')),
    stores text[] NOT NULL,
    filename text NOT NULL DEFAULT '',
    size_bytes bigint NOT NULL DEFAULT 0,
    work_dir text NOT NULL DEFAULT '',
    source_job_id bigint REFERENCES gallery_jobs(id) ON DELETE SET NULL,
    products jsonb NOT NULL DEFAULT '[]',
    results jsonb NOT NULL DEFAULT '[]',
    warnings jsonb NOT NULL DEFAULT '[]',
    progress text NOT NULL DEFAULT '',
    error text,
    cancel_requested boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    finished_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS gallery_jobs_state_idx ON gallery_jobs (state, id);
