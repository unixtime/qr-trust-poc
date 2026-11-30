"""Checked migration handoff for the separately authorized verifier test DB.

This module never opens a connection, provisions a database, or reads credentials.
The caller must supply an already authorized connection inside its own transaction
and identity pins from the reviewed provisioning receipt. Pins are not permission.
These checks prevent accidental target reuse; they are not a security boundary
against an administrator, a compromised server, or untrusted migration code.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Connection


DATABASE_NAME = "qr_verifier_test_20260909"
OWNER_NAME = "qr_verifier_test_owner_20260909"
ADMIN_NAME = "qr_admin"
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


class TargetMismatch(RuntimeError):
    """Refuse the handoff without exposing observed connection metadata."""


@dataclass(frozen=True)
class VerifierTarget:
    database_oid: int
    owner_oid: int
    cluster_system_id: str

    def __post_init__(self):
        for value in (self.database_oid, self.owner_oid):
            if type(value) is not int or not 1 <= value <= 4294967295:
                raise ValueError("target OIDs must be explicit positive PostgreSQL OIDs")
        value = self.cluster_system_id
        if (type(value) is not str or not 1 <= len(value) <= 20
                or not value.isascii() or not value.isdecimal()
                or not 1 <= int(value) <= 18446744073709551615
                or str(int(value)) != value):
            raise ValueError("cluster identity must be a canonical positive uint64 string")


IDENTITY_SQL = """
SELECT pg_catalog.current_database()::text AS database_name,
       d.oid::bigint AS database_oid,
       r.rolname::text AS owner_name, r.oid::bigint AS owner_oid,
       (SELECT system_identifier::text FROM pg_catalog.pg_control_system()) AS cluster_system_id,
       pg_catalog.current_setting('server_version_num')::integer AS server_version_num,
       pg_catalog.pg_is_in_recovery() AS in_recovery,
       pg_catalog.current_setting('transaction_read_only') AS transaction_read_only,
       SESSION_USER::text AS session_user, CURRENT_USER::text AS current_user,
       pg_catalog.pg_backend_pid() AS backend_pid,
       d.datistemplate AS is_template, d.datallowconn AS allows_connections,
       pg_catalog.pg_encoding_to_char(d.encoding) AS encoding,
       r.rolcanlogin AS owner_can_login, r.rolsuper AS owner_superuser,
       r.rolcreatedb AS owner_create_db, r.rolcreaterole AS owner_create_role,
       r.rolreplication AS owner_replication, r.rolbypassrls AS owner_bypass_rls,
       r.rolinherit AS owner_inherits,
       (SELECT count(*) FROM pg_catalog.pg_auth_members m WHERE m.member = r.oid) AS owner_memberships
FROM pg_catalog.pg_database d
JOIN pg_catalog.pg_roles r ON r.oid = d.datdba
WHERE d.datname = pg_catalog.current_database()
"""

# A superuser-only cluster query must run before SET LOCAL ROLE. Verify the
# effective identity again on the same connection before migration code runs.
ROLE_SQL = """
SELECT pg_catalog.current_database()::text AS database_name,
       d.oid::bigint AS database_oid, d.datdba::bigint AS owner_oid,
       SESSION_USER::text AS session_user, CURRENT_USER::text AS current_user,
       r.oid::bigint AS effective_role_oid,
       pg_catalog.pg_backend_pid() AS backend_pid
FROM pg_catalog.pg_database d
JOIN pg_catalog.pg_roles r ON r.rolname = CURRENT_USER
WHERE d.datname = pg_catalog.current_database()
"""


def _require(row: Mapping[str, object], expected: Mapping[str, object]) -> None:
    for field, value in expected.items():
        actual = row.get(field)
        if type(actual) is not type(value) or actual != value:
            raise TargetMismatch(f"verifier test database mismatch: {field}")


def _check_identity(row: Mapping[str, object], target: VerifierTarget) -> int:
    _require(row, {
        "database_name": DATABASE_NAME, "database_oid": target.database_oid,
        "owner_name": OWNER_NAME, "owner_oid": target.owner_oid,
        "cluster_system_id": target.cluster_system_id,
        "session_user": ADMIN_NAME, "current_user": ADMIN_NAME,
        "in_recovery": False, "transaction_read_only": "off",
        "is_template": False, "allows_connections": True, "encoding": "UTF8",
        "owner_can_login": False, "owner_superuser": False,
        "owner_create_db": False, "owner_create_role": False,
        "owner_replication": False, "owner_bypass_rls": False,
        "owner_inherits": False, "owner_memberships": 0,
    })
    version = row.get("server_version_num")
    if type(version) is not int or not 180000 <= version < 190000:
        raise TargetMismatch("verifier test database mismatch: server_version_num")
    pid = row.get("backend_pid")
    if type(pid) is not int or pid <= 0:
        raise TargetMismatch("verifier test database mismatch: backend_pid")
    return pid


def upgrade_checked_test_database(connection: Connection, target: VerifierTarget) -> None:
    """Validate, lower the effective role, and run the real Alembic chain.

    Use inside the caller's connection.begin() context (or AsyncConnection.run_sync
    inside an async begin context). The caller owns commit/rollback/close. Errors
    must escape that context so it rolls back; never retry by switching targets.
    Native execution and transaction behavior still require live qualification.
    """
    if type(target) is not VerifierTarget:
        raise ValueError("an explicit VerifierTarget is required")
    if connection.dialect.name != "postgresql":
        raise TargetMismatch("PostgreSQL connection required")
    if connection.in_transaction() is not True:
        raise TargetMismatch("caller-owned transaction required")
    row = connection.execute(text(IDENTITY_SQL)).mappings().one()
    pid = _check_identity(row, target)

    # Identifiers are fixed in this test-only module, never interpolated from
    # connection strings, receipts, environment variables, or SQL result rows.
    connection.execute(text("SET LOCAL ROLE qr_verifier_test_owner_20260909"))
    effective = connection.execute(text(ROLE_SQL)).mappings().one()
    _require(effective, {
        "database_name": DATABASE_NAME, "database_oid": target.database_oid,
        "owner_oid": target.owner_oid, "session_user": ADMIN_NAME,
        "current_user": OWNER_NAME, "effective_role_oid": target.owner_oid,
        "backend_pid": pid,
    })
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    cfg.attributes["connection"] = connection
    command.upgrade(cfg, "head")
