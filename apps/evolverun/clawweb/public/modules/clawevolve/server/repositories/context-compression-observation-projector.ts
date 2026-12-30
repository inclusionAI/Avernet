import { createHash } from "node:crypto";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { canonicalJson } from "../services/evolution/contracts.js";
import type { WorkflowRunEvidenceInput } from "./workflow-evolution-repository.js";
import { normalizeCompressionSteps } from "@avernet/clawweb-shared/server/compression-steps";

type RecordValue = Record<string, unknown>;
type Projection = {
  phase: string;
  algorithmId: string;
  algorithmVersion: string | null;
  schemaVersion: string;
  status: string;
  inputTokens: number | null;
  outputTokens: number | null;
  savedTokens: number | null;
  compressionRatio: number | null;
  durationMs: number | null;
  inputMessages: number | null;
  outputMessages: number | null;
  effectiveInPrompt: boolean | null;
  wasCompressed: boolean | null;
  fallback: boolean | null;
  fallbackReason: string | null;
  skipReason: string | null;
  stepsApplied: string[];
  metadata: RecordValue;
};

function record(value: unknown): RecordValue | null {
  return value && typeof value === "object" && !Array.isArray(value) ? value as RecordValue : null;
}

function number(value: unknown): number | null {
  const parsed = typeof value === "number" ? value : typeof value === "string" && value.trim() ? Number(value) : NaN;
  return Number.isFinite(parsed) && parsed >= 0 && parsed <= Number.MAX_SAFE_INTEGER ? parsed : null;
}

function integer(value: unknown, max = Number.MAX_SAFE_INTEGER): number | null {
  const result = number(value);
  return result == null || result > max ? null : Math.floor(result);
}

function decimal(value: unknown, max: number): number | null {
  const result = number(value);
  return result == null || result > max ? null : result;
}

function bool(value: unknown): boolean | null {
  if (typeof value === "boolean") return value;
  if (typeof value === "number" && Number.isFinite(value)) return value !== 0;
  return null;
}

function text(value: unknown, max = 255): string | null {
  if (typeof value !== "string") return null;
  const result = value.trim();
  return result && result.length <= max && !/[\u0000-\u001f\u007f]/u.test(result) ? result : null;
}

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter((item): item is string => typeof item === "string")
    .map(item => item.trim())
    .filter(item => item.length > 0 && item.length <= 80 && !/[\r\n]/u.test(item))
    .slice(0, 50);
}

function get(source: RecordValue | null, ...keys: string[]): unknown {
  for (const key of keys) if (source?.[key] !== undefined && source[key] !== null) return source[key];
  return undefined;
}

function statusOf(source: RecordValue, fallback = "observed"): string {
  const value = text(get(source, "status", "action"), 32);
  if (value === "compressed" || value === "skipped" || value === "fallback" || value === "failed" || value === "error" || value === "observed") return value;
  if (bool(get(source, "fallback", "isFallback")) === true) return "fallback";
  if (bool(get(source, "wasCompressed", "compressed")) === true) return "compressed";

  // ClawMind's session summary is an aggregate counter, not a compression
  // result. Only treat it as compressed when every recorded phase completed
  // compression; a mixed/skipped session must not imply token savings.
  const phaseCount = integer(get(source, "phaseCount", "phase_count"));
  const compressedCount = integer(get(source, "compressedCount", "compressed_count"));
  const skippedCount = integer(get(source, "skippedCount", "skipped_count")) ?? 0;
  const errorCount = integer(get(source, "errorCount", "error_count")) ?? 0;
  if (phaseCount != null && compressedCount != null && phaseCount > 0) {
    if (compressedCount === phaseCount && skippedCount === 0 && errorCount === 0) return "compressed";
    if (skippedCount > 0 && compressedCount === 0 && errorCount === 0) return "skipped";
  }
  return fallback;
}

