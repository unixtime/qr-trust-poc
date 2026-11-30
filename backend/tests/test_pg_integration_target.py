"""Offline target refusal and migration-order checks; no PostgreSQL calls."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy.exc import MultipleResultsFound, NoResultFound

from backend.tests import pg_integration as pg


@pytest.fixture
def harness(monkeypatch):
    # Synthetic OIDs and cluster identity are not a provisioning receipt.
    target = pg.VerifierTarget(90001, 90002, "1234567890123456789")
    identity = {
        "database_name": pg.DATABASE_NAME, "database_oid": 90001,
        "owner_name": pg.OWNER_NAME, "owner_oid": 90002,
        "cluster_system_id": target.cluster_system_id,
        "server_version_num": 180004, "in_recovery": False,
        "transaction_read_only": "off", "session_user": pg.ADMIN_NAME,
        "current_user": pg.ADMIN_NAME, "backend_pid": 123,
        "is_template": False, "allows_connections": True, "encoding": "UTF8",
        "owner_can_login": False, "owner_superuser": False,
        "owner_create_db": False, "owner_create_role": False,
        "owner_replication": False, "owner_bypass_rls": False,
        "owner_inherits": False, "owner_memberships": 0,
    }
    effective = {
        "database_name": pg.DATABASE_NAME, "database_oid": 90001,
        "owner_oid": 90002, "session_user": pg.ADMIN_NAME,
        "current_user": pg.OWNER_NAME, "effective_role_oid": 90002,
        "backend_pid": 123,
    }
    events = []
    options = SimpleNamespace(transaction=True, fail_on=None, failure=RuntimeError("synthetic refusal"),
                              row_counts={})

    class Connection:
        dialect = SimpleNamespace(name="postgresql")

        def in_transaction(self):
            return options.transaction

        def execute(self, statement):
            sql = str(statement)
            names = {pg.IDENTITY_SQL: "identity", pg.ROLE_SQL: "effective",
                     "SET LOCAL ROLE qr_verifier_test_owner_20260909": "set-role"}
            assert sql in names, "unexpected SQL in target handoff"
            name = names[sql]
            events.append(name)
            if options.fail_on == name:
                raise options.failure
            class Rows:
                def mappings(self):
                    return self

                def one(self):
                    count = options.row_counts.get(name, 1)
                    if count == 0:
                        raise NoResultFound()
                    if count > 1:
                        raise MultipleResultsFound()
                    return identity if name == "identity" else effective

                def first(self):
                    # Intentionally weaker cardinality operation, used only
                    # when testing the deliberate one() -> first() mutation.
                    if options.row_counts.get(name, 1) == 0:
                        return None
                    return identity if name == "identity" else effective

            return Rows()

        def close(self):
            raise AssertionError("closed caller connection")

        def commit(self):
            raise AssertionError("committed caller transaction")

        def rollback(self):
            raise AssertionError("rolled back caller transaction")

    connection = Connection()

    def upgrade(cfg, revision):
        events.append("upgrade")
        assert cfg.attributes["connection"] is connection
        assert cfg.get_main_option("script_location") == str(pg.MIGRATIONS)
        assert pg.MIGRATIONS.is_dir()
        assert cfg.config_file_name is None
        assert revision == "head"
        if options.fail_on == "upgrade":
            raise options.failure

    monkeypatch.setattr(pg.command, "upgrade", upgrade)
    return SimpleNamespace(target=target, identity=identity, effective=effective,
                           connection=connection, events=events, options=options,
                           run=lambda: pg.upgrade_checked_test_database(connection, target))


def test_same_connection_handed_to_alembic_only_after_role_check(harness):
    harness.run()
    assert harness.events == ["identity", "set-role", "effective", "upgrade"]


@pytest.mark.parametrize("field,bad", [
    ("database_name", "qr_db"), ("database_name", "qr_observer_test_20260909"),
    ("database_name", "postgres"), ("database_oid", 90003),
    ("database_oid", "90001"), ("owner_name", "qr_admin"),
    ("owner_oid", 90003), ("cluster_system_id", "1234567890123456790"),
    ("session_user", "unexpected_admin"), ("current_user", pg.OWNER_NAME),
    ("in_recovery", True), ("transaction_read_only", "on"),
    ("is_template", True), ("allows_connections", False), ("encoding", "SQL_ASCII"),
    ("owner_can_login", True), ("owner_superuser", True),
    ("owner_create_db", True), ("owner_create_role", True),
    ("owner_replication", True), ("owner_bypass_rls", True),
    ("owner_inherits", True), ("owner_memberships", 1),
    ("owner_memberships", False), ("owner_superuser", 0),
    ("server_version_num", 179999), ("server_version_num", 190000),
    ("server_version_num", "180004"), ("backend_pid", 0), ("backend_pid", True),
])
def test_wrong_identity_refuses_before_role_or_migrations(harness, field, bad):
    harness.identity[field] = bad
    with pytest.raises(pg.TargetMismatch, match=field) as caught:
        harness.run()
    assert harness.events == ["identity"]
    assert str(caught.value) == f"verifier test database mismatch: {field}"


@pytest.mark.parametrize("field", [
    "database_name", "database_oid", "owner_name", "owner_oid", "cluster_system_id",
    "session_user", "current_user", "in_recovery", "transaction_read_only",
    "is_template", "allows_connections", "encoding", "owner_can_login",
    "owner_superuser", "owner_create_db", "owner_create_role", "owner_replication",
    "owner_bypass_rls", "owner_inherits", "owner_memberships", "server_version_num", "backend_pid",
])
def test_missing_identity_field_fails_closed(harness, field):
    del harness.identity[field]
    with pytest.raises(pg.TargetMismatch, match=field):
        harness.run()
    assert harness.events == ["identity"]


@pytest.mark.parametrize("field,bad", [
    ("database_name", "qr_db"), ("database_oid", 90003), ("owner_oid", 90003),
    ("session_user", "unexpected_admin"), ("current_user", pg.ADMIN_NAME),
    ("effective_role_oid", 90003), ("backend_pid", 124),
])
def test_failed_role_or_session_switch_never_reaches_migrations(harness, field, bad):
    harness.effective[field] = bad
    with pytest.raises(pg.TargetMismatch, match=field):
        harness.run()
    assert harness.events == ["identity", "set-role", "effective"]


@pytest.mark.parametrize("stage,events", [
    ("identity", ["identity"]), ("set-role", ["identity", "set-role"]),
    ("effective", ["identity", "set-role", "effective"]),
    ("upgrade", ["identity", "set-role", "effective", "upgrade"]),
])
def test_failure_propagates_without_retry_or_fallback(harness, stage, events):
    harness.options.fail_on = stage
    with pytest.raises(RuntimeError) as caught:
        harness.run()
    assert caught.value is harness.options.failure
    assert harness.events == events


@pytest.mark.parametrize("count,error", [(0, NoResultFound), (2, MultipleResultsFound)])
@pytest.mark.parametrize("stage", ["identity", "effective"])
def test_missing_or_multiple_catalog_rows_prevent_migrations(harness, count, error, stage):
    harness.options.row_counts[stage] = count
    with pytest.raises(error):
        harness.run()
    assert "upgrade" not in harness.events


@pytest.mark.parametrize("value", [None, 0, -1, True, "90001", 4294967296])
@pytest.mark.parametrize("field", ["database_oid", "owner_oid"])
def test_invalid_oid_pins_are_rejected(field, value):
    values = dict(database_oid=90001, owner_oid=90002, cluster_system_id="123")
    values[field] = value
    with pytest.raises(ValueError, match="OIDs"):
        pg.VerifierTarget(**values)


@pytest.mark.parametrize("value", [None, 123, True, "", "0", "0123", "-1", " 123", "١٢٣", "18446744073709551616", "9" * 5000])
def test_invalid_cluster_pin_is_rejected(value):
    with pytest.raises(ValueError, match="cluster identity"):
        pg.VerifierTarget(90001, 90002, value)


@pytest.mark.parametrize("dialect", ["sqlite", "mysql", "unknown"])
def test_non_postgres_connection_rejected_before_queries(harness, dialect):
    harness.connection.dialect.name = dialect
    with pytest.raises(pg.TargetMismatch, match="PostgreSQL"):
        harness.run()
    assert harness.events == []


@pytest.mark.parametrize("transaction", [False, None, 1])
def test_missing_caller_transaction_rejected_before_queries(harness, transaction):
    harness.options.transaction = transaction
    with pytest.raises(pg.TargetMismatch, match="transaction"):
        harness.run()
    assert harness.events == []


def test_missing_pin_object_rejected_before_queries(harness):
    with pytest.raises(ValueError, match="VerifierTarget"):
        pg.upgrade_checked_test_database(harness.connection, None)
    assert harness.events == []
