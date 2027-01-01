import { epochToDb, type IDatabase } from "@avernet/clawweb-shared/server/db";
import {
  guardianMechanismRegistryKey,
} from "./guardian-mechanism-registry.js";
import type {
  CreateGuardianRepairEpisodeInput,
  GuardianRepairEpisode,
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
};

function createdAt(row: GuardianRepairEpisodeDbRow, db: IDatabase): number {
  const epoch = db.dialect.dbToEpoch(row.gmt_create);
  return epoch == null ? Date.now() : epoch * 1000;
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
  const episode = parsed as Partial<GuardianRepairEpisode>;
  return {
    episodeId: String(episode.episodeId ?? row.event_key ?? row.outcome_id),
    phase: episode.phase as GuardianRepairEpisodePhase,
    resolution: episode.resolution as GuardianRepairEpisodeResolution,
    flowId: String(episode.flowId ?? ""),
    workflowId: String(episode.workflowId ?? row.workflow_id ?? ""),
    runId: episode.runId ?? null,
    nodeId: String(episode.nodeId ?? row.node_id ?? ""),
    executorType: String(episode.executorType ?? ""),
    attempt: Number(episode.attempt ?? 0),
    maxAttempts: Number(episode.maxAttempts ?? 0),
    failureSignature: String(episode.failureSignature ?? ""),
    observedFailureMode: String(episode.observedFailureMode ?? ""),
    proposedFailureReason: episode.proposedFailureReason ?? null,
    action: String(episode.action ?? ""),
    lessonIdHit: episode.lessonIdHit ?? row.lesson_id ?? null,
    analysisStatus: episode.analysisStatus ?? null,
    applied: Boolean(episode.applied ?? row.applied),
    succeeded: Boolean(episode.succeeded ?? row.succeeded),
    analysisLatencyMs: episode.analysisLatencyMs ?? null,
    createdAt: Number(episode.createdAt ?? createdAt(row, db)),
    source: "clawmind-guardian",
    scope: episode.scope as GuardianRepairEpisodeScope,
    evidence: episode.evidence ?? null,
  };
}

export class GuardianRsiRepository implements GuardianMechanismRegistryStore {
  constructor(private readonly db: IDatabase) {}

  async recordRepairEpisode(input: CreateGuardianRepairEpisodeInput): Promise<{ episode: GuardianRepairEpisode; duplicate: boolean }> {
    const evidenceJson = JSON.stringify(input);
    const findExisting = async (db: IDatabase): Promise<GuardianRepairEpisodeDbRow | null> => (
      (await db.query<GuardianRepairEpisodeDbRow>(
        "SELECT * FROM workflow_healing_outcomes WHERE event_key = ? LIMIT 1",
        [input.episodeId],
      ))[0] ?? null
    );
    const resolveExisting = (row: GuardianRepairEpisodeDbRow): { episode: GuardianRepairEpisode; duplicate: boolean } => {
      if (row.action !== "repair_episode" || row.evidence_json !== evidenceJson) {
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
           VALUES (?, ?, ?, ?, 'repair_episode', ?, ?, ?, NULL, ?, ?, ?, ?, ?)`,
          [
            input.episodeId, input.lessonIdHit ?? null, input.workflowId, input.nodeId,
            input.applied ? 1 : 0, input.succeeded ? 1 : 0, input.resolution,
            input.source, episodeCreatedAt, now, evidenceJson, input.episodeId,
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

  private repairEpisodeFilter(options: GuardianRepairEpisodeQuery = {}): { where: string; params: unknown[] } {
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
      params.push(epochToDb(this.db.dbType, Math.floor(options.fromMs / 1000)));
    }
    if (options.toMs !== undefined) {
      clauses.push("gmt_create <= ?");
      params.push(epochToDb(this.db.dbType, Math.floor(options.toMs / 1000)));
    }
    return { where: clauses.join(" AND "), params };
  }

  private parseRows(rows: GuardianRepairEpisodeDbRow[]): GuardianRepairEpisode[] {
    const episodes: GuardianRepairEpisode[] = [];
    for (const row of rows) {
      try {
        episodes.push(parseStoredEpisode(row, this.db));
      } catch {
        // A malformed legacy audit row must not make telemetry reads fail.
      }
    }
    return episodes;
  }

  private async queryEpisodes(options: GuardianRepairEpisodeQuery = {}): Promise<GuardianRepairEpisode[]> {
    const { where, params } = this.repairEpisodeFilter(options);
    const rows = await this.db.query<GuardianRepairEpisodeDbRow>(
      `SELECT * FROM workflow_healing_outcomes WHERE ${where} ORDER BY gmt_create DESC, id DESC`,
      params,
    );
    const episodes = this.parseRows(rows);
    if (!options.flowId?.trim()) return episodes;
    return episodes.filter((episode) => episode.flowId === options.flowId?.trim());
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

  async getRepairEpisodeStats(options: Omit<GuardianRepairEpisodeQuery, "limit" | "offset"> = {}): Promise<GuardianRepairEpisodeStats> {
    const episodes = await this.queryEpisodes(options);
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
}
