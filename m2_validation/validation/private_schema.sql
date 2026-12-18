CREATE SCHEMA IF NOT EXISTS m2_practice;
REVOKE ALL ON SCHEMA m2_practice FROM PUBLIC;
CREATE TABLE IF NOT EXISTS m2_practice.artifacts (
  sequence bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
  id text PRIMARY KEY CHECK (id ~ '^[0-9a-f]{64}$'),
  kind text NOT NULL CHECK (kind IN ('configuration','source_packet','research','publication','receipt')),
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  payload text NOT NULL CHECK (octet_length(payload) <= 25000000),
  sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS m2_practice_artifact_lookup ON m2_practice.artifacts(kind,name,sequence DESC);
REVOKE ALL ON m2_practice.artifacts FROM PUBLIC;
GRANT USAGE ON SCHEMA m2_practice TO m2_source_collector;
GRANT SELECT, INSERT ON m2_practice.artifacts TO m2_source_collector;
GRANT USAGE ON SEQUENCE m2_practice.artifacts_sequence_seq TO m2_source_collector;
