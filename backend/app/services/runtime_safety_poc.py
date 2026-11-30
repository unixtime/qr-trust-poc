from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse


@dataclass(frozen=True)
class RuntimeSafetyVerdict:
    state: str
    reason: str
    decision_state: str
    open_allowed: bool

    @property
    def is_clean(self) -> bool:
        return self.state == "clean"


def evaluate_runtime_safety(destination: str) -> RuntimeSafetyVerdict:
    """
    Deterministic PoC runtime provider.

    Demo query/path markers exercise runtime-safety decisions without a live
    reputation feed. The scanner also appraises unsigned/unknown-key URLs, but
    must never treat this provider's clean result as issuer authentication.
    """
    parsed = urlparse(destination.strip())
    query = parse_qs(parsed.query)
    markers = {
        value.strip().lower()
        for key in ("runtime", "risk", "safety")
        for value in query.get(key, ())
    }
    path = parsed.path.lower().rstrip("/")

    # A block or expired clearance takes precedence over advisory markers.
    if markers & {"blocked", "malware", "phishing"} or path.endswith("/blocked"):
        return RuntimeSafetyVerdict(
            state="blocked",
            reason=(
                "The demo runtime provider reports a block condition."
            ),
            decision_state="blocked",
            open_allowed=False,
        )

    if "expired" in markers:
        return RuntimeSafetyVerdict(
            state="expired",
            reason=(
                "The demo runtime verdict has expired. Expired clearance is not live clearance."
            ),
            decision_state="blocked",
            open_allowed=False,
        )

    if markers & {"risky", "warning", "suspicious"} or path.endswith("/risky"):
        return RuntimeSafetyVerdict(
            state="risky",
            reason="The demo runtime provider reports elevated destination risk.",
            decision_state="verified_issuer_destination_risky",
            open_allowed=True,
        )

    if markers & {"unavailable", "unknown"}:
        return RuntimeSafetyVerdict(
            state="unavailable",
            reason=(
                "The demo runtime provider is unavailable."
            ),
            decision_state="verified_issuer_destination_risky",
            open_allowed=True,
        )

    if "stale" in markers:
        return RuntimeSafetyVerdict(
            state="stale",
            reason=(
                "The demo runtime data is stale."
            ),
            decision_state="verified_issuer_destination_risky",
            open_allowed=True,
        )

    return RuntimeSafetyVerdict(
        state="clean",
        reason="The demo runtime provider found no block or warning marker; this is not issuer authentication.",
        decision_state="verified_issuer",
        open_allowed=True,
    )
