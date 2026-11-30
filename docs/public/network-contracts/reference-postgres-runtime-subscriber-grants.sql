begin;

grant usage on schema qr_trust to :"runtime_subscriber_role";

grant select (subscriber_id, durable_name, status)
  on qr_trust.nats_subscribers to :"runtime_subscriber_role";
grant select (subscriber_id, subject)
  on qr_trust.nats_subscriber_subjects to :"runtime_subscriber_role";

grant select (artifact_id, artifact_hash, artifact_type, version, canonical_json, publication_status)
  on qr_trust.published_artifacts to :"runtime_subscriber_role";

grant insert (
  provider_id, destination_host, destination_url, final_url, verdict, risk_score,
  reason_codes, observed_at, expires_at, scanner_scope, provider_checked_at,
  provider_response_status, source_artifact_hash
) on qr_trust.runtime_observations to :"runtime_subscriber_role";
grant select (source_artifact_hash)
  on qr_trust.runtime_observations to :"runtime_subscriber_role";

commit;
