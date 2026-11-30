"""Additive, author-internal exact-output check for draft -00 sections 7-8.

The existing formal table supplies state and annotation membership. The order
and attention rules below are transcribed from sections 7.1, 7.2 and 8.2, not
obtained from the production Decision serializer. This is not an independent
implementer, raw-evidence appraisal, or a replacement for frozen v1 results.
"""
from __future__ import annotations

import itertools
import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.trust_residuals_formal_table import (  # noqa: E402
    FORMAL_FAMILIES,
    FORMAL_PROFILES,
    FORMAL_VALID_TIERS as FORMAL_TIERS,
    formal_table_decision,
)

DRAFT_SHA256 = "3848da2279624f4f8f179d5fc070d9b88c6baaaf59b46a0595fd7e9b989fa49c"
# Section 7.2 step 6. The two terminal-only annotations cannot interleave
# with that accumulation: D3 returns invalid-claim then profile warning;
# D13/D14/D15 return the sole incomplete-verification warning.
ANNOTATION_ORDER = (
    "stale-offline-warning",
    "limited-runtime-safety-visibility",
    "artifact-warning",
    "redirect-variation-warning",
    "invalid-trust-claim-warning",
    "policy-profile-warning",
    "incomplete-verification-warning",
)
STATES = frozenset({
    "unverified", "signed-unaccepted-issuer", "verified-issuer",
    "verified-issuer-destination-risky", "blocked",
})
MANDATORY_CONFIGURATIONS = tuple(
    subset for size in range(7)
    for subset in itertools.combinations(FORMAL_FAMILIES, size)
)


class OutputValidationError(ValueError):
    """Missing, ambiguous, or invalid exact-output fields."""


def required_attention(state: str, annotations: Sequence[str]) -> str:
    """Section 8.2 derivation; intentionally no production helper call."""
    if state == "blocked":
        return "block"
    if state in {"signed-unaccepted-issuer", "verified-issuer-destination-risky"} or annotations:
        return "warning"
    if state == "unverified":
        return "neutral"
    if state == "verified-issuer":
        return "positive"
    raise OutputValidationError("unknown primary state")


def output_identity(value: Mapping[str, Any]) -> tuple[Any, ...]:
    """Validate supplied fields without reconstructing or sorting the output.

    Extra diagnostic fields are not Delta outputs and are ignored. The separate
    capture namespace may not carry any of the three decision-output fields.
    """
    if not isinstance(value, Mapping):
        raise OutputValidationError("output must be an object")
    decision_fields = {"primary_state", "annotations", "attention_level"}
    if "capture_outcome" in value:
        if decision_fields & value.keys():
            raise OutputValidationError("capture and decision outputs are disjoint")
        if value["capture_outcome"] != "unreadable" or value.get("capture_action") != "re-capture":
            raise OutputValidationError("invalid capture outcome or action")
        return ("capture", "unreadable", "re-capture")
    if "capture_action" in value or not decision_fields <= value.keys():
        raise OutputValidationError("missing or mixed decision fields")
    state, annotations, attention = (value[k] for k in ("primary_state", "annotations", "attention_level"))
    if not isinstance(state, str) or state not in STATES:
        raise OutputValidationError("unknown primary state")
    if not isinstance(annotations, list) or any(not isinstance(a, str) for a in annotations):
        raise OutputValidationError("annotations must be a JSON array of strings")
    if len(annotations) != len(set(annotations)) or set(annotations) - set(ANNOTATION_ORDER):
        raise OutputValidationError("unknown or duplicate annotation")
    if attention != required_attention(state, annotations):
        raise OutputValidationError("attention does not match supplied state and annotations")
    return ("decision", state, tuple(annotations), attention)


def exact_match(actual: Mapping[str, Any], expected: Mapping[str, Any]) -> bool:
    expected_identity = output_identity(expected)  # A broken oracle is an error.
    try:
        return output_identity(actual) == expected_identity
    except OutputValidationError:
        return False


