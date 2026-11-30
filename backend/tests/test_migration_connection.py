"""Migration entry-point routing only; no database or migration SQL is executed."""

from __future__ import annotations

import logging.config
import runpy
import sys
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace

import alembic
import pytest
from alembic.config import Config


ENV_PATH = Path(__file__).resolve().parents[1] / "migrations" / "env.py"


class SuppliedConnection:
    dialect = SimpleNamespace(name="sqlite")

    def __init__(self, truthy=True):
        self.truthy = truthy

    def __bool__(self):
        return self.truthy

    def close(self):
        raise AssertionError("migration entry point closed the caller's connection")

    def commit(self):
        raise AssertionError("migration entry point committed the caller's connection")

    def rollback(self):
        raise AssertionError("migration entry point rolled back the caller's connection")


@pytest.fixture
def migration_harness(monkeypatch):
    events = []
    cfg = Config()
    cfg.set_main_option("sqlalchemy.url", "postgresql://unused.example/test")
    metadata = object()
    default_connection = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    options = SimpleNamespace(offline=False, allow_default=False, failure=None)

    @contextmanager
    def transaction():
        events.append(("begin",))
        try:
            yield
        finally:
            events.append(("end",))

    def run_migrations():
        events.append(("migrate",))
        if options.failure is not None:
            raise options.failure

    class DefaultEngine:
        @asynccontextmanager
        async def connect(self):
            assert options.allow_default, "supplied connection reached the global engine"
            events.append(("default-open",))

            class AsyncConnection:
                async def run_sync(self, operation):
                    operation(default_connection)

            try:
                yield AsyncConnection()
            finally:
                events.append(("default-close",))

    context = ModuleType("alembic.context")
    context.config = cfg
    context.is_offline_mode = lambda: options.offline
    context.configure = lambda **kwargs: events.append(("configure", kwargs))
    context.begin_transaction = transaction
    context.run_migrations = run_migrations
    database = ModuleType("backend.app.db.database")
    database.async_engine = DefaultEngine()
    database.Base = SimpleNamespace(metadata=metadata)
    models = ModuleType("backend.app.db.models")
    db_package = ModuleType("backend.app.db")
    db_package.__path__ = []
    db_package.models = models
    monkeypatch.setattr(alembic, "context", context)
    monkeypatch.setitem(sys.modules, "alembic.context", context)
    monkeypatch.setitem(sys.modules, "backend.app.db", db_package)
    monkeypatch.setitem(sys.modules, "backend.app.db.database", database)
    monkeypatch.setitem(sys.modules, "backend.app.db.models", models)
    monkeypatch.setattr(logging.config, "fileConfig", lambda name: events.append(("logging", name)))
    return SimpleNamespace(
        cfg=cfg, events=events, options=options, metadata=metadata,
        default_connection=default_connection,
        run=lambda: runpy.run_path(str(ENV_PATH)),
    )


@pytest.mark.parametrize("truthy", [True, False])
def test_supplied_connection_is_used_without_global_engine(migration_harness, truthy):
    h = migration_harness
    connection = SuppliedConnection(truthy)
    h.cfg.attributes["connection"] = connection
    h.run()
    assert h.events == [
        ("configure", {"connection": connection, "target_metadata": h.metadata}),
        ("begin",), ("migrate",), ("end",),
    ]


async def test_supplied_connection_does_not_start_nested_event_loop(migration_harness):
    h = migration_harness
    h.cfg.attributes["connection"] = SuppliedConnection()
    h.run()
    assert [event[0] for event in h.events] == ["configure", "begin", "migrate", "end"]


def test_supplied_migration_failure_propagates_without_fallback(migration_harness):
    h = migration_harness
    h.cfg.attributes["connection"] = SuppliedConnection()
    failure = RuntimeError("synthetic migration refusal")
    h.options.failure = failure
    with pytest.raises(RuntimeError) as caught:
        h.run()
    assert caught.value is failure
    assert [event[0] for event in h.events] == ["configure", "begin", "migrate", "end"]


@pytest.mark.parametrize("explicit_none", [False, True])
def test_default_async_engine_path_remains_available(migration_harness, explicit_none):
    h = migration_harness
    h.options.allow_default = True
    h.cfg.config_file_name = "synthetic-alembic.ini"
    if explicit_none:
        h.cfg.attributes["connection"] = None
    h.run()
    assert h.events == [
        ("logging", "synthetic-alembic.ini"), ("default-open",),
        ("configure", {"connection": h.default_connection, "target_metadata": h.metadata}),
        ("begin",), ("migrate",), ("end",), ("default-close",),
    ]


def test_offline_path_remains_offline_with_supplied_connection(migration_harness):
    h = migration_harness
    h.options.offline = True
    h.cfg.attributes["connection"] = SuppliedConnection()
    h.run()
    assert h.events == [
        ("configure", {"url": "postgresql://unused.example/test", "target_metadata": h.metadata}),
        ("begin",), ("migrate",), ("end",),
    ]


@pytest.mark.parametrize(
    ("schemas", "versions", "expected_schema", "error"),
    [
        ([], [], "public", None),
        (["ag_catalog"], ["20260901_0009"], "ag_catalog", None),
        (["ag_catalog", "public"], [], None, "Multiple PostgreSQL Alembic ledgers"),
        (["public"], ["unrelated_fixture"], None, "unknown QR Trust revisions"),
    ],
)
def test_postgres_ledger_selection_in_caller_transaction(
    migration_harness, schemas, versions, expected_schema, error
):
    class Result(list):
        def scalars(self):
            return self

        def all(self):
            return self

    class PostgresConnection(SuppliedConnection):
        dialect = SimpleNamespace(name="postgresql")
        migration_lock_acquired = False

        def in_transaction(self):
            return True

        def begin(self):
            raise AssertionError("migration attempted to replace the caller's transaction")

        def exec_driver_sql(self, statement):
            if "pg_catalog.pg_advisory_xact_lock" in statement:
                assert not self.migration_lock_acquired
                self.migration_lock_acquired = True
                return Result()
            assert "pg_catalog.pg_class" in statement
            assert self.migration_lock_acquired
            return Result(schemas)

        def execute(self, statement):
            assert f"{schemas[0]}.alembic_version" in str(statement)
            return Result(versions)

    h = migration_harness
    h.cfg.set_main_option("script_location", str(ENV_PATH.parent))
    connection = PostgresConnection()
    h.cfg.attributes["connection"] = connection
    if error:
        with pytest.raises(RuntimeError, match=error):
            h.run()
        assert h.events == []
    else:
        h.run()
        assert h.events == [
            ("configure", {"connection": connection, "target_metadata": h.metadata,
                           "version_table_schema": expected_schema}),
            ("begin",), ("migrate",), ("end",),
        ]
