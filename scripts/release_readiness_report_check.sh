#!/usr/bin/env sh
set -eu

fixture_dir="$(mktemp -d "${TMPDIR:-/tmp}/qrtrust-release-readiness.XXXXXX")"
output_file="$fixture_dir/output"
examples="$(pwd)/docs/public/network-contracts/examples"

cleanup() {
  rm -f "$output_file" "$fixture_dir"/*.json "$fixture_dir"/*.md
  rmdir "$fixture_dir"
}

trap cleanup EXIT HUP INT TERM

run_report() {
  report_file="$fixture_dir/$1.md"
  RELEASE_READINESS_REPORT="$report_file" \
    QRTRUST_PRODUCTION_EVIDENCE_REQUIREMENTS_JSON="$examples/production-evidence-requirements-reference.json" \
    QRTRUST_PRODUCTION_EVIDENCE_INDEX_JSON="$2" \
    QRTRUST_PRODUCTION_EVIDENCE_COLLECTION_TEMPLATE_JSON="$fixture_dir/template.json" \
    QRTRUST_PRODUCTION_EVIDENCE_COLLECTION_TEMPLATE_MD="$fixture_dir/template.md" \
    QRTRUST_PRODUCTION_EVIDENCE_GAP_JSON="$fixture_dir/gap.json" \
    QRTRUST_PRODUCTION_EVIDENCE_GAP_MD="$fixture_dir/gap.md" \
    QRTRUST_PRODUCTION_EVIDENCE_INTAKE_JSON="$fixture_dir/intake.json" \
    QRTRUST_PRODUCTION_EVIDENCE_INTAKE_MD="$fixture_dir/intake.md" \
    QRTRUST_PRODUCTION_EVIDENCE_CLOSURE_JSON="$fixture_dir/closure.json" \
    QRTRUST_PRODUCTION_EVIDENCE_CLOSURE_MD="$fixture_dir/closure.md" \
    QRTRUST_DEPLOYED_SCANNER_VERIFIER_PROFILE_JSON="$examples/verifier-profile-reference.json" \
    QRTRUST_DEPLOYED_SCANNER_FLEET_PACKET_JSON="${3:-$examples/scanner-fleet-evidence-reference.json}" \
    QRTRUST_DEPLOYED_SCANNER_PROVIDER_PROFILE_EVIDENCE_PACKET_JSON="${4:-$examples/ios-provider-profile-evidence-reference.json}" \
    QRTRUST_DEPLOYED_SCANNER_OBSERVED_AT="${5:-2026-05-22T12:00:00Z}" \
    QRTRUST_DEPLOYED_SCANNER_READINESS_JSON="$fixture_dir/scanner.json" \
    QRTRUST_DEPLOYED_SCANNER_READINESS_MD="$fixture_dir/scanner.md" \
    sh ./scripts/release_readiness_report.sh >"$output_file"
}

require_report_text() {
  pattern="$1"
  description="$2"

  if grep -Fq "$pattern" "$report_file"; then
    printf "PASS: %s\n" "$description"
  else
    printf "FAIL: %s\n" "$description" >&2
    printf "Expected to find: %s\n" "$pattern" >&2
    printf "Report: %s\n" "$report_file" >&2
    sed -n '1,180p' "$report_file" >&2
    exit 1
  fi
}

run_report "explicit-index" "$examples/operator-evidence-index-production-candidate.json"
require_report_text "## Deployed Scanner Evidence" "deployed scanner evidence has its own section"
require_report_text "Status: READY_FOR_DEPLOYED_SCANNER_REVIEW" "the reference scanner verdict is visible"
require_report_text "Captured scanner build: \`ios-reference-0.1.0\`" "the verdict identifies its captured build"
require_report_text "Physical capture: separate review required." "reference readiness leaves physical capture for separate review"
require_report_text "Scanner Markdown: \`$fixture_dir/scanner.md\`" "the current scanner report is linked"
require_report_text "## Production Reference Evidence" "production evidence section exists"
require_report_text "Status: BLOCKED_FOR_PRODUCTION" "blocked production verdict is visible"
require_report_text "Closure bundle: \`blocked_until_operator_refs_complete\`" "closure status is reported"
require_report_text "Remaining operator refs: \`13\`" "missing operator refs are reported"
require_report_text "$fixture_dir/closure.md" "operator closure handoff path is reported"

# Failed generation must not reuse the preceding scanner or production verdict.
printf '%s\n' '{"status":"ready_for_human_review","summary":{"refs_missing":0,"intake_blockers":0},"closure_items":[]}' \
  > "$fixture_dir/closure.json"
cp "$fixture_dir/scanner.json" "$fixture_dir/stale-scanner.json"
run_report "missing-inputs" "" "$fixture_dir/missing-fleet.json"
cmp "$fixture_dir/stale-scanner.json" "$fixture_dir/scanner.json"
require_report_text 'Scanner report: `scanner_report_generation_failed`' "scanner generation failure replaces the stale verdict"
if ! sed -n '/^## Deployed Scanner Evidence$/,/^## Production Reference Evidence$/p' "$report_file" | grep -Fxq 'Status: UNKNOWN'; then
  printf '%s\n' 'FAIL: scanner verdict must stay unknown after generation fails' >&2
  exit 1
fi
if grep -Eq '^Status: READY_FOR_DEPLOYED_SCANNER_REVIEW|^- Scanner (JSON|Markdown):' "$report_file"; then
  printf '%s\n' 'FAIL: the report reused stale scanner evidence' >&2
  exit 1
fi
if ! sed -n '/^## Production Reference Evidence$/,/^## Check Summary$/p' "$report_file" | grep -Fxq 'Status: UNKNOWN'; then
  printf '%s\n' 'FAIL: production verdict must stay unknown after generation fails' >&2
  exit 1
fi
require_report_text "Closure bundle: \`closure_generation_failed\`" "failure is reported instead of the stale closure status"
require_report_text "Set QRTRUST_PRODUCTION_EVIDENCE_INDEX_JSON" "missing input remains visible in the failed check"
if grep -Fq 'Status: READY_FOR_HUMAN_REVIEW' "$report_file"; then
  printf '%s\n' 'FAIL: the report reused a stale production verdict' >&2
  exit 1
fi
if grep -Fq 'JSON handoff:' "$report_file"; then
  printf '%s\n' 'FAIL: the report links an unavailable production handoff' >&2
  exit 1
fi

node --input-type=module - "$fixture_dir" <<'JS'
import { readFileSync, writeFileSync } from "node:fs"
import { join } from "node:path"

const dir = process.argv[2]
const examples = "docs/public/network-contracts/examples"
const fleet = JSON.parse(readFileSync(join(examples, "scanner-fleet-evidence-reference.json")))
const provider = JSON.parse(readFileSync(join(examples, "ios-provider-profile-evidence-reference.json")))
fleet.active_verifier_profile.profile_version += 1
provider.scanner_app.build_version += "-different"
provider.evidence_rows.pop()

writeFileSync(join(dir, "fleet.json"), JSON.stringify(fleet))
writeFileSync(join(dir, "provider.json"), JSON.stringify(provider))
JS

QRTRUST_DEPLOYED_SCANNER_VERIFIER_PROFILE_JSON="$examples/verifier-profile-reference.json" \
  QRTRUST_DEPLOYED_SCANNER_FLEET_PACKET_JSON="$fixture_dir/fleet.json" \
  QRTRUST_DEPLOYED_SCANNER_PROVIDER_PROFILE_EVIDENCE_PACKET_JSON="$fixture_dir/provider.json" \
  QRTRUST_DEPLOYED_SCANNER_OBSERVED_AT="2026-05-22T12:00:00Z" \
  QRTRUST_DEPLOYED_SCANNER_READINESS_JSON="$fixture_dir/report.json" \
  QRTRUST_DEPLOYED_SCANNER_READINESS_MD="$fixture_dir/report.md" \
  make --no-print-directory network-deployed-scanner-readiness-report >"$output_file"

node --input-type=module - "$fixture_dir/report.json" <<'JS'
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"

const report = JSON.parse(readFileSync(process.argv[2]))
const checks = new Map(report.checks.map((check) => [check.id, check]))
assert.equal(report.status, "native_evidence_incomplete")
assert.equal(checks.get("verifier_profile_distribution").status, "passed")
assert.equal(checks.get("native_artifact_coverage").status, "passed")
assert.equal(checks.get("native_provider_profile_artifact_coverage").status, "passed")
assert.equal(checks.get("scanner_evidence_binding").status, "warning")
assert.match(checks.get("scanner_evidence_binding").detail, /different verifier profile/)
assert.match(checks.get("scanner_evidence_binding").detail, /different scanner builds/)
assert.equal(checks.get("provider_profile_fixture_coverage").status, "warning")
console.log("PASS: unrelated scanner evidence and missing provider fixtures prevent review readiness")
JS

run_report "unrelated-scanner" "$examples/operator-evidence-index-production-candidate.json" \
  "$fixture_dir/fleet.json" "$fixture_dir/provider.json"
require_report_text 'Status: NATIVE_EVIDENCE_INCOMPLETE' "the integrated report shows the incomplete scanner verdict"
require_report_text '| Deployed Scanner Report Generation | PASS |' "a generation pass is reported separately"

node --input-type=module - "$fixture_dir" "$examples" <<'JS'
import { readFileSync, writeFileSync } from "node:fs"
import { join } from "node:path"

const [dir, examples] = process.argv.slice(2)
for (const name of ["scanner-fleet-evidence-reference", "ios-provider-profile-evidence-reference"]) {
  const filename = name + ".json"
  const packet = JSON.parse(readFileSync(join(examples, filename)))
  const [first, second] = packet.evidence_rows
  const firstTrace = first.accessibility_ref
  first.accessibility_ref = second.accessibility_ref
  second.accessibility_ref = firstTrace
  writeFileSync(join(dir, filename), JSON.stringify(packet))
}
JS

run_report "mismatched-traces" "$examples/operator-evidence-index-production-candidate.json" \
  "$fixture_dir/scanner-fleet-evidence-reference.json" "$fixture_dir/ios-provider-profile-evidence-reference.json"
require_report_text 'Status: NATIVE_EVIDENCE_INCOMPLETE' "tracked trace files must match the packet rows"
node --input-type=module - "$fixture_dir/scanner.json" <<'JS'
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"

const report = JSON.parse(readFileSync(process.argv[2]))
assert.equal(report.physical_capture_status, "not_assessed")
for (const packet of [report.scanner_fleet, report.provider_profile_evidence]) {
  assert.equal(packet.missing_or_invalid_artifacts.length, 2)
  assert.ok(packet.missing_or_invalid_artifacts.every((issue) =>
    issue.kind === "accessibility" && issue.reason.includes("must include fixture_id")
  ))
}
console.log("PASS: content checks reject unrelated traces for both packet types")
JS

run_report "expired-profile" "$examples/operator-evidence-index-production-candidate.json" "" "" "2027-01-01T00:00:00Z"
require_report_text 'Status: BLOCKED_BY_PROFILE' "the integrated report shows the blocked profile verdict"

printf "Release readiness report check passed.\n"
