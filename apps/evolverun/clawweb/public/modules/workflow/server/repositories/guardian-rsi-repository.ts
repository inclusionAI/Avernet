import { createHash } from "node:crypto";
import { epochToDb, type IDatabase } from "@avernet/clawweb-shared/server/db";
import {
  guardianMechanismRegistryKey,
} from "./guardian-mechanism-registry.js";
import { parseGuardianExperimentAssignmentEvidence, type GuardianExperimentArm } from "../contracts/guardian-rsi-experiment.js";
import { isValidGuardianRepairEpisode } from "../contracts/guardian-rsi.js";
import type {
  CreateGuardianRepairEpisodeInput,
  GuardianRepairEpisode,
  GuardianRepairEpisodeListItem,
  GuardianRepairEpisodeQuery,
  GuardianRepairEpisodeStats,
  GuardianRepairEpisodePhase,
  GuardianRepairEpisodeResolution,
  GuardianRepairEpisodeScope,
  GuardianMechanismQuery,
  GuardianMechanismRegistryStore,
  GuardianMechanismRevision,
  GuardianMechanismUpsertInput,
} from "../contracts/guardian-rsi.js";

function percentile(values: number[], probability: number): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const index = (sorted.length - 1) * probability;
  const lower = Math.floor(index);
  const upper = Math.ceil(index);
  if (lower === upper) return sorted[lower] ?? null;
  const lowerValue = sorted[lower];
  const upperValue = sorted[upper];
  return lowerValue == null || upperValue == null
    ? null
    : lowerValue + (upperValue - lowerValue) * (index - lower);
}

function computeLearningGain(episodes: GuardianRepairEpisode[]): number | null {
  let experiment: { experimentId: string; manifestDigest: string } | undefined;
  const arms = new Map<GuardianExperimentArm, { revision: string; rescued: number; eligible: number }>();
  for (const episode of episodes) {
    const assignment = parseGuardianExperimentAssignmentEvidence(episode.evidence);
    if (!assignment) continue; // Ordinary observations are not experiment evidence.
    const { experimentArm, experimentId, manifestDigest, mechanismRevisionId } = assignment;
    if (!experimentArm || !experimentId || !manifestDigest || !mechanismRevisionId) return null;
    experiment ??= { experimentId, manifestDigest };
    if (experiment.experimentId !== experimentId || experiment.manifestDigest !== manifestDigest) return null;

    const arm = arms.get(experimentArm) ?? { revision: mechanismRevisionId, rescued: 0, eligible: 0 };
    if (arm.revision !== mechanismRevisionId) return null;
    arms.set(experimentArm, arm);
    // All assigned records must agree on their binding; only settled outcomes contribute to rates.
    if (episode.phase !== "settled" || (episode.resolution !== "rescued" && episode.resolution !== "failed")) continue;
    arm.eligible += 1;
    if (episode.resolution === "rescued") arm.rescued += 1;
  }
  const baseline = arms.get("baseline");
  const candidate = arms.get("candidate");
  return baseline?.eligible && candidate?.eligible
    ? candidate.rescued / candidate.eligible - baseline.rescued / baseline.eligible
    : null;
}

function episodeCollectionHash(episodes: GuardianRepairEpisode[]): string {
  return `sha256:${createHash("sha256").update(JSON.stringify(episodes)).digest("hex")}`;
}

function episodeSnapshotVersion(collectionHash: string): string {
  return `guardian-rsi-episode-snapshot/v1:${collectionHash}`;
}

export function guardianRsiEpisodeCollectionHash(episodes: GuardianRepairEpisode[]): string {
  return episodeCollectionHash(episodes);
}

/**
 * The episode list is a dashboard projection, not the internal persisted episode.
 * Keep this allowlist independent from the detail projection so list callers cannot
 * accidentally re-expose evidence, pairing, or proposed-reason fields.
 */
