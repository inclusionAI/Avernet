import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import express from "express";
import { generateKeyPairSync, sign } from "node:crypto";
import Database from "better-sqlite3";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { createRequiredInternalEngineSignature } from "@avernet/clawweb-shared/server/middleware/internal-engine-signature";
import { GuardianRsiRepository } from "../../repositories/guardian-rsi-repository.js";
import { createGuardianRsiInternalRouter, createGuardianRsiRouter } from "../guardian-rsi.js";
import { createGuardianRsiExperimentRouter } from "../guardian-rsi-experiment.js";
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
  const failingRepo = {
    recordRepairEpisode: async () => { throw new Error("database secret/internal detail"); },
    listRepairEpisodeListItems: async () => { throw new Error("database secret/internal detail"); },
    getRepairEpisodeStats: async () => { throw new Error("database secret/internal detail"); },
    listMechanisms: async () => { throw new Error("database secret/internal detail"); },
    findRepairEpisode: async () => { throw new Error("database secret/internal detail"); },
  } as unknown as GuardianRsiRepository;
  const workingPermissionRepo = {
    getViewByIdsForOwner: async () => ({ restrictedIds: new Set(["workflow-1"]), viewableIds: new Set(["workflow-1", "wf-a"]) }),
  } as never;
  app.use("/api/workflows", createGuardianRsiExperimentRouter(repo, workingPermissionRepo));
  app.use("/api/failing-internal/guardian-rsi", createGuardianRsiInternalRouter(failingRepo, { auth: (_req, _res, next) => next() }));
  app.use("/api/failing-workflows", createGuardianRsiRouter(failingRepo, workingPermissionRepo));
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

  it("accepts complete Unicode evidence keys and rejects split UTF-16 before storing or exporting", async () => {
    const split = "x".repeat(511) + "\ud83d";
    const validKey = "x".repeat(510) + "🐾";
    const generated = baseEpisode({ evidence: { pairKey: validKey } });
    const ingest = (value: GuardianRepairEpisode) => request("/signed/repair-episodes", "POST", value, signedHeaders(value));
    expect((await ingest(generated)).status).toBe(201);
    for (const change of [{ episodeId: "split-key", evidence: { pairKey: split } }, { episodeId: "bad-flow", flowId: "\udc3e" }, { episodeId: "\ud83d" }]) {
      expect((await ingest({ ...generated, ...change })).status).toBe(400);
    }
    const path = "/api/workflows/workflow-1/guardian-rsi/experiments/export?format=json";
    const read = () => request(path, "GET", undefined, { "X-User-Id": "viewer" });
    const good = await read();
    expect(good.status).toBe(200);
    expect((await good.json()).episodes.map(entry => entry.pairKey)).toEqual(["workflow-1|legacy|" + "x".repeat(510) + "%F0%9F%90%BE"]);
    // SQLite keeps the raw historical JSON escapes even if the string is not Unicode scalar text.
    await db.exec("UPDATE workflow_healing_outcomes SET evidence_json = ? WHERE event_key = ?", [
      JSON.stringify({ ...generated, evidence: { pairKey: split } }), generated.episodeId,
    ]);
    expect((await read()).status).toBe(409);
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

  describe("signed bot evidence replays", () => {
    const post = (body: unknown) => request("/signed/repair-episodes", "POST", body, signedHeaders(body));
    const outcomes = () => db.query<{ evidence_json: string }>("SELECT * FROM workflow_healing_outcomes ORDER BY id");

    // a5eac76af1 (#5881's parent): the route emitted these keys in this order,
    // omitting both bot aliases, and the repository stored JSON.stringify(episode).
    // Keep this fixture independent of the current route, writer and baseEpisode.
    const legacy = {
      episodeId: "legacy-bot-replay", phase: "settled", resolution: "rescued", flowId: "flow-1",
      workflowId: "workflow-1", runId: "run-1", nodeId: "node-1", executorType: "http",
      attempt: 1, maxAttempts: 2, failureSignature: "timeout:v1", observedFailureMode: "timeout",
      proposedFailureReason: "timeout", action: "retry", lessonIdHit: null, analysisStatus: "succeeded",
      applied: true, succeeded: true, analysisLatencyMs: 12, createdAt: 1_700_000_000_000,
      source: "clawmind-guardian", scope: "attempt",
      evidence: {
        errorClass: "TimeoutError", failureReason: "timeout", rescueAttempt: true, experimentArm: "candidate",
        experimentId: "exp-1", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "guardian:r1",
        pairKey: "pair-1", artifactRefs: ["artifact-1"], traceRefs: ["trace-1"],
      },
    } satisfies GuardianRepairEpisode;
    async function seedLegacy(episode: GuardianRepairEpisode = legacy) {
      await db.exec(`INSERT INTO workflow_healing_outcomes
        (outcome_id, event_key, workflow_id, node_id, action, applied, succeeded, verdict, created_by, gmt_create, gmt_modified, evidence_json)
        VALUES (?, ?, ?, ?, 'repair_episode', 1, 1, 'rescued', 'clawmind-guardian', ?, ?, ?)`, [
        episode.episodeId, episode.episodeId, episode.workflowId, episode.nodeId,
        episode.createdAt / 1000, episode.createdAt / 1000, JSON.stringify(episode),
      ]);
    }

    it.each([
      { alias: "botId", shape: "full evidence", stored: legacy },
      { alias: "bot_id", shape: "full evidence", stored: legacy },
      // Bot-only wire evidence produced {}, not null, before #5881.
      { alias: "botId", shape: "empty evidence", stored: { ...legacy, evidence: {} } },
    ])("acknowledges a pre-#5881 replay with $alias ($shape) without backfilling the bot", async ({ alias, stored }) => {
      await seedLegacy(stored);
      const before = await outcomes();
      expect(before).toHaveLength(1);
      const response = await post({ ...stored, evidence: { [alias]: "bot-a", ...stored.evidence } });
      expect(response.status).toBe(200);
      expect(await response.json()).toEqual({ duplicate: true, episode: stored });
      expect(await outcomes()).toEqual(before); // Includes row id, timestamps and exact evidence_json bytes.
    });

    it.each([
      ["evidence", { evidence: { ...legacy.evidence, botId: "bot-a", traceRefs: ["trace-2"] } }],
      ["business field", { evidence: { ...legacy.evidence, botId: "bot-a" }, action: "adjust-timeout" }],
    ] as const)("rejects a legacy replay that changes another %s", async (_label, changes) => {
      await seedLegacy();
      const before = await outcomes();
      expect((await post({ ...legacy, ...changes })).status).toBe(409);
      expect(await outcomes()).toEqual(before);
    });

    it.each([
      ["different values", { botId: "bot-a", bot_id: "bot-b" }],
      ["null camel", { botId: null }], ["null snake", { bot_id: null }],
      ["null camel with valid snake", { botId: null, bot_id: "bot-a" }],
      ["valid camel with null snake", { botId: "bot-a", bot_id: null }],
    ] as const)("rejects %s before writing an outcome", async (_label, aliases) => {
      const response = await post({ ...baseEpisode(), evidence: { rescueAttempt: true, ...aliases } });
      expect.soft(response.status).toBe(400);
      expect(await outcomes()).toHaveLength(0);
    });

    it.each([
      ["camel", { botId: "bot-a" }], ["snake", { bot_id: "bot-a" }],
      ["equal aliases", { botId: "bot-a", bot_id: "bot-a" }],
    ] as const)("persists one canonical bot from %s and accepts its equivalent replay", async (_label, aliases) => {
      const episode = baseEpisode({ evidence: { rescueAttempt: true, botId: "bot-a" } });
      const created = await post({ ...episode, evidence: { rescueAttempt: true, ...aliases } });
      expect(created.status).toBe(201);
      const before = await outcomes();
      expect(before).toHaveLength(1);
      expect(JSON.parse(before[0]!.evidence_json).evidence).toEqual(episode.evidence);
      const duplicate = await post(episode);
      expect(duplicate.status).toBe(200);
      expect(await duplicate.json()).toMatchObject({ duplicate: true, episode });
      expect(await outcomes()).toEqual(before);
    });

    it("rejects replacing or removing a previously recorded bot", async () => {
      const episode = baseEpisode({ evidence: { rescueAttempt: true, botId: "bot-a" } });
      expect((await post(episode)).status).toBe(201);
      const before = await outcomes();
      for (const evidence of [{ rescueAttempt: true, botId: "bot-b" }, { rescueAttempt: true }]) {
        expect((await post({ ...episode, evidence })).status).toBe(409);
        expect(await outcomes()).toEqual(before);
      }
    });

    it("rejects adding a bot to a no-bot episode created by the current writer", async () => {
      // Same episode as the SQL fixture: only the writer generation is different.
      expect((await post(legacy)).status).toBe(201);
      const before = await outcomes();
      expect((await post(legacy)).status).toBe(200);
      expect((await post({ ...legacy, evidence: { ...legacy.evidence, botId: "bot-a" } })).status).toBe(409);
      expect(await outcomes()).toEqual(before);
    });
  });

  it("round-trips diagnostic text from new and historical episodes through list, experiment and export", async () => {
    const evidence = { errorClass: "", failureReason: "retry timed out\r\nwaiting for response" };
    const historical = baseEpisode({ episodeId: "legacy-diagnostic", proposedFailureReason: evidence.failureReason, evidence });
    // Seed the old writer's bytes, not a row created by today's validator.
    await db.exec(`INSERT INTO workflow_healing_outcomes
      (outcome_id, event_key, workflow_id, node_id, action, applied, succeeded, verdict, created_by, gmt_create, gmt_modified, evidence_json)
      VALUES (?, ?, ?, ?, 'repair_episode', 1, 1, 'rescued', 'clawmind-guardian', ?, ?, ?)`, [
      historical.episodeId, historical.episodeId, historical.workflowId, historical.nodeId,
      historical.createdAt / 1000, historical.createdAt / 1000, JSON.stringify(historical),
    ]);
    const current = baseEpisode({ episodeId: "new-diagnostic", evidence });
    for (const [episode, status] of [[current, 201], [historical, 200]] as const) {
      const response = await request("/signed/repair-episodes", "POST", episode, signedHeaders(episode));
      expect(response.status).toBe(status);
      expect(await response.json()).toMatchObject({ duplicate: status === 200, episode: { evidence } });
    }
    const read = async (suffix: string) => {
      const response = await request(`/api/workflows/workflow-1/guardian-rsi/${suffix}`, "GET", undefined, { "X-User-Id": "viewer" });
      expect(response.status).toBe(200);
      return response.json();
    };
    const listed = await read("episodes");
    const { experiment } = await read("experiments");
    const exported = await read("experiments/export?format=json");
    expect(listed.total).toBe(2);
    expect(experiment.overall.sampleSize).toBe(2);
    for (const rows of [listed.episodes, experiment.references.episodeRefs, exported.episodes]) {
      expect(rows.map((row: { episodeId: string }) => row.episodeId).sort()).toEqual([historical.episodeId, current.episodeId]);
      expect(JSON.stringify(rows)).not.toContain("waiting for response");
    }
  });

  it.each([
    ["mismatched workflow", { workflowId: "workflow-1" }],
    ["conflicting bot aliases", { evidence: { botId: "bot-a", bot_id: "bot-b" } }],
  ] as const)("isolates a historical row with %s to its SQL workflow and time range", async (_label, malformed) => {
    const start = 1_700_000_000_000;
    for (const [id, owner, at, changes] of [
      ["alias-row", "wf-a", start, { evidence: { bot_id: "bot-a" } }],
      ["bad-row", "wf-a", start + 2000, malformed],
      ["other-row", "workflow-1", start, { evidence: { botId: "bot-b" } }],
    ] as const) {
      const payload = { ...baseEpisode({ episodeId: id, workflowId: owner, createdAt: at }), ...changes };
      await db.exec(`INSERT INTO workflow_healing_outcomes
        (outcome_id, event_key, workflow_id, node_id, action, applied, succeeded, verdict, created_by, gmt_create, gmt_modified, evidence_json)
        VALUES (?, ?, ?, ?, 'repair_episode', 1, 1, 'rescued', 'clawmind-guardian', ?, ?, ?)`,
      [id, id, owner, payload.nodeId, at / 1000, at / 1000, JSON.stringify(payload)]);
    }
    const read = (owner: string, path: string) => request(`/api/workflows/${owner}/guardian-rsi/${path}`, "GET", undefined, { "X-User-Id": "viewer" });
    for (const [owner, id] of [["wf-a", "alias-row"], ["workflow-1", "other-row"]]) {
      const list = await read(owner, "episodes");
      expect(list.status).toBe(200);
      expect((await list.json()).episodes).toMatchObject([{ episodeId: id, workflowId: owner }]);
    }
    for (const path of ["experiments", "experiments/export?format=json", "experiments/export?format=csv"]) {
      const rejected = await read("wf-a", path);
      expect(rejected.status).toBe(409);
      expect(await rejected.json()).toMatchObject({ error: "Conflict" });
    }
    // The same bad row cannot enter the other workflow, or poison an earlier window.
    for (const [owner, query, id, botId] of [["workflow-1", "", "other-row", "bot-b"], ["wf-a", `&toMs=${start}`, "alias-row", "bot-a"]]) {
      const exported = await read(owner, `experiments/export?format=json${query}`);
      expect(exported.status).toBe(200);
      expect((await exported.json()).episodes).toMatchObject([{ episodeId: id, workflowId: owner, botId }]);
    }
    const csv = await read("wf-a", `experiments/export?format=csv&toMs=${start}`);
    expect(csv.status).toBe(200);
    expect(await csv.text()).toContain(",bot-a,alias-row,wf-a,");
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
    for (const overrides of [{ applied: "true" }, { nodeId: "node\n1" }, { evidence: { errorClass: 12 } },
      { evidence: { failureReason: false } }, { evidence: { failureReason: "invalid\u0000text" } }]) {
      expect((await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", { ...baseEpisode(), ...overrides })).status).toBe(400);
    }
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

  it("returns only the independent list allowlist and never exposes internal evidence", async () => {
    const episode = baseEpisode({
      episodeId: "list-redacted",
      workflowId: "wf-a",
      runId: "private-run",
      proposedFailureReason: "private proposed reason",
      evidence: {
        errorClass: "SecretError",
        failureReason: "private evidence reason",
        pairKey: "explicit-private-pair",
        artifactRefs: ["artifact://private"],
        traceRefs: ["trace-private"],
        rescueAttempt: true,
      },
    });
    expect((await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", episode)).status).toBe(201);

    const response = await request("/api/workflows/wf-a/guardian-rsi/episodes", "GET", undefined, { "X-User-Id": "viewer" });
    expect(response.status).toBe(200);
    const payload = await response.json();
    expect(payload.episodes).toEqual([{
      episodeId: "list-redacted",
      createdAt: episode.createdAt,
      workflowId: "wf-a",
      nodeId: "node-1",
      attempt: 1,
      maxAttempts: 2,
      failureSignature: "timeout:v1",
      action: "retry",
      lessonIdHit: null,
      resolution: "rescued",
      phase: "settled",
      executorType: "http",
    }]);
    expect(Object.keys(payload.episodes[0]).sort()).toEqual([
      "action", "attempt", "createdAt", "episodeId", "executorType", "failureSignature",
      "lessonIdHit", "maxAttempts", "nodeId", "phase", "resolution", "workflowId",
    ].sort());
    const serialized = JSON.stringify(payload);
    for (const secret of ["private proposed reason", "private evidence reason", "SecretError", "artifact://private", "trace-private", "explicit-private-pair", "private-run"]) {
      expect(serialized).not.toContain(secret);
    }
    expect(payload.episodes[0]).not.toHaveProperty("evidence");
    expect(payload.episodes[0]).not.toHaveProperty("proposedFailureReason");
    expect(payload.episodes[0]).not.toHaveProperty("pairKey");
  });

  it("returns a stable internal error while logging route failures server-side", async () => {
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      const responses = await Promise.all([
        request("/api/failing-internal/guardian-rsi/repair-episodes", "POST", baseEpisode({ episodeId: "route-error" })),
        request("/api/failing-workflows/wf-a/guardian-rsi/episodes", "GET", undefined, { "X-User-Id": "viewer" }),
        request("/api/failing-workflows/wf-a/guardian-rsi/stats", "GET", undefined, { "X-User-Id": "viewer" }),
        request("/api/failing-workflows/wf-a/guardian-rsi/mechanisms", "GET", undefined, { "X-User-Id": "viewer" }),
        request("/api/failing-workflows/wf-a/guardian-rsi/episodes/route-error", "GET", undefined, { "X-User-Id": "viewer" }),
      ]);
      for (const response of responses) {
        expect(response.status).toBe(500);
        const body = await response.json();
        expect(body).toEqual({ error: "Internal Server Error", message: "Internal error" });
        expect(JSON.stringify(body)).not.toContain("database secret/internal detail");
      }
      expect(errorSpy).toHaveBeenCalledTimes(5);
    } finally {
      errorSpy.mockRestore();
    }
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

  it("normalizes snake_case bot evidence for blast-radius statistics", async () => {
    const episode = baseEpisode({
      episodeId: "bot-radius",
      workflowId: "wf-a",
      evidence: { errorClass: "TimeoutError", rescueAttempt: true, bot_id: "bot-1" } as never,
    });
    expect((await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", episode)).status).toBe(201);
    const response = await request("/api/workflows/wf-a/guardian-rsi/stats", "GET", undefined, { "X-User-Id": "viewer" });
    expect(response.status).toBe(200);
    expect((await response.json()).stats.blastRadiusBotCount).toBe(1);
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
      timeToRecoveryP50Ms: 2_500, timeToRecoveryP95Ms: 2_500,
      learningGain: null,
      blastRadiusWorkflowCount: 1, blastRadiusBotCount: 0, blastRadiusRunCount: 1,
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

  it("computes learning gain and blast radius from assigned episode evidence without schema changes", async () => {
    const binding = {
      experimentId: "exp-learning-gain",
      manifestDigest: `sha256:${"a".repeat(64)}`,
      mechanismRevisionId: "guardian:r7",
    };
    const episodes = [
      baseEpisode({ episodeId: "baseline-rescue", workflowId: "wf-a", flowId: "flow-b", runId: "run-b", resolution: "rescued", evidence: { ...binding, experimentArm: "baseline", botId: "bot-1" } }),
      baseEpisode({ episodeId: "baseline-failure", workflowId: "wf-b", flowId: "flow-c", runId: "run-c", resolution: "failed", succeeded: false, evidence: { ...binding, experimentArm: "baseline", botId: "bot-2" } }),
      baseEpisode({ episodeId: "candidate-rescue", workflowId: "wf-c", flowId: "flow-d", runId: "run-d", resolution: "rescued", evidence: { ...binding, experimentArm: "candidate", botId: "bot-2" } }),
      baseEpisode({ episodeId: "candidate-failure", workflowId: "wf-a", flowId: "flow-e", runId: "run-e", resolution: "failed", succeeded: false, evidence: { ...binding, experimentArm: "candidate" } }),
    ];
    for (const episode of episodes) expect((await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", episode)).status).toBe(201);
    const response = await request("/api/workflows/guardian-rsi/stats?scope=all", "GET", undefined, { "X-Test-Admin": "true" });
    expect(response.status).toBe(200);
    expect((await response.json()).stats).toMatchObject({
      learningGain: 0,
      blastRadiusWorkflowCount: 3,
      blastRadiusBotCount: 2,
      blastRadiusRunCount: 4,
    });
  });

  it("returns no learning gain when assigned outcomes do not share one immutable binding", async () => {
    const digestA = `sha256:${"a".repeat(64)}`;
    const digestB = `sha256:${"b".repeat(64)}`;
    const episodes = [
      baseEpisode({
        episodeId: "baseline-bound-a", workflowId: "wf-a", resolution: "rescued",
        evidence: { experimentArm: "baseline", experimentId: "exp-a", manifestDigest: digestA, mechanismRevisionId: "guardian:r1" },
      }),
      baseEpisode({
        episodeId: "candidate-bound-b", workflowId: "wf-a", resolution: "failed", succeeded: false,
        evidence: { arm: "candidate", experimentId: "exp-b", manifestDigest: digestB, mechanismRevisionId: "guardian:r2" } as never,
      }),
    ];
    for (const item of episodes) expect((await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", item)).status).toBe(201);

    const response = await request("/api/workflows/wf-a/guardian-rsi/stats", "GET", undefined, { "X-User-Id": "viewer" });
    expect(response.status).toBe(200);
    expect((await response.json()).stats.learningGain).toBeNull();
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

  it("returns a stable error when the workflow permission lookup fails", async () => {
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      const response = await request("/api/broken-workflows/wf-a/guardian-rsi/stats", "GET", undefined, { "X-User-Id": "viewer" });
      expect(response.status).toBe(500);
      expect(await response.json()).toEqual({ error: "Internal Server Error", message: "Internal error" });
      expect(errorSpy).toHaveBeenCalledTimes(1);
    } finally {
      errorSpy.mockRestore();
    }
  });

  it("keeps workflow reads behind the workflow ACL", async () => {
    await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", baseEpisode({ episodeId: "acl-allowed", workflowId: "workflow-1" }));
    await request("/api/internal/workflows/guardian-rsi/repair-episodes", "POST", baseEpisode({ episodeId: "acl-denied", workflowId: "workflow-2" }));
    expect((await request("/api/workflows/workflow-1/guardian-rsi/episodes")).status).toBe(401);
    expect((await request("/api/workflows/workflow-1/guardian-rsi/episodes", "GET", undefined, { "X-User-Id": "viewer" })).status).toBe(200);
    expect((await request("/api/workflows/workflow-2/guardian-rsi/episodes", "GET", undefined, { "X-User-Id": "viewer" })).status).toBe(403);
  });
});
