"""Approved boundary regressions: no external acquisition or issuer bootstrap."""
import json
import socket
from unittest.mock import Mock

import pytest

from backend.app.api.endpoints import verifier as v
from backend.app.services import trust_residuals_decision as core
from backend.app.services.qr_artifact_poc import QRArtifactError, decode_envelope_from_qr_payload
from backend.app.services.runtime_safety_poc import RuntimeSafetyVerdict


@pytest.fixture(autouse=True)
def no_egress(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("Boundary regression must not acquire external evidence")
    monkeypatch.setattr(socket, "getaddrinfo", denied)
    monkeypatch.setattr(socket.socket, "connect", denied)


@pytest.mark.parametrize("url", [
    "https://[not-ipv6]/pay", "https://[example.com/pay", "https://example.com:bad/pay",
    "https://example.com:65536/pay", "https:///pay", "https://example.com\n.evil/pay",
])
def test_malformed_url_is_nonopenable_not_server_error(client, url):
    response = client.post("/scanner/decisions", json={"qr_payload": url})
    assert response.status_code == 200
    assert response.json()["open_allowed"] is False


@pytest.mark.parametrize("state,tier,allowed", [
    ("clean", "pass", True), ("risky", "warn", True), ("blocked", "block", False),
    ("stale", "stale", True), ("unavailable", "unavailable", True),
])
@pytest.mark.parametrize("unknown_key", [False, True])
def test_untrusted_navigation_appraises_runtime_without_promoting_issuer(client, monkeypatch, state, tier, allowed, unknown_key):
    # Inject an acquired verdict, not a URL marker masquerading as threat intel.
    provider = Mock(return_value=RuntimeSafetyVerdict(state, "Synthetic provider observation", "verified_issuer", allowed))
    monkeypatch.setattr(v, "evaluate_runtime_safety", provider)
    payload = "https://acme.example/pay"
    if unknown_key:
        envelope = json.loads(client.post("/verifier/demo-materials", json={}).json()["qr_payload"])
        envelope["claims"]["certificate_ref"] = "cert:missing:test"
        envelope["signature"] = "invalid-but-nonempty"
        payload = json.dumps(envelope)
    response = client.post("/scanner/decisions", json={"qr_payload": payload})
    assert response.status_code == 200
    body = response.json()
    provider.assert_called_once_with("https://acme.example/pay")
    assert body["residual_vector"]["runtime_safety"]["tier"] == tier
    assert body["decision_state"] == ("blocked" if state == "blocked" else "unverified")
    assert body["open_allowed"] is allowed
    assert body["model_decision"]["primary_state"] == ("blocked" if state == "blocked" else "unverified")
    if unknown_key:
        assert "signature-not-verified" in body["model_decision"]["reason_codes"]


@pytest.mark.parametrize("change", ["bad-signature", "algorithm", "missing-key"])
def test_unknown_key_never_claims_verified_signature(client, change):
    envelope = json.loads(client.post("/verifier/demo-materials", json={}).json()["qr_payload"])
    envelope["claims"]["certificate_ref"] = "cert:missing:test"
    if change == "bad-signature":
        envelope["signature"] = "invalid-but-nonempty"
    elif change == "algorithm":
        envelope["code_algorithm_id"] = "unsupported"
    body = client.post("/scanner/decisions", json={"qr_payload": json.dumps(envelope)}).json()
    assert body["decision_state"] == "unverified"
    assert body["issuer"]["status"] == "unknown"
    assert body["model_decision"]["primary_state"] == "unverified"
    assert "signed-by-unaccepted-issuer" not in body["model_decision"]["reason_codes"]
    assert body["residual_vector"]["issuer_chain"]["cause"] == "unknown-issuer"
    assert "issuer_unknown" in body["scanner_ux"]["reason_codes"]


def test_unsigned_expired_runtime_clearance_remains_nonopenable(client):
    body = client.post("/scanner/decisions", json={"qr_payload": "https://example.org/pay?runtime=expired"}).json()
    assert body["decision_state"] == "blocked"
    assert body["open_allowed"] is False
    assert body["residual_vector"]["runtime_safety"] == {"tier": "stale", "cause": "verdict-expired"}
    # The product's expired-clearance open gate is stricter than bounded Delta.
    assert body["model_decision"]["primary_state"] == "unverified"


@pytest.mark.parametrize("case", ["version", "signature", "duplicate-first", "duplicate-last", "duplicate-claim", "deep-json"])
def test_unsupported_carriers_never_open_nested_destination_or_call_provider(client, monkeypatch, case):
    raw = client.post("/verifier/demo-materials", json={}).json()["qr_payload"]
    envelope = json.loads(raw)
    if case == "version":
        envelope["claims"]["version"] = "1"
        raw = json.dumps(envelope)
    elif case == "signature":
        del envelope["signature"]
        raw = json.dumps(envelope)
    elif case == "duplicate-first":
        raw = raw.replace('"signature":', '"signature":"bad","signature":', 1)
    elif case == "duplicate-last":
        raw = raw[:-1] + ',"signature":"bad"}'
    elif case == "duplicate-claim":
        raw = raw.replace('"payload":', '"payload":"https://attacker.example/","payload":', 1)
    else:
        raw = '[' * 1100 + '0' + ']' * 1100
    provider = Mock(side_effect=AssertionError("Unsupported JSON is not a navigation target"))
    monkeypatch.setattr(v, "evaluate_runtime_safety", provider)
    with pytest.raises(QRArtifactError):
        decode_envelope_from_qr_payload(raw)
    response = client.post("/scanner/decisions", json={"qr_payload": raw})
    assert response.status_code == 200
    assert response.json()["open_allowed"] is False
    assert response.json()["model_decision"]["primary_state"] == "unverified"
    provider.assert_not_called()


HAPPY = dict(zip(core.RESIDUAL_FAMILIES, ["pass"] * 6))


@pytest.mark.parametrize("case", ["extra", "missing", "tier", "duplicate", "reverse", "string", "none", "set", "profile-type"])
def test_validated_decision_boundary_rejects_outside_closed_contract(case):
    vector, mandatory, profile = dict(HAPPY), [], "bounded-online"
    if case == "extra": vector["extra"] = "block"
    if case == "missing": del vector["freshness"]
    if case == "tier": vector["destination_policy"] = "unmodeled"
    if case == "duplicate": mandatory = ["freshness", "freshness"]
    if case == "reverse": mandatory = ["freshness", "issuer_chain"]
    if case == "string": mandatory = "freshness"
    if case == "none": mandatory = None
    if case == "set": mandatory = {"freshness"}
    if case == "profile-type": profile = []
    with pytest.raises(ValueError):
        core.decide_validated(vector, profile=profile, mandatory_residuals=mandatory)


@pytest.mark.parametrize("family", ["destination_policy", "redirect_flow"])
@pytest.mark.parametrize("profile", sorted(core.KNOWN_PROFILES))
@pytest.mark.parametrize("required", [False, True])
def test_unavailable_literal_controls_agree_with_separate_formal_oracle(family, profile, required):
    from scripts.trust_residuals_exact_output import expected_output, exact_match
    vector = dict(HAPPY, **{family: "unavailable"})
    mandatory = (family,) if required else ()
    strict_block = required and profile == "strict-online"
    expected = {"primary_state": "blocked" if strict_block else "unverified",
                "annotations": [] if strict_block else ["incomplete-verification-warning"],
                "attention_level": "block" if strict_block else "warning"}
    assert expected_output(vector, profile=profile, mandatory_residuals=mandatory) == expected
    assert exact_match(core.decide_validated(vector, profile=profile, mandatory_residuals=mandatory).as_dict(), expected)
