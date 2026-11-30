import { createHash } from "node:crypto"
import { mkdirSync, readFileSync, writeFileSync } from "node:fs"
import { dirname, relative } from "node:path"
import { fileURLToPath } from "node:url"
import { requireProductionEvidenceIndexPath } from "./production-evidence-index-input.js"

import { Console, Effect } from "effect"

import {
  assertOperatorEvidenceIndex,
  assertProductionEvidenceIntakeReportMatches,
  type DeploymentReadinessBundle,
  type OperatorEvidenceIndex,
  type ProductionEvidenceCollectionTemplate,
  type ProductionEvidenceGapReport,
  type ProductionEvidenceIntakeReport,
  type ProductionEvidenceRequirements,
  type ReferenceNetworkAdoptionStageGate,
} from "../index.js"

const ROOT_DIR = fileURLToPath(new URL("../../../", import.meta.url))
const DEFAULT_OUTPUT = fileURLToPath(
  new URL("../../../local/reference-network-handoff-bundle.json", import.meta.url),
)
const DEFAULT_ADOPTION_JSON = fileURLToPath(
  new URL("../../../local/reference-network-adoption-stage.json", import.meta.url),
)
const DEFAULT_ADOPTION_MARKDOWN = fileURLToPath(
  new URL("../../../local/reference-network-adoption-stage.md", import.meta.url),
)
const DEFAULT_ADOPTION_GAP_MAP = fileURLToPath(
  new URL(
    "../../../docs/public/network-contracts/production-adoption-gap-map.md",
    import.meta.url,
  ),
)
const DEFAULT_NETWORK_ARCHITECTURE_PLAN = fileURLToPath(
  new URL("../../../docs/public/NETWORK_ARCHITECTURE_PLAN.md", import.meta.url),
)
const DEFAULT_READINESS_BUNDLE = fileURLToPath(
  new URL("../../../local/network-readiness-bundle.json", import.meta.url),
)
const DEFAULT_READINESS_REPORT_JSON = fileURLToPath(
  new URL("../../../local/network-readiness-report.json", import.meta.url),
)
const DEFAULT_READINESS_REPORT_MARKDOWN = fileURLToPath(
  new URL("../../../local/network-readiness-report.md", import.meta.url),
)
const DEFAULT_OPERATOR_EVIDENCE_INDEX_PACKET = fileURLToPath(
  new URL(
    "../../../docs/public/network-contracts/examples/operator-evidence-index-reference.json",
    import.meta.url,
  ),
)
const DEFAULT_PRODUCTION_EVIDENCE_REQUIREMENTS_JSON = fileURLToPath(
  new URL(
    "../../../docs/public/network-contracts/examples/production-evidence-requirements-reference.json",
    import.meta.url,
  ),
)
const DEFAULT_PRODUCTION_EVIDENCE_COLLECTION_TEMPLATE_JSON = fileURLToPath(
  new URL(
    "../../../local/production-evidence-collection-template.json",
    import.meta.url,
  ),
)
const DEFAULT_PRODUCTION_EVIDENCE_COLLECTION_TEMPLATE_MARKDOWN = fileURLToPath(
  new URL(
    "../../../local/production-evidence-collection-template.md",
    import.meta.url,
  ),
)
const DEFAULT_PRODUCTION_EVIDENCE_GAP_JSON = fileURLToPath(
  new URL("../../../local/production-evidence-gap-report.json", import.meta.url),
)
const DEFAULT_PRODUCTION_EVIDENCE_GAP_MARKDOWN = fileURLToPath(
  new URL("../../../local/production-evidence-gap-report.md", import.meta.url),
)
const DEFAULT_PRODUCTION_EVIDENCE_INTAKE_JSON = fileURLToPath(
  new URL("../../../local/production-evidence-intake-report.json", import.meta.url),
)

const HANDOFF_FILE_ROLES = [
  "adoption_stage_json_report",
  "adoption_stage_markdown_report",
  "production_adoption_gap_map",
  "network_architecture_plan",
  "deployment_readiness_bundle",
  "deployment_readiness_json_report",
  "deployment_readiness_markdown_report",
  "operator_evidence_index_packet",
  "production_operator_evidence_index_packet",
  "production_evidence_requirements_json",
  "production_evidence_collection_template_json",
  "production_evidence_collection_template_markdown",
  "production_evidence_gap_json_report",
  "production_evidence_gap_markdown_report",
  "production_evidence_intake_json_report",
] as const

