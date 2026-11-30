"""Offline controls for native-test opt-in, connection checks and scoped cleanup."""
from types import SimpleNamespace

import pytest

from backend.tests import native_pg as n
from backend.tests.test_pg_integration_target import harness


def env():
    return {"QRTRUST_NATIVE_PG":"1", "QRTRUST_NATIVE_PG_DATABASE_OID":"90001",
            "QRTRUST_NATIVE_PG_OWNER_OID":"90002", "QRTRUST_NATIVE_PG_CLUSTER_ID":"123",
            "QRTRUST_NATIVE_PG_PASSWORD":"synthetic-secret"}


def test_default_does_not_consult_secret_or_database_environment():
    class NoSecrets(dict):
        def get(self, name, default=None):
            assert name == "QRTRUST_NATIVE_PG"
            return default
    assert n.settings_from_environment(NoSecrets()) is None


@pytest.mark.parametrize("name", list(env()))
def test_each_required_native_setting_is_required(name):
    values = env()
    del values[name]
    if name == "QRTRUST_NATIVE_PG":
        assert n.settings_from_environment(values) is None
    else:
        with pytest.raises(ValueError):
            n.settings_from_environment(values)


@pytest.mark.parametrize("value", ["true", "0", "yes", " 1"])
def test_invalid_opt_in_is_not_silently_skipped(value):
    with pytest.raises(ValueError, match="exactly 1"):
        n.settings_from_environment({**env(), "QRTRUST_NATIVE_PG":value})


@pytest.mark.parametrize("value", ["0", "090001", "-1", " 90001", "١٢٣", "9"*1000, "4294967296"])
def test_invalid_oid_pin_refused(value):
    with pytest.raises(ValueError):
        n.settings_from_environment({**env(), "QRTRUST_NATIVE_PG_DATABASE_OID":value})


def test_secret_not_in_settings_representation():
    assert "synthetic-secret" not in repr(n.settings_from_environment(env()))


@pytest.fixture
def async_harness(harness, monkeypatch):
    events = []
    options = SimpleNamespace(identity_count=1, head="head", close_error=False)
    class Connection:
        closed = False
        async def fetch(self, sql):
            if sql == n.IDENTITY_SQL:
                events.append("identity")
                return [harness.identity] * options.identity_count
            if sql == n.ROLE_SQL:
                events.append("effective")
                return [harness.effective]
            events.append("head")
            assert sql == "select version_num from public.alembic_version"
            return [{"version_num":options.head}]
        async def execute(self, sql):
            assert sql == "SET ROLE qr_verifier_test_owner_20260909"
            events.append("set-role")
        async def close(self, **kwargs):
            events.append("close")
            if options.close_error:
                raise RuntimeError("synthetic close error")
            self.closed = True
        def is_closed(self):
            return self.closed
        def terminate(self):
            events.append("terminate")
            self.closed = True
    connection = Connection()
    async def connect(**kwargs):
        events.append("connect")
        assert kwargs == dict(host="127.0.0.1",port=5432,user=n.ADMIN_NAME,
            database=n.DATABASE_NAME,password="synthetic-secret",ssl=False,timeout=3,
            command_timeout=0.3,server_settings={"application_name":"qr_verifier_native_pytest"})
        return connection
    monkeypatch.setattr(n.ScriptDirectory, "from_config", lambda cfg: SimpleNamespace(get_current_head=lambda:"head"))
    return SimpleNamespace(connection=connection, connect=connect, events=events,
        settings=n.NativeSettings(harness.target, "synthetic-secret"), options=options,
        identity=harness.identity, effective=harness.effective)


async def test_native_connection_uses_fixed_target_and_checks_before_return(async_harness):
    h = async_harness
    assert await n.connect_checked(h.settings, h.connect) is h.connection
    assert h.events == ["connect", "identity", "set-role", "effective", "head"]


