import {
  OBSERVED_SCANNER_NAVIGATION,
  type ScannerFleetEvidencePacket,
  type ScannerFleetEvidenceRow,
} from "./scanner-fleet-evidence.js"

interface ProviderProfileEvidenceTrace {
  readonly fixture_id: string
  readonly profile_state: string
  readonly expected_status: string
  readonly required_labels: ReadonlyArray<string>
}

export function validateScannerAccessibilityTrace(
  text: string,
  row: ScannerFleetEvidenceRow | undefined,
  captureSemantics: ScannerFleetEvidencePacket["capture_semantics"],
): string | undefined {
  if (!row) return "artifact is not linked to scanner-fleet row metadata"

  if (/\b(TODO|PLACEHOLDER|REPLACE (THIS|WITH))\b|\.\.\./i.test(text)) {
    return "accessibility trace still contains placeholder text"
  }

  if (!fieldEquals(text, "fixture_id", row.fixture_id)) {
    return `accessibility trace must include fixture_id: ${row.fixture_id}`
  }

  if (!fieldEquals(text, "decision_state", row.decision_state)) {
    return `accessibility trace must include decision_state: ${row.decision_state}`
  }

  if (
    !fieldEquals(text, "decision_color", row.decision_color) &&
    !statusMentionsColor(text, row.decision_color)
  ) {
    return `accessibility trace must include decision_color: ${row.decision_color}`
  }

  if (!fieldExists(text, "title")) {
    return "accessibility trace must include a title field"
  }

  if (!fieldExists(text, "message")) {
    return "accessibility trace must include a message field"
  }

  if (captureSemantics === OBSERVED_SCANNER_NAVIGATION
    && row.decision_color === "red") {
    if (!fieldEquals(text, "opening_refused", "true") || !fieldEquals(text, "hold_required", "false")) {
      return "observed red accessibility trace must record opening_refused: true and hold_required: false"
    }
    if (row.fixture_id === "red_redirect_destination_unverified" &&
      !fieldEquals(text, "residual.redirect_flow", "unavailable (resolution-unavailable)")) {
      return "unverified redirect accessibility trace must record the resolution-unavailable residual"
    }
  }

  return undefined
}

export function validateProviderAccessibilityTrace(
  text: string,
  row: ProviderProfileEvidenceTrace | undefined,
): string | undefined {
  if (!row) return "artifact is not linked to provider-profile evidence metadata"

  if (/\b(TODO|PLACEHOLDER|REPLACE (THIS|WITH))\b|\.\.\./i.test(text)) {
    return "accessibility trace still contains placeholder text"
  }

  const requiredFields = [
    ["fixture_id", row.fixture_id],
    ["profile_state", row.profile_state],
    ["expected_status", row.expected_status],
  ] as const

  for (const [fieldName, expected] of requiredFields) {
    if (!fieldEquals(text, fieldName, expected)) {
      return `accessibility trace must include ${fieldName}: ${expected}`
    }
  }

  if (!fieldExists(text, "title")) {
    return "accessibility trace must include a title field"
  }

  if (!fieldExists(text, "message")) {
    return "accessibility trace must include a message field"
  }

  if (!Array.isArray(row.required_labels) || row.required_labels.length === 0) {
    return "provider-profile row must declare required labels"
  }
  const normalizedTrace = normalizeTraceValue(text)
  for (const label of row.required_labels) {
    if (!normalizedTrace.includes(normalizeTraceValue(label))) {
      return `accessibility trace must include label: ${label}`
    }
  }

  return undefined
}

function fieldExists(text: string, fieldName: string): boolean {
  return fieldValue(text, fieldName) !== undefined
}

function fieldEquals(text: string, fieldName: string, expected: string): boolean {
  const actual = fieldValue(text, fieldName)
  if (actual === undefined) {
    return false
  }

  return normalizeTraceValue(actual) === normalizeTraceValue(expected)
}

function statusMentionsColor(
  text: string,
  expectedColor: ScannerFleetEvidenceRow["decision_color"],
): boolean {
  const status = fieldValue(text, "status")
  if (status === undefined) {
    return false
  }

  return normalizeTraceValue(status).includes(normalizeTraceValue(expectedColor))
}

function fieldValue(text: string, fieldName: string): string | undefined {
  // detect-non-literal-regexp wants a literal pattern. The only interpolated
  // value is fieldName, and it passes through escapeRegExp first -- the
  // mitigation the rule exists to demand is inside the flagged expression.
  // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
  const fieldPattern = new RegExp(
    `^\\s*${escapeRegExp(fieldName)}\\s*:\\s*(.+?)\\s*$`,
    "im",
  )
  return text.match(fieldPattern)?.[1]?.trim()
}

function normalizeTraceValue(value: string): string {
  return value.trim().replace(/\s+/g, " ").toLowerCase()
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
}
