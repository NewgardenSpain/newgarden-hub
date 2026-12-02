-- Seguimiento en vivo de los trabajos de galería y relanzado de los pendientes.
ALTER TABLE gallery_jobs ADD COLUMN activity jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE gallery_jobs ADD COLUMN resumed_from bigint REFERENCES gallery_jobs(id) ON DELETE SET NULL;
CREATE UNIQUE INDEX gallery_jobs_resumed_from ON gallery_jobs(resumed_from) WHERE resumed_from IS NOT NULL;