type HandoffFileRole = (typeof HANDOFF_FILE_ROLES)[number]

interface HandoffFileSource {
  readonly role: HandoffFileRole
  readonly path: string
}

interface HandoffFileInput extends HandoffFileSource {
  readonly content: Buffer
}

interface HandoffFile {
  readonly role: HandoffFileRole
  readonly path: string
  readonly sha256: string
  readonly bytes: number
}

interface ReferenceNetworkHandoffBundle {
  readonly artifact_type: "reference_network_handoff_bundle"
  readonly schema_version: "2026-11-20"
  readonly generated_at: string
  readonly bundle_role: "reference_network_stage_and_readiness_handoff"
  readonly status:
    | "reference_review"
    | "blocked_for_production_evidence_review"
    | "ready_for_production_evidence_review"
  readonly adoption: {
    readonly stage: ReferenceNetworkAdoptionStageGate["stage"]
    readonly stage_name: ReferenceNetworkAdoptionStageGate["stage_name"]
    readonly claim_mode: ReferenceNetworkAdoptionStageGate["claim_mode"]
    readonly status: ReferenceNetworkAdoptionStageGate["status"]
    readonly blocking_boundaries: ReferenceNetworkAdoptionStageGate[
      "blocking_boundaries"
    ]
    readonly warning_boundaries: ReferenceNetworkAdoptionStageGate[
      "warning_boundaries"
    ]
  }
  readonly readiness: DeploymentReadinessBundle["report"]
  readonly production_evidence_intake: Pick<
    ProductionEvidenceIntakeReport,
    "status" | "requirements_id" | "operator_evidence_index_id" | "summary"
  >
  readonly files: ReadonlyArray<HandoffFile>
  readonly review_notes: ReadonlyArray<string>
}

