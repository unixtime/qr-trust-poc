import { Effect } from "effect"

import type { PostgresQueryClientShape } from "./postgres-driver.js"
import type {
  RuntimeSafetyInput,
  RuntimeSafetyProviderShape,
  RuntimeSafetyVerdict,
} from "./runtime-safety.js"

const observedVerdicts = {
  clear: {
    reason: "runtime_clear",
    message: "Current runtime evidence reported no destination risk.",
  },
  risky: {
    reason: "runtime_destination_risky",
    message: "Current runtime evidence reported elevated destination risk.",
  },
  blocked: {
    reason: "runtime_destination_blocked",
    message: "Current runtime evidence blocks this destination.",
  },
} as const

export const makePostgresRuntimeSafetyProvider = (
  client: PostgresQueryClientShape,
  providerId?: string,
): RuntimeSafetyProviderShape => ({
  inspect: (input) =>
    Effect.gen(function* () {
      const unavailable = unavailableVerdict(input, providerId)
      if (!providerId || !input.governance) {
        return unavailable
      }

      const result = yield* Effect.tryPromise(() => client.query(
        `
select
  o.verdict,
  o.risk_score,
  (
    o.final_url = $4
    and o.provider_response_status = 'usable'
    and o.provider_checked_at <= o.observed_at
    and o.expires_at > $6::timestamptz
    and o.provider_checked_at + make_interval(secs => p.verdict_ttl_seconds) > $6::timestamptz
  ) as usable
from qr_trust.runtime_observations o
join qr_trust.runtime_safety_providers p on p.provider_id = o.provider_id
where o.provider_id = $1 and p.status = 'active'
  and o.destination_host = $2 and o.destination_url = $3
  and o.scanner_scope = $5::jsonb
  and o.observed_at <= $6::timestamptz
order by
  o.observed_at desc,
  case o.verdict when 'blocked' then 0 when 'risky' then 1 when 'clear' then 3 else 2 end,
  usable asc nulls first,
  o.risk_score desc
limit 1
`.trim(),
        [
          providerId,
          input.destinationUrl.hostname.toLowerCase(),
          input.destinationUrl.href,
          unavailable.effective_url,
          JSON.stringify(input.governance),
          unavailable.observed_at,
        ],
      )).pipe(Effect.option)

      const evidence = result._tag === "Some" ? result.value.rows[0] : undefined
      const status = evidence?.verdict
      if (
        evidence?.usable !== true ||
        (status !== "clear" && status !== "risky" && status !== "blocked") ||
        typeof evidence.risk_score !== "number"
      ) {
        return unavailable
      }

      return {
        ...unavailable,
        status,
        risk_score_delta: evidence.risk_score,
        reason_codes: [observedVerdicts[status].reason],
        message: observedVerdicts[status].message,
      }
    }),
})

const unavailableVerdict = (
  input: RuntimeSafetyInput,
  providerId?: string,
): RuntimeSafetyVerdict => ({
  status: "unavailable",
  provider: providerId ?? "unconfigured",
  observed_at: input.observedAt.toISOString(),
  effective_url: input.finalUrl ?? input.destinationUrl.href,
  risk_score_delta: 30,
  reason_codes: ["runtime_provider_unavailable"],
  message: "Current runtime safety evidence is unavailable for this destination.",
})
