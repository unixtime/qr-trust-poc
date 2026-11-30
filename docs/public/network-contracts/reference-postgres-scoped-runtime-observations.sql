alter table qr_trust.runtime_observations
  add column if not exists scanner_scope jsonb,
  add column if not exists provider_checked_at timestamptz,
  add column if not exists provider_response_status text;

create index if not exists runtime_observations_scanner_lookup_idx
  on qr_trust.runtime_observations
    (provider_id, destination_host, observed_at desc)
  where scanner_scope is not null;
