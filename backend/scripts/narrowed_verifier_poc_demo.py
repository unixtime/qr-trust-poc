"""
Demonstrate the integrated narrowed verifier pipeline.

The verifier keeps no per-presentation state: it checks the signed schema,
certificate status, validity window, and destination revalidation on every
presentation, so a repeated presentation of the same signed artifact is
evaluated identically each time.

Usage:
    ./.venv/bin/python scripts/narrowed_verifier_poc_demo.py
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import logging
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.services.narrowed_verifier_poc import NarrowedVerifierService  # noqa: E402
from backend.app.services.signed_schema_poc import (  # noqa: E402
    SUPPORTED_ALGORITHM_ID,
    SignedQRCodeClaims,
    build_demo_certificate,
    create_signed_envelope,
)

from demo_verifier_context import build_demo_trust  # noqa: E402


def make_claims(
    now: datetime,
    payload: str = "https://acme.example/pay",
    *,
    issued_offset_minutes: int = -1,
    expires_offset_minutes: int = 5,
) -> SignedQRCodeClaims:
    return SignedQRCodeClaims(
        version="2",
        certificate_ref="cert:acme-demo:2026-01",
        issued_at=(now + timedelta(minutes=issued_offset_minutes)).isoformat(),
        expires_at=(now + timedelta(minutes=expires_offset_minutes)).isoformat(),
        payload=payload,
    )


async def main() -> None:
    logging.getLogger("qrcode_api").setLevel(logging.ERROR)

    certificate, private_key_pem = build_demo_certificate(
        certificate_ref="cert:acme-demo:2026-01",
        algorithm_id=SUPPORTED_ALGORITHM_ID,
    )
    now = datetime.now(timezone.utc)
    verifier = NarrowedVerifierService(now_fn=lambda: now)
    active_trust = build_demo_trust(certificate, now)

    # Case 1: a valid envelope is accepted, and accepted again on a repeated
    # presentation — there is no per-presentation state to consume or block on.
    claims_valid = make_claims(now)
    envelope_valid = create_signed_envelope(
        claims_valid,
        private_key_pem,
        code_algorithm_id=SUPPORTED_ALGORITHM_ID,
    )
    first_scan = await verifier.verify_presented_code(
        envelope_valid,
        certificate,
        active_trust,
    )
    second_scan = await verifier.verify_presented_code(
        envelope_valid,
        certificate,
        active_trust,
    )

    # Case 2: expired credential is blocked at the time_window stage.
    claims_expired = make_claims(
        now,
        issued_offset_minutes=-10,
        expires_offset_minutes=-1,
    )
    envelope_expired = create_signed_envelope(
        claims_expired,
        private_key_pem,
        code_algorithm_id=SUPPORTED_ALGORITHM_ID,
    )
    expired_result = await verifier.verify_presented_code(
        envelope_expired,
        certificate,
        active_trust,
    )

    # Case 3: not-yet-valid credential is blocked at the time_window stage.
    claims_not_yet_valid = make_claims(
        now,
        issued_offset_minutes=1,
        expires_offset_minutes=6,
    )
    envelope_not_yet_valid = create_signed_envelope(
        claims_not_yet_valid,
        private_key_pem,
        code_algorithm_id=SUPPORTED_ALGORITHM_ID,
    )
    not_yet_valid_result = await verifier.verify_presented_code(
        envelope_not_yet_valid,
        certificate,
        active_trust,
    )

    # Case 4: a revoked signing key is blocked at the key_status stage.
    revoked_trust = replace(
        active_trust,
        key=replace(active_trust.key, state="revoked", revocation_reason="Demo issuer revoked the key"),
    )
    revoked_result = await verifier.verify_presented_code(
        envelope_valid,
        certificate,
        revoked_trust,
    )

    # Case 5: an inactive issuer is blocked at the issuer_status stage.
    inactive_trust = replace(active_trust, issuer=replace(active_trust.issuer, status="suspended"))
    inactive_result = await verifier.verify_presented_code(envelope_valid, certificate, inactive_trust)

    # Case 6: destination mismatch is blocked at the payload_revalidation stage.
    claims_mismatch = make_claims(now, payload="https://other.example/pay")
    envelope_mismatch = create_signed_envelope(
        claims_mismatch,
        private_key_pem,
        code_algorithm_id=SUPPORTED_ALGORITHM_ID,
    )
    mismatch_result = await verifier.verify_presented_code(
        envelope_mismatch,
        certificate,
        active_trust,
    )

    print("Narrowed Verifier PoC")
    print("=====================")
    print(f"First valid scan: {'ALLOW' if first_scan.allowed else 'BLOCK'}")
    print(f"  stage: {first_scan.stage}")
    print(f"  reason: {first_scan.reason}")

    print(
        "Repeated presentation of the same code:"
        f" {'ALLOW' if second_scan.allowed else 'BLOCK'}"
    )
    print(f"  stage: {second_scan.stage}")
    print(f"  reason: {second_scan.reason}")
    print(
        "  no per-presentation state:"
        f" {'PASS' if first_scan == second_scan else 'FAIL'}"
    )

    print(f"Expired credential: {'ALLOW' if expired_result.allowed else 'BLOCK'}")
    print(f"  stage: {expired_result.stage}")
    print(f"  reason: {expired_result.reason}")

    print(f"Not-yet-valid credential: {'ALLOW' if not_yet_valid_result.allowed else 'BLOCK'}")
    print(f"  stage: {not_yet_valid_result.stage}")
    print(f"  reason: {not_yet_valid_result.reason}")

    print(f"Revoked signing key: {'ALLOW' if revoked_result.allowed else 'BLOCK'}")
    print(f"  stage: {revoked_result.stage}")
    print(f"  reason: {revoked_result.reason}")

    print(f"Inactive issuer: {'ALLOW' if inactive_result.allowed else 'BLOCK'}")
    print(f"  stage: {inactive_result.stage}")
    print(f"  reason: {inactive_result.reason}")

    print(f"Destination mismatch: {'ALLOW' if mismatch_result.allowed else 'BLOCK'}")
    print(f"  stage: {mismatch_result.stage}")
    print(f"  reason: {mismatch_result.reason}")


if __name__ == "__main__":
    asyncio.run(main())
