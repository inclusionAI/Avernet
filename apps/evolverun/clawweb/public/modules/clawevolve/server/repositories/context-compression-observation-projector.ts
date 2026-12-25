import { createHash } from "node:crypto";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { canonicalJson } from "../services/evolution/contracts.js";
import type { WorkflowRunEvidenceInput } from "./workflow-evolution-repository.js";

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
  if (typeof value === "number" && Number.isFinite(value)) return Math.max(0, value);
  if (typeof value === "string" && value.trim() && Number.isFinite(Number(value))) return Math.max(0, Number(value));
  return null;
}

function integer(value: unknown): number | null {
  const result = number(value);
  return result == null ? null : Math.floor(result);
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
  return fallback;
}

function algorithmOf(source: RecordValue, fallback: RecordValue | null): { id: string; version: string | null; steps: string[] } {
  const steps = stringList(get(source, "stepsApplied", "steps_applied", "rulesApplied", "rules_applied"));
  const fallbackSteps = stringList(get(fallback, "stepsApplied", "steps_applied", "rulesApplied", "rules_applied"));
  const algorithm = text(get(source, "algorithmId", "algorithm_id", "algorithm", "strategy"), 96)
    ?? text(get(fallback, "algorithmId", "algorithm_id", "algorithm", "strategy"), 96)
    ?? (steps.length > 0 ? `pipeline:${steps.join("+")}` : fallbackSteps.length > 0 ? `pipeline:${fallbackSteps.join("+")}` : "clawmind:unknown");
  const version = text(get(source, "algorithmVersion", "algorithm_version"), 64)
    ?? text(get(fallback, "algorithmVersion", "algorithm_version"), 64);
  return { id: algorithm, version, steps: steps.length > 0 ? steps : fallbackSteps };
}

