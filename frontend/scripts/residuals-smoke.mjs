// Residual lattice invariants (spec §4, §7): family order, tier ranking, deciding family, tone.
// Run with: node --experimental-strip-types scripts/residuals-smoke.mjs
import assert from "node:assert/strict"
import { en } from "../src/i18n/catalog/en.ts"
import { es } from "../src/i18n/catalog/es.ts"
import { scannerHoldMs, scannerOpenTarget } from "../src/routes/lab/scanner-open-policy.ts"
import {
  decidingFamily,
  residualFamilyOrder,
  residualTierRank,
  residualTone,
  tierRank,
} from "../src/routes/lab/residuals.ts"

assert.deepEqual(residualFamilyOrder, [
  "issuer_chain",
  "destination_policy",
  "redirect_flow",
  "runtime_safety",
  "freshness",
  "artifact_integrity",
])

assert.equal(residualTierRank.pass, 0)
assert.equal(residualTierRank["not-applicable"], 0)
assert.equal(residualTierRank.stale, 2)
assert.equal(residualTierRank.warn, 3)
assert.equal(residualTierRank.fail, 4)
assert.equal(residualTierRank.block, 5)
assert.equal(tierRank("never-seen-tier"), 4)

const entry = (tier, cause = null) => ({ tier, cause })
const allPass = {
  issuer_chain: entry("pass"),
  destination_policy: entry("pass"),
  redirect_flow: entry("not-applicable"),
  runtime_safety: entry("not-checked"),
  freshness: entry("pass"),
  artifact_integrity: entry("pass"),
}
assert.equal(decidingFamily(allPass), "runtime_safety"); // not-checked ranks 1 — it IS a residual
assert.equal(decidingFamily({ ...allPass, runtime_safety: entry("pass") }), null)
assert.equal(decidingFamily({ ...allPass, freshness: entry("block", "object-expired") }), "freshness")
assert.equal(
  decidingFamily({ ...allPass, issuer_chain: entry("revoked-issuer"), freshness: entry("block") }),
  "issuer_chain",
); // tie at rank 5 → first in family order

assert.equal(residualTone("pass"), "green")
assert.equal(residualTone("not-applicable"), "muted")
assert.equal(residualTone("not-checked"), "amber")
assert.equal(residualTone("warn"), "amber")
assert.equal(residualTone("fail"), "red")
assert.equal(residualTone("block"), "red")

const signed = {
  decision_state: "verified_issuer",
  open_allowed: true,
  destination: { display_url: "https://example.test/preview" },
  contract: {
    decision_color: "green",
    destination: { final_url: "https://example.test/approved" },
    hold_to_open: { required: false, duration_ms: 0 },
  },
  scanner_ux: null,
}
assert.equal(scannerOpenTarget(signed), "https://example.test/approved")
assert.equal(scannerOpenTarget({ ...signed, open_allowed: false }, 1000), null)

const caution = {
  ...signed,
  decision_state: "verified_issuer_destination_risky",
  scanner_ux: { risk_level: "amber", hold_required: false, hold_ms: 0 },
  contract: { ...signed.contract, decision_color: "orange", hold_to_open: { required: true, duration_ms: 950 } },
}
assert.equal(scannerHoldMs(caution), 950)
assert.equal(scannerOpenTarget(caution), null)
assert.equal(scannerOpenTarget(caution, 949), null)
assert.equal(scannerOpenTarget(caution, 950), "https://example.test/approved")
assert.equal(scannerOpenTarget(caution, Number.NaN), null)
for (const refused of [
  { ...caution, open_allowed: false },
  { ...caution, decision_state: "blocked" },
  { ...caution, decision_state: "profile_revoked" },
  { ...caution, decision_state: "unknown" },
  { ...caution, contract: { ...caution.contract, decision_color: "red" } },
  { ...caution, scanner_ux: { ...caution.scanner_ux, risk_level: "red" } },
]) {
  assert.equal(scannerHoldMs(refused), 0)
  assert.equal(scannerOpenTarget(refused), null)
  assert.equal(scannerOpenTarget(refused, 950), null)
}
assert.equal(scannerOpenTarget({ ...signed, contract: null, destination: { display_url: "/preview" } }), null)

// Source pins: the verdict step must actually render the residual surface, and
// must carry none of the vocabulary the papers never declared.
import { readFileSync } from "node:fs"
const verdictSource = readFileSync(new URL("../src/routes/lab/steps/VerdictStep.tsx", import.meta.url), "utf8")
for (const id of ["verdict-model-decision", "verdict-residuals", "residual-${family}"]) {
  assert.ok(verdictSource.includes(id), `VerdictStep must render data-testid ${id}`)
}
assert.equal(/usagePolicy|usage_policy|nonce/.test(verdictSource), false, "VerdictStep still mentions usage policy or nonce")
const enCatalog = readFileSync(new URL("../src/i18n/catalog/en.ts", import.meta.url), "utf8")
const scannerSchema = JSON.parse(
  readFileSync(
    new URL("../../docs/public/network-contracts/scanner-decision.schema.json", import.meta.url),
    "utf8",
  ),
)
const protocolCauses = scannerSchema.$defs.residual_cause.enum
for (const family of ["issuer_chain", "destination_policy", "redirect_flow", "runtime_safety", "freshness", "artifact_integrity"]) {
  assert.ok(enCatalog.includes(`"lab.residual.family.${family}"`), `missing family label ${family}`)
  assert.ok(enCatalog.includes(`"lab.residual.question.${family}"`), `missing family question ${family}`)
}
for (const tier of ["pass", "not-applicable", "not-checked", "unknown", "unavailable", "stale", "warn", "fail", "unaccepted-issuer", "invalid-managed-claim", "revoked-issuer", "block"]) {
  assert.ok(enCatalog.includes(`"lab.residual.tier.${tier}"`), `missing tier label ${tier}`)
}
for (const cause of protocolCauses) {
  assert.ok(enCatalog.includes(`"lab.residual.cause.${cause}"`), `missing cause label ${cause}`)
}

// The verdict step's known-cause set is what decides between catalogue copy and a
// raw <code> fallback. Every protocol cause must be in it, or the UI shows the slug.
for (const cause of protocolCauses) {
  assert.ok(verdictSource.includes(`"${cause}"`), `VerdictStep knownCauses is missing ${cause}`)
}

// GitLab #7: the five cycle-3 labels use the same period-free style as their
// neighbors. Two slugs were subsequently canonicalized; pin their live names.
const spanishOverrides = JSON.parse(readFileSync(
  new URL("../src/i18n/catalog/es.overrides.json", import.meta.url), "utf8",
))
for (const cause of ["key-suspended", "trust-state-unavailable", "resolution-unavailable", "normalization-failure", "policy-invalid"]) {
  const key = `lab.residual.cause.${cause}`
  for (const [locale, catalog] of [["en", en], ["es", es]]) {
    assert.equal(typeof catalog[key], "string", `${locale}: missing ${key}`)
    assert.ok(catalog[key].trim().length > 0, `${locale}: empty ${key}`)
    assert.equal(catalog[key].trimEnd().endsWith("."), false, `${locale}: ${key} must not end with a period`)
  }
  assert.equal(spanishOverrides[key], es[key], `${key}: Spanish override must match the reviewed catalog`)
}

console.log("residuals smoke: ok")
