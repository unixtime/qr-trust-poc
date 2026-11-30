import { createHash } from "node:crypto"

import { Effect } from "effect"
import {
  AckPolicy,
  DeliverPolicy,
  NatsError,
  ReplayPolicy,
  type JsMsg,
  type NatsConnection,
} from "nats"
import type { Pool } from "pg"

import { decodeEventEnvelope } from "../contracts.js"
import { canonicalJsonStringify } from "../hash.js"
import {
  natsGovernanceConsumerFilterConfig,
  loadNatsSubscriberAuthorization,
  natsSubscriberMaterializationSubjectsForStream,
  natsSubscriberSubjectAllowed,
  type NatsSubscriberAuthorization,
} from "../services/nats-governance-subscriber.js"
import { connectNatsJs, retryMissingJetStream } from "../services/nats-js-publisher.js"
import { normalizeSubjectToken } from "../services/nats-propagation.js"
import { makePgPool } from "../services/postgres-driver.js"
import { loadRuntimeEvidenceDatabaseUrl, readRuntimeEvidenceSecret } from "../services/runtime-evidence-config.js"

const stream = "QRTRUST_SCANNER_AUDIT"
const eventType = "scanner.decision.recorded"
const shutdown = new AbortController()
process.once("SIGINT", () => shutdown.abort())
process.once("SIGTERM", () => shutdown.abort())

class AuditError extends Error {}

const ensureConsumer = async (
  connection: NatsConnection,
  durable: string,
  subjects: ReadonlyArray<string>,
): Promise<void> => {
  const manager = await connection.jetstreamManager()
  try {
    const { config } = await manager.consumers.info(stream, durable)
    const existing = config.filter_subjects ?? (config.filter_subject ? [config.filter_subject] : [])
    if (config.ack_policy !== AckPolicy.Explicit || config.deliver_policy !== DeliverPolicy.All ||
        config.deliver_subject || canonicalJsonStringify([...existing].sort()) !== canonicalJsonStringify([...subjects].sort())) {
      throw new AuditError("The audit durable has incompatible acknowledgement or filter settings.")
    }
  } catch (cause) {
    if (!(cause instanceof NatsError) || cause.api_error?.err_code !== 10014) {
      throw cause
    }
    await manager.consumers.add(stream, {
      durable_name: durable,
      ack_policy: AckPolicy.Explicit,
      deliver_policy: DeliverPolicy.All,
      replay_policy: ReplayPolicy.Instant,
      max_ack_pending: 1,
      ...natsGovernanceConsumerFilterConfig(subjects),
    })
  }
}

const persist = async (
  pool: Pool,
  message: JsMsg,
  authorization: NatsSubscriberAuthorization,
): Promise<{ event_id: string; inserted: boolean }> => {
  let body: unknown
  try {
    body = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(message.data))
  } catch {
    throw new AuditError("The audit delivery is not valid JSON.")
  }
  const input = body && typeof body === "object" && "envelope" in body ? body.envelope : undefined
  const decoded = await Effect.runPromise(Effect.either(decodeEventEnvelope(input)))
  if (decoded._tag === "Left") {
    throw new AuditError("The audit delivery has an invalid event envelope.")
  }
  const envelope = decoded.right
  const root = normalizeSubjectToken(envelope.root_program_id)
  if (envelope.type !== eventType || !root ||
      message.subject !== `qrtrust.${root}.${eventType}.v1` ||
      !natsSubscriberSubjectAllowed(authorization, message.subject) ||
      message.headers?.get("Nats-Msg-Id") !== envelope.event_id ||
      canonicalJsonStringify(body) !== canonicalJsonStringify({ envelope })) {
    throw new AuditError("The audit delivery is outside the authorized envelope or subject.")
  }

  const client = await pool.connect()
  const values = [envelope.event_id, JSON.stringify(envelope)]
  try {
    await client.query("begin isolation level read committed")
    await client.query("set local synchronous_commit = on")
    const write = await client.query(
      `insert into qr_trust.scanner_audit_receipts
        (event_id, envelope, payload_sha256, first_subject, first_stream_sequence)
        values ($1, $2::jsonb, $3, $4, $5)
        on conflict (event_id) do nothing`,
      [...values, createHash("sha256").update(message.data).digest("hex"), message.subject, message.seq],
    )
    const inserted = write.rowCount === 1
    if (!inserted) {
      const existing = await client.query<{ matches: boolean }>(
        "select envelope = $2::jsonb and first_subject = $3 as matches from qr_trust.scanner_audit_receipts where event_id = $1",
        [...values, message.subject],
      )
      if (existing.rows[0]?.matches !== true) {
        throw new AuditError("The audit event ID conflicts with the stored receipt.")
      }
    }
    await client.query("commit")
    return { event_id: envelope.event_id, inserted }
  } catch (cause) {
    await client.query("rollback")
    throw cause
  } finally {
    client.release()
  }
}

const main = async (): Promise<void> => {
  const subscriberId = process.env.QRTRUST_SCANNER_AUDIT_SUBSCRIBER_ID?.trim()
  const passwordFile = process.env.QRTRUST_NETWORK_NATS_PASSWORD_FILE?.trim()
  if (!subscriberId || !passwordFile) {
    throw new AuditError("Set the scanner audit subscriber ID and NATS password file.")
  }
  const rawMax = process.env.QRTRUST_SCANNER_AUDIT_MAX_MESSAGES
  const maxMessages = rawMax === undefined ? Infinity : Number(rawMax)
  if (rawMax !== undefined && (!Number.isSafeInteger(maxMessages) || maxMessages < 1)) {
    throw new AuditError("Scanner audit max messages must be a positive integer.")
  }

  const url = await loadRuntimeEvidenceDatabaseUrl()
  const password = await readRuntimeEvidenceSecret(passwordFile, "the NATS password")
  const pool = makePgPool({ connectionString: url, max: 1, connectionTimeoutMillis: 2_000, statement_timeout: 2_000 })
  try {
    const authorization = await Effect.runPromise(loadNatsSubscriberAuthorization(pool, subscriberId))
    const subjects = natsSubscriberMaterializationSubjectsForStream(authorization, stream)
    if (subjects.length === 0) {
      throw new AuditError("The scanner audit subscriber has no authorized subjects.")
    }
    const connection = await Effect.runPromise(connectNatsJs({
      servers: process.env.QRTRUST_NETWORK_NATS_URL ?? "nats://127.0.0.1:4222",
      user: process.env.QRTRUST_NETWORK_NATS_USER ?? "qrtrust_scanner_audit_subscriber",
      pass: password,
      timeout_ms: 2_000,
    }))
    try {
      await retryMissingJetStream(
        () => ensureConsumer(connection, authorization.durable_name, subjects),
        shutdown.signal,
      )
      const consumer = await connection.jetstream().consumers.get(stream, authorization.durable_name)
      let processed = 0
      while (processed < maxMessages && !shutdown.signal.aborted) {
        const message = await consumer.next({ expires: 2_000 })
        if (!message) {
          continue
        }
        const outcome = await persist(pool, message, authorization)
        if (!await message.ackAck({ timeout: 2_000 })) {
          throw new AuditError("The audit receipt was committed but JetStream did not confirm acknowledgement.")
        }
        processed += 1
        console.log(JSON.stringify({ ...outcome, sequence: message.seq, redelivered: message.redelivered, ack_confirmed: true }))
      }
    } finally {
      await connection.close()
    }
  } finally {
    await pool.end()
  }
}

main().catch((cause: unknown) => {
  console.error(cause instanceof AuditError ? cause.message : "Scanner audit worker failed.")
  process.exitCode = 1
})
