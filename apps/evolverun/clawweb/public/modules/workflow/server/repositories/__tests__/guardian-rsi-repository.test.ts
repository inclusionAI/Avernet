import Database from "better-sqlite3";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { GuardianRsiRepository } from "../guardian-rsi-repository.js";
import type { GuardianRepairEpisode } from "../../contracts/guardian-rsi.js";

const episode = (overrides: Partial<GuardianRepairEpisode> = {}): GuardianRepairEpisode => ({
  episodeId: "episode-list-1",
  phase: "settled",
  resolution: "rescued",
  flowId: "flow-1",
  workflowId: "wf-a",
  runId: "private-run",
  nodeId: "node-1",
  executorType: "http",
  attempt: 1,
  maxAttempts: 2,
  failureSignature: "timeout:v1",
  observedFailureMode: "timeout",
  proposedFailureReason: "private proposed reason",
  action: "retry",
  lessonIdHit: null,
  analysisStatus: "succeeded",
  applied: true,
  succeeded: true,
  analysisLatencyMs: 12,
  createdAt: 1_700_000_000_000,
  source: "clawmind-guardian",
  scope: "attempt",
  evidence: {
    errorClass: "SecretError",
    failureReason: "private evidence reason",
    pairKey: "explicit-private-pair",
    artifactRefs: ["artifact://private"],
    traceRefs: ["trace-private"],
    rescueAttempt: true,
  },
  ...overrides,
});

