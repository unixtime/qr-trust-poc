begin;

grant usage on schema qr_trust to :"scanner_audit_role";
grant select (subscriber_id, durable_name, status)
  on qr_trust.nats_subscribers to :"scanner_audit_role";
grant select (subscriber_id, subject)
  on qr_trust.nats_subscriber_subjects to :"scanner_audit_role";
grant select, insert (event_id, envelope, payload_sha256, first_subject, first_stream_sequence)
  on qr_trust.scanner_audit_receipts to :"scanner_audit_role";

commit;
