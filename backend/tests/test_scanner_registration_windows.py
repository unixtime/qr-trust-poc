"""Registration must retain the same trust windows as the direct verifier.

These exercise the process-local demo store, not PostgreSQL persistence or an
independent implementation. No external service is needed.
"""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from backend.app.api.endpoints import verifier as endpoint
from backend.app.schemas.poc import CertificateRecordInput, IssuerVerificationStateInput
from backend.app.services.scanner_trust_store import ScannerTrustStore, evaluate_trust_window
from backend.app.services.signed_schema_poc import SignedQRCodeClaims


NOW = datetime(2026, 9, 9, 12, tzinfo=timezone.utc)
LOWER = NOW - timedelta(minutes=20)
UPPER = NOW - timedelta(minutes=10)


@pytest.fixture(autouse=True)
def isolated_store(monkeypatch):
    store = ScannerTrustStore()
    monkeypatch.setattr(endpoint, "_scanner_trust_store", store)
    monkeypatch.setattr(endpoint, "load_governance_projection", lambda *a, **k: None)
    return store


@pytest.fixture
def certificate():
    return CertificateRecordInput(
        issuer_name="Window Test Issuer",
        certificate_ref="cert:window-test:1",
        algorithm_id="rsa-pss-sha256-v1",
        # Trust-window unit tests do not perform cryptography.
        public_key_pem="test-only-public-material",
    )


@pytest.mark.parametrize("key_state", ["active", "retired", "revoked", "suspended"])
def test_registration_preserves_state_windows_and_reason(certificate, key_state):
    state = IssuerVerificationStateInput(
        verified_domains=["acme.example"],
        key_state=key_state,
        key_not_before=LOWER.isoformat(),
        key_not_after=UPPER.isoformat(),
        key_revocation_reason="Test revocation reason",
    )
    endpoint._register_scanner_trust(certificate, state)
    key, issuer = endpoint._scanner_trust_store.resolve(certificate.certificate_ref)
    assert key.not_before == LOWER, "registration dropped state.key_not_before"
    assert key.not_after == UPPER, "registration dropped state.key_not_after"
    assert key.state == key_state
    assert key.revocation_reason == state.key_revocation_reason
    assert issuer.root_id == "root:qrtrust-demo"
    round_trip = endpoint._scanner_record_for(certificate.certificate_ref)
    assert round_trip.issuer_state.key_not_before == LOWER.isoformat()
    assert round_trip.issuer_state.key_not_after == UPPER.isoformat()


@pytest.mark.parametrize("issued_at,allowed", [
    (LOWER - timedelta(seconds=1), False),
    (LOWER, True),
    (UPPER, True),
    (UPPER + timedelta(seconds=1), False),
])
def test_registered_key_enforces_both_bounds_at_claim_issuance(certificate, issued_at, allowed):
    state = IssuerVerificationStateInput(
        verified_domains=["acme.example"], key_state="retired",
        key_not_before=LOWER.isoformat(), key_not_after=UPPER.isoformat(),
    )
    endpoint._register_scanner_trust(certificate, state)
    key, issuer = endpoint._scanner_trust_store.resolve(certificate.certificate_ref)
    claims = SignedQRCodeClaims(
        version="2", certificate_ref=certificate.certificate_ref,
        issued_at=issued_at.isoformat(), expires_at=None,
        payload="https://acme.example/pay",
    )
    result = evaluate_trust_window(now=NOW, claims=claims, key=key, issuer=issuer, skew_seconds=0)
    assert result.allowed is allowed, "registered key lost its issuance-window restriction"
    assert result.cause == (None if allowed else "key-window-mismatch")
    # NOW is later than UPPER. Retirement still accepts artifacts issued inside
    # the historical window; this is not an issuance witness or backdating defense.


@pytest.mark.parametrize("bounds", [
    {}, {"key_not_before": LOWER.isoformat()}, {"key_not_after": UPPER.isoformat()},
])
def test_missing_bounds_keep_legacy_unbounded_defaults(certificate, bounds):
    endpoint._register_scanner_trust(certificate, IssuerVerificationStateInput(**bounds))
    key, _ = endpoint._scanner_trust_store.resolve(certificate.certificate_ref)
    assert key.not_before == (LOWER if "key_not_before" in bounds else endpoint._UNBOUNDED_PAST)
    assert key.not_after == (UPPER if "key_not_after" in bounds else None)
    assert key.state == "active"


@pytest.mark.parametrize("fields", [
    {"key_not_before": "not-a-date"},
    {"key_not_after": "not-a-date"},
    {"key_not_before": UPPER.isoformat(), "key_not_after": LOWER.isoformat()},
    {"key_not_before": LOWER.isoformat(), "key_not_after": LOWER.isoformat()},
    {"issuer_record_issued_at": "not-a-date"},
    {"issuer_record_expires_at": "not-a-date"},
    {"issuer_record_issued_at": UPPER.isoformat(), "issuer_record_expires_at": LOWER.isoformat()},
])
def test_invalid_windows_fail_before_any_registration_write(certificate, fields, monkeypatch, isolated_store):
    writes = []
    for method in ("put_issuer", "put_key", "set_governance"):
        monkeypatch.setattr(isolated_store, method, lambda *a, _method=method, **k: writes.append(_method))
    with pytest.raises(HTTPException) as error:
        endpoint._register_scanner_trust(certificate, IssuerVerificationStateInput(**fields))
    assert error.value.status_code == 422
    assert writes == [], "invalid trust state partially changed registration"


@pytest.mark.parametrize("bound,offset", [("key_not_before", 1), ("key_not_after", -1)])
def test_scanner_blocks_real_signed_demo_outside_registered_window(client, bound, offset):
    response = client.post("/verifier/demo-materials", json={})
    assert response.status_code == 200
    demo = response.json()
    scan_request = {"qr_payload": demo["qr_payload"]}
    for source in ("computed", "cached"):
        accepted = client.post("/scanner/decisions", json=scan_request)
        assert accepted.status_code == 200
        assert accepted.json()["open_allowed"] is True
        assert accepted.json()["verdict_source"] == source
    claims = demo["verify_request"]["envelope"]["claims"]
    issued = datetime.fromisoformat(claims["issued_at"].replace("Z", "+00:00"))
    state = IssuerVerificationStateInput(**demo["issuer_state"])
    state = state.model_copy(update={bound: (issued + timedelta(seconds=offset)).isoformat()})
    endpoint._register_scanner_trust(CertificateRecordInput(**demo["certificate"]), state)
    decision = client.post("/scanner/decisions", json=scan_request)
    assert decision.status_code == 200
    data = decision.json()
    assert data["open_allowed"] is False, "scanner opened a code outside its registered key window"
    assert data["verdict_source"] == "computed", "old cached allow survived a key-window change"
    assert data["residual_vector"]["issuer_chain"]["cause"] == "key-window-mismatch"