function toGuardianRepairEpisodeListItem(episode: GuardianRepairEpisode): GuardianRepairEpisodeListItem {
  return {
    episodeId: episode.episodeId,
    createdAt: episode.createdAt,
    workflowId: episode.workflowId,
    nodeId: episode.nodeId,
    attempt: episode.attempt,
    maxAttempts: episode.maxAttempts,
    failureSignature: episode.failureSignature,
    action: episode.action,
    lessonIdHit: episode.lessonIdHit,
    resolution: episode.resolution,
    phase: episode.phase,
    executorType: episode.executorType,
  };
}

export class GuardianRepairEpisodeConflictError extends Error {
  readonly code = "GUARDIAN_REPAIR_EPISODE_CONFLICT";

  constructor(episodeId: string) {
    super(`Guardian repair episode ${episodeId} already exists with different content`);
    this.name = "GuardianRepairEpisodeConflictError";
  }
}

type GuardianMechanismDbRow = {
  id: number;
  mechanism_id: string;
  revision: string;
  workflow_id: string | null;
  status: string;
  policy_digest: string;
  operator_catalog_digest: string | null;
  provenance_json: string | null;
  gmt_create: number | string;
  gmt_modified: number | string;
};

function mechanismTime(value: number | string, db: IDatabase): number {
  const epoch = db.dialect.dbToEpoch(value);
  return epoch == null ? Date.now() : epoch * 1000;
}

function parseMechanism(row: GuardianMechanismDbRow, db: IDatabase): GuardianMechanismRevision {
  let provenance: Record<string, unknown> | null = null;
  if (row.provenance_json) {
    try {
      const parsed: unknown = JSON.parse(row.provenance_json);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) provenance = parsed as Record<string, unknown>;
    } catch {
      provenance = null;
    }
  }
  return {
    mechanismId: row.mechanism_id,
    revision: row.revision,
    workflowId: row.workflow_id,
    status: row.status as GuardianMechanismRevision["status"],
    policyDigest: row.policy_digest,
    operatorCatalogDigest: row.operator_catalog_digest,
    provenance,
    createdAt: mechanismTime(row.gmt_create, db),
    updatedAt: mechanismTime(row.gmt_modified, db),
  };
}

type GuardianRepairEpisodeDbRow = {
  id: number;
  outcome_id: string;
  lesson_id: string | null;
  workflow_id: string | null;
  node_id: string | null;
  action: string;
  applied: number;
  succeeded: number;
  verdict: string;
  created_by: string | null;
  gmt_create: number | string;
  gmt_modified: number | string;
  evidence_json: string | null;
  event_key: string | null;
  note: string | null;
};

// Keep the writer format outside the immutable public snapshot, so existing
// receivers can still acknowledge exact replays during a rolling deployment.
const BOT_AWARE_EPISODE_FORMAT = "guardian-rsi:bot-id:v1";

function matchesPreBotIdSnapshot(row: GuardianRepairEpisodeDbRow, input: CreateGuardianRepairEpisodeInput): boolean {
  if (row.note !== null || !input.evidence?.botId) return false;
  // Pre-bot writers serialized an evidence object (even {}), never null, when
  // the request supplied evidence. Remove only the formerly discarded field.
  const evidence = { ...input.evidence };
  delete evidence.botId;
  return row.evidence_json === JSON.stringify({ ...input, evidence });
}

function createdAt(row: GuardianRepairEpisodeDbRow, db: IDatabase): number {
  const epoch = db.dialect.dbToEpoch(row.gmt_create);
  return epoch == null ? Date.now() : epoch * 1000;
}

/** Map the legacy spelling on read only; validate the resulting evidence with the normal contract. */
function decodeStoredEvidence(value: unknown): unknown {
  if (!value || typeof value !== "object" || Array.isArray(value) || !Object.hasOwn(value, "bot_id")) return value;
  const { bot_id, ...evidence } = value as Record<string, unknown>;
  if (Object.hasOwn(evidence, "botId") && evidence.botId !== bot_id) {
    throw new Error("Guardian repair episode has conflicting bot identifiers");
  }
  return { ...evidence, botId: bot_id };
}

