import { afterEach, beforeEach, describe, expect, it } from "vitest";
import express from "express";
import { generateKeyPairSync, sign } from "node:crypto";
import Database from "better-sqlite3";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { createRequiredInternalEngineSignature } from "@avernet/clawweb-shared/server/middleware/internal-engine-signature";
import { GuardianRsiRepository } from "../../repositories/guardian-rsi-repository.js";
import { createGuardianRsiInternalRouter, createGuardianRsiRouter } from "../guardian-rsi.js";
import type { GuardianRepairEpisode } from "../../contracts/guardian-rsi.js";

let db: SqliteDatabase;
let server: ReturnType<express.Application["listen"]> | null = null;
let baseUrl = "";
let signingPrivateKey: ReturnType<typeof generateKeyPairSync>["privateKey"];

const baseEpisode = (overrides: Partial<GuardianRepairEpisode> = {}): GuardianRepairEpisode => ({
  episodeId: "episode-1",
  phase: "settled",
  resolution: "rescued",
  flowId: "flow-1",
  workflowId: "workflow-1",
  runId: "run-1",
  nodeId: "node-1",
  executorType: "http",
  attempt: 1,
  maxAttempts: 2,
  failureSignature: "timeout:v1",
  observedFailureMode: "timeout",
  proposedFailureReason: "timeout",
  action: "retry",
  lessonIdHit: null,
  analysisStatus: "succeeded",
  applied: true,
  succeeded: true,
  analysisLatencyMs: 12,
  createdAt: 1_700_000_000_000,
  source: "clawmind-guardian",
  scope: "attempt",
  evidence: { errorClass: "TimeoutError", rescueAttempt: true },
  ...overrides,
});

