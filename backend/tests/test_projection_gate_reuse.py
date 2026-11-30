"""One projection check per signed scan, without weakening hydration or outage gates.

These are in-process HTTP tests with the existing fake PostgreSQL transport.
They do not qualify a live database, observer worker, or deployment.
"""

from __future__ import annotations

import pytest

from backend.app.api.endpoints import verifier as verifier_module
from backend.app.core.config import config
from backend.tests.test_trust_projection_acceptance import (
    _demo_qr_and_verify_request,
    _install_projection,
    _scan,
    _shared_database,
)


@pytest.fixture(autouse=True)
def _no_external_services(monkeypatch):
    monkeypatch.setattr(config, "QRTRUST_NETWORK_DATABASE_URL", None)
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "REDIS_STARTUP_ENABLED", False)
    monkeypatch.setenv("QRTRUST_NETWORK_DATABASE_URL", "")


def test_signed_scan_checks_projection_once_before_record_and_cache(client, monkeypatch):
    db = _shared_database()
    _install_projection(monkeypatch, db)
    qr_payload, _ = _demo_qr_and_verify_request(client, db)
    # A demo issuance already inserted a record. Remove it so the first scan
    # proves that hydration happens before record lookup, not merely somewhere.
    verifier_module._scanner_trust_store.clear()
    events = []
    original_ensure = verifier_module._ensure_trust_projection
    original_record = verifier_module._scanner_record_for
    original_get = verifier_module._verdict_cache.get

    async def ensure():
        events.append("projection")
        return await original_ensure()

    def record(certificate_ref):
        events.append("record")
        return original_record(certificate_ref)

    async def cache_get(key):
        events.append("cache")
        return await original_get(key)

    monkeypatch.setattr(verifier_module, "_ensure_trust_projection", ensure)
    monkeypatch.setattr(verifier_module, "_scanner_record_for", record)
    monkeypatch.setattr(verifier_module._verdict_cache, "get", cache_get)

    for source in ("computed", "cached"):
        events.clear()
        decision = _scan(client, qr_payload)
        assert decision["decision_state"] == "verified_issuer"
        assert decision["open_allowed"] is True
        assert decision["verdict_source"] == source
        assert events == ["projection", "record", "cache"]


def test_scanner_reuses_unavailable_result_without_retry_or_cache(client, monkeypatch):
    db = _shared_database()
    _install_projection(monkeypatch, db)
    qr_payload, _ = _demo_qr_and_verify_request(client, db)
    assert _scan(client, qr_payload)["decision_state"] == "verified_issuer"
    calls = []

    async def unavailable_then_fresh():
        calls.append("projection")
        # A duplicate call must not erase the first gate's unavailable result.
        return "unavailable" if len(calls) == 1 else "fresh"

    async def forbidden(*args, **kwargs):
        raise AssertionError("unavailable projection reached cache or verification")

    def forbidden_record(*args, **kwargs):
        raise AssertionError("unavailable projection reached record resolution")

    monkeypatch.setattr(verifier_module, "_ensure_trust_projection", unavailable_then_fresh)
    monkeypatch.setattr(verifier_module, "_scanner_record_for", forbidden_record)
    monkeypatch.setattr(verifier_module._verdict_cache, "get", forbidden)
    monkeypatch.setattr(verifier_module._verdict_cache, "set", forbidden)
    monkeypatch.setattr(verifier_module._verifier, "verify_presented_code", forbidden)

    decision = _scan(client, qr_payload)
    assert calls == ["projection"]
    assert decision["decision_state"] == "unknown"
    assert decision["open_allowed"] is False
    assert decision["verifier_stage"] == "key_status"
    assert decision["primary_message"] == (
        "The verifier cannot confirm issuer and key status right now. "
        "Do not open this destination until verification is available."
    )
    assert decision["scanner_ux"]["reason_codes"] == ["trust_cache_unavailable"]


def test_cold_scanner_outage_precedes_missing_record_fallback(client, monkeypatch):
    db = _shared_database()
    _install_projection(monkeypatch, db)
    qr_payload, _ = _demo_qr_and_verify_request(client, db)
    verifier_module._scanner_trust_store.clear()
    calls = []

    async def unavailable():
        calls.append("projection")
        return "unavailable"

    monkeypatch.setattr(verifier_module, "_ensure_trust_projection", unavailable)
    decision = _scan(client, qr_payload)
    assert calls == ["projection"]
    assert decision["open_allowed"] is False
    assert decision["decision_state"] == "unknown"
    assert decision["issuer"] == {"name": None, "tier": None, "status": "unknown"}
    assert decision["scanner_ux"]["reason_codes"] == ["trust_cache_unavailable"]


@pytest.mark.parametrize("route", ["/verifier/verify", "/verifier/verify-scanned"])
@pytest.mark.parametrize("available", [False, True])
def test_direct_verifier_routes_still_run_their_own_gate(client, monkeypatch, route, available):
    db = _shared_database()
    _install_projection(monkeypatch, db)
    qr_payload, verify_request = _demo_qr_and_verify_request(client, db)
    calls = []

    async def ensure():
        calls.append("projection")
        return "fresh" if available else "unavailable"

    monkeypatch.setattr(verifier_module, "_ensure_trust_projection", ensure)
    body = dict(verify_request)
    if route == "/verifier/verify-scanned":
        body = {
            "qr_payload": qr_payload,
            "certificate": verify_request["certificate"],
            "issuer_state": verify_request["issuer_state"],
        }
    # An HTTP body cannot supply the internal gate result.
    body["projection_state"] = "fresh"
    response = client.post(route, json=body)
    assert response.status_code == 200
    result = response.json()
    assert calls == ["projection"]
    assert result["allowed"] is available
    if not available:
        assert result["cause"] == "trust-state-unavailable"
        assert result["stage"] == "key_status"