describe("Guardian RSI repository episode projections", () => {
  it("returns the independent list allowlist without persisted evidence fields", async () => {
    const raw = new Database(":memory:");
    const db = new SqliteDatabase(raw);
    try {
      await runMigrations(db, "sqlite");
      const repo = new GuardianRsiRepository(db);
      await repo.recordRepairEpisode(episode());

      const result = await repo.listRepairEpisodeListItems({ workflowId: "wf-a" });

      expect(result.total).toBe(1);
      expect(result.rows).toEqual([{
        episodeId: "episode-list-1",
        createdAt: 1_700_000_000_000,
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
      expect(result.rows[0]).not.toHaveProperty("proposedFailureReason");
      expect(result.rows[0]).not.toHaveProperty("evidence");
      expect(result.rows[0]).not.toHaveProperty("pairKey");
    } finally {
      await db.close();
    }
  });

  it("checks stored diagnostic bounds without hiding valid blank text or accepting malformed history", async () => {
    const db = new SqliteDatabase(new Database(":memory:"));
    try {
      await runMigrations(db, "sqlite");
      const repo = new GuardianRsiRepository(db);
      const item = episode({ evidence: { failureReason: "", errorClass: "" } });
      await repo.recordRepairEpisode(item);
      const snapshot = () => repo.getRepairEpisodeExperimentSnapshot({ workflowId: item.workflowId });
      expect(await snapshot()).toMatchObject({ invalidRows: 0, rows: [{ evidence: item.evidence }] });
      // Exercise the historical reader independently of the write path.
      for (const changes of [{ evidence: { errorClass: "x".repeat(256) } }, { evidence: { failureReason: "x".repeat(2001) } },
        { phase: "other" }, { applied: "true" }, { flowId: "" }]) {
        await db.exec("UPDATE workflow_healing_outcomes SET evidence_json = ? WHERE event_key = ?", [
          JSON.stringify({ ...item, ...changes }), item.episodeId,
        ]);
        expect(await snapshot()).toMatchObject({ total: 1, invalidRows: 1, rows: [] });
      }
    } finally { await db.close(); }
  });

  it("decodes the historical bot alias without rewriting stored evidence or weakening its validation", async () => {
    const db = new SqliteDatabase(new Database(":memory:"));
    try {
      await runMigrations(db, "sqlite");
      const repo = new GuardianRsiRepository(db);
      const item = episode();
      await repo.recordRepairEpisode(item);
      // Early rows may omit the redundant JSON workflowId. The SQL column still owns the scope.
      const { workflowId, ...legacy } = item;
      const replaceEvidence = async (evidence: Record<string, unknown>) => {
        const json = JSON.stringify({ ...legacy, evidence });
        await db.exec("UPDATE workflow_healing_outcomes SET evidence_json = ? WHERE event_key = ?", [json, item.episodeId]);
        return json;
      };
      for (const evidence of [{ bot_id: "bot-1" }, { bot_id: "bot-1", botId: "bot-1" }]) {
        const json = await replaceEvidence(evidence);
        const stored = await repo.findRepairEpisode(item.episodeId);
        expect(stored?.workflowId).toBe(workflowId);
        expect(stored?.evidence).toEqual({ botId: "bot-1" });
        expect((await repo.getRepairEpisodeStats({ workflowId })).blastRadiusBotCount).toBe(1);
        expect(await db.query("SELECT evidence_json FROM workflow_healing_outcomes WHERE event_key = ?", [item.episodeId]))
          .toEqual([{ evidence_json: json }]);
      }
      for (const evidence of [{ bot_id: null }, { bot_id: "bad id" }, { bot_id: "bot-1", unknownField: true }]) {
        await replaceEvidence(evidence);
        expect(await repo.getRepairEpisodeExperimentSnapshot({ workflowId })).toMatchObject({ invalidRows: 1, rows: [] });
      }
      // Even an unscoped read cannot infer a missing SQL owner from valid JSON.
      await db.exec("UPDATE workflow_healing_outcomes SET workflow_id = NULL, evidence_json = ? WHERE event_key = ?", [JSON.stringify(item), item.episodeId]);
      expect(await repo.getRepairEpisodeExperimentSnapshot()).toMatchObject({ total: 1, invalidRows: 1, rows: [] });
    } finally { await db.close(); }
  });

  it("uses the arm alias and refuses learning gain without one immutable binding", async () => {
    const raw = new Database(":memory:");
    const db = new SqliteDatabase(raw);
    try {
      await runMigrations(db, "sqlite");
      const repo = new GuardianRsiRepository(db);
      const binding = {
        experimentId: "exp-alias",
        manifestDigest: `sha256:${"a".repeat(64)}`,
        mechanismRevisionId: "guardian:r1",
      };
      await repo.recordRepairEpisode(episode({
        episodeId: "alias-baseline", resolution: "failed", succeeded: false,
        evidence: { ...binding, arm: "baseline" } as never,
      }));
      await repo.recordRepairEpisode(episode({
        episodeId: "alias-candidate", evidence: { ...binding, arm: "candidate" } as never,
      }));
      expect((await repo.getRepairEpisodeStats()).learningGain).toBe(1);

      await repo.recordRepairEpisode(episode({
        episodeId: "second-binding", evidence: {
          ...binding, experimentId: "exp-other", arm: "candidate",
        } as never,
      }));
      expect((await repo.getRepairEpisodeStats()).learningGain).toBeNull();
    } finally {
      await db.close();
    }
  });
});

describe("Guardian RSI stored episode identity", () => {
  let db: SqliteDatabase;
  let repo: GuardianRsiRepository;

  beforeEach(async () => {
    db = new SqliteDatabase(new Database(":memory:"));
    await runMigrations(db, "sqlite");
    repo = new GuardianRsiRepository(db);
  });
  afterEach(async () => { await db.close(); });

  // Seed old writer bytes directly so the current writer cannot normalize the IDs.
  async function insertHistory(item: GuardianRepairEpisode, outcomeId: string, jsonIds: Record<string, unknown>) {
    const { episodeId: eventKey, ...payload } = item;
    await db.exec(`INSERT INTO workflow_healing_outcomes
      (outcome_id, event_key, workflow_id, node_id, action, applied, succeeded, verdict, gmt_create, gmt_modified, evidence_json)
      VALUES (?, ?, ?, ?, 'repair_episode', ?, ?, ?, ?, ?, ?)`, [
      outcomeId, eventKey, item.workflowId, item.nodeId, Number(item.applied), Number(item.succeeded), item.resolution,
      item.createdAt / 1000, item.createdAt / 1000, JSON.stringify({ ...payload, ...jsonIds }),
    ]);
  }

  it("does not link a rescued candidate to an existing failed episode in the same workflow", async () => {
    const failed = episode({ episodeId: "failed-baseline", resolution: "failed", succeeded: false,
      evidence: { experimentArm: "baseline", pairKey: "p" } });
    const rescued = episode({ episodeId: "rescued-candidate", evidence: { experimentArm: "candidate", pairKey: "p" } });
    await insertHistory(failed, failed.episodeId, { episodeId: failed.episodeId });
    await insertHistory(rescued, rescued.episodeId, { episodeId: failed.episodeId });

    const scope = { workflowId: failed.workflowId };
    expect(await repo.getRepairEpisodeExperimentSnapshot(scope)).toMatchObject({
      total: 2, invalidRows: 1, rows: [failed], stats: { total: 1, failed: 1, rescued: 0 },
    });
    expect((await repo.listRepairEpisodes(scope)).rows).toEqual([failed]);
    await expect(repo.findRepairEpisode(rescued.episodeId)).rejects.toThrow(/inconsistent episode identity/);
    expect(await repo.findRepairEpisode(failed.episodeId)).toEqual(failed);
  });

  it("uses the event key for missing legacy IDs and retains a separate SQL outcome ID", async () => {
    const missing = episode({ episodeId: "event-missing-json-id" });
    const canonical = episode({ episodeId: "event-canonical" });
    const alias = episode({ episodeId: "event-snake-case" });
    await insertHistory(missing, "outcome-missing-json-id", {});
    await insertHistory(canonical, "outcome-canonical", { episodeId: canonical.episodeId });
    await insertHistory(alias, "outcome-snake-case", { episode_id: alias.episodeId });

    const snapshot = await repo.getRepairEpisodeExperimentSnapshot({ workflowId: missing.workflowId });
    expect(snapshot.invalidRows).toBe(0);
    expect(snapshot.rows).toEqual([alias, canonical, missing]);
    for (const item of [missing, canonical, alias]) expect(await repo.findRepairEpisode(item.episodeId)).toEqual(item);
    expect(await repo.findRepairEpisode("outcome-missing-json-id")).toBeNull();
  });

  it("does not use outcome_id to repair a missing or invalid SQL event key", async () => {
    const item = episode();
    await insertHistory(item, "valid-outcome", {});
    const setKey = (key: string | null) => db.exec("UPDATE workflow_healing_outcomes SET event_key = ? WHERE outcome_id = ?", [key, "valid-outcome"]);
    const snapshot = () => repo.getRepairEpisodeExperimentSnapshot({ workflowId: item.workflowId });

    await setKey("not a valid key");
    expect(await snapshot()).toMatchObject({ total: 1, invalidRows: 1, rows: [] });
    expect(await repo.findRepairEpisode("valid-outcome")).toBeNull();
    await setKey(null); // Rows without an event key are outside the existing Guardian query scope.
    expect(await snapshot()).toMatchObject({ total: 0, invalidRows: 0, rows: [] });
    expect(await repo.findRepairEpisode("valid-outcome")).toBeNull();
  });

  it.each([
    { episodeId: "outcome-42" }, { episode_id: "outcome-42" },
    { episodeId: "42", episode_id: "other" }, { episodeId: "other", episode_id: "42" },
    { episodeId: null, episode_id: "42" }, { episode_id: null }, { episodeId: 42 },
    { episodeId: ["42"] }, { episodeId: { id: "42" } }, { episodeId: " 42 " },
  ])("does not substitute or coerce present JSON identity fields: %j", async jsonIds => {
    const item = episode({ episodeId: "42" });
    await insertHistory(item, "outcome-42", jsonIds);
    expect(await repo.getRepairEpisodeExperimentSnapshot({ workflowId: item.workflowId }))
      .toMatchObject({ total: 1, invalidRows: 1, rows: [] });
    await expect(repo.findRepairEpisode("42")).rejects.toThrow(/inconsistent episode identity/);
    expect(await repo.findRepairEpisode("outcome-42")).toBeNull();
  });
});

describe("Guardian RSI repository learning gain", () => {
  const binding = { experimentId: "exp-gain", manifestDigest: `sha256:${"a".repeat(64)}` };
  const baseline = { ...binding, arm: "baseline", mechanismRevisionId: "guardian:r1" };
  const candidate = { ...binding, experimentArm: "candidate", mechanismRevisionId: "guardian:r2" } as const;
  let db: SqliteDatabase;
  let repo: GuardianRsiRepository;

  beforeEach(async () => {
    db = new SqliteDatabase(new Database(":memory:"));
    await runMigrations(db, "sqlite");
    repo = new GuardianRsiRepository(db);
  });
  afterEach(async () => { await db.close(); });

  async function record(id: string, evidence: Record<string, unknown>, overrides: Partial<GuardianRepairEpisode> = {}) {
    // Historical evidence is read from JSON, including aliases and invalid bindings.
    await repo.recordRepairEpisode(episode({ episodeId: id, evidence, ...overrides }));
  }
  const gain = async () => (await repo.getRepairEpisodeStats()).learningGain;

  it("compares distinct arm revisions using only settled, assigned rescue outcomes", async () => {
    await record("baseline-failed", baseline, { resolution: "failed", succeeded: false });
    await record("candidate-proposed", candidate, { phase: "proposed", resolution: "not-applied", applied: false, succeeded: false });
    await record("observational-rescue", { botId: "bot-1", pairKey: "not-an-assignment" });
    await record("holdout", { ...binding, experimentArm: "holdout", mechanismRevisionId: "guardian:r3" });
    expect(await gain()).toBeNull(); // No eligible candidate outcome yet.

    await record("candidate-rescued", candidate);
    await record("candidate-failed", candidate, { resolution: "failed", succeeded: false });
    expect(await gain()).toBe(0.5); // candidate 1/2 minus baseline 0/1
  });

  it("returns null when a single arm contains a second revision", async () => {
    await record("baseline-failed", baseline, { resolution: "failed", succeeded: false });
    await record("candidate-rescued", candidate);
    expect(await gain()).toBe(1);
    await record("candidate-other-revision", { ...candidate, mechanismRevisionId: "guardian:r3" });
    expect(await gain()).toBeNull();
  });

  it.each([
    ["other manifest", { ...candidate, manifestDigest: `sha256:${"b".repeat(64)}` }],
    ["other experiment", { ...candidate, experimentId: "exp-other" }],
    ["missing arm", { experimentId: binding.experimentId }],
    ["unknown arm", { arm: "unknown" }],
    ["incomplete holdout", { experimentArm: "holdout" }],
  ] as const)("rejects mixed or incomplete assignments even on a proposed episode: %s", async (_label, evidence) => {
    await record("baseline", baseline);
    await record("candidate", candidate);
    await record("bad-proposal", evidence, { phase: "proposed", resolution: "not-applied", applied: false, succeeded: false });
    expect(await gain()).toBeNull();
  });

  it.each([
    ["experiment identifier", { experimentId: "bad experiment" }],
    ["manifest digest", { manifestDigest: "not-a-sha256" }],
    ["revision identifier", { mechanismRevisionId: " guardian:r1" }],
  ] as const)("rejects an invalid %s even when both arms agree", async (_label, invalidField) => {
    await record("baseline", { ...baseline, ...invalidField });
    await record("candidate", { ...candidate, mechanismRevisionId: baseline.mechanismRevisionId, ...invalidField });
    expect(await gain()).toBeNull();
  });
});
