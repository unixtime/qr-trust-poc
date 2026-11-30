import type { ScannerDecisionResponse } from "@/lib/verifier-client"

function scannerCanOpen(decision: ScannerDecisionResponse): boolean {
  return (
    decision.open_allowed === true &&
    decision.decision_state !== "blocked" &&
    decision.decision_state !== "profile_revoked" &&
    decision.decision_state !== "unknown" &&
    decision.contract?.decision_color !== "red" &&
    decision.scanner_ux?.risk_level !== "red"
  )
}

export function scannerDestinationUrl(decision: ScannerDecisionResponse): string | null {
  const contract = decision.contract?.destination
  return (
    contract?.final_url ||
    contract?.resolver_url ||
    contract?.url ||
    decision.destination.final_url ||
    decision.destination.resolver_url ||
    decision.destination.display_url ||
    null
  )
}

export function scannerHoldMs(decision: ScannerDecisionResponse): number {
  if (!scannerCanOpen(decision)) return 0

  const ux = decision.scanner_ux
  const hold = decision.contract?.hold_to_open
  if (!ux?.hold_required && !hold?.required) return 0

  const durations = [ux?.hold_ms, hold?.duration_ms].filter(
    (value): value is number => typeof value === "number" && Number.isFinite(value),
  )
  return Math.max(800, ...durations)
}

export function scannerOpenTarget(
  decision: ScannerDecisionResponse,
  elapsedMs: number | null = null,
): string | null {
  if (!scannerCanOpen(decision)) return null

  const holdMs = scannerHoldMs(decision)
  if (holdMs > 0 && (elapsedMs === null || !Number.isFinite(elapsedMs) || elapsedMs < holdMs)) {
    return null
  }
  const destination = scannerDestinationUrl(decision)
  if (!destination || !/^https?:\/\//i.test(destination)) return null

  try {
    const url = new URL(destination)
    return url.protocol === "https:" || url.protocol === "http:" ? destination : null
  } catch {
    return null
  }
}
