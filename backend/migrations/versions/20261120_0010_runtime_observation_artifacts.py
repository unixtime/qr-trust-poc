"""Allow runtime safety observations in the published artifact store."""

from alembic import op

revision = "20261120_0010"
down_revision = "20260901_0009"
branch_labels = None
depends_on = None

_TABLE = "published_artifacts"
_CHECK = "published_artifacts_artifact_type_check"
_TYPES = (
    "root_manifest",
    "delegated_authority_manifest",
    "issuer_record",
    "destination_policy",
    "revocation_status_event",
    "assurance_status_event",
    "verifier_cache_entry",
)


def _replace_artifact_type_check(artifact_types: tuple[str, ...]) -> None:
    values = ", ".join(f"'{artifact_type}'" for artifact_type in artifact_types)
    op.drop_constraint(_CHECK, _TABLE, type_="check", schema="qr_trust")
    op.create_check_constraint(
        _CHECK, _TABLE, f"artifact_type in ({values})", schema="qr_trust"
    )


def upgrade() -> None:
    _replace_artifact_type_check((*_TYPES, "runtime_safety_observation"))


def downgrade() -> None:
    _replace_artifact_type_check(_TYPES)