function algorithmOf(source: RecordValue, fallback: RecordValue | null): { id: string; version: string | null; steps: string[] } {
  const steps = stringList(get(source, "stepsApplied", "steps_applied", "rulesApplied", "rules_applied"));
  const fallbackSteps = stringList(get(fallback, "stepsApplied", "steps_applied", "rulesApplied", "rules_applied"));
  const algorithm = text(get(source, "algorithmId", "algorithm_id", "algorithm", "strategy"), 96)
    ?? text(get(fallback, "algorithmId", "algorithm_id", "algorithm", "strategy"), 96)
    ?? text(`pipeline:${(steps.length ? steps : fallbackSteps).join("+")}`, 96);
  const id = !algorithm || algorithm === "pipeline:" ? "clawmind:unknown" : algorithm;
  const version = text(get(source, "algorithmVersion", "algorithm_version"), 64)
    ?? text(get(fallback, "algorithmVersion", "algorithm_version"), 64);
  return { id, version, steps: steps.length > 0 ? steps : fallbackSteps };
}

function phaseProjection(source: RecordValue, fallback: RecordValue | null, phase: string, metadata: RecordValue): Projection {
  const algorithm = algorithmOf(source, fallback);
  const inputTokens = integer(get(source, "inputTokens", "input_tokens", "tokensBefore", "tokens_before"))
    ?? integer(get(fallback, "inputTokens", "input_tokens", "tokensBefore", "tokens_before"));
  const outputTokens = integer(get(source, "outputTokens", "output_tokens", "tokensAfter", "tokens_after"))
    ?? integer(get(fallback, "outputTokens", "output_tokens", "tokensAfter", "tokens_after"));
  const fallbackReason = text(get(source, "fallbackReason", "fallback_reason"), 255);
  const skipReason = text(get(source, "skipReason", "skip_reason", "reason"), 255);
  const status = statusOf(source);
  const explicitSavedTokens = integer(get(source, "savedTokens", "saved_tokens", "tokensSaved", "tokens_saved"));
  const explicitCompressionRatio = decimal(get(source, "compressionRatio", "compression_ratio", "ratio"), 9999.99999999);
  // Never infer savings from an aggregate that includes skipped/error phases.
  // Explicit producer metrics remain valid; only the derived fallback is gated.
  const canDeriveCompression = status === "compressed" || status === "fallback";
  const savedTokens = explicitSavedTokens
    ?? (canDeriveCompression && inputTokens != null && outputTokens != null ? Math.max(inputTokens - outputTokens, 0) : null);
  const compressionRatio = explicitCompressionRatio
    ?? (canDeriveCompression && inputTokens != null && inputTokens > 0 && outputTokens != null ? outputTokens / inputTokens : null);
  const fallbackFlag = bool(get(source, "fallback", "isFallback")) ?? (fallbackReason != null ? true : null);
  return {
    phase: text(phase, 64) ?? "unknown",
    algorithmId: algorithm.id,
    algorithmVersion: algorithm.version,
    schemaVersion: text(get(source, "schemaVersion", "schema_version"), 64)
      ?? text(get(fallback, "schemaVersion", "schema_version"), 64)
      ?? "context-compression/v1",
    status,
    inputTokens,
    outputTokens,
    savedTokens,
    compressionRatio,
    durationMs: decimal(get(source, "durationMs", "duration_ms", "elapsedMs", "elapsed_ms"), 99_999_999_999.999),
    inputMessages: integer(get(source, "inputMessages", "input_messages", "messagesBefore", "messages_before"), 2_147_483_647),
    outputMessages: integer(get(source, "outputMessages", "output_messages", "messagesAfter", "messages_after"), 2_147_483_647),
    effectiveInPrompt: bool(get(source, "effectiveInPrompt", "effective_in_prompt", "effective", "applied")),
    wasCompressed: bool(get(source, "wasCompressed", "was_compressed", "compressed", "compressionApplied", "compression_applied")),
    fallback: fallbackFlag,
    fallbackReason,
    skipReason,
    stepsApplied: algorithm.steps,
    metadata,
  };
}

