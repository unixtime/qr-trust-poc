const fs = require("node:fs")
const path = require("node:path")

const observedNavigation = "observed-navigation-v1"
const manifestFilename = "qrtrust-evidence-manifest.json"
const scannerArtifactFields = {
  screenshot: "screenshot_ref",
  history_entry: "history_entry_ref",
  accessibility: "accessibility_ref",
}

function isExportManifest(name) {
  return /^qrtrust-evidence-manifest(?: \d+| \(\d+\))?\.json$/.test(name)
}

function scannerCaptureSemantics(packet) {
  if (packet.capture_semantics === undefined) return "historical"
  if (packet.capture_semantics !== observedNavigation) {
    throw new Error("Unsupported scanner fleet capture semantics.")
  }
  return observedNavigation
}

function requireReviewedRedirectPacket(entries, packet) {
  const redirectFiles = [
    "redirect-destination-unverified.png",
    "history-redirect-destination-unverified.png",
    "accessibility-redirect-destination-unverified.txt",
  ]
  const hasRedirect = entries.some((entry) =>
    redirectFiles.includes(entry.replace(/(?: \d+| \(\d+\))(?=\.[^.]+$)/, "")),
  )
  if (!hasRedirect) return

  const row = packet.evidence_rows.find(
    (row) => row.fixture_id === "red_redirect_destination_unverified",
  )
  const expectedNames = row && Object.values(scannerArtifactFields).map(
    (field) => path.basename(row[field]),
  )
  if (scannerCaptureSemantics(packet) !== observedNavigation ||
    !expectedNames || redirectFiles.some((name, index) => name !== expectedNames[index])) {
    throw new Error("Unverified redirect files require the matching observed-navigation-v1 packet.")
  }
}

function readObservedScannerExport(sourceDir, sourceEntries, packet, requireManifest) {
  if (scannerCaptureSemantics(packet) !== observedNavigation) return null
  if (!requireManifest && !sourceEntries.some(isExportManifest)) return null

  if (!sourceEntries.includes(manifestFilename)) {
    throw new Error(`Observed scanner export requires the exact ${manifestFilename} file.`)
  }
  const manifest = JSON.parse(fs.readFileSync(path.join(sourceDir, manifestFilename), "utf8"))
  if (manifest.artifact_capture !== "rendered_from_app_data" || !Array.isArray(manifest.entries)) {
    throw new Error("Observed scanner export must include its app-rendered manifest.")
  }
  const scanResults = new Map()
  for (const entry of manifest.entries) {
    if (entry?.kind !== "scanner" || entry.origin !== "scan_result") continue
    if (scanResults.has(entry.fixture_id)) {
      throw new Error(`Duplicate scan result in app export: ${entry.fixture_id}`)
    }
    scanResults.set(entry.fixture_id, entry)
  }

  const matches = new Set()
  for (const row of packet.evidence_rows) {
    const scan = scanResults.get(row.fixture_id)
    if (!scan) continue
    if (scan.decision_state !== row.decision_state || scan.decision_color !== row.decision_color) {
      throw new Error(`App export decision does not match packet: ${row.fixture_id}`)
    }
    for (const [kind, field] of Object.entries(scannerArtifactFields)) {
      if (scan[kind] !== path.basename(row[field])) {
        throw new Error(`App export artifact does not match packet: ${row.fixture_id}/${kind}`)
      }
    }
    matches.add(row.fixture_id)
  }
  return { manifest, matches }
}

module.exports = {
  isExportManifest,
  manifestFilename,
  readObservedScannerExport,
  requireReviewedRedirectPacket,
  scannerArtifactFields,
  scannerCaptureSemantics,
}
