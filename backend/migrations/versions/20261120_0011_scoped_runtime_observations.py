"""Retain the provenance needed to use runtime observations in scanner decisions."""

from alembic import op

revision = "20261120_0011"
down_revision = "20261120_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        alter table qr_trust.runtime_observations
          add column if not exists scanner_scope jsonb,
          add column if not exists provider_checked_at timestamptz,
          add column if not exists provider_response_status text
    """)
    op.execute("""
        create index if not exists runtime_observations_scanner_lookup_idx
          on qr_trust.runtime_observations
            (provider_id, destination_host, observed_at desc)
          where scanner_scope is not null
    """)


def downgrade() -> None:
    op.execute("lock table qr_trust.runtime_observations in access exclusive mode")
    op.execute("""
        do $$
        begin
          if exists (
            select 1 from qr_trust.runtime_observations
            where scanner_scope is not null
              or provider_checked_at is not null
              or provider_response_status is not null
          ) then
            raise exception 'Runtime observation provenance must be retained for downgrade';
          end if;
        end $$
    """)
    op.execute("drop index if exists qr_trust.runtime_observations_scanner_lookup_idx")
    op.execute("""
        alter table qr_trust.runtime_observations
          drop column scanner_scope,
          drop column provider_checked_at,
          drop column provider_response_status
    """)