function phaseEntries(compression: RecordValue, fallback: RecordValue | null): Array<{ source: RecordValue; phase: string; metadata: RecordValue }> {
  const entries: Array<{ source: RecordValue; phase: string; metadata: RecordValue }> = [];
  const structured = record(compression.structuredContext);
  const structuredStats = record(structured?.stats);
  const stats = structuredStats ?? record(compression.stats);
  if (stats) {
    const steps = structuredStats ? normalizeCompressionSteps(structuredStats.steps) : [];
    entries.push({
      source: stats,
      phase: "structured-context",
      metadata: {
        source: "structuredContext.stats",
        ...(steps.length > 0 ? { steps } : {}),
      },
    });
  }
  const session = record(compression.session) ?? record(structured?.session);
  const summary = record(session?.summary);
  if (summary && (integer(summary.phaseCount) ?? 0) > 0) {
    entries.push({ source: summary, phase: "session-summary", metadata: { source: "session.summary" } });
  }
  const phases = session?.phases;
  if (Array.isArray(phases)) {
    phases.slice(0, 100).forEach((value, index) => {
      const source = record(value);
      if (!source) return;
      entries.push({
        source,
        phase: text(get(source, "phase", "name", "stage"), 64) ?? `session-phase-${index + 1}`,
        metadata: {
          source: "session.phase",
          kind: text(get(source, "kind"), 32) ?? "phase",
          ...(text(get(source, "hook"), 80) ? { hook: text(get(source, "hook"), 80) } : {}),
          ...(text(get(source, "action"), 80) ? { action: text(get(source, "action"), 80) } : {}),
        },
      });
    });
  }
  if (entries.length === 0 && fallback && get(fallback, "inputTokens", "input_tokens", "outputTokens", "output_tokens", "algorithmId", "algorithm_id", "status") !== undefined) {
    entries.push({ source: fallback, phase: text(get(fallback, "phase", "stage"), 64) ?? "compression", metadata: { source: "event" } });
  }
  return entries;
}

function observationId(eventId: string, index: number, projection: Projection): string {
  return createHash("sha256")
    .update(`${eventId}:${index}:${projection.phase}:${projection.algorithmId}:${projection.algorithmVersion ?? ""}`)
    .digest("hex");
}

function missingTable(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return /workflow_compression_observations/i.test(message)
    && /no such table|doesn't exist|does not exist|unknown table|table .*not found/i.test(message);
}

export async function projectCompressionObservations(tx: IDatabase, event: WorkflowRunEvidenceInput): Promise<void> {
  const payload = record(event.payload);
  const evidence = record(payload?.evidence);
  const compression = record(evidence?.compression);
  // The manually managed observation schema is narrower than the evidence
  // journal (e.g. flow_id is 128 vs 190). Do not truncate identities.
  if (!compression || event.flowId.length > 128 || (event.nodeId?.length ?? 0) > 191) return;
  const entries = phaseEntries(compression, compression);
  if (entries.length === 0) return;
  const now = tx.dialect.now();
  const params = entries.flatMap((entry, index) => {
    const data = phaseProjection(entry.source, compression, entry.phase, entry.metadata);
    return [observationId(event.eventId, index, data), event.eventId, event.eventSeq, event.flowId, event.workflowId, event.nodeId ?? null,
      data.phase, data.algorithmId, data.algorithmVersion, data.schemaVersion, data.status, data.inputTokens, data.outputTokens,
      data.savedTokens, data.compressionRatio, data.durationMs, data.inputMessages, data.outputMessages,
      data.effectiveInPrompt == null ? null : Number(data.effectiveInPrompt),
      data.wasCompressed == null ? null : Number(data.wasCompressed), data.fallback == null ? null : Number(data.fallback),
      data.fallbackReason, data.skipReason, data.stepsApplied.length > 0 ? JSON.stringify(data.stepsApplied) : null,
      event.payloadDigest, canonicalJson(data.metadata), event.occurredAtMs, now, now];
  });
  const values = "(?, ?, ?, ?, ?, ?, 'clawmind', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)";
  const conflict = tx.dbType === "sqlite"
    ? "ON CONFLICT(observation_id) DO NOTHING"
    : "ON DUPLICATE KEY UPDATE observation_id = observation_id";
  await tx.exec(
    `INSERT INTO workflow_compression_observations
       (observation_id, event_id, event_seq, flow_id, workflow_id, node_id, producer, phase,
        algorithm_id, algorithm_version, schema_version, status, input_tokens, output_tokens,
        saved_tokens, compression_ratio, duration_ms, input_messages, output_messages,
        effective_in_prompt, was_compressed, fallback, fallback_reason, skip_reason,
        steps_applied_json, source_payload_digest, metadata_json, occurred_at_ms, gmt_create, gmt_modified)
     VALUES ${entries.map(() => values).join(", ")} ${conflict}`,
    params,
  );
}

export { missingTable as isCompressionObservationTableMissing };