def expected_output(
    residuals: Mapping[str, str], *, profile: str,
    mandatory_residuals: Iterable[str] = (),
) -> dict[str, Any]:
    formal = formal_table_decision(residuals, profile=profile, mandatory_residuals=mandatory_residuals)
    if formal.annotations - set(ANNOTATION_ORDER):
        raise OutputValidationError("formal table supplied an unknown annotation")
    annotations = [a for a in ANNOTATION_ORDER if a in formal.annotations]
    return {"primary_state": formal.primary_state, "annotations": annotations,
            "attention_level": required_attention(formal.primary_state, annotations)}


def compare_vector(residuals: Mapping[str, str], *, profile: str,
                   mandatory_residuals: tuple[str, ...] = ()) -> dict[str, Any]:
    # Production code is used only for the actual side of this comparison.
    from backend.app.services.trust_residuals_decision import decide_validated

    expected = expected_output(residuals, profile=profile, mandatory_residuals=mandatory_residuals)
    actual = decide_validated(residuals, profile=profile, mandatory_residuals=mandatory_residuals).as_dict()
    return {"match": exact_match(actual, expected), "actual": actual, "expected": expected}


def run_sweep() -> dict[str, Any]:
    from backend.app.services.trust_residuals_decision import evaluate_capture

    vectors = [dict(zip(FORMAL_FAMILIES, tiers, strict=True))
               for tiers in itertools.product(*(FORMAL_TIERS[f] for f in FORMAL_FAMILIES))]
    if len(vectors) != 11520 or len(MANDATORY_CONFIGURATIONS) != 64 or len(FORMAL_PROFILES) != 5:
        raise ValueError("modeled input grid changed; review coverage before updating this check")
    count = mismatch_count = capture_count = 0
    mismatches = []
    per_profile = {}
    for profile in FORMAL_PROFILES:
        per_profile[profile] = 0
        for mandatory in MANDATORY_CONFIGURATIONS:
            for vector in vectors:
                comparison = compare_vector(vector, profile=profile, mandatory_residuals=mandatory)
                count += 1
                per_profile[profile] += 1
                if not comparison["match"]:
                    mismatch_count += 1
                    if len(mismatches) < 10:
                        mismatches.append({"residuals": vector, "profile": profile,
                                           "mandatory_residuals": mandatory, **comparison})
            # D0 is pre-Delta; repeating it across policy contexts does not
            # turn these 320 invocations into distinct capture scenarios.
            capture = evaluate_capture(qr_decodable=False)
            expected_capture = {"capture_outcome": "unreadable", "capture_action": "re-capture"}
            actual_capture = capture.as_dict() if capture is not None else {}
            capture_count += 1
            if not exact_match(actual_capture, expected_capture):
                mismatch_count += 1
                if len(mismatches) < 10:
                    mismatches.append({"profile": profile, "mandatory_residuals": mandatory,
                                       "actual": actual_capture, "expected": expected_capture})
    return {
        "schema_version": 1, "check": "author-internal-exact-output-v2",
        "draft_sha256": DRAFT_SHA256,
        "comparison_surface": ["primary_state", "ordered_annotations", "attention_level"],
        "decision_comparisons": count, "capture_invocations": capture_count,
        "total_comparisons": count + capture_count,
        "vector_count": len(vectors), "profile_count": len(FORMAL_PROFILES),
        "mandatory_configuration_count": len(MANDATORY_CONFIGURATIONS),
        "decision_comparisons_by_profile": per_profile,
        "mismatch_count": mismatch_count, "mismatch_examples": mismatches,
        "independent_implementations_tested": 0,
        "limits": "Finite modeled grid, shared historical formal-table oracle; no raw-evidence appraisal, runtime acquisition, independent implementer, or field-effectiveness result.",
    }


if __name__ == "__main__":
    report = run_sweep()
    print(json.dumps(report, indent=2))
    raise SystemExit(1 if report["mismatch_count"] else 0)
