import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import express from "express";
import Database from "better-sqlite3";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { GuardianRsiRepository } from "../../repositories/guardian-rsi-repository.js";
import { createGuardianRsiRouter } from "../guardian-rsi.js";
import { createGuardianRsiExperimentRouter } from "../guardian-rsi-experiment.js";
import type { GuardianRepairEpisode } from "../../contracts/guardian-rsi.js";

let db: SqliteDatabase;
let repo: GuardianRsiRepository;
let server: ReturnType<express.Application["listen"]> | null = null;
let baseUrl = "";

function episode(overrides: Partial<GuardianRepairEpisode> = {}): GuardianRepairEpisode {
  return {
    episodeId: "experiment-episode", phase: "settled", resolution: "rescued", flowId: "flow-1", workflowId: "wf-1",
    runId: "run-1", nodeId: "node-1", executorType: "http", attempt: 1, maxAttempts: 1,
    failureSignature: "timeout:v1", observedFailureMode: "timeout", proposedFailureReason: null, action: "retry",
    lessonIdHit: null, analysisStatus: "succeeded", applied: true, succeeded: true, analysisLatencyMs: 10,
    createdAt: 1_700_000_000_000, source: "clawmind-guardian", scope: "attempt", evidence: null, ...overrides,
  };
}

