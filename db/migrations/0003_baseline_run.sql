-- The earlier run this one is compared with, for reports repeated on each new export.
ALTER TABLE runs ADD COLUMN baseline_run_id uuid;
ALTER TABLE runs ADD FOREIGN KEY (tenant_id, baseline_run_id) REFERENCES runs (tenant_id, id);
ALTER TABLE runs ADD CHECK (baseline_run_id IS NULL OR baseline_run_id <> id);