function phaseProjection(source: RecordValue, fallback: RecordValue | null, phase: string, metadata: RecordValue): Projection {
  const algorithm = algorithmOf(source, fallback);
  const inputTokens = number(get(source, "inputTokens", "input_tokens", "tokensBefore", "tokens_before"))
    ?? number(get(fallback, "inputTokens", "input_tokens", "tokensBefore", "tokens_before"));
  const outputTokens = number(get(source, "outputTokens", "output_tokens", "tokensAfter", "tokens_after"))
    ?? number(get(fallback, "outputTokens", "output_tokens", "tokensAfter", "tokens_after"));
  const savedTokens = number(get(source, "savedTokens", "saved_tokens", "tokensSaved", "tokens_saved"))
    ?? (inputTokens != null && outputTokens != null ? Math.max(inputTokens - outputTokens, 0) : null);
  const compressionRatio = number(get(source, "compressionRatio", "compression_ratio", "ratio"))
    ?? (inputTokens && outputTokens != null ? outputTokens / inputTokens : null);
  const fallbackReason = text(get(source, "fallbackReason", "fallback_reason"), 255);
  const skipReason = text(get(source, "skipReason", "skip_reason", "reason"), 255);
  const fallbackFlag = bool(get(source, "fallback", "isFallback")) ?? (fallbackReason != null ? true : null);
  return {
    phase: text(phase, 64) ?? "unknown",
    algorithmId: algorithm.id,
    algorithmVersion: algorithm.version,
    schemaVersion: text(get(source, "schemaVersion", "schema_version"), 64)
      ?? text(get(fallback, "schemaVersion", "schema_version"), 64)
      ?? "context-compression/v1",
    status: statusOf(source),
    inputTokens,
    outputTokens,
    savedTokens,
    compressionRatio,
    durationMs: number(get(source, "durationMs", "duration_ms", "elapsedMs", "elapsed_ms")),
    inputMessages: integer(get(source, "inputMessages", "input_messages", "messagesBefore", "messages_before")),
    outputMessages: integer(get(source, "outputMessages", "output_messages", "messagesAfter", "messages_after")),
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
  const structuredStats = record(structured?.stats) ?? record(compression.stats);
  if (structuredStats) entries.push({ source: structuredStats, phase: "structured-context", metadata: { source: "structuredContext.stats" } });
  const session = record(compression.session) ?? record(structured?.session);
  const phases = session?.phases;
  if (Array.isArray(phases)) {
    phases.slice(0, 100).forEach((value, index) => {
      const source = record(value);
      if (!source) return;
      entries.push({
        source,
        phase: text(get(source, "phase", "name", "stage"), 64) ?? `session-phase-${index + 1}`,
        metadata: {
          source: text(get(source, "source"), 32) ?? "session",
          kind: text(get(source, "kind"), 32) ?? "phase",
          ...(text(get(source, "hook"), 80) ? { hook: text(get(source, "hook"), 80) } : {}),
          ...(text(get(source, "action"), 80) ? { action: text(get(source, "action"), 80) } : {}),
        },
      });
    });
  }
  if (entries.length === 0 && fallback) entries.push({ source: fallback, phase: text(get(fallback, "phase", "stage"), 64) ?? "compression", metadata: { source: "event" } });
  return entries;
}

function observationId(eventId: string, index: number, projection: Projection): string {
  return createHash("sha256")
    .update(`${eventId}:${index}:${projection.phase}:${projection.algorithmId}:${projection.algorithmVersion ?? ""}`)
    .digest("hex");
}

function missingTable(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return /no such table|doesn't exist|does not exist|unknown table|table .*not found/i.test(message);
}

export async function projectCompressionObservations(tx: IDatabase, event: WorkflowRunEvidenceInput): Promise<void> {
  const payload = record(event.payload);
  const evidence = record(payload?.evidence);
  const compression = record(evidence?.compression);
  if (!compression) return;
  const root = compression;
  const entries = phaseEntries(compression, root);
  for (const [index, entry] of entries.entries()) {
    const projection = phaseProjection(entry.source, root, entry.phase, entry.metadata);
    const id = observationId(event.eventId, index, projection);
    const existing = await tx.query<{ observation_id: string }>(
      "SELECT observation_id FROM workflow_compression_observations WHERE observation_id = ? LIMIT 1",
      [id],
    );
    if (existing.length > 0) continue;
    const now = tx.dialect.now();
    await tx.exec(
      `INSERT INTO workflow_compression_observations
       (observation_id, event_id, event_seq, flow_id, workflow_id, node_id, producer, phase,
        algorithm_id, algorithm_version, schema_version, status, input_tokens, output_tokens,
        saved_tokens, compression_ratio, duration_ms, input_messages, output_messages,
        effective_in_prompt, was_compressed, fallback, fallback_reason, skip_reason,
        steps_applied_json, source_payload_digest, metadata_json, occurred_at_ms, gmt_create, gmt_modified)
       VALUES (?, ?, ?, ?, ?, ?, 'clawmind', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      [id, event.eventId, event.eventSeq, event.flowId, event.workflowId, event.nodeId ?? null,
        projection.phase, projection.algorithmId, projection.algorithmVersion, projection.schemaVersion,
        projection.status, projection.inputTokens, projection.outputTokens, projection.savedTokens,
        projection.compressionRatio, projection.durationMs, projection.inputMessages, projection.outputMessages,
        projection.effectiveInPrompt == null ? null : projection.effectiveInPrompt ? 1 : 0,
        projection.wasCompressed == null ? null : projection.wasCompressed ? 1 : 0,
        projection.fallback == null ? null : projection.fallback ? 1 : 0, projection.fallbackReason,
        projection.skipReason, projection.stepsApplied.length > 0 ? JSON.stringify(projection.stepsApplied) : null,
        event.payloadDigest, canonicalJson(projection.metadata), event.occurredAtMs, now, now],
    );
  }
}

export { missingTable as isCompressionObservationTableMissing };
