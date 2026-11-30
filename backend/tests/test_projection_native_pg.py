"""Real PostgreSQL, in-process HTTP. Opt in as described in NATIVE_POSTGRES.md."""
from __future__ import annotations

from datetime import timedelta
import os
from types import SimpleNamespace

import asyncpg
import httpx
import pytest
import pytest_asyncio

from backend.tests.native_pg import (
    TEST_DSN, SeedIdentity, settings_from_environment, connect_checked,
    close_connection, serialized_database, seeded_rows,
)

pytestmark = pytest.mark.native_postgres


@pytest_asyncio.fixture
async def native_case(monkeypatch):
    settings = settings_from_environment(os.environ)
    if settings is None:
        pytest.skip("opt-in native PostgreSQL test; see backend/tests/NATIVE_POSTGRES.md")
    # Import application only after opting in and checking required settings.
    from backend.app.api.endpoints import verifier as v
    from backend.app.core.config import config
    from backend.app.main import app
    from backend.app.schemas.poc import DemoMaterialsRequest
    from backend.app.services.scanner_trust_store import ScannerTrustStore
    from backend.app.services.trust_projection import TrustProjectionManager
    from backend.app.services.verdict_cache import VerdictCache
    from backend.app.services.redis_service import redis_service

    original_connect = asyncpg.connect
    connections = []
    async def routed_connect(*args, **kwargs):
        if args != (TEST_DSN,) or set(kwargs) - {"timeout"}:
            raise AssertionError("native fixture refused an unexpected connection target")
        c = await connect_checked(settings, original_connect)
        connections.append(c)
        return c

    async with serialized_database(settings, original_connect) as controller:
        with monkeypatch.context() as patch:
            patch.setattr(asyncpg, "connect", routed_connect)
            patch.setattr(config, "DATABASE_URL", TEST_DSN)
            patch.setattr(config, "QRTRUST_NETWORK_DATABASE_URL", None)
            patch.setattr(config, "REDIS_STARTUP_ENABLED", False)
            patch.setattr(config, "VERIFIER_SCAN_SPIKE_INTERVAL_SECONDS", 0)
            patch.setattr(redis_service, "redis_client", None)
            patch.setattr(v, "_scanner_trust_store", ScannerTrustStore())
            patch.setattr(v, "_trust_projection_manager", TrustProjectionManager(max_staleness_seconds=30))
            patch.setattr(v, "_verdict_cache", VerdictCache())
            patch.setattr(v, "_request_rate_limiter", type(v._request_rate_limiter)())
            identity = SeedIdentity.new()
            patch.setattr(v, "_DEMO_KEY_REF_BASE", identity.certificate)
            patch.setattr(v, "_demo_keys", [])
            demo = v._build_demo_materials_response(DemoMaterialsRequest(verified_domains=["acme.example"]))
            async with seeded_rows(controller, identity, demo.certificate):
                v._scanner_trust_store.clear()  # force actual native hydration
                events, writes = [], []
                real_ensure, real_record = v._ensure_trust_projection, v._scanner_record_for
                real_get, real_set = v._verdict_cache.get, v._verdict_cache.set
                async def ensure():
                    events.append("projection")
                    return await real_ensure()
                def record(ref):
                    events.append("record")
                    return real_record(ref)
                async def cache_get(key):
                    events.append("cache")
                    return await real_get(key)
                async def cache_set(*args, **kwargs):
                    writes.append(args[0])
                    return await real_set(*args, **kwargs)
                patch.setattr(v, "_ensure_trust_projection", ensure)
                patch.setattr(v, "_scanner_record_for", record)
                patch.setattr(v._verdict_cache, "get", cache_get)
                patch.setattr(v._verdict_cache, "set", cache_set)
                try:
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
                        async def scan():
                            events.clear()
                            response = await client.post("/scanner/decisions", json={"qr_payload":demo.qr_payload})
                            assert response.status_code == 200
                            return response.json()
                        yield SimpleNamespace(scan=scan, events=events, writes=writes,
                            v=v, controller=controller, identity=identity)
                finally:
                    leaked = [c for c in connections if not c.is_closed()]
                    for c in leaked:
                        await close_connection(c)
                    assert not leaked, "production path leaked native test connections"
        # A separate query proves that cleanup really happened, not just returned.
        assert await controller.fetchval("select count(*) from qr_trust.root_programs where root_program_id=$1", identity.root) == 0


async def test_native_hydration_and_cached_permission_check_projection_once(native_case):
    for source in ("computed", "cached"):
        decision = await native_case.scan()
        assert decision["decision_state"] == "verified_issuer"
        assert decision["open_allowed"] is True
        assert decision["verdict_source"] == source
        assert native_case.events == ["projection", "record", "cache"]


async def test_native_sql_timeout_staleness_and_recovery(native_case):
    from backend.app.services.trust_projection import TrustProjectionManager
    t = native_case
    assert (await t.scan())["open_allowed"] is True
    async with t.controller.transaction():
        await t.controller.execute("SET LOCAL idle_in_transaction_session_timeout='15s'")
        await t.controller.execute("LOCK TABLE qr_trust.governance_versions IN ACCESS EXCLUSIVE MODE")
        assert (await t.scan())["open_allowed"] is True
        assert t.events == ["projection", "record", "cache"]
        t.v._trust_projection_manager._last_success -= timedelta(seconds=35)
        for cold in (False, True):
            if cold:
                t.v._scanner_trust_store.clear()
                t.v._trust_projection_manager = TrustProjectionManager(max_staleness_seconds=30)
            before = len(t.writes)
            decision = await t.scan()
            assert t.events == ["projection"]
            assert decision["decision_state"] == "unknown"
            assert decision["open_allowed"] is False
            assert decision["verifier_stage"] == "key_status"
            assert decision["scanner_ux"]["reason_codes"] == ["trust_cache_unavailable"]
            assert decision["primary_message"] == ("The verifier cannot confirm issuer and key status right now. "
                "Do not open this destination until verification is available.")
            assert len(t.writes) == before
    assert (await t.scan())["open_allowed"] is True
    assert t.events == ["projection", "record", "cache"]


async def test_native_revocation_invalidates_permission_and_is_terminal(native_case):
    from backend.app.services.trust_state import bump_trust_state
    t = native_case
    assert (await t.scan())["verdict_source"] == "computed"
    assert (await t.scan())["verdict_source"] == "cached"
    before = t.v._trust_projection_manager.token
    async with t.controller.transaction():
        await t.controller.execute("update qr_trust.issuer_certificates set key_status='revoked',revoked_at=now(),revocation_reason='native pytest' where certificate_id=$1", t.identity.certificate)
        after = await bump_trust_state(t.controller)
    assert after.epoch == before.epoch and after.version == before.version + 1
    decision = await t.scan()
    assert decision["decision_state"] == "blocked"
    assert decision["open_allowed"] is False
    assert decision["verdict_source"] == "computed"
    assert t.events == ["projection", "record", "cache"]
    assert t.writes[-1] != t.writes[0]
    with pytest.raises(asyncpg.RaiseError, match="revocation is terminal"):
        async with t.controller.transaction():
            await t.controller.execute("update qr_trust.issuer_certificates set key_status='active' where certificate_id=$1", t.identity.certificate)
    assert await t.controller.fetchval("select key_status from qr_trust.issuer_certificates where certificate_id=$1", t.identity.certificate) == "revoked"
