export const requireProductionEvidenceIndexPath = (): string => {
  const path = process.env.QRTRUST_PRODUCTION_EVIDENCE_INDEX_JSON?.trim()
  if (!path) {
    throw new Error(
      "Set QRTRUST_PRODUCTION_EVIDENCE_INDEX_JSON to the operator-owned evidence index.",
    )
  }
  return path
}
