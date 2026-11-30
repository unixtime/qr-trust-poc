#!/usr/bin/env sh
set -eu

REPO_ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
SOURCE_DIR="${1:-${SCANNER_RELEASE_EVIDENCE_SOURCE_DIR:-}}"
SCANNER_PACKET="${QRTRUST_SCANNER_FLEET_EVIDENCE_PACKET:-docs/public/network-contracts/examples/scanner-fleet-evidence-reference.json}"
PROVIDER_PACKET="${QRTRUST_IOS_PROVIDER_PROFILE_EVIDENCE_PACKET:-docs/public/network-contracts/examples/ios-provider-profile-evidence-reference.json}"

usage() {
  cat <<'EOF'
Usage:
  sh scripts/import_scanner_release_evidence_export.sh /path/to/exported-ios-evidence
  make import-scanner-release-evidence-downloads

This imports matching artifacts from an iOS export into the scanner-fleet
and provider-profile reference destinations. The export can include rendered
app results and bundled fixtures. Physical-device qualification requires separate
observed captures. Missing artifacts are skipped for incremental imports.
Observed scanner exports use the exact manifest and filenames. For historical
scanner and provider-profile reference imports, the newest matching artifact is
selected when macOS duplicate export names exist.

Set SCANNER_RELEASE_EVIDENCE_OVERWRITE=true to replace existing destination
artifacts.
For an unverified redirect export, set QRTRUST_SCANNER_FLEET_EVIDENCE_PACKET
to the reviewed observed-navigation-v1 packet before importing.
EOF
}

if [ -z "$SOURCE_DIR" ]; then
  usage
  exit 2
fi

if [ ! -d "$SOURCE_DIR" ]; then
  printf "FAIL: source directory does not exist: %s\n" "$SOURCE_DIR"
  usage
  exit 1
fi

case "${SCANNER_RELEASE_EVIDENCE_OVERWRITE:-false}" in
  true) overwrite=true ;;
  *) overwrite=false ;;
esac

printf "Importing scanner release reference artifacts from %s\n" "$SOURCE_DIR"

node - "$SOURCE_DIR" \
  "$REPO_ROOT" "$SCANNER_PACKET" "$PROVIDER_PACKET" <<'NODE'
const fs = require("node:fs")
const path = require("node:path")

const sourceDir = process.argv[2]
const repoRoot = process.argv[3]
const { isExportManifest, requireReviewedRedirectPacket } = require(path.join(repoRoot, "scripts/scanner_app_export.cjs"))
const scannerPacket = readJson(path.resolve(repoRoot, process.argv[4]))
const providerPacket = readJson(path.resolve(repoRoot, process.argv[5]))

function readJson(filePath) {
  return JSON.parse(fs.readFileSync(filePath, "utf8"))
}

function escapeRegExp(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
}

function expectedFilenames(rows, fields) {
  return rows.flatMap((row) =>
    fields.map((field) => path.basename(row[field]))
  )
}

function matchesExpectedFilename(entry, expectedFilename) {
  const parsed = path.parse(expectedFilename)
  const pattern = new RegExp(`^${escapeRegExp(parsed.name)}(?:[ ]\\d+|[ ]\\(\\d+\\))?${escapeRegExp(parsed.ext)}$`)
  return pattern.test(entry)
}

const entries = fs.readdirSync(sourceDir)
try {
  requireReviewedRedirectPacket(entries, scannerPacket)
} catch (error) {
  console.error(`FAIL: ${error.message}`)
  console.error("Set QRTRUST_SCANNER_FLEET_EVIDENCE_PACKET to the reviewed packet and rerun the import.")
  process.exit(1)
}
const manifestFound = entries.some(isExportManifest)
const expected = [
  ...expectedFilenames(scannerPacket.evidence_rows, ["screenshot_ref", "history_entry_ref", "accessibility_ref"]),
  ...expectedFilenames(providerPacket.evidence_rows, ["screenshot_ref", "accessibility_ref"]),
]
const matchingArtifacts = entries.filter((entry) =>
  expected.some((expectedFilename) => matchesExpectedFilename(entry, expectedFilename))
)

if (!manifestFound && matchingArtifacts.length === 0) {
  console.log("")
  console.log("FAIL: no QR Trust evidence export detected in source folder.")
  console.log("The selected folder does not contain a manifest or any expected release evidence filenames.")
  console.log("Point SCANNER_RELEASE_EVIDENCE_SOURCE_DIR at the exported QR Trust evidence folder, then rerun:")
  console.log("  make scanner-release-evidence-export-status SCANNER_RELEASE_EVIDENCE_SOURCE_DIR=/path/to/exported-ios-evidence")
  process.exit(1)
}
NODE

printf "\n--- Scanner-fleet artifacts ---\n"
IPHONE_EVIDENCE_ALLOW_PARTIAL=true \
IPHONE_EVIDENCE_SKIP_EXISTING=true \
IPHONE_EVIDENCE_OVERWRITE="$overwrite" \
QRTRUST_EVIDENCE_IMPORT_APP_EXPORT=true \
QRTRUST_EVIDENCE_IMPORT_PREFER_NEWEST=true \
  sh "$REPO_ROOT/scripts/import_iphone_evidence.sh" "$SOURCE_DIR"

printf "\n--- Provider-profile artifacts ---\n"
IOS_PROVIDER_PROFILE_EVIDENCE_ALLOW_PARTIAL=true \
IOS_PROVIDER_PROFILE_EVIDENCE_SKIP_EXISTING=true \
IOS_PROVIDER_PROFILE_EVIDENCE_OVERWRITE="$overwrite" \
QRTRUST_EVIDENCE_IMPORT_PREFER_NEWEST=true \
  sh "$REPO_ROOT/scripts/import_ios_provider_profile_evidence.sh" "$SOURCE_DIR"

printf "\n--- Remaining evidence todo ---\n"
sh "$REPO_ROOT/scripts/scanner_release_evidence_todo.sh"
