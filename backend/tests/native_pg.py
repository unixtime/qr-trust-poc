"""Opt-in functional tests on the separately provisioned local PostgreSQL DB.

No provisioning, migrations, dotenv loading, password discovery, or dev fallback.
Admin authentication plus SET ROLE is NOT restricted-login isolation evidence.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Mapping
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory

from backend.tests.pg_integration import (
    ADMIN_NAME, DATABASE_NAME, OWNER_NAME, IDENTITY_SQL, ROLE_SQL, MIGRATIONS,
    VerifierTarget, TargetMismatch, _check_identity, _require,
)

TEST_DSN = f"postgresql://{ADMIN_NAME}@127.0.0.1:5432/{DATABASE_NAME}"


@dataclass(frozen=True)
class NativeSettings:
    target: VerifierTarget
    password: str = field(repr=False)

    def __post_init__(self):
        if type(self.target) is not VerifierTarget:
            raise ValueError("explicit verifier target required")
        if type(self.password) is not str or not self.password:
            raise ValueError("native test password required")


def settings_from_environment(env: Mapping[str, str]) -> NativeSettings | None:
    flag = env.get("QRTRUST_NATIVE_PG", "")
    if not flag:
        return None
    if flag != "1":
        raise ValueError("QRTRUST_NATIVE_PG must be exactly 1 or unset")
    def oid(suffix):
        raw = env.get("QRTRUST_NATIVE_PG_" + suffix, "")
        if (not raw.isascii() or not raw.isdecimal() or len(raw) > 10
                or raw.startswith("0")):
            raise ValueError("native test requires canonical OID pins")
        return int(raw)
    return NativeSettings(
        VerifierTarget(oid("DATABASE_OID"), oid("OWNER_OID"),
                       env.get("QRTRUST_NATIVE_PG_CLUSTER_ID", "")),
        env.get("QRTRUST_NATIVE_PG_PASSWORD", ""),
    )


def _one(rows):
    if len(rows) != 1:
        raise TargetMismatch("expected exactly one native catalog row")
    return rows[0]


async def close_connection(connection):
    try:
        await connection.close(timeout=2)
    finally:
        if not connection.is_closed():
            connection.terminate()


async def connect_checked(settings: NativeSettings, connect):
    """All connection coordinates are explicit; user data never supplies a DSN."""
    connection = None
    try:
        connection = await connect(
            host="127.0.0.1", port=5432, user=ADMIN_NAME, database=DATABASE_NAME,
            password=settings.password, ssl=False, timeout=3, command_timeout=0.3,
            server_settings={"application_name": "qr_verifier_native_pytest"},
        )
        pid = _check_identity(_one(await connection.fetch(IDENTITY_SQL)), settings.target)
        await connection.execute("SET ROLE qr_verifier_test_owner_20260909")
        _require(_one(await connection.fetch(ROLE_SQL)), {
            "database_name": DATABASE_NAME, "database_oid": settings.target.database_oid,
            "owner_oid": settings.target.owner_oid, "session_user": ADMIN_NAME,
            "current_user": OWNER_NAME, "effective_role_oid": settings.target.owner_oid,
            "backend_pid": pid,
        })
        cfg = Config()
        cfg.set_main_option("script_location", str(MIGRATIONS))
        head = ScriptDirectory.from_config(cfg).get_current_head()
        rows = await connection.fetch("select version_num from public.alembic_version")
        if _one(rows)["version_num"] != head:
            raise TargetMismatch("native database is not at the repository migration head")
        return connection
    except BaseException:
        if connection is not None:
            await close_connection(connection)
        raise


@dataclass(frozen=True)
class SeedIdentity:
    root: str
    issuer: str
    certificate: str

    @classmethod
    def new(cls):
        run = uuid4().hex
        return cls("pytest-" + run, "issuer-" + run, "cert:pytest:" + run)


async def seed_rows(connection, identity: SeedIdentity, certificate):
    from backend.app.services.trust_state import bump_trust_state
    async with connection.transaction():
        await connection.execute("insert into qr_trust.root_programs (root_program_id,name,program_scope) values ($1,'Native pytest','test-only')", identity.root)
        await connection.execute("insert into qr_trust.delegated_authorities (root_program_id,delegated_authority_id,name,authority_type) values ($1,'da','Native pytest','registry_operator')", identity.root)
        await connection.execute("insert into qr_trust.issuers (root_program_id,delegated_authority_id,issuer_id,display_name,issuer_class,assurance_tier,enrollment_status,expires_at) values ($1,'da',$2,$3,'business','domain_controlled','active',now()+interval '1 day')", identity.root, identity.issuer, certificate.issuer_name)
        await connection.execute("insert into qr_trust.issuer_domain_proofs (root_program_id,delegated_authority_id,issuer_id,domain,proof_method,verification_status,expires_at) values ($1,'da',$2,'acme.example','manual_review','verified',now()+interval '1 day')", identity.root, identity.issuer)
        await connection.execute("insert into qr_trust.issuer_certificates (certificate_id,root_program_id,delegated_authority_id,issuer_id,algorithm_id,public_key_ref,public_key_material_pem,not_before,not_after) values ($1,$2,'da',$3,$4,'pytest-public-material',$5,now()-interval '1 day',now()+interval '1 day')", identity.certificate, identity.root, identity.issuer, certificate.algorithm_id, certificate.public_key_pem)
        await bump_trust_state(connection)


# Exact newly created identity, child-first. No TRUNCATE, wildcard or global delete.
CLEANUP_SQL = (
    "delete from qr_trust.issuer_certificates where root_program_id=$1 and issuer_id=$2 and certificate_id=$3",
    "delete from qr_trust.issuer_domain_proofs where root_program_id=$1 and issuer_id=$2 and delegated_authority_id='da'",
    "delete from qr_trust.issuers where root_program_id=$1 and issuer_id=$2 and delegated_authority_id='da'",
    "delete from qr_trust.delegated_authorities where root_program_id=$1 and delegated_authority_id='da'",
    "delete from qr_trust.root_programs where root_program_id=$1",
)


async def cleanup_rows(connection, identity: SeedIdentity):
    from backend.app.services.trust_state import bump_trust_state
    args = (identity.root, identity.issuer, identity.certificate)
    async with connection.transaction():
        for sql, count in zip(CLEANUP_SQL, (3, 2, 2, 1, 1), strict=True):
            if await connection.execute(sql, *args[:count]) != "DELETE 1":
                raise AssertionError("native fixture cleanup cardinality mismatch")
        await bump_trust_state(connection)


@asynccontextmanager
async def seeded_rows(connection, identity: SeedIdentity, certificate):
    # Register cleanup immediately after the atomic insert transaction. A test
    # or subsequent fixture-setup failure cannot skip it by occurring pre-yield.
    await seed_rows(connection, identity, certificate)
    try:
        yield
    finally:
        await cleanup_rows(connection, identity)


@asynccontextmanager
async def serialized_database(settings, connect):
    controller = await connect_checked(settings, connect)
    try:
        # Cooperating suite lock only; does not exclude administrators or other apps.
        if not await controller.fetchval("select pg_try_advisory_lock(9043,34)"):
            raise RuntimeError("another native verifier suite owns the test database")
        yield controller
    finally:
        await close_connection(controller)