const program = Effect.gen(function* () {
  const outputPath =
    process.env.QRTRUST_REFERENCE_HANDOFF_BUNDLE_JSON ?? DEFAULT_OUTPUT
  const adoptionReportPath =
    process.env.QRTRUST_REFERENCE_HANDOFF_ADOPTION_JSON ?? DEFAULT_ADOPTION_JSON
  const readinessBundlePath =
    process.env.QRTRUST_REFERENCE_HANDOFF_READINESS_BUNDLE_JSON
    ?? DEFAULT_READINESS_BUNDLE
  const operatorEvidenceIndexPath =
    process.env.QRTRUST_REFERENCE_HANDOFF_OPERATOR_EVIDENCE_INDEX_PACKET
    ?? DEFAULT_OPERATOR_EVIDENCE_INDEX_PACKET
  const productionOperatorEvidenceIndexPath =
    process.env
      .QRTRUST_REFERENCE_HANDOFF_PRODUCTION_OPERATOR_EVIDENCE_INDEX_PACKET?.trim()
    || requireProductionEvidenceIndexPath()
  const productionEvidenceRequirementsPath =
    process.env.QRTRUST_REFERENCE_HANDOFF_PRODUCTION_EVIDENCE_REQUIREMENTS_JSON
    ?? process.env.QRTRUST_PRODUCTION_EVIDENCE_REQUIREMENTS_JSON
    ?? DEFAULT_PRODUCTION_EVIDENCE_REQUIREMENTS_JSON
  const productionEvidenceCollectionTemplatePath =
    process.env
      .QRTRUST_REFERENCE_HANDOFF_PRODUCTION_EVIDENCE_COLLECTION_TEMPLATE_JSON
    ?? process.env.QRTRUST_PRODUCTION_EVIDENCE_COLLECTION_TEMPLATE_JSON
    ?? DEFAULT_PRODUCTION_EVIDENCE_COLLECTION_TEMPLATE_JSON
  const productionEvidenceGapPath =
    process.env.QRTRUST_REFERENCE_HANDOFF_PRODUCTION_EVIDENCE_GAP_JSON
    ?? process.env.QRTRUST_PRODUCTION_EVIDENCE_GAP_JSON
    ?? DEFAULT_PRODUCTION_EVIDENCE_GAP_JSON

  const bundle = makeReferenceNetworkHandoffBundle({
    generatedAt:
      process.env.QRTRUST_REFERENCE_HANDOFF_GENERATED_AT
      ?? new Date().toISOString(),
    files: [
      {
        role: "adoption_stage_json_report",
        path: adoptionReportPath,
      },
      {
        role: "adoption_stage_markdown_report",
        path: process.env.QRTRUST_REFERENCE_HANDOFF_ADOPTION_MD
          ?? DEFAULT_ADOPTION_MARKDOWN,
      },
      {
        role: "production_adoption_gap_map",
        path: process.env.QRTRUST_REFERENCE_HANDOFF_ADOPTION_GAP_MAP
          ?? DEFAULT_ADOPTION_GAP_MAP,
      },
      {
        role: "network_architecture_plan",
        path: process.env.QRTRUST_REFERENCE_HANDOFF_NETWORK_ARCHITECTURE_PLAN
          ?? DEFAULT_NETWORK_ARCHITECTURE_PLAN,
      },
      {
        role: "deployment_readiness_bundle",
        path: readinessBundlePath,
      },
      {
        role: "deployment_readiness_json_report",
        path: process.env.QRTRUST_REFERENCE_HANDOFF_READINESS_REPORT_JSON
          ?? DEFAULT_READINESS_REPORT_JSON,
      },
      {
        role: "deployment_readiness_markdown_report",
        path: process.env.QRTRUST_REFERENCE_HANDOFF_READINESS_REPORT_MD
          ?? DEFAULT_READINESS_REPORT_MARKDOWN,
      },
      {
        role: "operator_evidence_index_packet",
        path: operatorEvidenceIndexPath,
      },
      {
        role: "production_operator_evidence_index_packet",
        path: productionOperatorEvidenceIndexPath,
      },
      {
        role: "production_evidence_requirements_json",
        path: productionEvidenceRequirementsPath,
      },
      {
        role: "production_evidence_collection_template_json",
        path: productionEvidenceCollectionTemplatePath,
      },
      {
        role: "production_evidence_collection_template_markdown",
        path: process.env
          .QRTRUST_REFERENCE_HANDOFF_PRODUCTION_EVIDENCE_COLLECTION_TEMPLATE_MD
          ?? process.env.QRTRUST_PRODUCTION_EVIDENCE_COLLECTION_TEMPLATE_MD
          ?? DEFAULT_PRODUCTION_EVIDENCE_COLLECTION_TEMPLATE_MARKDOWN,
      },
      {
        role: "production_evidence_gap_json_report",
        path: productionEvidenceGapPath,
      },
      {
        role: "production_evidence_gap_markdown_report",
        path: process.env.QRTRUST_REFERENCE_HANDOFF_PRODUCTION_EVIDENCE_GAP_MD
          ?? process.env.QRTRUST_PRODUCTION_EVIDENCE_GAP_MD
          ?? DEFAULT_PRODUCTION_EVIDENCE_GAP_MARKDOWN,
      },
      {
        role: "production_evidence_intake_json_report",
        path: process.env.QRTRUST_PRODUCTION_EVIDENCE_INTAKE_JSON
          ?? DEFAULT_PRODUCTION_EVIDENCE_INTAKE_JSON,
      },
    ],
  })

  yield* writeBundle(outputPath, `${JSON.stringify(bundle, null, 2)}\n`)
  yield* Console.log(
    JSON.stringify(
      {
        status: bundle.status,
        adoption_status: bundle.adoption.status,
        stage: bundle.adoption.stage_name,
        claim_mode: bundle.adoption.claim_mode,
        readiness: bundle.readiness.status,
        evidence_intake: bundle.production_evidence_intake.status,
        evidence_intake_blockers: bundle.production_evidence_intake.summary.blockers,
        files: bundle.files.length,
        output: outputPath,
      },
      null,
      2,
    ),
  )
})

interface ReferenceNetworkHandoffBundleConfig {
  readonly generatedAt: string
  readonly files: ReadonlyArray<HandoffFileSource>
}