function parseStoredEpisode(row: GuardianRepairEpisodeDbRow, db: IDatabase): GuardianRepairEpisode {
  if (!row.evidence_json) throw new Error(`Guardian repair episode ${row.outcome_id} has no evidence payload`);
  let parsed: unknown;
  try {
    parsed = JSON.parse(row.evidence_json);
  } catch {
    throw new Error(`Guardian repair episode ${row.outcome_id} has invalid evidence payload`);
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error(`Guardian repair episode ${row.outcome_id} has invalid evidence payload`);
  }
  const raw = parsed as Record<string, unknown>;
  // Scope filters use the SQL column. Older payloads can omit this redundant
  // field; a present, different ID is corruption, not another workflow.
  if (Object.hasOwn(raw, "workflowId") && raw.workflowId !== row.workflow_id) {
    throw new Error("Guardian repair episode has inconsistent workflow identity");
  }
  // All Guardian readers select rows by event_key, so project episodeId from
  // that key. Legacy payloads may omit the redundant field; when either
  // recognized spelling is present, every present own value must strictly
  // equal the SQL key (never coerce, trim, or fall back to outcome_id).
  for (const field of ["episodeId", "episode_id"] as const) {
    if (Object.hasOwn(raw, field) && (typeof raw[field] !== "string" || raw[field] !== row.event_key)) {
      throw new Error("Guardian repair episode has inconsistent episode identity");
    }
  }
  const episode = {
    episodeId: row.event_key,
    phase: raw.phase,
    resolution: raw.resolution,
    flowId: raw.flowId ?? "",
    workflowId: row.workflow_id,
    runId: raw.runId ?? null,
    nodeId: raw.nodeId ?? row.node_id,
    executorType: raw.executorType ?? "",
    attempt: raw.attempt ?? 0,
    maxAttempts: raw.maxAttempts ?? 0,
    failureSignature: raw.failureSignature ?? "",
    observedFailureMode: raw.observedFailureMode ?? "",
    proposedFailureReason: raw.proposedFailureReason ?? null,
    action: raw.action ?? "",
    lessonIdHit: raw.lessonIdHit ?? row.lesson_id ?? null,
    analysisStatus: raw.analysisStatus ?? null,
    applied: raw.applied ?? row.applied === 1,
    succeeded: raw.succeeded ?? row.succeeded === 1,
    analysisLatencyMs: raw.analysisLatencyMs ?? null,
    createdAt: raw.createdAt ?? createdAt(row, db),
    source: "clawmind-guardian" as const,
    scope: raw.scope,
    evidence: decodeStoredEvidence(raw.evidence ?? null),
  };
  if (!isValidGuardianRepairEpisode(episode)) {
    throw new Error(`Guardian repair episode ${row.outcome_id} has invalid evidence payload`);
  }
  return episode;
}

export class GuardianRsiRepository implements GuardianMechanismRegistryStore {
  constructor(private readonly db: IDatabase) {}

