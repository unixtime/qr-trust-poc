"""Pin the iOS scanner's open-destination contract.

The React lab has had scripts/frontend_scanner_open_contract_check.py guarding
its side of this for a while. iOS had no equivalent, and it drifted: every open
affordance gated on `destination != nil`, so a decision the verifier had already
refused still rendered "Review and open anyway". The server never offered that
action -- `_scanner_actions` returns "Do not open" plus a copy action when
`open_allowed` is false -- and IOS_END_USER_APP_DESIGN.md documents the blocked
state as the one state where "no escape hatch is offered". Only the client
disagreed, which is the client-side widening of a server trust decision that
this project exists to argue against.

The checks below pin the invariant that made the fix safe, rather than the
wording of any particular button: there is exactly one way to leave the app,
exactly one way to reach the sheet that leaves it, and both run through
`openableURL(for:)`, which refuses on the verifier's answer before it looks at
anything else.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import NoReturn


APP_DIR = Path("ios/VerifierLabApp/VerifierLabApp")
CONTENT_VIEW_PATH = APP_DIR / "ContentView.swift"
MODELS_PATH = APP_DIR / "Models.swift"
VIEW_MODEL_PATH = APP_DIR / "VerifierLabViewModel.swift"
API_PATH = APP_DIR / "VerifierAPI.swift"


def fail(message: str) -> NoReturn:
    print(f"ios scanner open contract failed: {message}", file=sys.stderr)
    raise SystemExit(1)


def read(path: Path) -> str:
    if not path.exists():
        fail(f"missing {path}")
    return path.read_text(encoding="utf-8")


def swift_sources() -> list[Path]:
    paths = sorted(APP_DIR.glob("*.swift"))
    if not paths:
        fail(f"no Swift sources found under {APP_DIR}")
    return paths


def extract_func(source: str, name: str, label: str) -> str:
    """Return the full text of a Swift function, braces balanced."""
    match = re.search(rf"\bfunc\s+{re.escape(name)}\b", source)
    if match is None:
        fail(f"missing func {name} in {label}")

    start = source.find("{", match.end())
    if start == -1:
        fail(f"could not find body of {name} in {label}")

    depth = 0
    for index in range(start, len(source)):
        char = source[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[match.start() : index + 1]

    fail(f"unbalanced braces in {name} in {label}")


def require_contains(body: str, needle: str, label: str) -> None:
    if needle not in body:
        fail(f"{label} must contain {needle!r}")


def require_ordered(body: str, label: str, *needles: str) -> None:
    cursor = -1
    for needle in needles:
        index = body.find(needle, cursor + 1)
        if index == -1:
            fail(f"{label} must contain {needle!r} after position {cursor}")
        cursor = index


def require_count(body: str, needle: str, count: int, label: str) -> None:
    actual = body.count(needle)
    if actual != count:
        fail(f"{label} expected {count} occurrence(s) of {needle!r}, found {actual}")


def check_single_exit_from_app() -> None:
    """Exactly one call can hand a URL to the system browser."""
    total_open_url = 0
    for path in swift_sources():
        source = read(path)
        if "UIApplication.shared.open" in source:
            fail(f"UIApplication.shared.open is not allowed in {path}")
        count = source.count("openURL(")
        if count and path != CONTENT_VIEW_PATH:
            fail(f"openURL call outside {CONTENT_VIEW_PATH} in {path}")
        total_open_url += count

    if total_open_url != 1:
        fail(f"expected exactly 1 openURL call across the app, found {total_open_url}")


def check_sheet_is_the_only_route() -> None:
    """The review sheet is the only thing that can reach that one call, and the
    final confirmation must still belong to an open review."""
    source = read(CONTENT_VIEW_PATH)
    view_model = read(VIEW_MODEL_PATH)

    prepare = extract_func(view_model, "prepareOpenDestination", str(VIEW_MODEL_PATH))
    require_count(view_model, "pendingOpenReview = OpenDestinationReview(", 1, str(VIEW_MODEL_PATH))
    require_ordered(
        prepare,
        "prepareOpenDestination",
        "guard openableURL(for: result) != nil else { return }",
        "pendingOpenReview = OpenDestinationReview(result: result)",
    )
    require_ordered(
        extract_func(view_model, "confirmOpenDestination", str(VIEW_MODEL_PATH)),
        "confirmOpenDestination",
        "guard let review = pendingOpenReview, review.id == reviewID else { return nil }",
        "pendingOpenReview = nil",
        "return openableURL(for: review.result)",
    )
    require_contains(
        extract_func(view_model, "replaceProviderProfile", str(VIEW_MODEL_PATH)),
        "pendingOpenReview = nil",
        "provider change dismisses scanner review",
    )
    require_ordered(
        source,
        "scanner review sheet",
        "get: { viewModel.pendingOpenReview }",
        "if let destinationURL = viewModel.openableURL(for: review.result)",
        "onOpen: {",
        "if let approvedURL = viewModel.confirmOpenDestination(review.id)",
        "openURL(approvedURL)",
    )


def check_chokepoint_refuses_first() -> None:
    """openableURL answers "may we?" before "with what?", in that order."""
    body = extract_func(read(VIEW_MODEL_PATH), "openableURL", str(VIEW_MODEL_PATH))
    require_ordered(
        body,
        "openableURL(for:)",
        'guard activeVerifierProfileState != "revoked" else { return nil }',
        "recentResults.first { $0.id == candidate.id }",
        "currentResult == candidate",
        "matchesProfileState: activeVerifierProfileState",
        "return currentResult.openableURL",
    )

    require_ordered(
        read(MODELS_PATH),
        "openableURL",
        "var openableURL: URL?",
        "guard !verifierRefusedOpen",
        "return nil",
        "[resolved?.finalURL, resolved?.resolverURL, resolved?.url, finalURL, resolverURL, destination]",
        'scheme == "http" || scheme == "https"',
        "let host = url.host, !host.isEmpty",
    )


def check_hold_obeys_navigation_contract() -> None:
    require_ordered(
        read(MODELS_PATH),
        "requiredHoldMilliseconds",
        "var requiredHoldMilliseconds: Int?",
        "navigationContract?.holdToOpen.required == true",
        "navigationContract?.holdToOpen.durationMilliseconds ?? 0",
    )
    require_ordered(
        read(CONTENT_VIEW_PATH),
        "scanner review hold",
        "if let holdMilliseconds = result.requiredHoldMilliseconds",
        "HoldToOpenButton(",
        "duration: Double(holdMilliseconds) / 1000.0",
        "onComplete: onOpen",
        "} else {",
        "Button(openTitle)",
    )


def check_model_carries_the_answer() -> None:
    """ScanResult stores the verifier's answer and exposes only the fail-closed
    reading of it."""
    models = read(MODELS_PATH)

    # Optional at rest: history decodes as [ScanResult] under `try?`, so a
    # non-optional field would let one legacy record wipe every stored scan.
    require_contains(models, "private let openAllowed: Bool?", str(MODELS_PATH))

    # Private, so no caller can write `openAllowed != false` and turn "no
    # answer" into "allowed".
    require_ordered(
        models,
        "verifierRefusedOpen",
        "var verifierRefusedOpen: Bool {",
        "openAllowed == false || tone == .blocked",
        'navigationContract?.decisionColor == "red" || scannerUX?.riskLevel == "red"',
    )

    view_model = read(VIEW_MODEL_PATH)

    # The server's answer actually reaches the model.
    result_from = extract_func(view_model, "result", str(VIEW_MODEL_PATH))
    require_contains(result_from, "openAllowed: decision.openAllowed", "result(from:)")
    require_contains(result_from, "navigationContract: decision.contract", "result(from:)")
    scan = extract_func(view_model, "handleScannedPayload", str(VIEW_MODEL_PATH))
    require_ordered(
        scan,
        "failed scanner check",
        "let permitsFallback = VerifierAPI.permitsUnverifiedFallback(after: error)",
        "let unverifiedOpenURL = permitsFallback ? fallbackURL : nil",
        "scannerUX: ScannerDecisionUX.unavailableFallback(for: unverifiedOpenURL)",
        "openAllowed: permitsFallback ? nil : false",
    )

    require_ordered(
        extract_func(read(API_PATH), "decideScannedQR", str(API_PATH)),
        "preserve a response failure across endpoint retries",
        "!Self.permitsUnverifiedFallback(after: error)",
        "fallbackBlockingError = error",
        "throw fallbackBlockingError ?? lastError ?? ScannerAppError.noAvailableVerifier",
    )

    # A revoked provider profile is refused locally, before the verifier is ever
    # called. Stale stays nil: its tone is .caution and its own copy says a
    # destination may still be visible.
    local_gate = extract_func(
        view_model, "localProfileStateResult", str(VIEW_MODEL_PATH)
    )
    require_contains(
        local_gate,
        "openAllowed: isRevoked ? false : nil",
        "localProfileStateResult",
    )


def check_no_affordance_uses_the_wrong_predicate() -> None:
    """Every visible open control is gated on the chokepoint, not on whether a
    destination string happens to exist. This is the exact defect the fix
    removed, so it is checked structurally rather than by counting."""
    lines = read(CONTENT_VIEW_PATH).splitlines()

    for index, line in enumerate(lines):
        if "prepareOpenDestination(" not in line or "func " in line:
            continue

        for offset in range(1, 6):
            previous = index - offset
            if previous < 0:
                break
            candidate = lines[previous].strip()
            if not candidate.startswith("if "):
                continue
            if "openableURL(" not in candidate:
                fail(
                    f"{CONTENT_VIEW_PATH}:{index + 1} gates an open action on "
                    f"{candidate!r}; it must gate on openableURL(...)"
                )
            break
        else:
            fail(
                f"{CONTENT_VIEW_PATH}:{index + 1} calls prepareOpenDestination "
                "with no enclosing openableURL(...) gate"
            )


def check_copy_survives_a_refusal() -> None:
    """The server pairs "Do not open" with a copy action, so a refused
    destination must still be inspectable. Copy is gated on the destination
    existing, deliberately not on permission to open it."""
    source = read(CONTENT_VIEW_PATH)
    require_ordered(
        source,
        "history row swipe actions",
        "if viewModel.openableURL(for: item) != nil {",
        "if item.destination != nil {",
        "UIPasteboard.general.string = item.destination",
    )


def check_scanner_import_lifecycle() -> None:
    source = read(CONTENT_VIEW_PATH)
    require_ordered(
        source,
        "camera and photo entry",
        "onPayload: submitScannerPayload",
        "scannerCameraError = reason",
        ".task(id: scannerPhotoItem)",
        "await importScannedImage(scannerPhotoItem)",
    )
    require_ordered(
        extract_func(source, "importScannedImage", str(CONTENT_VIEW_PATH)),
        "photo import",
        "await item.loadTransferable(type: Data.self)",
        "guard !Task.isCancelled, showingScanner, scannerPhotoItem == item else { return }",
        "scannerPhotoItem = nil",
        "QRImageDecoder.payloads(in: data)",
        "submitScannerPayload(payloads[0])",
    )
    require_ordered(
        extract_func(source, "submitScannerPayload", str(CONTENT_VIEW_PATH)),
        "accepted scan handoff",
        "guard showingScanner else { return }",
        "showingScanner = false",
        "await viewModel.handleScannedPayload(payload)",
    )


def check_provider_response_ownership() -> None:
    source = read(VIEW_MODEL_PATH)
    still_current = "guard revision == providerRevision else { return }"
    for method, request, success, failure in (
        ("handleScannedPayload", "api.decideScannedQR", "publish(scanResult)", "let fallbackURL"),
        ("checkProviderConnection", "api.checkVerifierStatus", "applyRuntimeProviderProfileState", "unreachableProviderStatus"),
        ("refreshProviderProfile", "api.fetchProviderProfileDocument", "replaceProviderProfile", "Profile refresh failed"),
    ):
        require_ordered(
            extract_func(source, method, str(VIEW_MODEL_PATH)),
            method,
            "let revision = providerRevision",
            request,
            still_current,
            success,
            "} catch {",
            still_current,
            failure,
        )


def check_unobserved_redirect_copy() -> None:
    source = read(VIEW_MODEL_PATH)
    for name, unobserved, mismatch in (
        ("title", "Redirect destination unverified", "Final destination changed"),
        (
            "message",
            "The verifier could not observe where the redirect led.",
            "The resolver led to a final destination that the issuer did not approve.",
        ),
    ):
        require_ordered(
            extract_func(source, name, str(VIEW_MODEL_PATH)),
            f"unobserved redirect {name}",
            'case "redirect_policy":',
            'if decision.destination.binding == "redirect_unobserved"',
            unobserved,
            mismatch,
        )


def check_red_guidance_matches_refusal() -> None:
    source = read(CONTENT_VIEW_PATH)
    require_ordered(
        source,
        "red scanner guidance",
        'Section("Signal colors") {',
        "signalColorRows",
        "private var colorMeaningCard:",
        "signalColorRows",
        "private var signalColorRows:",
        'colorMeaning(color: AppTheme.red, title: "Red", body: "Opening is blocked.',
    )
    require_ordered(
        source,
        "Scan screen guidance",
        "private var idleScanState:",
        "Green lets you open. Orange asks you to review. Red blocks opening.",
        "private var scanHero:",
        "See what the verifier checked and whether the destination can open.",
    )
    require_ordered(
        source,
        "Learn opening guidance",
        'title: "When you can open a destination",',
        "Red results block opening.",
    )
    require_contains(source, '"Red, opening blocked"', "red accessibility announcement")
    for stale in (
        "Opening is still your choice",
        "still choose what to open",
        "final choice",
        "Review and open anyway",
        "Hold to open anyway",
    ):
        require_count(source, stale, 0, "red guidance")


def main() -> None:
    check_single_exit_from_app()
    check_sheet_is_the_only_route()
    check_chokepoint_refuses_first()
    check_hold_obeys_navigation_contract()
    check_model_carries_the_answer()
    check_no_affordance_uses_the_wrong_predicate()
    check_copy_survives_a_refusal()
    check_scanner_import_lifecycle()
    check_provider_response_ownership()
    check_unobserved_redirect_copy()
    check_red_guidance_matches_refusal()
    print("iOS scanner open contract passed")


if __name__ == "__main__":
    main()
