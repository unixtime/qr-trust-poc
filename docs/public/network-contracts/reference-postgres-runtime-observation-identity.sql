alter table qr_trust.runtime_observations
  add column if not exists source_artifact_hash text
    check (source_artifact_hash ~ '^sha256:[0-9a-f]{64}$');

create unique index if not exists runtime_observations_source_artifact_hash_idx
  on qr_trust.runtime_observations (source_artifact_hash)
  where source_artifact_hash is not null;
