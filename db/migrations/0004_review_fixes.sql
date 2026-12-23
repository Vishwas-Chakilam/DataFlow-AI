-- Deleting a dataset also removes field names from the plans of its runs. Every other change stays refused.
CREATE OR REPLACE FUNCTION refuse_plan_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.digest <> OLD.digest THEN
    RAISE EXCEPTION 'published plan revisions are immutable';
  END IF;
  IF NEW.graph IS DISTINCT FROM OLD.graph
     AND NOT EXISTS (SELECT 1 FROM runs WHERE id = OLD.run_id AND purged_at IS NOT NULL) THEN
    RAISE EXCEPTION 'published plan revisions are immutable';
  END IF;
  RETURN NEW;
END $$;

CREATE TRIGGER audit_no_truncate BEFORE TRUNCATE ON audit_events
  FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();

-- One committed result per stage of a run. The old index repeated the primary key, so it did not enforce this.
DROP INDEX manifests_one_commit;
CREATE UNIQUE INDEX manifests_one_commit ON manifests (run_id, node_id) WHERE status = 'committed';
