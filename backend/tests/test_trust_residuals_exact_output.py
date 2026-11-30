"""Exact-output regression checks; this is internal validation, not a trial."""
from copy import deepcopy

import pytest

from backend.app.services import trust_residuals_decision as core
from scripts import trust_residuals_exact_output as exact

HAPPY = {
    "issuer_chain": "pass", "destination_policy": "pass", "redirect_flow": "pass",
    "runtime_safety": "pass", "freshness": "pass", "artifact_integrity": "pass",
}


def output(state, annotations=(), attention="warning"):
    return {"primary_state": state, "annotations": list(annotations), "attention_level": attention}


# Literal expectations derived from -00, not copied from either engine's output.
# Each tuple records the normative rule boundary that justifies its output.
GOLDENS = [
    ("D1 before insufficiency", {"issuer_chain": "no-issuer", "runtime_safety": "not-checked"},
     "strict-online", (), output("unverified", attention="neutral")),
    ("D2 before annotations", {"issuer_chain": "unaccepted-issuer", "artifact_integrity": "warn"},
     "bounded-online", (), output("signed-unaccepted-issuer")),
    ("D3 invalid claim", {"issuer_chain": "invalid-managed-claim"},
     "production-trusted", (), output("blocked", attention="block")),
    ("D3 testing exception precedes D8", {"issuer_chain": "invalid-managed-claim", "runtime_safety": "block"},
     "reference-testing", (), output("unverified", ("invalid-trust-claim-warning", "policy-profile-warning"))),
    ("D3 revocation has no testing exception", {"issuer_chain": "revoked-issuer"},
     "reference-testing", (), output("blocked", attention="block")),
    ("D6 precedes no issuer", {"issuer_chain": "no-issuer", "destination_policy": "fail"},
     "bounded-online", (), output("blocked", attention="block")),
    ("D7", {"redirect_flow": "fail"}, "bounded-offline", (), output("blocked", attention="block")),
    ("D8 precedes no issuer", {"issuer_chain": "no-issuer", "runtime_safety": "block"},
     "strict-online", (), output("blocked", attention="block")),
    ("D9 block", {"freshness": "block"}, "bounded-online", (), output("blocked", attention="block")),
    ("D9 strict warn", {"freshness": "warn"}, "strict-online", (), output("blocked", attention="block")),
    ("D10", {"artifact_integrity": "block"}, "reference-testing", (), output("blocked", attention="block")),
    ("D11 mandatory", {"artifact_integrity": "fail"}, "bounded-online", ("artifact_integrity",), output("blocked", attention="block")),
    ("D11 terminal discards later annotations", {"artifact_integrity": "fail", "freshness": "warn"},
     "bounded-online", (), output("unverified", ("artifact-warning",))),
    ("D13 strict", {"issuer_chain": "cross-root-contradiction"}, "strict-online", (), output("blocked", attention="block")),
    ("D13 bounded", {"issuer_chain": "cross-root-contradiction"}, "bounded-offline", (), output("unverified", ("incomplete-verification-warning",))),
    ("D14 stale strict", {"runtime_safety": "stale"}, "strict-online", (), output("blocked", attention="block")),
    ("D14 stale bounded", {"runtime_safety": "stale"}, "bounded-online", (), output("unverified", ("incomplete-verification-warning",))),
    ("D14 never checked bounded", {"runtime_safety": "not-checked"}, "production-trusted", (), output("unverified", ("incomplete-verification-warning",))),
    ("D14 unavailable strict", {"runtime_safety": "unavailable"}, "strict-online", (), output("blocked", attention="block")),
    ("D14 required replaces accumulated marks", {"runtime_safety": "unavailable", "freshness": "warn", "artifact_integrity": "warn"},
     "reference-testing", ("runtime_safety",), output("unverified", ("incomplete-verification-warning",))),
    ("7.2 accumulation order then D4", {"freshness": "warn", "runtime_safety": "unavailable", "artifact_integrity": "warn", "redirect_flow": "warn"},
     "reference-testing", (), output("verified-issuer", ("stale-offline-warning", "limited-runtime-safety-visibility", "artifact-warning", "redirect-variation-warning", "policy-profile-warning"))),
    ("D5 carries preceding annotations", {"freshness": "warn", "runtime_safety": "warn", "artifact_integrity": "warn", "redirect_flow": "warn"},
     "reference-testing", ("runtime_safety",), output("verified-issuer-destination-risky", ("stale-offline-warning", "artifact-warning", "redirect-variation-warning", "policy-profile-warning"))),
]


@pytest.mark.parametrize("label,changes,profile,mandatory,expected", GOLDENS, ids=[g[0] for g in GOLDENS])
def test_literal_draft_derivations(label, changes, profile, mandatory, expected):
    residuals = dict(HAPPY, **changes)
    assert exact.expected_output(residuals, profile=profile, mandatory_residuals=mandatory) == expected, label
    actual = core.decide(residuals, profile=profile, mandatory_residuals=mandatory).as_dict()
    assert exact.exact_match(actual, expected), label


