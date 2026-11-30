"""Make materialization of verified runtime artifacts idempotent."""

from alembic import op

revision = "20261120_0013"
down_revision = "20261120_0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        alter table qr_trust.runtime_observations
          add column source_artifact_hash text
            check (source_artifact_hash ~ '^sha256:[0-9a-f]{64}$')
    """)
    op.execute("""
        create unique index runtime_observations_source_artifact_hash_idx
          on qr_trust.runtime_observations (source_artifact_hash)
          where source_artifact_hash is not null
    """)


def downgrade() -> None:
    op.execute("lock table qr_trust.runtime_observations in access exclusive mode")
    op.execute("""
        do $$
        begin
          if exists (
            select 1 from qr_trust.runtime_observations
            where source_artifact_hash is not null
          ) then
            raise exception 'Runtime observation artifact identity must be retained for downgrade';
          end if;
        end $$
    """)
    op.execute("drop index qr_trust.runtime_observations_source_artifact_hash_idx")
    op.execute("alter table qr_trust.runtime_observations drop column source_artifact_hash")