const makeReferenceNetworkHandoffBundle = (
  config: ReferenceNetworkHandoffBundleConfig,
): ReferenceNetworkHandoffBundle => {
  const inputs = config.files.map((file) => ({ ...file, content: readFileSync(file.path) }))
  const files = inputs.map(fingerprintFile)
  assertRequiredRoles(files)
  const adoption = readAdoptionStageGate(requireSource(inputs, "adoption_stage_json_report"))
  const readiness = readDeploymentReadinessBundle(requireSource(inputs, "deployment_readiness_bundle"))
  assertCompatibleClaims(adoption, readiness)
  assertReadinessReportFingerprints(readiness, files)
  const intake = validateProductionEvidenceIntake(inputs)

  return {
    artifact_type: "reference_network_handoff_bundle",
    schema_version: "2026-11-20",
    generated_at: config.generatedAt,
    bundle_role: "reference_network_stage_and_readiness_handoff",
    status: handoffStatus(adoption, intake),
    adoption: {
      stage: adoption.stage,
      stage_name: adoption.stage_name,
      claim_mode: adoption.claim_mode,
      status: adoption.status,
      blocking_boundaries: adoption.blocking_boundaries,
      warning_boundaries: adoption.warning_boundaries,
    },
    readiness: readiness.report,
    production_evidence_intake: {
      status: intake.status,
      requirements_id: intake.requirements_id,
      operator_evidence_index_id: intake.operator_evidence_index_id,
      summary: intake.summary,
    },
    files,
    review_notes: makeReviewNotes(intake),
  }
}

const readAdoptionStageGate = (file: HandoffFileInput): ReferenceNetworkAdoptionStageGate => {
  const parsed = readJsonFile<unknown>(file)
  if (!isAdoptionStageGate(parsed)) {
    throw new Error(
      `Reference handoff expected an adoption-stage report JSON object at ${file.path}`,
    )
  }

  return parsed
}

const readDeploymentReadinessBundle = (
  file: HandoffFileInput,
): DeploymentReadinessBundle => {
  const parsed = readJsonFile<unknown>(file)
  if (!isDeploymentReadinessBundle(parsed)) {
    throw new Error(
      `Reference handoff expected a deployment-readiness bundle JSON object at ${file.path}`,
    )
  }

  return parsed
}

const isAdoptionStageGate = (
  value: unknown,
): value is ReferenceNetworkAdoptionStageGate =>
  isRecord(value)
  && value.artifact_type === "reference_network_adoption_stage_gate"
  && typeof value.stage === "number"
  && typeof value.stage_name === "string"
  && typeof value.claim_mode === "string"
  && typeof value.status === "string"
  && Array.isArray(value.blocking_boundaries)
  && Array.isArray(value.warning_boundaries)
  && Array.isArray(value.boundaries)

const isDeploymentReadinessBundle = (
  value: unknown,
): value is DeploymentReadinessBundle =>
  isRecord(value)
  && value.artifact_type === "deployment_readiness_bundle"
  && isRecord(value.report)
  && (value.report.mode === "reference" || value.report.mode === "production")
  && typeof value.report.status === "string"
  && Array.isArray(value.report.blocking_checks)
  && Array.isArray(value.report.warning_checks)
  && Array.isArray(value.files)

const assertCompatibleClaims = (
  adoption: ReferenceNetworkAdoptionStageGate,
  readiness: DeploymentReadinessBundle,
): void => {
  if (
    adoption.claim_mode === "production_candidate"
    && readiness.report.mode !== "production"
  ) {
    throw new Error(
      "Production-candidate adoption claims must be paired with a production-mode readiness bundle.",
    )
  }

  if (
    adoption.status === "ready_for_production_candidate"
    && readiness.report.status !== "ready_for_production_drill"
  ) {
    throw new Error(
      "Production-candidate handoff requires a readiness bundle that is ready_for_production_drill.",
    )
  }
}

const fingerprintFile = (file: HandoffFileInput): HandoffFile => ({
  role: file.role,
  path: normalizePath(relative(ROOT_DIR, file.path)),
  sha256: createHash("sha256").update(file.content).digest("hex"),
  bytes: file.content.byteLength,
})

