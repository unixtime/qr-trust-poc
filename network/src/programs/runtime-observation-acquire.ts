import { parseArgs } from "node:util"

import { Effect } from "effect"

import {
  canonicalJsonStringify,
  decodeRuntimeSafetyObservation,
  hashJson,
  makePgPool,
  makeRuntimeSafetyObservation,
  type GovernanceProjection,
  type RuntimeSafetyObservation,
} from "../index.js"
import {
  loadRuntimeEvidenceDatabaseUrl,
  readRuntimeEvidenceSecret,
} from "../services/runtime-evidence-config.js"
import type { RuntimeSafetyStatus } from "../services/runtime-safety.js"

const MAX_RESPONSE_BYTES = 8_192
const REQUEST_TIMEOUT_MS = 3_000
const WEB_RISK_ENDPOINT = "https://webrisk.googleapis.com/v1/uris:search"
const WEB_RISK_THREAT_TYPES = ["MALWARE", "SOCIAL_ENGINEERING", "UNWANTED_SOFTWARE"]
type ResponseStatus = RuntimeSafetyObservation["provider"]["response_status"]
type ProviderProtocol = "registered-json" | "google-web-risk-v1"

class AcquisitionError extends Error {}

interface ProviderEvidence {
  readonly verdict: RuntimeSafetyStatus
  readonly responseStatus: ResponseStatus
  readonly checkedAt: Date
  readonly riskScore: number
  readonly ttlSeconds: number
  readonly webRiskMatch?: boolean
}