@pytest.mark.parametrize("profile", exact.FORMAL_PROFILES)
def test_positive_terminal_under_each_profile(profile):
    annotations = ("policy-profile-warning",) if profile == "reference-testing" else ()
    expected = output("verified-issuer", annotations, "warning" if annotations else "positive")
    assert exact.expected_output(HAPPY, profile=profile) == expected
    assert exact.exact_match(core.decide(HAPPY, profile=profile).as_dict(), expected)


def test_d0_is_separate_and_has_no_decision_fields():
    expected = {"capture_outcome": "unreadable", "capture_action": "re-capture"}
    assert exact.exact_match(core.evaluate_capture(qr_decodable=False).as_dict(), expected)
    assert core.evaluate_capture(qr_decodable=True) is None
    for field in ("primary_state", "annotations", "attention_level"):
        assert not exact.exact_match(dict(expected, **{field: None}), expected)
    assert not exact.exact_match({"primary_state": "unreadable", "annotations": [], "attention_level": "neutral"}, expected)
    assert not exact.exact_match({"capture_outcome": "unreadable"}, expected)


@pytest.mark.parametrize("mutation", [
    lambda x: x["annotations"].reverse(),
    lambda x: x.__setitem__("attention_level", "positive"),
    lambda x: x["annotations"].append(x["annotations"][0]),
    lambda x: x["annotations"].append("unknown-annotation"),
    lambda x: x["annotations"].append(7),
    lambda x: x.__setitem__("annotations", "artifact-warning"),
    lambda x: x.__setitem__("primary_state", "unknown-state"),
    lambda x: x.pop("primary_state"),
    lambda x: x.pop("annotations"),
    lambda x: x.pop("attention_level"),
    lambda x: x.__setitem__("capture_action", "re-capture"),
], ids=["order", "attention", "duplicate", "unknown-annotation", "non-string", "not-array", "unknown-state", "missing-state", "missing-annotations", "missing-attention", "mixed-namespace"])
def test_malformed_or_changed_outputs_are_not_false_green(mutation):
    expected = output("unverified", ("invalid-trust-claim-warning", "policy-profile-warning"))
    saved = deepcopy(expected)
    actual = deepcopy(expected)
    mutation(actual)
    assert not exact.exact_match(actual, expected)
    assert expected == saved  # Never corrupt the oracle while making the mutant.


def test_valid_but_different_result_fails_and_diagnostics_do_not_matter():
    expected = output("verified-issuer", attention="positive")
    assert not exact.exact_match(output("blocked", attention="block"), expected)
    assert exact.exact_match(dict(expected, reason_codes=["a-local-diagnostic"]), expected)
    with pytest.raises(exact.OutputValidationError):
        exact.exact_match(expected, {"primary_state": "verified-issuer"})


def test_reordered_output_that_legacy_comparators_accept_is_rejected():
    from scripts import trust_residuals_evaluation as legacy
    from scripts.trust_residuals_formal_table import FormalOutcome

    expected = core.Decision("unverified", ("invalid-trust-claim-warning", "policy-profile-warning"))
    reordered = core.Decision("unverified", tuple(reversed(expected.annotations)))
    assert legacy.outcomes_match(expected, reordered)
    assert legacy.formal_agreement(reordered, FormalOutcome(expected.primary_state, frozenset(expected.annotations), "D3"))
    assert not exact.exact_match(reordered.as_dict(), expected.as_dict())


@pytest.mark.parametrize("fault", ["reordered_annotations", "wrong_attention"])
def test_actual_serializer_faults_are_detected_without_changing_oracle(monkeypatch, fault):
    vector = dict(HAPPY, freshness="warn", runtime_safety="unavailable", artifact_integrity="warn")
    expected_before = exact.expected_output(vector, profile="bounded-online")
    original = core.Decision.as_dict

    def broken(self):
        result = original(self)
        if fault == "reordered_annotations":
            result["annotations"].reverse()
        else:
            result["attention_level"] = "positive"
        return result

    monkeypatch.setattr(core.Decision, "as_dict", broken)
    comparison = exact.compare_vector(vector, profile="bounded-online")
    assert comparison["match"] is False
    assert comparison["expected"] == expected_before


def test_expected_derivation_does_not_call_production_helpers(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("oracle called the implementation under test")

    monkeypatch.setattr(core, "decide", forbidden)
    monkeypatch.setattr(core, "attention_level", forbidden)
    monkeypatch.setattr(core.Decision, "as_dict", forbidden)
    assert exact.expected_output(dict(HAPPY, issuer_chain="invalid-managed-claim"), profile="reference-testing") == output("unverified", ("invalid-trust-claim-warning", "policy-profile-warning"))


def test_exact_output_sweep_covers_the_full_finite_grid():
    report = exact.run_sweep()
    assert report["decision_comparisons"] == 11520 * 5 * 64
    assert report["capture_invocations"] == 5 * 64
    assert report["total_comparisons"] == 3_686_720
    assert set(report["decision_comparisons_by_profile"]) == set(exact.FORMAL_PROFILES)
    assert set(report["decision_comparisons_by_profile"].values()) == {11520 * 64}
    assert report["mismatch_count"] == 0, report["mismatch_examples"]
    assert report["mismatch_examples"] == []
    assert report["independent_implementations_tested"] == 0
