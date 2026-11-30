"""Store scanner audit envelopes before acknowledging JetStream delivery."""

from alembic import op

revision = "20261120_0015"
down_revision = "20261120_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table qr_trust.scanner_audit_receipts (
          event_id text primary key,
          envelope jsonb not null,
          payload_sha256 text not null check (payload_sha256 ~ '^[0-9a-f]{64}$'),
          first_subject text not null,
          first_stream_sequence bigint not null check (first_stream_sequence > 0),
          received_at timestamptz not null default clock_timestamp(),
          check (jsonb_typeof(envelope) = 'object'),
          check (envelope->>'event_id' is not distinct from event_id),
          check (envelope->>'type' is not distinct from 'scanner.decision.recorded')
        )
    """)
    op.execute("revoke all on qr_trust.scanner_audit_receipts from public")


def downgrade() -> None:
    op.execute("lock table qr_trust.scanner_audit_receipts in access exclusive mode")
    op.execute("""
        do $$
        begin
          if exists (select 1 from qr_trust.scanner_audit_receipts) then
            raise exception 'Scanner audit receipts must be retained for downgrade';
          end if;
        end $$
    """)
    op.execute("drop table qr_trust.scanner_audit_receipts")
