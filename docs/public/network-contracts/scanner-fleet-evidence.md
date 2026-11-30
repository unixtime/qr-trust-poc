# Scanner Fleet Evidence Contract

Date: 2026-05-20

Status:
- draft reference contract
- non-normative
- deployment handoff boundary

## Purpose

Scanner fleet evidence proves that deployed scanner clients actually apply the
paper's four-layer trust model in the user experience:

1. issuer legitimacy
2. destination binding
3. runtime destination safety
4. scanner-visible decision state

This evidence is separate from governance evidence. A root manifest or issuer
record can be valid while the deployed scanner UX still fails to warn users,
opens too quickly, hides the destination, or loses the decision path.

## Evidence Packet

The machine-readable evidence packet is defined in
`scanner-fleet-evidence.schema.json`;
`examples/scanner-fleet-evidence-reference.json` is the current reference
packet for the iOS scanner experience.

A production scanner-fleet packet should include:

- scanner app name and build version
- platform and operating-system version
- active verifier profile fingerprint
- scanner-decision endpoint fingerprint
- test date, operator, and reviewer
- fixture matrix used for the scan
- green/orange/red screenshots or recordings
- scan-decision JSON for each fixture
- hold-to-open or other friction logs when applicable
- history-entry evidence showing user-visible outcome persistence
- accessibility evidence for the decision screen

No packet should contain verifier API keys, admin tokens, private signing keys,
or raw secrets.

The reference schema and checker also require a no-secrets privacy posture and
raw URL redaction for committed scanner-fleet packets. Raw URLs belong in
test-only local artifacts, not in public deployment evidence.

The TypeScript reference package now includes an executable packet builder and
smoke check:

```sh
cd network && npm run scanner-fleet:evidence-smoke
```

The smoke check packages the minimum fixture matrix, links each row to the
active verifier profile fingerprint, checks hold-to-open evidence, requires
non-empty reason codes, requires screenshot,
history, and accessibility references for every row, rejects raw URL-shaped
domain fingerprints, rejects reused evidence artifact references, and proves the
packet fails closed when required fixtures, profile fingerprints, hold gates,
evidence references, red-outcome behavior, or privacy redaction are wrong.

New packets that record the current scanner's navigation behavior set
`capture_semantics` to `observed-navigation-v1`. A red row records
`opened_by_user`, `hold_required`, and `hold_completed` as false. An orange
row still requires a hold. The packet binds each row to its declared build
and requires `red_redirect_destination_unverified` with state `unknown` and
reason code `redirect_unobserved`. The corresponding accessibility trace
records the `resolution-unavailable` residual. Every red trace records
`opening_refused: true` and `hold_required: false`.

Historical packets omit `capture_semantics`. Their validation retains the
original resolver mismatch fixture and hold fields. The historical reference
packet remains a reference artifact.

When importing an app-rendered export, set
`QRTRUST_SCANNER_FLEET_EVIDENCE_PACKET` to the reviewed observed-navigation
packet. The scanner import reads the export manifest and selects entries
marked `scan_result` with matching decisions and exact artifact names.
The export status and both scanner import commands use this selection.
Bundled reference fixtures cannot supply observed scanner evidence. To import
separately recorded captures through the scanner-only command, use a source
folder containing those captures.

The packet smoke check validates references, not the backing files. Use the
non-blocking artifact status command while capture is still in progress:

```sh
cd network && npm run scanner-fleet:evidence-artifacts-status
```

Use the strict variant only when the native iPhone evidence package is expected
to be complete:

```sh
cd network && npm run scanner-fleet:evidence-artifacts-check
```

The strict check verifies that every screenshot, history-entry image, and
accessibility trace referenced by the packet exists under
`docs/public/evidence/iphone/` and is not an empty placeholder. It is
intentionally separate from the default network contract gate until the native
capture artifacts are committed.

## Minimum Fixture Matrix

The reference matrix should include at least:

- green accepted signed QR inside its validity window
- red expired QR (`freshness` block, cause `object-expired`)
- red destination mismatch
- red resolver final-target mismatch
- orange plain URL without a recognized trust signal
- orange verifier unavailable with visible destination
- stale verifier profile behavior
- revoked verifier profile behavior

The matrix may include additional local threats, but these outcomes are the
minimum scanner-visible contract.

The contract and service smoke checks require at least one row for each fixture
in the selected matrix and check row colors and states against the fixture
expectations. The observed-navigation matrix replaces the historical mismatch
fixture with the unverified redirect fixture.

## User-Visible Acceptance

For each fixture, evidence should show:

- final color
- short user-facing label
- destination fingerprint or domain summary
- whether an "open anyway" action is present
- whether hold-to-open was required
- decision-path explanation
- history entry after the scan

The scanner must preserve the distinction between:

- no recognized trust signal
- recognized issuer and approved destination
- recognized issuer but runtime risk
- active mismatch or block condition
- unavailable verifier service

## Event Requirements

Each scan evidence row should record:

- `decision_id`
- `scanner_client_id`
- `scanner_build`
- `profile_fingerprint`
- `decision_color`
- `decision_state`
- `reason_codes`
- `domain_fingerprint`
- `opened_by_user`
- `hold_required`
- `hold_completed`
- `observed_at`
- `screenshot_ref`
- `history_entry_ref`
- `accessibility_ref`

For privacy, scanner-fleet evidence should minimize raw URL retention. If a raw
destination is needed for a fixture, store it in a test-only packet or hash it
outside the user-visible history.

## Failure Conditions

A scanner fleet is not deployment-ready when:

- green can be produced without an active verifier profile
- an expired envelope still opens as green
- destination mismatch is hidden behind a generic warning
- verifier-unavailable scans are reported as safe
- red decisions can be opened by user action
- red or orange decisions open instantly without the configured user gate
- no evidence links a scan decision to a profile fingerprint
- reason codes, screenshots, history entries, or accessibility traces are absent
- two evidence rows point at the same screenshot, history entry, or
  accessibility trace
- logs contain secrets or admin tokens
- screenshots do not match persisted scanner-decision records

## Handoff Boundary

This evidence contract does not prove that the root program, delegated
authority, issuer enrollment, or destination policy is correct. It proves the
scanner fleet consumed the managed trust state and presented the decision to a
user in a disciplined way.

Governance evidence answers: "Was the trust state valid?"

Scanner fleet evidence answers: "Did the deployed scanner use that trust state
correctly at scan time?"