const main = async () => {
  const { values } = parseArgs({
    options: {
      "root-program-id": { type: "string" },
      "delegated-authority-id": { type: "string" },
      "issuer-id": { type: "string" },
      "destination-policy-id": { type: "string" },
      "destination-id": { type: "string" },
      "expected-destination-url": { type: "string" },
      preflight: { type: "boolean" },
    },
    allowPositionals: false,
  })
  const scope: GovernanceProjection = {
    root_program_id: required(values["root-program-id"], "--root-program-id"),
    delegated_authority_id: required(values["delegated-authority-id"], "--delegated-authority-id"),
    issuer_id: required(values["issuer-id"], "--issuer-id"),
    destination_policy_id: required(values["destination-policy-id"], "--destination-policy-id"),
  }
  const destinationId = required(values["destination-id"], "--destination-id")
  const providerId = required(process.env.QRTRUST_RUNTIME_PROVIDER_ID, "QRTRUST_RUNTIME_PROVIDER_ID")
  const endpoint = httpsUrl(
    required(process.env.QRTRUST_RUNTIME_PROVIDER_ENDPOINT, "QRTRUST_RUNTIME_PROVIDER_ENDPOINT"),
    "configured provider endpoint",
  )
  const protocol = process.env.QRTRUST_RUNTIME_PROVIDER_PROTOCOL || "registered-json"
  if (protocol !== "registered-json" && protocol !== "google-web-risk-v1") {
    throw new AcquisitionError("Unsupported runtime provider protocol.")
  }
  if (protocol === "google-web-risk-v1" && endpoint.href !== WEB_RISK_ENDPOINT) {
    throw new AcquisitionError("Google Web Risk requires the HTTPS uris.search endpoint.")
  }
  const destinationPin = values["expected-destination-url"]
  if (protocol === "google-web-risk-v1" && !values.preflight && !destinationPin) {
    throw new AcquisitionError("Google Web Risk collection requires --expected-destination-url.")
  }
  const tokenPath = required(process.env.QRTRUST_RUNTIME_PROVIDER_TOKEN_FILE, "QRTRUST_RUNTIME_PROVIDER_TOKEN_FILE")
  const pool = makePgPool({
    connectionString: await loadRuntimeEvidenceDatabaseUrl().catch((error: Error) => {
      throw new AcquisitionError(error.message)
    }),
    max: 1,
    connectionTimeoutMillis: 2_000,
    statement_timeout: 2_000,
  })
  const targetArgs = [
    scope.root_program_id,
    scope.delegated_authority_id,
    scope.issuer_id,
    scope.destination_policy_id,
    providerId,
    destinationId,
  ]

  try {
    const result = await pool.query(
      "select * from qr_trust.runtime_collector_target($1,$2,$3,$4,$5,$6)",
      targetArgs,
    )
    const target = result.rows[0]
    if (
      result.rows.length !== 1 || typeof target.url !== "string" ||
      typeof target.policy_url !== "string" || typeof target.destination_host !== "string" ||
      typeof target.base_url !== "string" || typeof target.verdict_ttl_seconds !== "number" ||
      target.verdict_ttl_seconds < 1
    ) {
      throw new AcquisitionError("No unique active collector assignment matched.")
    }
    if (httpsUrl(target.base_url, "registered provider endpoint").href !== endpoint.href) {
      throw new AcquisitionError("Configured provider endpoint differs from registration.")
    }
    const destinationUrl = httpsUrl(target.url, "policy destination")
    if (
      httpsUrl(target.policy_url, "registered policy destination").href !== destinationUrl.href ||
      destinationUrl.hostname !== target.destination_host ||
      target.url !== destinationUrl.href
    ) {
      throw new AcquisitionError("Collector destination differs from the approved policy URL.")
    }
    // This adapter sends the static public policy URL. Query-bearing payment
    // links need a provider contract that can handle their sensitive fields.
    if (destinationUrl.search || endpoint.search) {
      throw new AcquisitionError("Provider endpoint and public policy destination must omit query parameters.")
    }
    if (destinationPin !== undefined && destinationPin !== destinationUrl.href) {
      throw new AcquisitionError("Approved URL differs from the registered destination.")
    }
    const token = await readRuntimeEvidenceSecret(tokenPath, "the provider token")
      .catch((error: Error) => { throw new AcquisitionError(error.message) })
    if (!token || /[^\x21-\x7e]/.test(token)) {
      throw new AcquisitionError("Provider token is empty or contains invalid characters.")
    }
    if (values.preflight) {
      console.log(JSON.stringify({
        status: "preflight_passed",
        scope,
        destination_id: destinationId,
        destination_url: destinationUrl.href,
        provider_id: providerId,
        provider_protocol: protocol,
        provider_endpoint: endpoint.href,
        provider_ttl_seconds: target.verdict_ttl_seconds,
        destination_pin_matched: destinationPin === undefined ? null : true,
        credential_file_validated: true,
        provider_contacted: false,
      }))
      return
    }
    const evidence = await acquire(protocol, endpoint, destinationUrl, token, target.verdict_ttl_seconds)
    const observedAt = evidence.checkedAt
    const reason = `runtime_provider_${evidence.responseStatus === "usable"
      ? evidence.verdict
      : evidence.responseStatus}`
    const observation = makeRuntimeSafetyObservation({
      observation_id: `runtime_observation_${hashJson({
        providerId, scope, destination: destinationUrl.href, observedAt: observedAt.toISOString(),
        verdict: evidence.verdict, responseStatus: evidence.responseStatus,
        ttlSeconds: evidence.ttlSeconds, riskScore: evidence.riskScore,
      })}`,
      runtime_input: { destinationUrl, finalUrl: destinationUrl.href, observedAt },
      verdict: {
        status: evidence.verdict,
        provider: providerId,
        observed_at: observedAt.toISOString(),
        effective_url: destinationUrl.href,
        risk_score_delta: evidence.riskScore,
        reason_codes: [reason],
        message: "Registered provider returned scoped runtime evidence.",
      },
      provider_kind: "reputation_provider",
      provider_version: "http-1",
      response_status: evidence.responseStatus,
      ttl_seconds: evidence.ttlSeconds,
      governance: scope,
    })
    const validated = await Effect.runPromise(decodeRuntimeSafetyObservation(observation))
    const published = await pool.query(
      "select qr_trust.publish_runtime_collector_observation($1,$2,$3,$4,$5,$6,$7,$8) as event_id",
      [...targetArgs, target.base_url, canonicalJsonStringify(validated)],
    )
    const eventId = published.rows[0]?.event_id
    if (typeof eventId !== "string") {
      throw new AcquisitionError("Runtime collector did not receive a publication receipt.")
    }
    console.log(JSON.stringify({
      provider_id: providerId,
      verdict: evidence.verdict,
      response_status: evidence.responseStatus,
      event_id: eventId,
      observation_id: validated.observation_id,
      artifact_hash: `sha256:${hashJson(validated)}`,
      observed_at: validated.observed_at,
      expires_at: validated.expires_at,
      ...(protocol === "google-web-risk-v1" ? {
        provider_protocol: protocol,
        web_risk_match: evidence.webRiskMatch ?? null,
      } : {}),
    }))
  } finally {
    await pool.end()
  }
}

const acquire = async (
  protocol: ProviderProtocol,
  endpoint: URL,
  destination: URL,
  token: string,
  registeredTtl: number,
): Promise<ProviderEvidence> => {
  const signal = AbortSignal.timeout(REQUEST_TIMEOUT_MS)
  const url = new URL(endpoint)
  if (protocol === "google-web-risk-v1") {
    url.searchParams.set("uri", destination.href)
    for (const threatType of WEB_RISK_THREAT_TYPES) {
      url.searchParams.append("threatTypes", threatType)
    }
  }
  const request: RequestInit = protocol === "google-web-risk-v1"
    ? { method: "GET", headers: { "x-goog-api-key": token } }
    : {
        method: "POST",
        headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
        body: JSON.stringify({ destination_url: destination.href }),
      }
  try {
    const response = await fetch(url, {
      ...request,
      redirect: "manual",
      signal,
    })
    if (!response.ok) {
      await response.body?.cancel()
      return unavailable(
        response.status === 401 || response.status === 403 ? "auth_failed" : "unavailable",
      )
    }
    const mediaType = response.headers.get("content-type")?.split(";")[0]?.trim().toLowerCase()
    if (mediaType !== "application/json") {
      await response.body?.cancel()
      return unavailable("malformed")
    }
    const body = await boundedResponse(response)
    const evidence = protocol === "google-web-risk-v1"
      ? parseWebRiskEvidence(body, registeredTtl)
      : parseEvidence(body, destination, registeredTtl)
    return evidence ?? unavailable("malformed")
  } catch {
    return unavailable(signal.aborted ? "timeout" : "unavailable")
  }
}