async function request(path: string, method: "GET" | "POST" = "GET", body?: unknown, headers: Record<string, string> = {}): Promise<Response> {
  return fetch(`${baseUrl}${path}`, {
    method,
    headers: body === undefined && Object.keys(headers).length === 0
      ? undefined
      : { ...(body === undefined ? {} : { "Content-Type": "application/json" }), ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

beforeEach(async () => {
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
  const repo = new GuardianRsiRepository(db);
  const keyPair = generateKeyPairSync("ed25519");
  signingPrivateKey = keyPair.privateKey;
  const publicKeyB64 = keyPair.publicKey.export({ type: "spki", format: "der" }).toString("base64");
  const app = express();
  app.use(express.json());
  app.use((req, _res, next) => {
    req.isAdmin = req.header("X-Test-Admin") === "true";
    next();
  });
  app.use("/api/internal/workflows/guardian-rsi", createGuardianRsiInternalRouter(repo, {
    auth: (_req, _res, next) => next(),
  }));
  app.use("/signed", createGuardianRsiInternalRouter(repo, {
    auth: createRequiredInternalEngineSignature(publicKeyB64),
  }));
  app.use("/api/workflows", createGuardianRsiRouter(repo, {
    getViewByIdsForOwner: async () => ({ restrictedIds: new Set(["workflow-1"]), viewableIds: new Set(["workflow-1", "wf-a"]) }),
  } as never));
  app.use("/api/broken-workflows", createGuardianRsiRouter(repo, {
    getViewByIdsForOwner: async () => { throw new Error("permission database unavailable"); },
  } as never));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
    if (res.headersSent) return;
    res.status(500).json({ error: "Internal Server Error", message: error instanceof Error ? error.message : String(error) });
  });
  server = await new Promise<ReturnType<express.Application["listen"]>>((resolve) => {
    const instance = app.listen(0, () => resolve(instance));
  });
  baseUrl = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

afterEach(async () => {
  const activeServer = server;
  server = null;
  if (activeServer) await new Promise<void>((resolve) => activeServer.close(() => resolve()));
  await db.close();
});

describe("Workflow Guardian RSI routes", () => {
  const signedHeaders = (body: unknown, timestamp = Date.now()): Record<string, string> => {
    const serialized = JSON.stringify(body);
    return {
      "X-Timestamp": String(timestamp),
      "X-Signature": sign(null, Buffer.from(`${timestamp}.${serialized}`), signingPrivateKey).toString("base64"),
    };
  };

  it("requires a valid Ed25519 signature for the internal write route", async () => {
    const episode = baseEpisode({ episodeId: "signed-episode" });
    expect((await request("/signed/repair-episodes", "POST", episode)).status).toBe(401);
    expect((await request("/signed/repair-episodes", "POST", episode, {
      ...signedHeaders(episode), "X-Signature": "not-a-signature",
    })).status).toBe(401);
    expect((await request("/signed/repair-episodes", "POST", episode, signedHeaders(episode))).status).toBe(201);
  });

  it("writes idempotently and rejects a conflicting retry", async () => {
    const episode = baseEpisode();
    const created = await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", episode);
    expect(created.status).toBe(201);
    expect(await created.json()).toMatchObject({ duplicate: false, episode: { episodeId: episode.episodeId } });

    const duplicate = await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", episode);
    expect(duplicate.status).toBe(200);
    expect(await duplicate.json()).toMatchObject({ duplicate: true });

    const count = await db.query<{ count: number }>("SELECT COUNT(*) AS count FROM workflow_healing_outcomes WHERE action = 'repair_episode'");
    expect(Number(count[0]?.count)).toBe(1);

    const conflict = await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", { ...episode, action: "adjust-timeout" });
    expect(conflict.status).toBe(409);
  });

  it("enforces the MySQL VARCHAR(190) workflow and node identifier boundary", async () => {
    const identifier = "n".repeat(190);
    const accepted = await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", baseEpisode({
      episodeId: "boundary-190",
      flowId: identifier,
      workflowId: identifier,
      nodeId: identifier,
    }));
    expect(accepted.status).toBe(201);

    const rejected = await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", baseEpisode({
      episodeId: "boundary-191",
      workflowId: `${identifier}x`,
      nodeId: `${identifier}x`,
    }));
    expect(rejected.status).toBe(400);
    expect(await rejected.json()).toMatchObject({ error: "Bad Request" });
  });

  it("validates the redacted episode contract before persistence", async () => {
    const missing = { ...baseEpisode() } as Record<string, unknown>;
    delete missing.action;
    expect((await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", missing)).status).toBe(400);
    expect((await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", { ...baseEpisode(), resolution: "unknown" })).status).toBe(400);
    expect((await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", { ...baseEpisode(), source: "other" })).status).toBe(400);
  });

  it("accepts manifest and mechanism evidence while preserving the legacy payload", async () => {
    const manifestDigest = `sha256:${"a".repeat(64)}`;
    const accepted = await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", baseEpisode({
      episodeId: "experiment-evidence",
      evidence: {
        experimentArm: "candidate",
        experimentId: "exp-2026-12-31:candidate",
        manifestDigest,
        mechanismRevisionId: "candidate:r7",
        pairKey: "wf-1|flow-1|node-1|timeout",
        artifactRefs: ["artifact://episode/1", "artifact://episode/1"],
        traceRefs: ["trace-1"],
      },
    }));
    expect(accepted.status).toBe(201);
    expect(await accepted.json()).toMatchObject({
      episode: { evidence: {
        experimentArm: "candidate",
        experimentId: "exp-2026-12-31:candidate",
        manifestDigest,
        mechanismRevisionId: "candidate:r7",
      } },
    });
    const row = await db.query<{ evidence_json: string }>("SELECT evidence_json FROM workflow_healing_outcomes WHERE event_key = ?", ["experiment-evidence"]);
    expect(JSON.parse(row[0]!.evidence_json)).toMatchObject({
      evidence: {
        experimentArm: "candidate",
        experimentId: "exp-2026-12-31:candidate",
        manifestDigest,
        mechanismRevisionId: "candidate:r7",
        pairKey: "wf-1|flow-1|node-1|timeout",
        artifactRefs: ["artifact://episode/1"],
        traceRefs: ["trace-1"],
      },
    });

    const legacy = await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", baseEpisode({
      episodeId: "legacy-experiment-evidence",
      evidence: { experimentArm: "baseline", pairKey: "legacy-pair" },
    }));
    expect(legacy.status).toBe(201);
    const legacyRow = await db.query<{ evidence_json: string }>("SELECT evidence_json FROM workflow_healing_outcomes WHERE event_key = ?", ["legacy-experiment-evidence"]);
    expect(JSON.parse(legacyRow[0]!.evidence_json)).not.toHaveProperty("evidence.experimentId");
    expect(JSON.parse(legacyRow[0]!.evidence_json)).not.toHaveProperty("evidence.manifestDigest");

    const rejected = await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", baseEpisode({
      episodeId: "experiment-evidence-invalid-arm",
      evidence: { experimentArm: "unknown", artifactRefs: ["\u0000bad"] } as never,
    }));
    expect(rejected.status).toBe(400);
  });

  it("rejects malformed manifest and mechanism evidence identifiers and digests", async () => {
    const invalidCases: Array<[string, unknown]> = [
      ["experimentId", "-exp-1"],
      ["experimentId", "exp with spaces"],
      ["experimentId", `e${"x".repeat(256)}`],
      ["experimentId", "exp\n1"],
      ["manifestDigest", "sha256:" + "A".repeat(64)],
      ["manifestDigest", "sha256:" + "a".repeat(63)],
      ["manifestDigest", "a".repeat(64)],
      ["mechanismRevisionId", ".candidate"],
      ["mechanismRevisionId", "candidate revision"],
      ["mechanismRevisionId", `r${"x".repeat(256)}`],
      ["mechanismRevisionId", "candidate\u0000r7"],
      ["experimentId", null],
      ["manifestDigest", null],
      ["mechanismRevisionId", null],
    ];

    for (const [index, [field, value]] of invalidCases.entries()) {
      const response = await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", baseEpisode({
        episodeId: `invalid-${field}-${index}`,
        evidence: { [field]: value } as never,
      }));
      expect(response.status, `${field}=${String(value)}`).toBe(400);
      expect(await response.json()).toMatchObject({ message: `invalid evidence.${field}` });
    }
  });

  it("serves workflow-scoped statistics and recent episodes", async () => {
    const episodes = [
      baseEpisode({ episodeId: "rescued", workflowId: "wf-a", flowId: "flow-a", createdAt: 1_700_000_001_000 }),
      baseEpisode({ episodeId: "failed", workflowId: "wf-a", flowId: "flow-b", resolution: "failed", succeeded: false, createdAt: 1_700_000_002_000 }),
      baseEpisode({ episodeId: "proposed", workflowId: "wf-a", phase: "proposed", resolution: "not-applied", applied: false, succeeded: false, createdAt: 1_700_000_003_000 }),
    ];
    for (const episode of episodes) {
      expect((await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", episode)).status).toBe(201);
    }

    const listed = await request("/api/workflows/wf-a/guardian-rsi/episodes?flowId=flow-a", "GET", undefined, { "X-User-Id": "viewer" });
    expect(listed.status).toBe(200);
    expect(await listed.json()).toMatchObject({ total: 1, episodes: [{ episodeId: "rescued" }] });

    const statsResponse = await request("/api/workflows/wf-a/guardian-rsi/stats", "GET", undefined, { "X-User-Id": "viewer" });
    expect(statsResponse.status).toBe(200);
    expect((await statsResponse.json()).stats).toMatchObject({
      total: 3, received: 3, applied: 2, succeeded: 1, failed: 1, rescued: 1,
      proposed: 1, settled: 2, rescueRate: 0.5,
    });
  });

  it("returns only the redacted allowlist from an episode detail route", async () => {
    await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", baseEpisode({
      episodeId: "detail-redacted", workflowId: "wf-a", proposedFailureReason: "private reason",
      runId: "private-run", evidence: { errorClass: "SecretError", failureReason: "private evidence", rescueAttempt: true },
    }));
    const response = await request("/api/workflows/wf-a/guardian-rsi/episodes/detail-redacted", "GET", undefined, { "X-User-Id": "viewer" });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ episode: {
      episodeId: "detail-redacted", workflowId: "wf-a", nodeId: "node-1", resolution: "rescued",
      analysisLatencyMs: 12, failureSignature: "timeout:v1",
    } });
  });

  it("computes settled recurrence and lesson precision without cross-workflow or degraded rows", async () => {
    const episodes = [
      baseEpisode({ episodeId: "rescue-a", workflowId: "wf-a", failureSignature: "sig-a", lessonIdHit: "lesson-good", createdAt: 1_700_000_001_000 }),
      baseEpisode({ episodeId: "rescue-b", workflowId: "wf-a", failureSignature: "sig-b", lessonIdHit: null, createdAt: 1_700_000_002_000 }),
      baseEpisode({ episodeId: "later-failure", workflowId: "wf-a", failureSignature: "sig-a", resolution: "failed", succeeded: false, lessonIdHit: "lesson-bad", createdAt: 1_700_000_003_000 }),
      baseEpisode({ episodeId: "other-workflow", workflowId: "wf-other", failureSignature: "sig-b", lessonIdHit: "lesson-good", createdAt: 1_700_000_004_000 }),
      baseEpisode({ episodeId: "degraded", workflowId: "wf-a", failureSignature: "sig-a", phase: "settled", resolution: "analysis-degraded", applied: false, succeeded: false, lessonIdHit: "lesson-degraded", createdAt: 1_700_000_005_000 }),
      baseEpisode({ episodeId: "proposed", workflowId: "wf-a", failureSignature: "sig-b", phase: "proposed", resolution: "not-applied", applied: false, succeeded: false, lessonIdHit: "lesson-proposed", createdAt: 1_700_000_006_000 }),
    ];
    for (const episode of episodes) {
      expect((await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", episode)).status).toBe(201);
    }

    const response = await request("/api/workflows/wf-a/guardian-rsi/stats", "GET", undefined, { "X-User-Id": "viewer" });
    expect(response.status).toBe(200);
    expect((await response.json()).stats).toMatchObject({
      failureSignatureRecurrenceNumerator: 1,
      failureSignatureRecurrenceDenominator: 2,
      failureSignatureRecurrenceRate: 0.5,
      lessonPrecisionNumerator: 1,
      lessonPrecisionDenominator: 2,
      lessonPrecision: 0.5,
    });
  });

  it("computes recovery latency, fallback rate, and rescue cost proxy", async () => {
    const episodes = [
      baseEpisode({ episodeId: "proposal-metric", workflowId: "wf-a", flowId: "flow-m", nodeId: "node-m", phase: "proposed", resolution: "not-applied", applied: false, succeeded: false, createdAt: 1_700_000_000_000 }),
      baseEpisode({ episodeId: "rescue-metric", workflowId: "wf-a", flowId: "flow-m", nodeId: "node-m", attempt: 2, phase: "settled", resolution: "rescued", applied: true, succeeded: true, analysisLatencyMs: 120, createdAt: 1_700_000_002_500 }),
      baseEpisode({ episodeId: "degraded-metric", workflowId: "wf-a", phase: "settled", resolution: "analysis-degraded", applied: false, succeeded: false, analysisStatus: "timed-out", createdAt: 1_700_000_003_000 }),
    ];
    for (const episode of episodes) expect((await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", episode)).status).toBe(201);
    const response = await request("/api/workflows/wf-a/guardian-rsi/stats", "GET", undefined, { "X-User-Id": "viewer" });
    expect(response.status).toBe(200);
    expect((await response.json()).stats).toMatchObject({
      timeToRecoveryMsNumerator: 2_500, timeToRecoveryMsDenominator: 1, timeToRecoveryMs: 2_500,
      fallbackNumerator: 1, fallbackDenominator: 3, fallbackRate: 0.3333,
      costPerRescueMsNumerator: 120, costPerRescueMsDenominator: 1, costPerRescueMs: 120,
    });
  });

  it("pairs recovery only within an execution and strictly after the proposal", async () => {
    const episodes = [
      baseEpisode({ episodeId: "pair-proposal-1", workflowId: "wf-a", flowId: "flow-pair", runId: "run-pair", nodeId: "node-pair", attempt: 1, phase: "proposed", resolution: "not-applied", applied: false, succeeded: false, createdAt: 1_700_000_000_000 }),
      baseEpisode({ episodeId: "pair-proposal-2", workflowId: "wf-a", flowId: "flow-pair", runId: "run-pair", nodeId: "node-pair", attempt: 1, phase: "proposed", resolution: "not-applied", applied: false, succeeded: false, createdAt: 1_700_000_001_000 }),
      baseEpisode({ episodeId: "pair-rescue-1", workflowId: "wf-a", flowId: "flow-pair", runId: "run-pair", nodeId: "node-pair", attempt: 2, phase: "settled", resolution: "rescued", applied: true, succeeded: true, createdAt: 1_700_000_002_000 }),
      baseEpisode({ episodeId: "pair-rescue-2", workflowId: "wf-a", flowId: "flow-pair", runId: "run-pair", nodeId: "node-pair", attempt: 2, phase: "settled", resolution: "rescued", applied: true, succeeded: true, createdAt: 1_700_000_003_000 }),
      baseEpisode({ episodeId: "cross-run-proposal", workflowId: "wf-a", flowId: "flow-other", runId: "run-other", nodeId: "node-pair", attempt: 1, phase: "proposed", resolution: "not-applied", applied: false, succeeded: false, createdAt: 1_700_000_004_000 }),
      baseEpisode({ episodeId: "same-time-rescue", workflowId: "wf-a", flowId: "flow-other", runId: "run-other", nodeId: "node-pair", attempt: 2, phase: "settled", resolution: "rescued", applied: true, succeeded: true, createdAt: 1_700_000_004_000 }),
      baseEpisode({ episodeId: "unmatched-rescue", workflowId: "wf-a", flowId: "flow-unmatched", runId: "run-unmatched", nodeId: "node-pair", attempt: 2, phase: "settled", resolution: "rescued", applied: true, succeeded: true, createdAt: 1_700_000_005_000 }),
    ];
    for (const episode of episodes) expect((await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", episode)).status).toBe(201);
    const response = await request("/api/workflows/wf-a/guardian-rsi/stats", "GET", undefined, { "X-User-Id": "viewer" });
    expect(response.status).toBe(200);
    expect((await response.json()).stats).toMatchObject({
      timeToRecoveryMsNumerator: 4_000,
      timeToRecoveryMsDenominator: 2,
      timeToRecoveryMs: 2_000,
    });
  });

  it("returns zero for empty lesson and recurrence populations", async () => {
    const response = await request("/api/workflows/wf-a/guardian-rsi/stats", "GET", undefined, { "X-User-Id": "viewer" });
    expect(response.status).toBe(200);
    expect((await response.json()).stats).toMatchObject({
      failureSignatureRecurrenceNumerator: 0,
      failureSignatureRecurrenceDenominator: 0,
      failureSignatureRecurrenceRate: 0,
      lessonPrecisionNumerator: 0,
      lessonPrecisionDenominator: 0,
      lessonPrecision: 0,
    });
  });

  it("requires explicit global scope and administrator access", async () => {
    await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", baseEpisode({ episodeId: "global" }));
    expect((await request("/api/workflows/guardian-rsi/episodes")).status).toBe(400);
    expect((await request("/api/workflows/guardian-rsi/episodes?scope=all")).status).toBe(403);
    expect((await request("/api/workflows/guardian-rsi/episodes?scope=all", "GET", undefined, { "X-Test-Admin": "true" })).status).toBe(200);
  });

  it("serves mechanism versions through the same workflow ACL and admin global gate", async () => {
    const repo = new GuardianRsiRepository(db);
    await repo.upsertMechanism({
      mechanismId: "guardian-policy", revision: "candidate-7", workflowId: "workflow-1",
      status: "candidate", policyDigest: "sha256:candidate-7", operatorCatalogDigest: "ops-7",
      provenance: { experimentId: "exp-7" }, createdAt: 1_700_000_000_000, updatedAt: 1_700_000_001_000,
    });
    const scoped = await request("/api/workflows/workflow-1/guardian-rsi/mechanisms", "GET", undefined, { "X-User-Id": "viewer" });
    expect(scoped.status).toBe(200);
    expect(await scoped.json()).toMatchObject({
      mechanisms: expect.arrayContaining([
        expect.objectContaining({ revision: "candidate-7", workflowId: "workflow-1", status: "candidate" }),
        expect.objectContaining({ revision: "1", workflowId: null, status: "baseline" }),
      ]),
      semantics: { promotion: expect.stringContaining("read-only") },
    });
    expect((await request("/api/workflows/guardian-rsi/mechanisms?scope=all")).status).toBe(403);
    const global = await request("/api/workflows/guardian-rsi/mechanisms?scope=all", "GET", undefined, { "X-Test-Admin": "true" });
    expect(global.status).toBe(200);
    expect((await global.json()).mechanisms).toEqual(expect.arrayContaining([
      expect.objectContaining({ mechanismId: "guardian-policy", revision: "1", workflowId: null }),
    ]));
  });

  it("returns an error response when the workflow permission lookup fails", async () => {
    const response = await request("/api/broken-workflows/wf-a/guardian-rsi/stats", "GET", undefined, { "X-User-Id": "viewer" });
    expect(response.status).toBe(500);
    expect(await response.json()).toMatchObject({ error: "Internal Server Error", message: "permission database unavailable" });
  });

  it("keeps workflow reads behind the workflow ACL", async () => {
    await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", baseEpisode({ episodeId: "acl-allowed", workflowId: "workflow-1" }));
    await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", baseEpisode({ episodeId: "acl-denied", workflowId: "workflow-2" }));
    expect((await request("/api/workflows/workflow-1/guardian-rsi/episodes")).status).toBe(401);
    expect((await request("/api/workflows/workflow-1/guardian-rsi/episodes", "GET", undefined, { "X-User-Id": "viewer" })).status).toBe(200);
    expect((await request("/api/workflows/workflow-2/guardian-rsi/episodes", "GET", undefined, { "X-User-Id": "viewer" })).status).toBe(403);
  });
});