  async recordRepairEpisode(input: CreateGuardianRepairEpisodeInput): Promise<{ episode: GuardianRepairEpisode; duplicate: boolean }> {
    // Historical column fallbacks are for reads, not for repairing a malformed new write.
    if (!isValidGuardianRepairEpisode(input)) throw new TypeError("Invalid Guardian repair episode");
    const evidenceJson = JSON.stringify(input);
    const findExisting = async (db: IDatabase): Promise<GuardianRepairEpisodeDbRow | null> => (
      (await db.query<GuardianRepairEpisodeDbRow>(
        "SELECT * FROM workflow_healing_outcomes WHERE event_key = ? LIMIT 1",
        [input.episodeId],
      ))[0] ?? null
    );
    const resolveExisting = (row: GuardianRepairEpisodeDbRow): { episode: GuardianRepairEpisode; duplicate: boolean } => {
      if (row.action !== "repair_episode" || (row.evidence_json !== evidenceJson && !matchesPreBotIdSnapshot(row, input))) {
        throw new GuardianRepairEpisodeConflictError(input.episodeId);
      }
      return { episode: parseStoredEpisode(row, this.db), duplicate: true };
    };

    try {
      return await this.db.transaction(async (tx) => {
        const existing = await findExisting(tx);
        if (existing) return resolveExisting(existing);
        const now = tx.dialect.now();
        const episodeCreatedAt = epochToDb(tx.dbType, Math.floor(input.createdAt / 1000));
        await tx.exec(
          `INSERT INTO workflow_healing_outcomes
           (outcome_id, lesson_id, workflow_id, node_id, action, applied, succeeded, verdict, note,
            created_by, gmt_create, gmt_modified, evidence_json, event_key)
           VALUES (?, ?, ?, ?, 'repair_episode', ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
          [
            input.episodeId, input.lessonIdHit ?? null, input.workflowId, input.nodeId,
            input.applied ? 1 : 0, input.succeeded ? 1 : 0, input.resolution,
            BOT_AWARE_EPISODE_FORMAT, input.source, episodeCreatedAt, now, evidenceJson, input.episodeId,
          ],
        );
        const row = await findExisting(tx);
        if (!row) throw new Error("记录 Guardian repair episode 失败");
        return { episode: parseStoredEpisode(row, tx), duplicate: false };
      });
    } catch (error) {
      if (!(error instanceof Error) || !/duplicate|unique constraint|unique key/i.test(error.message)) throw error;
      const existing = await findExisting(this.db);
      if (!existing) throw error;
      return resolveExisting(existing);
    }
  }

  async listMechanisms(options: GuardianMechanismQuery = {}): Promise<GuardianMechanismRevision[]> {
    const clauses: string[] = [];
    const params: unknown[] = [];
    if (options.workflowId?.trim()) {
      clauses.push("(workflow_id IS NULL OR workflow_id = ?)");
      params.push(options.workflowId.trim());
    }
    if (options.includeRetired !== true) clauses.push("status <> 'retired'");
    const where = clauses.length ? `WHERE ${clauses.join(" AND ")}` : "";
    const rows = await this.db.query<GuardianMechanismDbRow>(
      `SELECT * FROM guardian_mechanism_registry ${where} ORDER BY gmt_modified DESC, id DESC`,
      params,
    );
    return rows.map(row => parseMechanism(row, this.db));
  }

  async upsertMechanism(input: GuardianMechanismUpsertInput): Promise<GuardianMechanismRevision> {
    const now = Date.now();
    const workflowId = input.workflowId?.trim() || null;
    const mechanismId = input.mechanismId.trim();
    const revision = input.revision.trim();
    const registryKey = guardianMechanismRegistryKey({ mechanismId, revision, workflowId });
    const prior = (await this.db.query<GuardianMechanismDbRow>(
      "SELECT * FROM guardian_mechanism_registry WHERE registry_key = ? LIMIT 1",
      [registryKey],
    ))[0];
    const createdAt = prior ? mechanismTime(prior.gmt_create, this.db) : (input.createdAt ?? now);
    const updatedAt = input.updatedAt ?? now;
    const provenanceJson = input.provenance == null ? null : JSON.stringify(input.provenance);
    if (prior) {
      await this.db.exec(
        `UPDATE guardian_mechanism_registry
         SET status = ?, policy_digest = ?, operator_catalog_digest = ?, provenance_json = ?,
             gmt_modified = ?
         WHERE registry_key = ?`,
        [input.status, input.policyDigest.trim(), input.operatorCatalogDigest?.trim() || null, provenanceJson,
          epochToDb(this.db.dbType, Math.floor(updatedAt / 1000)), registryKey],
      );
    } else {
      await this.db.exec(
        `INSERT INTO guardian_mechanism_registry
         (registry_key, mechanism_id, revision, workflow_id, status, policy_digest, operator_catalog_digest,
          provenance_json, gmt_create, gmt_modified)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
        [registryKey, mechanismId, revision, workflowId, input.status, input.policyDigest.trim(),
          input.operatorCatalogDigest?.trim() || null, provenanceJson,
          epochToDb(this.db.dbType, Math.floor(createdAt / 1000)),
          epochToDb(this.db.dbType, Math.floor(updatedAt / 1000))],
      );
    }
    const row = (await this.db.query<GuardianMechanismDbRow>(
      "SELECT * FROM guardian_mechanism_registry WHERE registry_key = ? LIMIT 1",
      [registryKey],
    ))[0];
    if (!row) throw new Error("Guardian mechanism registry write failed");
    return parseMechanism(row, this.db);
  }

  async findRepairEpisode(episodeId: string): Promise<GuardianRepairEpisode | null> {
    const row = (await this.db.query<GuardianRepairEpisodeDbRow>(
      `SELECT * FROM workflow_healing_outcomes
       WHERE action = 'repair_episode' AND event_key = ? LIMIT 1`,
      [episodeId],
    ))[0];
    return row ? parseStoredEpisode(row, this.db) : null;
  }

  private repairEpisodeFilter(
    options: GuardianRepairEpisodeQuery = {},
    db: IDatabase = this.db,
  ): { where: string; params: unknown[] } {
    const clauses = ["action = 'repair_episode'", "event_key IS NOT NULL", "evidence_json IS NOT NULL"];
    const params: unknown[] = [];
    if (options.workflowId?.trim()) {
      clauses.push("workflow_id = ?");
      params.push(options.workflowId.trim());
    }
    const workflowIds = (options.workflowIds ?? []).map((id) => id.trim()).filter(Boolean);
    if (workflowIds.length > 0) {
      clauses.push(`workflow_id IN (${workflowIds.map(() => "?").join(",")})`);
      params.push(...workflowIds);
    }
    if (options.fromMs !== undefined) {
      clauses.push("gmt_create >= ?");
      params.push(epochToDb(db.dbType, Math.floor(options.fromMs / 1000)));
    }
    if (options.toMs !== undefined) {
      clauses.push("gmt_create <= ?");
      params.push(epochToDb(db.dbType, Math.floor(options.toMs / 1000)));
    }
    return { where: clauses.join(" AND "), params };
  }

  private parseRowsWithInvalidCount(
    rows: GuardianRepairEpisodeDbRow[],
    db: IDatabase = this.db,
  ): { episodes: GuardianRepairEpisode[]; invalidRows: number } {
    const episodes: GuardianRepairEpisode[] = [];
    let invalidRows = 0;
    for (const row of rows) {
      try {
        episodes.push(parseStoredEpisode(row, db));
      } catch {
        invalidRows += 1;
        // Ordinary dashboard reads remain tolerant of malformed legacy rows.
      }
    }
    return { episodes, invalidRows };
  }

  private parseRows(rows: GuardianRepairEpisodeDbRow[], db: IDatabase = this.db): GuardianRepairEpisode[] {
    return this.parseRowsWithInvalidCount(rows, db).episodes;
  }

  private async queryEpisodes(
    options: GuardianRepairEpisodeQuery = {},
    db: IDatabase = this.db,
    maxRows?: number,
  ): Promise<GuardianRepairEpisode[]> {
    const { where, params } = this.repairEpisodeFilter(options, db);
    const boundedMaxRows = maxRows !== undefined && !options.flowId?.trim()
      ? Math.max(1, Math.floor(maxRows))
      : null;
    const rows = await db.query<GuardianRepairEpisodeDbRow>(
      `SELECT * FROM workflow_healing_outcomes WHERE ${where} ORDER BY gmt_create DESC, id DESC${boundedMaxRows === null ? "" : " LIMIT ?"}`,
      boundedMaxRows === null ? params : [...params, boundedMaxRows],
    );
    const episodes = this.parseRows(rows, db);
    if (!options.flowId?.trim()) return episodes;
    return episodes.filter((episode) => episode.flowId === options.flowId?.trim());
  }

  async listRepairEpisodeListItems(options: GuardianRepairEpisodeQuery = {}): Promise<{ rows: GuardianRepairEpisodeListItem[]; total: number }> {
    const result = await this.listRepairEpisodes(options);
    return { rows: result.rows.map(toGuardianRepairEpisodeListItem), total: result.total };
  }

  async listRepairEpisodes(options: GuardianRepairEpisodeQuery = {}): Promise<{ rows: GuardianRepairEpisode[]; total: number }> {
    const limit = Math.min(Math.max(Number(options.limit ?? 50), 1), 200);
    const offset = Math.max(Number(options.offset ?? 0), 0);
    if (options.flowId?.trim()) {
      const episodes = await this.queryEpisodes(options);
      return { rows: episodes.slice(offset, offset + limit), total: episodes.length };
    }

    const { where, params } = this.repairEpisodeFilter(options);
    const totalRow = (await this.db.query<{ total: number | string }>(
      `SELECT COUNT(*) AS total FROM workflow_healing_outcomes WHERE ${where}`,
      params,
    ))[0];
    const rows = await this.db.query<GuardianRepairEpisodeDbRow>(
      `SELECT * FROM workflow_healing_outcomes WHERE ${where}
       ORDER BY gmt_create DESC, id DESC LIMIT ? OFFSET ?`,
      [...params, limit, offset],
    );
    return { rows: this.parseRows(rows), total: Number(totalRow?.total ?? rows.length) };
  }

  private computeRepairEpisodeStats(episodes: GuardianRepairEpisode[]): GuardianRepairEpisodeStats {
    const total = episodes.length;
    const applied = episodes.filter((episode) => episode.applied).length;
    const succeeded = episodes.filter((episode) => episode.succeeded).length;
    const byAction = new Map<string, { action: string; total: number; applied: number; succeeded: number }>();
    const byResolution = new Map<string, { resolution: string; total: number }>();
    for (const episode of episodes) {
      const action = byAction.get(episode.action) ?? { action: episode.action, total: 0, applied: 0, succeeded: 0 };
      action.total += 1;
      action.applied += episode.applied ? 1 : 0;
      action.succeeded += episode.succeeded ? 1 : 0;
      byAction.set(episode.action, action);
      const resolution = byResolution.get(episode.resolution) ?? { resolution: episode.resolution, total: 0 };
      resolution.total += 1;
      byResolution.set(episode.resolution, resolution);
    }
    const settledEpisodes = episodes.filter((episode) => episode.phase === "settled");
    const metricEligibleSettledEpisodes = settledEpisodes.filter((episode) => episode.resolution !== "analysis-degraded");
    const failed = settledEpisodes.filter((episode) => episode.resolution === "failed").length;
    const rescued = settledEpisodes.filter((episode) => episode.resolution === "rescued").length;
    const applicableSettled = rescued + failed;

    // Recurrence is deliberately conservative: only a strictly later createdAt
    // in this query's selected range counts, and the workflow/signature pair is
    // matched exactly. Episodes sharing a timestamp are not ordered guesses.
    const settledByTime = new Map<number, GuardianRepairEpisode[]>();
    for (const episode of metricEligibleSettledEpisodes) {
      const group = settledByTime.get(episode.createdAt) ?? [];
      group.push(episode);
      settledByTime.set(episode.createdAt, group);
    }
    const laterWorkflowSignatures = new Set<string>();
    let failureSignatureRecurrenceNumerator = 0;
    for (const createdAt of [...settledByTime.keys()].sort((a, b) => b - a)) {
      const group = settledByTime.get(createdAt) ?? [];
      for (const episode of group) {
        if (episode.resolution === "rescued"
          && laterWorkflowSignatures.has(JSON.stringify([episode.workflowId, episode.failureSignature]))) {
          failureSignatureRecurrenceNumerator += 1;
        }
      }
      for (const episode of group) {
        laterWorkflowSignatures.add(JSON.stringify([episode.workflowId, episode.failureSignature]));
      }
    }

    // Lesson precision excludes analysis-degraded settled rows and all
    // non-settled/unverified rows from both the numerator and denominator.
    const lessonPrecisionEligibleEpisodes = metricEligibleSettledEpisodes.filter((episode) =>
      Boolean(episode.lessonIdHit?.trim()));
    const lessonPrecisionNumerator = lessonPrecisionEligibleEpisodes.filter((episode) => episode.succeeded).length;
    const lessonPrecisionDenominator = lessonPrecisionEligibleEpisodes.length;

    // Pair each settled rescue with the earliest unmatched proposal from the
    // same execution identity and attempt sequence. flowId is the ClawMind run
    // identity; runId is included when the host provides one. Strict timestamp
    // and attempt ordering prevent same-event and cross-attempt guesses.
    const proposalQueues = new Map<string, GuardianRepairEpisode[]>();
    const recoveryDeltas: number[] = [];
    const costSamples: number[] = [];
    const chronological = [...episodes].sort((a, b) =>
      a.createdAt - b.createdAt || a.episodeId.localeCompare(b.episodeId));
    const recoveryKey = (episode: GuardianRepairEpisode): string => JSON.stringify([
      episode.workflowId, episode.flowId, episode.runId ?? "", episode.nodeId,
      episode.failureSignature, episode.scope,
    ]);
    for (const episode of chronological) {
      const key = recoveryKey(episode);
      if (episode.phase === "proposed") {
        const queue = proposalQueues.get(key) ?? [];
        queue.push(episode);
        proposalQueues.set(key, queue);
      } else if (episode.phase === "settled" && episode.resolution === "rescued") {
        const queue = proposalQueues.get(key);
        const proposalIndex = queue?.findIndex((candidate) =>
          candidate.createdAt < episode.createdAt && candidate.attempt < episode.attempt);
        if (queue && proposalIndex !== undefined && proposalIndex >= 0) {
          const [proposal] = queue.splice(proposalIndex, 1);
          recoveryDeltas.push(episode.createdAt - proposal.createdAt);
        }
        if (Number.isFinite(episode.analysisLatencyMs) && (episode.analysisLatencyMs ?? 0) >= 0) {
          costSamples.push(episode.analysisLatencyMs ?? 0);
        }
      }
    }
    const sum = (values: number[]) => values.reduce((totalValue, value) => totalValue + value, 0);
    const timeToRecoveryMsNumerator = sum(recoveryDeltas);
    const timeToRecoveryMsDenominator = recoveryDeltas.length;
    const timeToRecoveryP50Ms = percentile(recoveryDeltas, 0.5);
    const timeToRecoveryP95Ms = percentile(recoveryDeltas, 0.95);

    const distinct = (values: Array<string | null | undefined>): number =>
      new Set(values.map(value => value?.trim()).filter((value): value is string => Boolean(value))).size;
    const blastRadiusWorkflowCount = distinct(episodes.map(episode => episode.workflowId));
    const blastRadiusRunCount = distinct(episodes.map(episode => episode.runId));
    const blastRadiusBotCount = distinct(episodes.map(episode => episode.evidence?.botId));
    const costPerRescueMsNumerator = sum(costSamples);
    const costPerRescueMsDenominator = costSamples.length;
    const fallbackNumerator = episodes.filter((episode) => episode.resolution === "analysis-degraded").length;
    const fallbackDenominator = total;
    return {
      total,
      received: total,
      applied,
      succeeded,
      failed,
      rescued,
      notApplied: episodes.filter((episode) => episode.resolution === "not-applied").length,
      analysisDegraded: episodes.filter((episode) => episode.resolution === "analysis-degraded").length,
      proposed: episodes.filter((episode) => episode.phase === "proposed").length,
      settled: episodes.filter((episode) => episode.phase === "settled").length,
      unverified: episodes.filter((episode) => episode.applied && episode.phase !== "settled").length,
      appliedRate: total ? Number((applied / total).toFixed(4)) : 0,
      successRate: applied ? Number((succeeded / applied).toFixed(4)) : 0,
      rescueRate: applicableSettled ? Number((rescued / applicableSettled).toFixed(4)) : 0,
      failureSignatureRecurrenceNumerator,
      failureSignatureRecurrenceDenominator: rescued,
      failureSignatureRecurrenceRate: rescued
        ? Number((failureSignatureRecurrenceNumerator / rescued).toFixed(4))
        : 0,
      lessonPrecisionNumerator,
      lessonPrecisionDenominator,
      lessonPrecision: lessonPrecisionDenominator
        ? Number((lessonPrecisionNumerator / lessonPrecisionDenominator).toFixed(4))
        : 0,
      timeToRecoveryMsNumerator,
      timeToRecoveryMsDenominator,
      timeToRecoveryMs: timeToRecoveryMsDenominator
        ? Math.round(timeToRecoveryMsNumerator / timeToRecoveryMsDenominator)
        : 0,
      timeToRecoveryP50Ms,
      timeToRecoveryP95Ms,
      learningGain: computeLearningGain(episodes),
      blastRadiusWorkflowCount,
      blastRadiusBotCount,
      blastRadiusRunCount,
      fallbackNumerator,
      fallbackDenominator,
      fallbackRate: fallbackDenominator ? Number((fallbackNumerator / fallbackDenominator).toFixed(4)) : 0,
      costPerRescueMsNumerator,
      costPerRescueMsDenominator,
      costPerRescueMs: costPerRescueMsDenominator
        ? Math.round(costPerRescueMsNumerator / costPerRescueMsDenominator)
        : 0,
      byAction: [...byAction.values()],
      byResolution: [...byResolution.values()],
    };
  }

  async getRepairEpisodeStats(
    options: Omit<GuardianRepairEpisodeQuery, "limit" | "offset"> = {},
  ): Promise<GuardianRepairEpisodeStats> {
    return this.computeRepairEpisodeStats(await this.queryEpisodes(options));
  }

  async getRepairEpisodeExperimentSnapshot(options: GuardianRepairEpisodeQuery = {}): Promise<{
    stats: GuardianRepairEpisodeStats;
    rows: GuardianRepairEpisode[];
    total: number;
    invalidRows: number;
    collectionHash: string;
    snapshotVersion: string;
  }> {
    const limit = Math.min(Math.max(Number(options.limit ?? 200), 1), 200);
    return this.db.transaction(async (tx) => {
      // Read one bounded, repeatable snapshot. The extra row distinguishes an
      // exactly-full result from a scope that must be rejected as too large.
      const { where, params } = this.repairEpisodeFilter(options, tx);
      const rawRows = await tx.query<GuardianRepairEpisodeDbRow>(
        `SELECT * FROM workflow_healing_outcomes WHERE ${where} ORDER BY gmt_create DESC, id DESC LIMIT ?`,
        [...params, limit + 1],
      );
      const parsed = this.parseRowsWithInvalidCount(rawRows, tx);
      const rows = parsed.episodes.slice(0, limit);
      // A malformed row inside the bounded prefix is not equivalent to an
      // absent row: silently skipping it could make an over-limit scope look
      // complete and would compute stats over a different population.
      const invalidRows = parsed.invalidRows;
      const collectionHash = episodeCollectionHash(rows);
      return {
        stats: this.computeRepairEpisodeStats(rows),
        rows,
        total: rawRows.length,
        invalidRows,
        collectionHash,
        snapshotVersion: episodeSnapshotVersion(collectionHash),
      };
    }, { isolation: "repeatable-read" });
  }
}