const boundedResponse = async (response: Response): Promise<unknown> => {
  const chunks: Uint8Array[] = []
  let bytes = 0
  const reader = response.body?.getReader()
  if (!reader) return undefined
  try {
    for (;;) {
      const part = await reader.read()
      if (part.done) break
      bytes += part.value.byteLength
      if (bytes > MAX_RESPONSE_BYTES) {
        await reader.cancel()
        return undefined
      }
      chunks.push(part.value)
    }
    try {
      return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(Buffer.concat(chunks)))
    } catch {
      return undefined
    }
  } finally {
    reader.releaseLock()
  }
}

const parseEvidence = (
  value: unknown,
  destination: URL,
  registeredTtl: number,
): ProviderEvidence | undefined => {
  if (!value || typeof value !== "object" || Array.isArray(value)) return undefined
  const body = value as Record<string, unknown>
  const verdict = body.verdict
  const score = body.risk_score
  const ttl = body.ttl_seconds
  if (
    (verdict !== "clear" && verdict !== "risky" && verdict !== "blocked" && verdict !== "unavailable") ||
    body.destination_url !== destination.href ||
    typeof score !== "number" || !Number.isInteger(score) || score < 0 || score > 100 ||
    typeof ttl !== "number" || !Number.isSafeInteger(ttl) || ttl < 1 ||
    typeof body.checked_at !== "string" || !body.checked_at.endsWith("Z")
  ) return undefined

  const checkedAt = new Date(body.checked_at)
  const ttlSeconds = Math.min(ttl, registeredTtl)
  const now = Date.now()
  if (!Number.isFinite(checkedAt.getTime()) || checkedAt.getTime() > now ||
      checkedAt.getTime() + ttlSeconds * 1_000 <= now) return undefined
  return {
    verdict,
    responseStatus: verdict === "unavailable" ? "unavailable" : "usable",
    checkedAt,
    riskScore: score,
    ttlSeconds,
  }
}

const parseWebRiskEvidence = (
  value: unknown,
  registeredTtl: number,
): ProviderEvidence | undefined => {
  if (!value || typeof value !== "object" || Array.isArray(value)) return undefined
  if (Object.keys(value).length === 0) {
    return { ...unavailable("no_match"), webRiskMatch: false }
  }
  const { threat } = value as Record<string, unknown>
  if (!threat || typeof threat !== "object" || Array.isArray(threat)) return undefined
  const { threatTypes, expireTime } = threat as Record<string, unknown>
  if (
    !Array.isArray(threatTypes) || threatTypes.length === 0 ||
    !threatTypes.every((type: unknown) => typeof type === "string" && WEB_RISK_THREAT_TYPES.includes(type)) ||
    typeof expireTime !== "string" || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?Z$/.test(expireTime)
  ) return undefined

  const expiresAt = new Date(expireTime)
  if (!Number.isFinite(expiresAt.getTime()) ||
      expiresAt.toISOString().slice(0, 19) !== expireTime.slice(0, 19)) return undefined
  const checkedAt = new Date()
  const ttlSeconds = Math.min(registeredTtl, Math.floor((expiresAt.getTime() - checkedAt.getTime()) / 1_000))
  if (ttlSeconds < 1) return undefined
  return {
    verdict: "blocked",
    responseStatus: "usable",
    checkedAt,
    riskScore: 100,
    ttlSeconds,
    webRiskMatch: true,
  }
}

const unavailable = (responseStatus: ResponseStatus): ProviderEvidence => ({
  verdict: "unavailable",
  responseStatus,
  checkedAt: new Date(),
  riskScore: 30,
  ttlSeconds: 1,
})

const httpsUrl = (value: string, field: string): URL => {
  const url = URL.parse(value)
  if (!url || url.protocol !== "https:" || url.username || url.password || url.hash) {
    throw new AcquisitionError(`Invalid HTTPS ${field}.`)
  }
  return url
}

const required = (value: string | undefined, name: string): string => {
  if (!value?.trim()) throw new AcquisitionError(`Set ${name}.`)
  return value.trim()
}

main().catch((error: unknown) => {
  console.error(error instanceof AcquisitionError ? error.message : "Runtime evidence acquisition failed.")
  process.exitCode = 1
})