@pytest.mark.parametrize("where,field,value,events", [
    ("identity","database_name","qr_db",["connect","identity","close"]),
    ("identity","cluster_system_id","456",["connect","identity","close"]),
    ("effective","current_user",n.ADMIN_NAME,["connect","identity","set-role","effective","close"]),
])
async def test_mismatch_closes_connection_before_application_queries(async_harness, where, field, value, events):
    h = async_harness
    getattr(h, where)[field] = value
    with pytest.raises(n.TargetMismatch):
        await n.connect_checked(h.settings, h.connect)
    assert h.events == events
    assert h.connection.is_closed()


@pytest.mark.parametrize("count", [0,2])
async def test_native_catalog_cardinality_is_strict(async_harness, count):
    h = async_harness
    h.options.identity_count = count
    with pytest.raises(n.TargetMismatch, match="exactly one"):
        await n.connect_checked(h.settings, h.connect)
    assert h.events == ["connect","identity","close"]


async def test_migration_head_mismatch_refuses_and_closes(async_harness):
    h = async_harness
    h.options.head = "old-head"
    with pytest.raises(n.TargetMismatch, match="migration head"):
        await n.connect_checked(h.settings, h.connect)
    assert h.events[-1] == "close"


async def test_failed_close_terminates_connection_and_remains_a_failure(async_harness):
    h = async_harness
    h.options.close_error = True
    with pytest.raises(RuntimeError, match="close error"):
        await n.close_connection(h.connection)
    assert h.events == ["close", "terminate"]
    assert h.connection.is_closed()


async def test_cleanup_executes_on_test_or_later_setup_failure(monkeypatch):
    calls = []
    identity = n.SeedIdentity.new()
    async def seed(*args):
        calls.append(("seed",args))
    async def cleanup(*args):
        calls.append(("cleanup",args))
    monkeypatch.setattr(n,"seed_rows",seed)
    monkeypatch.setattr(n,"cleanup_rows",cleanup)
    with pytest.raises(RuntimeError, match="after seed"):
        async with n.seeded_rows("connection",identity,"certificate"):
            raise RuntimeError("after seed before fixture yield")
    assert calls == [("seed",("connection",identity,"certificate")),
                     ("cleanup",("connection",identity))]


async def test_failed_seed_does_not_attempt_cleanup(monkeypatch):
    async def seed(*args):
        raise RuntimeError("atomic seed failed")
    async def cleanup(*args):
        pytest.fail("must not clean rows after failed atomic seed")
    monkeypatch.setattr(n,"seed_rows",seed)
    monkeypatch.setattr(n,"cleanup_rows",cleanup)
    with pytest.raises(RuntimeError, match="atomic seed"):
        async with n.seeded_rows("connection",n.SeedIdentity.new(),"certificate"):
            pytest.fail("entered failed seed")


@pytest.mark.parametrize("mismatch", [False, True])
async def test_cleanup_is_exactly_scoped_and_transactional(monkeypatch, mismatch):
    from backend.app.services import trust_state
    events = []
    identity = n.SeedIdentity.new()
    class Tx:
        async def __aenter__(self):
            events.append("begin")
        async def __aexit__(self, kind, *args):
            events.append("rollback" if kind else "commit")
    class C:
        def transaction(self):
            return Tx()
        async def execute(self, sql, *args):
            i = len([e for e in events if isinstance(e, tuple)])
            assert sql == n.CLEANUP_SQL[i]
            assert "root_program_id=$1" in sql
            assert args == (identity.root,identity.issuer,identity.certificate)[:(3,2,2,1,1)[i]]
            events.append((sql,args))
            return "DELETE 0" if mismatch else "DELETE 1"
    async def bump(c):
        events.append("bump")
    monkeypatch.setattr(trust_state,"bump_trust_state",bump)
    if mismatch:
        with pytest.raises(AssertionError, match="cardinality"):
            await n.cleanup_rows(C(),identity)
        assert events[-1] == "rollback" and "bump" not in events
    else:
        await n.cleanup_rows(C(),identity)
        assert len(events) == 8 and events[-2:] == ["bump","commit"]