const assertReadinessReportFingerprints = (
  bundle: DeploymentReadinessBundle,
  files: ReadonlyArray<HandoffFile>,
): void => {
  for (const format of ["json", "markdown"] as const) {
    const attached = files.find((file) => file.role === `deployment_readiness_${format}_report`)
    const expected = bundle.files.filter((file) => file.role === `readiness_${format}_report`)
    if (
      !attached || expected.length !== 1
      || attached.sha256 !== expected[0]?.sha256 || attached.bytes !== expected[0]?.bytes
    ) {
      throw new Error(`Reference handoff readiness ${format} report does not match the readiness bundle.`)
    }
  }
}

const validateProductionEvidenceIntake = (
  files: ReadonlyArray<HandoffFileInput>,
): ProductionEvidenceIntakeReport => {
  assertOperatorEvidenceIndex(readJsonFile<OperatorEvidenceIndex>(
    requireSource(files, "operator_evidence_index_packet"),
  ))
  const operatorEvidenceIndex = readJsonFile<OperatorEvidenceIndex>(
    requireSource(files, "production_operator_evidence_index_packet"),
  )
  assertOperatorEvidenceIndex(operatorEvidenceIndex)
  if (operatorEvidenceIndex.claim_mode !== "production_candidate") {
    throw new Error("Reference handoff production operator evidence index packet must use claim_mode production_candidate")
  }
  const report = readJsonFile<ProductionEvidenceIntakeReport>(
    requireSource(files, "production_evidence_intake_json_report"),
  )
  assertProductionEvidenceIntakeReportMatches(report, {
    generatedAt: report.generated_at,
    operatorEvidenceIndex,
    requirements: readJsonFile<ProductionEvidenceRequirements>(
      requireSource(files, "production_evidence_requirements_json"),
    ),
    collectionTemplate: readJsonFile<ProductionEvidenceCollectionTemplate>(
      requireSource(files, "production_evidence_collection_template_json"),
    ),
    gapReport: readJsonFile<ProductionEvidenceGapReport>(
      requireSource(files, "production_evidence_gap_json_report"),
    ),
  })
  return report
}

const requireSource = (
  files: ReadonlyArray<HandoffFileInput>,
  role: HandoffFileRole,
): HandoffFileInput => {
  const match = files.find((file) => file.role === role)
  if (!match) {
    throw new Error(`Reference handoff bundle is missing required role ${role}`)
  }

  return match
}

const readJsonFile = <T>(input: HandoffFileInput): T =>
  JSON.parse(input.content.toString("utf8")) as T

const assertRequiredRoles = (files: ReadonlyArray<HandoffFile>): void => {
  const roles = new Set(files.map((file) => file.role))
  const missingRoles = HANDOFF_FILE_ROLES.filter((role) => !roles.has(role))
  if (missingRoles.length > 0) {
    throw new Error(
      `Reference handoff bundle is missing required file roles: ${missingRoles.join(", ")}`,
    )
  }
}

const handoffStatus = (
  adoption: ReferenceNetworkAdoptionStageGate,
  intake: ProductionEvidenceIntakeReport,
): ReferenceNetworkHandoffBundle["status"] => {
  if (adoption.claim_mode === "reference_only") {
    return "reference_review"
  }
  return adoption.claim_mode === "production_candidate"
    && adoption.status === "ready_for_production_candidate"
    && intake.status === "accepted_for_review"
    ? "ready_for_production_evidence_review"
    : "blocked_for_production_evidence_review"
}

const makeReviewNotes = (
  intake: ProductionEvidenceIntakeReport,
): ReadonlyArray<string> => {
  const notes = [
    "The adoption-stage report and deployment-readiness bundle are separate claims and should be reviewed together.",
    "The handoff fingerprints public-safe reports and evidence indexes; operator-owned production evidence must remain outside the public repository.",
    "The production evidence collection template is a checklist for operators; placeholder refs are not proof.",
    "The production evidence gap report identifies missing operator-owned ops:// refs.",
  ]

  notes.push(intake.status === "blocked"
    ? "Resolve the intake blockers before submitting evidence for production review."
    : "Human release approval is required before production deployment.")

  return notes
}

const writeBundle = (path: string, content: string): Effect.Effect<void> =>
  Effect.sync(() => {
    mkdirSync(dirname(path), { recursive: true })
    writeFileSync(path, content)
  })

const normalizePath = (path: string): string => path.replaceAll("\\", "/")

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value)

Effect.runPromise(program).catch((error: unknown) => {
  console.error(error)
  process.exitCode = 1
})
