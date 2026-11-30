#!/usr/bin/env sh
set -eu

REPO_ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
SOURCE_DIR="${1:-${SCANNER_RELEASE_EVIDENCE_SOURCE_DIR:-}}"
SCANNER_PACKET="${QRTRUST_SCANNER_FLEET_EVIDENCE_PACKET:-docs/public/network-contracts/examples/scanner-fleet-evidence-reference.json}"
PROVIDER_PACKET="${QRTRUST_IOS_PROVIDER_PROFILE_EVIDENCE_PACKET:-docs/public/network-contracts/examples/ios-provider-profile-evidence-reference.json}"

usage() {
  cat <<'EOF'
Usage:
  sh scripts/scanner_release_evidence_export_status.sh /path/to/exported-ios-evidence
  make scanner-release-evidence-downloads-status

This checks whether a native iOS evidence export folder contains artifacts that
match the scanner-fleet and provider-profile reference packets and summarizes
the origins declared in the newest manifest. It does not modify evidence files.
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

case "$SCANNER_PACKET" in
  /*) SCANNER_PACKET_ABS="$SCANNER_PACKET" ;;
  *) SCANNER_PACKET_ABS="${REPO_ROOT}/${SCANNER_PACKET}" ;;
esac

case "$PROVIDER_PACKET" in
  /*) PROVIDER_PACKET_ABS="$PROVIDER_PACKET" ;;
  *) PROVIDER_PACKET_ABS="${REPO_ROOT}/${PROVIDER_PACKET}" ;;
esac

node - "$SOURCE_DIR" "$SCANNER_PACKET_ABS" "$PROVIDER_PACKET_ABS" "$REPO_ROOT" <<'NODE'
const fs = require("node:fs")
const path = require("node:path")

const sourceDir = process.argv[2]
const scannerPacketPath = process.argv[3]
const providerPacketPath = process.argv[4]
const { isExportManifest, manifestFilename, readObservedScannerExport, requireReviewedRedirectPacket } =
  require(path.join(process.argv[5], "scripts/scanner_app_export.cjs"))

function readJson(filePath) {
  return JSON.parse(fs.readFileSync(filePath, "utf8"))
}

function escapeRegExp(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
}

function expectedScannerArtifacts(packet) {
  return packet.evidence_rows.flatMap((row) => [
    { fixture: row.fixture_id, kind: "screenshot", filename: path.basename(row.screenshot_ref) },
    { fixture: row.fixture_id, kind: "history", filename: path.basename(row.history_entry_ref) },
    { fixture: row.fixture_id, kind: "accessibility", filename: path.basename(row.accessibility_ref) },
  ])
}

function expectedProviderArtifacts(packet) {
  return packet.evidence_rows.flatMap((row) => [
    { fixture: row.fixture_id, kind: "screenshot", filename: path.basename(row.screenshot_ref) },
    { fixture: row.fixture_id, kind: "accessibility", filename: path.basename(row.accessibility_ref) },
  ])
}

function matchingFiles(filename, exactOnly = false) {
  const parsed = path.parse(filename)
  const pattern = new RegExp(`^${escapeRegExp(parsed.name)}(?:[ ]\\d+|[ ]\\(\\d+\\))?${escapeRegExp(parsed.ext)}$`)

  return fs.readdirSync(sourceDir)
    .filter((entry) => exactOnly ? entry === filename : pattern.test(entry))
    .map((entry) => {
      const fullPath = path.join(sourceDir, entry)
      const stat = fs.statSync(fullPath)
      return stat.isFile() ? { entry, mtimeMs: stat.mtimeMs } : null
    })
    .filter(Boolean)
    .sort((left, right) => {
      if (right.mtimeMs !== left.mtimeMs) {
        return right.mtimeMs - left.mtimeMs
      }
      return right.entry.localeCompare(left.entry)
    })
}

function newestManifest() {
  return fs.readdirSync(sourceDir)
    .filter(isExportManifest)
    .map((entry) => ({ entry, mtimeMs: fs.statSync(path.join(sourceDir, entry)).mtimeMs }))
    .sort((left, right) => {
      if (right.mtimeMs !== left.mtimeMs) {
        return right.mtimeMs - left.mtimeMs
      }
      return right.entry.localeCompare(left.entry)
    })[0]
}

function readManifestEntries(manifest) {
  if (!manifest) {
    return []
  }

  try {
    const parsed = readJson(path.join(sourceDir, manifest.entry))
    return Array.isArray(parsed.entries)
      ? parsed.entries.filter((entry) => entry && typeof entry === "object" && !Array.isArray(entry))
      : []
  } catch {
    return []
  }
}

const scannerPacket = readJson(scannerPacketPath)
const providerPacket = readJson(providerPacketPath)
let appExport
let importIssue
try {
  const entries = fs.readdirSync(sourceDir)
  requireReviewedRedirectPacket(entries, scannerPacket)
  appExport = readObservedScannerExport(sourceDir, entries, scannerPacket, true)
} catch (error) {
  importIssue = error.message
}

const expected = [
  ...expectedScannerArtifacts(scannerPacket).map((artifact) => ({ group: "scanner", ...artifact })),
  ...expectedProviderArtifacts(providerPacket).map((artifact) => ({ group: "provider", ...artifact })),
]

const matches = expected.map((artifact) => {
  const observedScannerFile = appExport && artifact.group === "scanner"
  const eligible = !importIssue && (!observedScannerFile || appExport.matches.has(artifact.fixture))
  return {
    ...artifact,
    matches: eligible ? matchingFiles(artifact.filename, observedScannerFile) : [],
  }
})
const present = matches.filter((artifact) => artifact.matches.length > 0)
const missing = matches.filter((artifact) => artifact.matches.length === 0)
const manifest = appExport ? { entry: manifestFilename } : newestManifest()
const manifestEntries = appExport
  ? appExport.manifest.entries.filter((entry) => entry && typeof entry === "object" && !Array.isArray(entry))
  : readManifestEntries(manifest)
const manifestFixtureIds = new Set(manifestEntries.map((entry) => entry.fixture_id).filter(Boolean))
const scanResults = manifestEntries.filter((entry) => entry.kind === "scanner" && entry.origin === "scan_result").length
const providerStates = manifestEntries.filter((entry) => entry.kind === "provider_profile" && entry.origin === "provider_state").length
const referenceFixtures = manifestEntries.filter((entry) =>
  (entry.kind === "scanner" || entry.kind === "provider_profile") && entry.origin === "reference_fixture"
).length
const unknownOrigins = manifestEntries.length - scanResults - providerStates - referenceFixtures
const requiredReviewerFixtures = [
  "orange_stale_verifier_profile",
  "red_revoked_verifier_profile",
  "signed_profile_import_active",
  "unsigned_nonlocal_profile_rejected",
  "unsigned_local_reviewer_profile_allowed",
]
const missingReviewerFixtures = requiredReviewerFixtures.filter((fixture) => !manifestFixtureIds.has(fixture))
const requiredFixtures = [
  ...scannerPacket.evidence_rows.map((row) => ({ group: "scanner", fixture: row.fixture_id })),
  ...providerPacket.evidence_rows.map((row) => ({ group: "provider", fixture: row.fixture_id })),
]
const missingManifestFixtures = manifest
  ? requiredFixtures.filter((required) => !manifestFixtureIds.has(required.fixture))
  : []

console.log("Scanner release evidence export status")
console.log(`Source folder: ${sourceDir}`)
console.log(`Selected manifest: ${manifest ? manifest.entry : "not found"}`)
console.log(`Manifest fixtures: ${manifestEntries.length > 0 ? manifestFixtureIds.size : "not available"}/${requiredFixtures.length}`)
console.log(`Matching artifacts: ${present.length}/${expected.length}`)
if (manifestEntries.length > 0) {
  console.log(`Manifest entries by declared origin: ${scanResults} scan results, ${providerStates} provider states, ${referenceFixtures} reference fixtures, ${unknownOrigins} unknown`)
}
console.log("Export status counts eligible source files. Physical-device qualification requires separate observed captures.")
if (appExport) {
  const scannerFiles = present.filter((item) => item.group === "scanner").length
  const totalScannerFiles = expected.filter((item) => item.group === "scanner").length
  console.log(`Eligible scan-result files: ${scannerFiles}/${totalScannerFiles}`)
}
if (importIssue) {
  console.log(`Import blocked: ${importIssue}`)
  if (importIssue.startsWith("Unverified redirect files require")) {
    console.log("Set QRTRUST_SCANNER_FLEET_EVIDENCE_PACKET to the reviewed packet.")
  }
}

if (!manifest && present.length === 0) {
  console.log("\nNo export detected:")
  console.log("- The selected folder does not contain a QR Trust evidence manifest or any expected artifact filenames.")
  console.log("- If the iPhone saved an evidence folder, rerun this command with that folder instead of its parent.")
  console.log("- Example: make scanner-release-evidence-export-status SCANNER_RELEASE_EVIDENCE_SOURCE_DIR=/path/to/QRTrustEvidence")
}

if (!importIssue && !appExport && manifest && missingReviewerFixtures.length > 0) {
  console.log("\nExport compatibility warning:")
  console.log("- The newest manifest is missing reviewer-reference fixtures required by the current release gate.")
  console.log("- This usually means the iOS app was exported from an older build.")
  for (const fixture of missingReviewerFixtures) {
    console.log(`  - ${fixture}`)
  }
  console.log("- Rebuild and run the latest iOS app, open Settings, export the evidence packet again, then rerun this command.")
}

if (!importIssue && !appExport && manifest && missingManifestFixtures.length > 0 && missingReviewerFixtures.length === 0) {
  console.log("\nManifest coverage note:")
  console.log("- The newest manifest does not list every release-reference fixture. This is acceptable for incremental exports, but the missing files below still block strict release readiness.")
}

if (present.length > 0) {
  console.log("\nReady to import:")
  for (const artifact of present) {
    console.log(`- ${artifact.group}/${artifact.fixture}/${artifact.kind}: ${artifact.matches[0].entry}`)
  }
}

if (!importIssue && missing.length > 0) {
  console.log("\nStill needed for the selected packet:")
  for (const artifact of missing) {
    console.log(`- ${artifact.group}/${artifact.fixture}/${artifact.kind}: ${artifact.filename}`)
  }
}

if (!importIssue) {
  console.log("\nNext commands:")
  if (present.length > 0) {
    console.log("- Use the same packet and source folder with make import-scanner-release-evidence-export.")
    console.log("- make scanner-release-evidence-todo")
  } else {
    console.log("- Export evidence from the iOS Settings tab, or point SCANNER_RELEASE_EVIDENCE_SOURCE_DIR at the exported evidence folder, then rerun this status command.")
  }
}
NODE