beforeEach(async () => {
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
  repo = new GuardianRsiRepository(db);
  const app = express();
  app.use(express.json());
  app.use((req, _res, next) => { req.isAdmin = req.header("X-Test-Admin") === "true"; next(); });
  const permissions = {
    getViewByIdsForOwner: async () => ({ restrictedIds: new Set(["wf-1"]), viewableIds: new Set(["wf-1"]) }),
  } as never;
  app.use("/api/workflows", createGuardianRsiExperimentRouter(repo, permissions), createGuardianRsiRouter(repo, permissions));
  app.use((error: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
    res.status(500).json({ error: "Internal Server Error", message: error instanceof Error ? error.message : String(error) });
  });
  await repo.recordRepairEpisode(episode({
    episodeId: "base", resolution: "failed", succeeded: false,
    evidence: { errorClass: "TimeoutError", experimentArm: "baseline", traceRefs: ["trace:base"] } as never,
  }));
  await repo.recordRepairEpisode(episode({
    episodeId: "candidate", evidence: { errorClass: "TimeoutError", experimentArm: "candidate", botId: "bot-1", artifactRefs: ["sha256:candidate"] } as never,
  }));
  server = await new Promise<ReturnType<express.Application["listen"]>>((resolve) => {
    const instance = app.listen(0, () => resolve(instance));
  });
  baseUrl = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

afterEach(async () => {
  const active = server;
  server = null;
  if (active) await new Promise<void>(resolve => active.close(() => resolve()));
  await db.close();
});

async function request(path: string, headers: Record<string, string> = {}): Promise<Response> {
  return fetch(`${baseUrl}${path}`, { headers });
}

describe("Guardian RSI Experiment View route", () => {
  it("returns a read-only evidence projection for a workflow", async () => {
    const response = await request("/api/workflows/wf-1/guardian-rsi/experiments", { "X-User-Id": "viewer" });
    expect(response.status).toBe(200);
    const body = await response.json();
    expect(body.experiment).toMatchObject({
      contractVersion: "guardian-rsi-experiment/v1",
      readOnly: true,
      deterministic: true,
      scope: { workflowId: "wf-1" },
      cohorts: {
        baseline: { sampleSize: 1, failed: 1 },
        candidate: { sampleSize: 1, rescued: 1 },
        holdout: { sampleSize: 0 },
      },
      pairedComparison: { pairCount: 1, comparablePairCount: 1, candidateWins: 1 },
      references: { artifactRefs: ["sha256:candidate"], truncated: false },
    });
    expect(body.experiment.references.episodeRefs).toEqual(expect.arrayContaining([
      expect.objectContaining({ episodeId: "base", detailPath: "/api/workflows/wf-1/guardian-rsi/episodes/base" }),
    ]));
    expect(body.experiment.references.traceRefs).toEqual([{ episodeId: "base", refs: ["trace:base"] }]);
  });

  it("requires explicit global scope and admin access for the global view", async () => {
    expect((await request("/api/workflows/guardian-rsi/experiments")).status).toBe(400);
    expect((await request("/api/workflows/guardian-rsi/experiments?scope=all")).status).toBe(403);
    expect((await request("/api/workflows/guardian-rsi/experiments?scope=all", { "X-Test-Admin": "true" })).status).toBe(200);
  });

  it("exports JSON, CSV, manifest, and config through the same read scope", async () => {
    const json = await request("/api/workflows/wf-1/guardian-rsi/experiments/export?format=json", { "X-User-Id": "viewer" });
    expect(json.status).toBe(200);
    expect(json.headers.get("content-disposition")).toContain("guardian-rsi-experiment-json.json");
    const jsonBody = await json.json();
    expect(jsonBody.experimentConfig).toMatchObject({ recorded: false, source: "derived-contract" });
    expect(jsonBody.episodes).toEqual(expect.arrayContaining([
      expect.objectContaining({ episodeId: "candidate", botId: "bot-1" }),
    ]));

    const csv = await request("/api/workflows/wf-1/guardian-rsi/experiments/export?format=csv", { "X-User-Id": "viewer" });
    expect(csv.status).toBe(200);
    expect(csv.headers.get("content-type")).toContain("text/csv");
    expect((await csv.text()).split("\n")[0]).toContain("rowType,arm,experimentId,manifestDigest,mechanismRevisionId,botId,episodeId,workflowId,flowId");

    const manifest = await request("/api/workflows/wf-1/guardian-rsi/experiments/export?format=manifest", { "X-User-Id": "viewer" });
    expect((await manifest.json()).artifacts).toEqual([{ ref: "sha256:candidate", kind: "artifact-ref" }]);

    const config = await request("/api/workflows/wf-1/guardian-rsi/experiments/export?format=config", { "X-User-Id": "viewer" });
    expect((await config.json()).scope).toEqual({ workflowId: "wf-1", fromMs: null, toMs: null });
  });

  it("traces a JSON-exported win to the two authorized settlements without selecting a later candidate", async () => {
    await repo.recordRepairEpisode(episode({ episodeId: "later-candidate", createdAt: 1_700_000_000_123,
      resolution: "failed", succeeded: false, evidence: { errorClass: "timeout", experimentArm: "candidate" } }));
    const viewer = { "X-User-Id": "viewer" };
    const prefix = "/api/workflows/wf-1/guardian-rsi";
    const exported = await request(`${prefix}/experiments/export?format=json`, viewer);
    expect(exported.status).toBe(200);
    const pkg = await exported.json();
    const paired = pkg.experiment.pairedComparison;
    const key = pkg.episodes.find((row: { episodeId: string }) => row.episodeId === "base").pairKey;
    expect(paired.pairs).toEqual([{ pairKey: key, baselineEpisodeId: "base", candidateEpisodeId: "candidate", outcome: "candidate-win" }]);
    for (const [id, resolution] of [[paired.pairs[0].baselineEpisodeId, "failed"], [paired.pairs[0].candidateEpisodeId, "rescued"]]) {
      const path = pkg.episodes.find((row: { episodeId: string }) => row.episodeId === id).detailPath;
      const detail = await request(path, viewer);
      expect(detail.status).toBe(200);
      expect((await detail.json()).episode).toMatchObject({ episodeId: id, workflowId: "wf-1", resolution });
      expect((await request(`/api/workflows/guardian-rsi/episodes/${id}?scope=all`, viewer)).status).toBe(403);
    }
  });

  it("rejects an otherwise valid candidate whose payload points to a real baseline episode", async () => {
    const damaged = episode({ episodeId: "base", evidence: { errorClass: "timeout", experimentArm: "candidate" } });
    await db.exec("UPDATE workflow_healing_outcomes SET evidence_json = ? WHERE event_key = ?", [JSON.stringify(damaged), "candidate"]);
    const viewer = { "X-User-Id": "viewer" };
    const root = "/api/workflows/wf-1/guardian-rsi";
    for (const path of ["/experiments", "/experiments/export?format=json"]) {
      const response = await request(root + path, viewer);
      expect(response.status).toBe(409);
      expect(await response.json()).toMatchObject({ error: "Conflict" });
    }
    expect((await (await request(`${root}/episodes/base`, viewer)).json()).episode.resolution).toBe("failed");
  });

  it("does not bypass global admin scope for exports", async () => {
    expect((await request("/api/workflows/guardian-rsi/experiments/export?format=json&scope=all")).status).toBe(403);
    expect((await request("/api/workflows/guardian-rsi/experiments/export?format=unknown&scope=all", { "X-Test-Admin": "true" })).status).toBe(400);
  });

  it("fails closed when a bounded evidence snapshot exceeds the supported limit", async () => {
    for (let index = 0; index < 199; index += 1) {
      await new GuardianRsiRepository(db).recordRepairEpisode(episode({
        episodeId: `extra-${index}`,
        flowId: `flow-${index}`,
        createdAt: 1_700_000_000_000 + index + 1,
        evidence: { experimentArm: "candidate" } as never,
      }));
    }
    const response = await request("/api/workflows/wf-1/guardian-rsi/experiments", { "X-User-Id": "viewer" });
    expect(response.status).toBe(413);
    expect(await response.json()).toMatchObject({ error: "Payload Too Large" });
  });

  it("does not expose repository exception details", async () => {
    vi.spyOn(repo, "getRepairEpisodeExperimentSnapshot").mockRejectedValue(new Error("database secret/internal detail"));

    const response = await request("/api/workflows/wf-1/guardian-rsi/experiments", { "X-User-Id": "viewer" });

    expect(response.status).toBe(500);
    expect(await response.json()).toEqual({ error: "Internal Server Error", message: "Internal error" });
  });

  it("fails closed when a malformed historical row is inside the bounded snapshot", async () => {
    const malformedRows = [
      ["malformed-json", "{not-json"],
      ["malformed-boolean", JSON.stringify({ ...episode({ episodeId: "malformed-boolean" }), applied: "false" })],
      ["malformed-enum", JSON.stringify({ ...episode({ episodeId: "malformed-enum" }), phase: "bogus" })],
    ] as const;
    for (const [id, evidenceJson] of malformedRows) {
      await db.exec(`INSERT INTO workflow_healing_outcomes
        (outcome_id, workflow_id, node_id, action, applied, succeeded, verdict, created_by, gmt_create, gmt_modified, evidence_json, event_key)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`, [
        id, "wf-1", "node-bad", "repair_episode", 0, 0, "failed", "clawmind-guardian",
        1_800_000_000, 1_800_000_000, evidenceJson, id,
      ]);
    }

    const response = await request("/api/workflows/wf-1/guardian-rsi/experiments", { "X-User-Id": "viewer" });

    expect(response.status).toBe(409);
    expect(await response.json()).toMatchObject({ error: "Conflict" });
  });

  it("rejects same-cardinality content changes against the snapshot fingerprint", async () => {
    const readSnapshot = repo.getRepairEpisodeExperimentSnapshot.bind(repo);
    vi.spyOn(repo, "getRepairEpisodeExperimentSnapshot").mockImplementation(async (options) => {
      const snapshot = await readSnapshot(options);
      const first = snapshot.rows[0];
      if (!first) throw new Error("expected seeded experiment episode");
      return {
        ...snapshot,
        // Preserve count and the original fingerprint/version to model a
        // content change after the snapshot was captured.
        rows: [{ ...first, failureSignature: "changed-after-snapshot" }, ...snapshot.rows.slice(1)],
      };
    });

    const response = await request("/api/workflows/wf-1/guardian-rsi/experiments", { "X-User-Id": "viewer" });
    expect(response.status).toBe(409);
    expect(await response.json()).toMatchObject({ error: "Conflict" });
  });
});
