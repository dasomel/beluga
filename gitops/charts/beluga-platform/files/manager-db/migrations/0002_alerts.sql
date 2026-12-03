-- ADR-0011 D-ALERT-34 / Manager D-MALERT-3: alerts that Alertmanager delivers to the Manager portal.
-- Applied as role manager_owner on EVERY run of the migration Job, after 0001 (which already grants CONNECT and
-- USAGE on public to manager_writer), so every statement is re-runnable.
--
-- alert_occurrence: one row per alert occurrence, keyed by Alertmanager's label fingerprint and startsAt (a re-fire of
-- the same labels has a new startsAt, so it is a new occurrence). The Manager upserts redeliveries idempotently and
-- never reopens a resolved occurrence. Unlike sso_change_event this is not an audit trail: the Manager may DELETE
-- (retention prune of resolved and long-silent rows, default 30 days), so manager_writer gets DELETE here only.
-- alert_heartbeat: last time the always-firing Watchdog reached the portal (one row per alertname).

CREATE TABLE IF NOT EXISTS alert_occurrence (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  fingerprint       text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{16}$'),
  starts_at         timestamptz NOT NULL,
  ends_at           timestamptz,
  status            text NOT NULL CHECK (status IN ('firing', 'resolved')),
  alertname         text NOT NULL,
  severity          text NOT NULL CHECK (severity IN ('critical', 'warning', 'info', 'unknown')),
  labels            jsonb NOT NULL,
  annotations       jsonb NOT NULL,
  generator_url     text,
  receiver          text NOT NULL,
  first_received_at timestamptz NOT NULL DEFAULT now(),
  last_received_at  timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT alert_occurrence_identity UNIQUE (fingerprint, starts_at)
);

CREATE INDEX IF NOT EXISTS alert_occurrence_status_starts_idx ON alert_occurrence (status, starts_at DESC);

CREATE TABLE IF NOT EXISTS alert_heartbeat (
  alertname         text PRIMARY KEY,
  alert_starts_at   timestamptz NOT NULL,
  last_received_at  timestamptz NOT NULL DEFAULT now()
);

-- Column-level INSERT/UPDATE: id and first_received_at stay server-generated. REVOKE ALL first so a re-run converges.
REVOKE ALL ON alert_occurrence FROM manager_writer;
GRANT SELECT, DELETE ON alert_occurrence TO manager_writer;
GRANT INSERT (fingerprint, starts_at, ends_at, status, alertname, severity, labels, annotations, generator_url,
              receiver, last_received_at)
  ON alert_occurrence TO manager_writer;
GRANT UPDATE (ends_at, status, alertname, severity, labels, annotations, generator_url, receiver, last_received_at)
  ON alert_occurrence TO manager_writer;

REVOKE ALL ON alert_heartbeat FROM manager_writer;
GRANT SELECT ON alert_heartbeat TO manager_writer;
GRANT INSERT (alertname, alert_starts_at, last_received_at) ON alert_heartbeat TO manager_writer;
GRANT UPDATE (alert_starts_at, last_received_at) ON alert_heartbeat TO manager_writer;
