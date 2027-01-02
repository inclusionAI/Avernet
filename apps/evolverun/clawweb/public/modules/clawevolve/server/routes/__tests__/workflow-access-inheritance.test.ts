import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import express from "express";
import Database from "better-sqlite3";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import type { DirectoryBot } from "@avernet/clawweb-shared/server/services/bot-directory";
import { createClawevolveModule, type ClawevolveModule } from "../../create-module.js";

/** Regressions for the documented browser view union (workflow-access.md):
 * browser workflow access is the union of the user's direct grants and the exact
 * Bot grants of the Bots the host directory returns. ClawEvolve routes authorize
 * through the module's BotWorkflowPermissionRepository, so a host directory must
 * flow into it; without one, only direct grants apply (issue-groups stays 403). */
let db: SqliteDatabase;
let module: ClawevolveModule | undefined;
let server: ReturnType<express.Application["listen"]> | undefined;
let baseUrl: string;
const dispatch = vi.fn(async () => ({ runId: "must-not-dispatch", sessionId: null, platformResponse: {} }));
const putObject = vi.fn(async () => ({ etag: "unused" }));
const getObject = vi.fn(async () => ({ content: Buffer.from("unused"), contentType: null, etag: null }));
const createSignedUrl = vi.fn(async () => "https://objects.example.test/unused");

const collaboratingBot: DirectoryBot = {
  botId: "bot-1", displayBotId: "bot-1", ownerId: "bot-owner-b",
  status: "active", source: "host",
};
const unrelatedBot: DirectoryBot = {
  botId: "bot-2", displayBotId: "bot-2", ownerId: "owner-c",
  status: "active", source: "host",
};

beforeEach(async () => {
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
  // Evolve knowledge read model, identical to evolve-knowledge.test.ts fixtures.
  await db.exec("ALTER TABLE workflow_healing_suggestions ADD COLUMN proposal_json TEXT");
  await db.exec("ALTER TABLE workflow_healing_suggestions ADD COLUMN proposal_digest TEXT");
  await db.exec("ALTER TABLE workflow_healing_suggestions ADD COLUMN apply_task_id TEXT");
  await db.exec(`CREATE TABLE workflow_run_evidence_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE, payload_digest TEXT NOT NULL,
    flow_id TEXT NOT NULL, workflow_id TEXT NOT NULL, node_id TEXT, event_type TEXT NOT NULL,
    producer TEXT NOT NULL, event_seq INTEGER NOT NULL, occurred_at_ms INTEGER NOT NULL, payload_json TEXT NOT NULL,
    gmt_create INTEGER DEFAULT 0, gmt_modified INTEGER DEFAULT 0
  )`);
  await db.exec(`CREATE TABLE workflow_evolution_analysis_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, analysis_id TEXT NOT NULL UNIQUE, request_key TEXT NOT NULL UNIQUE,
    scope_type TEXT NOT NULL, scope_json TEXT NOT NULL, flow_id TEXT, workflow_id TEXT, status TEXT NOT NULL,
    evidence_status TEXT, evidence_snapshot_ref TEXT, evidence_snapshot_digest TEXT, evidence_manifest_json TEXT,
    task_id TEXT, step_id TEXT, analysis_version TEXT NOT NULL, result_json TEXT, result_digest TEXT,
    diagnosis_count INTEGER NOT NULL DEFAULT 0, error_code TEXT, requested_by TEXT, requested_at_ms INTEGER NOT NULL,
    completed_at_ms INTEGER, state_version INTEGER NOT NULL DEFAULT 0, gmt_create INTEGER, gmt_modified INTEGER
  )`);
  for (const mock of [dispatch, putObject, getObject, createSignedUrl]) mock.mockClear();
});

afterEach(async () => {
  if (server) await new Promise<void>((resolve) => server!.close(() => resolve()));
  server = undefined;
  await module?.stop();
  module = undefined;
  await db?.close();
});

async function startHost(directory?: { listBots: (userId: string, status: "active" | "all") => Promise<DirectoryBot[]> }) {
  module = createClawevolveModule({
    db, dispatch,
    artifactStore: { putObject, getObject, createSignedUrl },
    ...(directory ? { hostBotDirectory: directory } : {}),
  });
  const app = express();
  app.use(express.json());
  app.use("/api/evolve", module.publicRouter);
  const started = await new Promise<ReturnType<express.Application["listen"]>>((resolve, reject) => {
    const instance = app.listen(0, "127.0.0.1", () => resolve(instance));
    instance.once("error", reject);
  });
  server = started;
  baseUrl = `http://127.0.0.1:${(started.address() as { port: number }).port}/api/evolve`;
}

function grantWorkflowAccess(workflowId: string, botId: string | null, ownerId: string, canView: number) {
  return db.exec(
    `INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, can_view, can_edit, can_execute)
     VALUES (?, ?, ?, ?, 0, 0)`,
    [botId, ownerId, workflowId, canView],
  ).then(() => undefined);
}

/** flow_runs.origin_bot_id stores "botId:ownerId" (run-read-repository scopeKey);
 * fixtures MUST seed that composite — a bare Bot ID never matches a real row. */
function originOf(botId: string, ownerId: string): string {
  return `${botId}:${ownerId}`;
}

/** Seed a completed single-run analysis whose diagnosis contributes one issue
 * group source, attributed to a specific Bot through flow_runs.origin_bot_id. */
async function seedAnalysis(flowId: string, originBotId: string, signature: string) {
  await db.exec("INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, origin_bot_id) VALUES (?, 'wf', 'completed', 1, ?)",
    [flowId, originBotId]);
  const result = { schemaVersion: 'workflow-evolution-analysis/v1', analysisId: flowId, facts: [], inferences: [], unknowns: [],
    diagnoses: [{ diagnosisId: flowId, flowIds: [flowId], nodeId: 'fetch', failureSignature: signature, failureMode: signature,
      severity: 'high', reasoning: flowId, evidenceEventIds: [] }] };
  await db.exec("INSERT INTO workflow_evolution_analysis_runs (analysis_id, request_key, scope_type, scope_json, flow_id, workflow_id, status, analysis_version, result_json, requested_at_ms, completed_at_ms) VALUES (?,?,'single_run','{}',?,'wf','completed','v1',?,1,2)",
    [flowId, flowId, flowId, JSON.stringify(result)]);
}

/** Seed a completed multi-run analysis whose scope covers several runs and whose
 * diagnoses each belong to one covered run (a run SET, not one run). */
async function seedMultiRunAnalysis(analysisId: string, runs: Array<{ flowId: string; originBotId: string | null }>,
  diagnoses: Array<{ diagnosisId: string; flowId: string; signature: string }>) {
  for (const run of runs) {
    await db.exec("INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, origin_bot_id) VALUES (?, 'wf', 'completed', 1, ?)",
      [run.flowId, run.originBotId]);
  }
  const result = { schemaVersion: 'workflow-evolution-analysis/v1', analysisId, facts: [], inferences: [], unknowns: [],
    diagnoses: diagnoses.map(d => ({ diagnosisId: d.diagnosisId, flowIds: [d.flowId], nodeId: 'fetch',
      failureSignature: d.signature, failureMode: d.signature, severity: 'high', reasoning: d.signature, evidenceEventIds: [] })) };
  await db.exec("INSERT INTO workflow_evolution_analysis_runs (analysis_id, request_key, scope_type, scope_json, flow_id, workflow_id, status, analysis_version, result_json, requested_at_ms, completed_at_ms) VALUES (?,?,'multi_run',?,?,'wf','completed','v1',?,1,2)",
    [analysisId, analysisId, JSON.stringify({ flowIds: runs.map(run => run.flowId) }), runs[0].flowId, JSON.stringify(result)]);
}

function issueGroups(workflowId: string, actor: string) {
  return fetch(`${baseUrl}/issue-groups?workflowId=${encodeURIComponent(workflowId)}&page=1&pageSize=20&versionScope=current`, {
    headers: { "X-User-Id": actor },
  });
}

describe("ClawEvolve browser view union on /api/evolve/issue-groups", () => {
  it("inherits exact-Bot view grants from the host Bot directory", async () => {
    await grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await startHost({ listBots: async () => [collaboratingBot] });
    const response = await issueGroups("wf", "collab-user");
    expect(response.status).toBe(200);
    const body = await response.json() as { groups: unknown[] };
    expect(Array.isArray(body.groups)).toBe(true);
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("keeps inherited-only requests 403 when the module has no host directory", async () => {
    await grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await startHost();
    const response = await issueGroups("wf", "collab-user");
    expect(response.status).toBe(403);
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("confers nothing for directory Bots without a matching exact grant row", async () => {
    await grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await startHost({ listBots: async () => [unrelatedBot] });
    const response = await issueGroups("wf", "collab-user");
    expect(response.status).toBe(403);
  });

  it("keeps serving direct owner grants without a host directory", async () => {
    await grantWorkflowAccess("wf", null, "direct-owner", 1);
    await startHost();
    const response = await issueGroups("wf", "direct-owner");
    expect(response.status).toBe(200);
    const body = await response.json() as { groups: unknown[] };
    expect(Array.isArray(body.groups)).toBe(true);
  });

  it("scopes inherited issue groups to the caller's directory Bots only (two-Bot isolation)", async () => {
    await grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    // One signature observed on two Bots' runs, one signature exclusive to the other
    // Bot. origin_bot_id uses the real "botId:ownerId" composite — the bare-IDs the
    // first round seeded masked that its filter never matched real rows.
    await seedAnalysis("flow-shared-own", originOf("bot-1", "bot-owner-b"), "shared-timeout");
    await seedAnalysis("flow-shared-other", originOf("bot-2", "owner-c"), "shared-timeout");
    await seedAnalysis("flow-exclusive-other", originOf("bot-2", "owner-c"), "quota-exhausted");
    await startHost({ listBots: async () => [collaboratingBot] });
    const response = await fetch(`${baseUrl}/issue-groups?workflowId=wf&page=1&pageSize=20`, {
      headers: { "X-User-Id": "collab-user" },
    });
    expect(response.status).toBe(200);
    const body = await response.json() as {
      groups: Array<{ signature: string; flowIds: string[]; sources: Array<{ flowId: string }>; summary: unknown; summarySources: unknown[] }>;
      page: { total: number };
    };
    // The other Bot's run never reaches the inherited viewer: mixed-signature group
    // shrank, the exclusive group dropped entirely, and shrunken groups carry no
    // frozen workflow summary.
    expect(body.groups.map(group => group.signature)).toEqual(["shared-timeout"]);
    expect(body.groups[0].flowIds).toEqual(["flow-shared-own"]);
    expect(body.groups[0].sources.map(source => source.flowId)).toEqual(["flow-shared-own"]);
    expect(body.groups[0].summary).toBeNull();
    expect(body.groups[0].summarySources).toEqual([]);
    expect(body.page.total).toBe(1);
    // A viewer whose scope is "all" still reads the unshrunken workflow picture.
    await grantWorkflowAccess("wf", null, "bot-owner", 1);
    const direct = await fetch(`${baseUrl}/issue-groups?workflowId=wf&page=1&pageSize=20`, {
      headers: { "X-User-Id": "bot-owner" },
    });
    expect(direct.status).toBe(200);
    const directBody = await direct.json() as { page: { total: number } };
    expect(directBody.page.total).toBe(2);
  });

  it("keeps workflows 403 for directory members when no grant row exists at all", async () => {
    await seedAnalysis("flow-no-grant", originOf("bot-1", "bot-owner-b"), "shared-timeout");
    await startHost({ listBots: async () => [collaboratingBot] });
    const response = await issueGroups("wf", "collab-user");
    expect(response.status).toBe(403);
  });
});

describe("Bot-restricted run visibility across knowledge endpoints", () => {
  /** workflow-access.md keeps every run-derived read inside the caller's run
   * view scope. These regressions seed real "botId:ownerId" rows so a filter
   * that matches bare Bot IDs would fail them. */
  async function seedRun(flowId: string, originBotId: string) {
    await db.exec(
      "INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, origin_bot_id) VALUES (?, 'wf', 'completed', 1, ?)",
      [flowId, originBotId],
    );
  }
  async function seedLegacyDiagnosis(diagnosisId: string, flowId: string, signature: string) {
    await db.exec(
      `INSERT INTO workflow_healing_diagnoses (diagnosis_id, flow_id, workflow_id, node_id, failure_signature, failure_mode, gmt_create, gmt_modified)
       VALUES (?, ?, 'wf', 'fetch', ?, ?, 100, 100)`,
      [diagnosisId, flowId, signature, signature],
    );
  }
  async function seedSuggestion(signature: string, evidenceFlows: string[]) {
    await db.exec(
      `INSERT INTO workflow_healing_suggestions (workflow_id, weak_node_id, failure_signature, failure_mode, fix_kind, fix_spec, source_diagnosis_ids, impact_run_ids, status)
       VALUES ('wf', 'fetch', ?, 'mode', 'fix', 'spec', '[]', ?, 'pending')`,
      [signature, JSON.stringify(evidenceFlows)],
    );
  }
  function knowledgeGet(path: string, actor: string) {
    return fetch(`${baseUrl}${path}`, { headers: { "X-User-Id": actor } });
  }

  it("rebuilds /diagnoses, /suggestions and /weak-links from readable runs only", async () => {
    await grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await seedRun("flow-own", originOf("bot-1", "bot-owner-b"));
    await seedRun("flow-other", originOf("bot-2", "owner-c"));
    await seedLegacyDiagnosis("DG-own", "flow-own", "timeout");
    await seedLegacyDiagnosis("DG-other", "flow-other", "quota");
    await seedSuggestion("timeout-fix", ["flow-own"]);
    await seedSuggestion("mixed-fix", ["flow-own", "flow-other"]);
    await seedSuggestion("other-fix", ["flow-other"]);
    await startHost({ listBots: async () => [collaboratingBot] });

    const restrictedDiagnoses = await (await knowledgeGet("/diagnoses?workflowId=wf", "collab-user")).json() as
      { diagnoses: Array<{ diagnosis_id: string }>; total: number };
    expect(restrictedDiagnoses.diagnoses.map(row => row.diagnosis_id)).toEqual(["DG-own"]);
    expect(restrictedDiagnoses.total).toBe(1);

    const restrictedSuggestions = await (await knowledgeGet("/suggestions?workflowId=wf", "collab-user")).json() as
      { suggestions: Array<{ signature: string }>; total: number };
    // Fail-closed: a suggestion whose evidence mixes readable and unreadable runs
    // still discloses the other Bot's failure data, so it stays hidden.
    expect(restrictedSuggestions.suggestions.map(row => row.signature)).toEqual(["timeout-fix"]);
    expect(restrictedSuggestions.total).toBe(1);

    const restrictedWeakLinks = await (await knowledgeGet("/weak-links?workflowId=wf", "collab-user")).json() as
      { weakLinks: Array<{ failure_signature: string }>; total: number };
    expect(restrictedWeakLinks.weakLinks.map(row => row.failure_signature)).toEqual(["timeout"]);
    expect(restrictedWeakLinks.total).toBe(1);

    // A workflow-level owner still reads the whole workflow picture.
    await grantWorkflowAccess("wf", null, "bot-owner", 1);
    const allDiagnoses = await (await knowledgeGet("/diagnoses?workflowId=wf", "bot-owner")).json() as
      { diagnoses: Array<{ diagnosis_id: string }>; total: number };
    expect(allDiagnoses.total).toBeGreaterThanOrEqual(2);
    const allSuggestions = await (await knowledgeGet("/suggestions?workflowId=wf", "bot-owner")).json() as
      { suggestions: Array<{ signature: string }>; total: number };
    expect(allSuggestions.suggestions.map(row => row.signature).sort()).toEqual(["mixed-fix", "other-fix", "timeout-fix"]);
    const allWeakLinks = await (await knowledgeGet("/weak-links?workflowId=wf", "bot-owner")).json() as
      { weakLinks: Array<{ failure_signature: string; occurrence_count: number }>; total: number };
    expect(allWeakLinks.weakLinks.map(row => row.failure_signature).sort()).toEqual(["quota", "timeout"]);
  });

  it("keeps single-diagnosis reads inside the caller's readable runs", async () => {
    await grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await seedRun("flow-own", originOf("bot-1", "bot-owner-b"));
    await seedRun("flow-other", originOf("bot-2", "owner-c"));
    await seedLegacyDiagnosis("DG-own", "flow-own", "timeout");
    await seedLegacyDiagnosis("DG-other", "flow-other", "quota");
    await startHost({ listBots: async () => [collaboratingBot] });
    expect((await knowledgeGet("/diagnoses/DG-own", "collab-user")).status).toBe(200);
    const other = await knowledgeGet("/diagnoses/DG-other", "collab-user");
    expect(other.status).toBe(403);
    expect(await other.json()).toMatchObject({ error: "Forbidden" });
  });

  it("scopes /runs/:flowId/analysis-result to readable runs", async () => {
    await grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await seedAnalysis("flow-own-analysis", originOf("bot-1", "bot-owner-b"), "timeout");
    await seedAnalysis("flow-other-analysis", originOf("bot-2", "owner-c"), "quota");
    await startHost({ listBots: async () => [collaboratingBot] });
    const own = await knowledgeGet("/runs/flow-own-analysis/analysis-result", "collab-user");
    expect(own.status).toBe(200);
    const other = await knowledgeGet("/runs/flow-other-analysis/analysis-result", "collab-user");
    expect(other.status).toBe(403);
    expect(await other.json()).toMatchObject({ error: "Forbidden" });
  });

  it("denies a completed analysis whose run set mixes a readable and an unreadable run", async () => {
    // The reviewer's regression: viewer reads only Bot A; a completed analysis
    // covers A and B. Requesting A must NOT return B's diagnostic marker — the
    // whole run set and its evidence must be readable before any of it returns.
    await grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await seedMultiRunAnalysis("AN-mixed", [
      { flowId: "flow-A", originBotId: originOf("bot-1", "bot-owner-b") },
      { flowId: "flow-B", originBotId: originOf("bot-2", "owner-c") },
    ], [
      { diagnosisId: "d-a", flowId: "flow-A", signature: "timeout-a" },
      { diagnosisId: "d-b", flowId: "flow-B", signature: "quota-b-marker" },
    ]);
    await startHost({ listBots: async () => [collaboratingBot] });
    const mixed = await knowledgeGet("/runs/flow-A/analysis-result", "collab-user");
    expect(mixed.status).toBe(403);
    expect(await mixed.json()).toMatchObject({ error: "Forbidden" });
  });

  it("returns a completed multi-run analysis when every covered run is readable", async () => {
    await grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await seedMultiRunAnalysis("AN-readable", [
      { flowId: "flow-A1", originBotId: originOf("bot-1", "bot-owner-b") },
      { flowId: "flow-A2", originBotId: originOf("bot-1", "bot-owner-b") },
    ], [
      { diagnosisId: "d-1", flowId: "flow-A1", signature: "timeout-one" },
      { diagnosisId: "d-2", flowId: "flow-A2", signature: "timeout-two" },
    ]);
    await startHost({ listBots: async () => [collaboratingBot] });
    const ok = await knowledgeGet("/runs/flow-A1/analysis-result", "collab-user");
    expect(ok.status).toBe(200);
    const body = await ok.json() as { analysis: { diagnoses: Array<{ failureSignature: string }> } };
    // A fully readable set still exposes the whole analysis run picture.
    expect(body.analysis.diagnoses.map(item => item.failureSignature).sort()).toEqual(["timeout-one", "timeout-two"]);
  });

  it("keeps unattributed (origin-less) runs readable in run-list parity", async () => {
    // flow-run-repository's run list always includes NULL/empty origin rows when
    // any bot is allowed; knowledge views must not regress runs the list shows
    // into 403/hidden — they cannot be attributed to any other Bot.
    await grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await seedAnalysis("flow-unattributed", null, "legacy-timeout");
    await seedAnalysis("flow-other-analysis", originOf("bot-2", "owner-c"), "quota");
    await startHost({ listBots: async () => [collaboratingBot] });
    const legacy = await knowledgeGet("/runs/flow-unattributed/analysis-result", "collab-user");
    expect(legacy.status).toBe(200);
    const other = await knowledgeGet("/runs/flow-other-analysis/analysis-result", "collab-user");
    expect(other.status).toBe(403);

    // The run scope a Bot-restricted viewer rebuilds issue groups from keeps the
    // same parity: unattributed sources stay in, other Bots' sources stay out.
    await seedAnalysis("flow-shared-own", originOf("bot-1", "bot-owner-b"), "shared-timeout");
    await seedAnalysis("flow-shared-unattributed", null, "shared-timeout");
    await seedAnalysis("flow-shared-other", originOf("bot-2", "owner-c"), "shared-timeout");
    const restricted = await fetch(`${baseUrl}/issue-groups?workflowId=wf&page=1&pageSize=20`, {
      headers: { "X-User-Id": "collab-user" },
    });
    expect(restricted.status).toBe(200);
    const body = await restricted.json() as { groups: Array<{ signature: string; sources: Array<{ flowId: string }> }> };
    const group = body.groups.find(item => item.signature === "shared-timeout");
    expect(group?.sources.map(source => source.flowId).sort()).toEqual(["flow-shared-own", "flow-shared-unattributed"]);
  });

  it("validates POST /group-repairs against the caller's scoped digest, not the unscoped group", async () => {
    // Edit-only Bot grant over a mixed group: one own-Bot source, one other-Bot
    // source. GET serves the scoped rebuild's digest, so POST must validate the
    // client payload against that same scoped group — validating against the
    // unscoped group would make selectRepairCandidates reject every restricted
    // editor's digest with a perpetual group_changed.
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, can_view, can_edit, can_execute)
      VALUES ('bot-1', 'bot-owner-b', 'wf', 0, 1, 0)`);
    await seedAnalysis("flow-mixed-own", originOf("bot-1", "bot-owner-b"), "mixed-repair");
    await seedAnalysis("flow-mixed-other", originOf("bot-2", "owner-c"), "mixed-repair");
    await startHost({ listBots: async () => [collaboratingBot] });
    const get = await (await knowledgeGet("/group-repairs?workflowId=wf&signature=mixed-repair", "collab-user")).json() as { inputDigest: string | null };
    expect(get.inputDigest).not.toBeNull();
    const post = await fetch(`${baseUrl}/group-repairs`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-User-Id": "collab-user" },
      body: JSON.stringify({ workflowId: "wf", signature: "mixed-repair", inputDigest: get.inputDigest, candidateIds: [] }),
    });
    // The scoped digest passes the group gate: the request proceeds and stops at
    // selection shape (no candidates posted) — never at a perpetual group_changed.
    expect(post.status).toBe(409);
    expect(await post.json()).toMatchObject({ error: "invalid_selection" });
  });

  it("scopes /group-repairs group reads to readable runs for restricted editors", async () => {
    // Edit-only Bot grant: the editor gate passes, run visibility stays Bot-scoped.
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, can_view, can_edit, can_execute)
      VALUES ('bot-1', 'bot-owner-b', 'wf', 0, 1, 0)`);
    await seedAnalysis("flow-own", originOf("bot-1", "bot-owner-b"), "timeout");
    await seedAnalysis("flow-other", originOf("bot-2", "owner-c"), "quota");
    await startHost({ listBots: async () => [collaboratingBot] });
    // Their own Bot's group is found with its scoped digest; the other Bot's
    // exclusive group is dropped entirely, so its digest stays null.
    const own = await (await knowledgeGet("/group-repairs?workflowId=wf&signature=timeout", "collab-user")).json() as { inputDigest: string | null };
    expect(own.inputDigest).not.toBeNull();
    const other = await (await knowledgeGet("/group-repairs?workflowId=wf&signature=quota", "collab-user")).json() as { inputDigest: string | null; candidates: unknown[] };
    expect(other.inputDigest).toBeNull();
    expect(other.candidates).toEqual([]);
    // A workflow-level editor still sees the whole-workflow picture.
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, can_view, can_edit, can_execute)
      VALUES (NULL, 'workflow-editor', 'wf', 0, 1, 0)`);
    const editor = await (await knowledgeGet("/group-repairs?workflowId=wf&signature=quota", "workflow-editor")).json() as { inputDigest: string | null };
    expect(editor.inputDigest).not.toBeNull();
  });

  it("filters unreadable projected diagnoses before pagination so they cannot hide a readable one", async () => {
    await grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await seedRun("flow-own", originOf("bot-1", "bot-owner-b"));
    await seedRun("flow-other", originOf("bot-2", "owner-c"));
    // One analysis yields two projected diagnoses: the other Bot's row is first,
    // the readable row second. With page size 1 the readable row must still be the
    // first page — visibility applies before the page slice, never after it.
    const result = { schemaVersion: 'workflow-evolution-analysis/v1', analysisId: 'AN-diag',
      facts: [], inferences: [], unknowns: [],
      diagnoses: [
        { diagnosisId: 'd-other', flowIds: ['flow-other'], nodeId: 'fetch', failureSignature: 'quota-other', failureMode: 'quota', severity: 'high', reasoning: 'quota', evidenceEventIds: [] },
        { diagnosisId: 'd-own', flowIds: ['flow-own'], nodeId: 'fetch', failureSignature: 'timeout-own', failureMode: 'timeout', severity: 'high', reasoning: 'timeout', evidenceEventIds: [] },
      ] };
    await db.exec(`INSERT INTO workflow_evolution_analysis_runs (analysis_id, request_key, scope_type, scope_json, flow_id, workflow_id, status, analysis_version, result_json, requested_at_ms, completed_at_ms)
      VALUES ('AN-diag','AN-diag','multi_run','{"flowIds":["flow-other","flow-own"]}','flow-other','wf','completed','v1',?,1,2)`, [JSON.stringify(result)]);
    await startHost({ listBots: async () => [collaboratingBot] });
    const page = await (await knowledgeGet("/diagnoses?workflowId=wf&limit=1", "collab-user")).json() as
      { diagnoses: Array<{ failure_signature: string }>; total: number };
    expect(page.diagnoses.map(row => row.failure_signature)).toEqual(["timeout-own"]);
    expect(page.total).toBe(1);
  });

  it("scopes historical group-repair task selections to readable runs for restricted editors", async () => {
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, can_view, can_edit, can_execute)
      VALUES ('bot-1', 'bot-owner-b', 'wf', 0, 1, 0)`);
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, can_view, can_edit, can_execute)
      VALUES (NULL, 'workflow-editor', 'wf', 0, 1, 0)`);
    await seedRun("flow-own", originOf("bot-1", "bot-owner-b"));
    await seedRun("flow-other", originOf("bot-2", "owner-c"));
    // Historical group-repair selections freeze run-derived candidates; a
    // restricted editor must not receive a selection that names another run.
    const selectionOf = (flowIds: string[]) => JSON.stringify({ applicationInput: { repairSelection: {
      schemaVersion: 'issue-group-repair/v1', workflowId: 'wf', signature: 'sig', inputDigest: 'digest',
      candidates: flowIds.map((flowId, index) => ({ id: `cand-${index}`, summary: `fix ${flowId}`, proposal: { flowId }, sources: [{ flowId }] })),
      excludedIds: [] } } });
    await db.exec(`INSERT INTO ce_tasks (task_id, task_name, remark, task_type, user_id, bot_id, status, config_json, created_by)
      VALUES ('GR-OWN','repair','group-repair:wf','issue_group_repair','collab-user','bot-1','running',?,'collab-user')`, [selectionOf(['flow-own'])]);
    await db.exec(`INSERT INTO ce_tasks (task_id, task_name, remark, task_type, user_id, bot_id, status, config_json, created_by)
      VALUES ('GR-MIXED','repair','group-repair:wf','issue_group_repair','collab-user','bot-1','running',?,'collab-user')`, [selectionOf(['flow-own', 'flow-other'])]);
    await db.exec(`INSERT INTO ce_tasks (task_id, task_name, remark, task_type, user_id, bot_id, status, config_json, created_by)
      VALUES ('GR-OTHER','repair','group-repair:wf','issue_group_repair','collab-user','bot-1','running',?,'collab-user')`, [selectionOf(['flow-other'])]);
    await db.exec(`INSERT INTO ce_steps (step_id, task_id, step_type, step_no, command, status) VALUES
      ('S-OWN','GR-OWN','suggestion_apply',1,'cmd','running'),
      ('S-MIXED','GR-MIXED','suggestion_apply',1,'cmd','running'),
      ('S-OTHER','GR-OTHER','suggestion_apply',1,'cmd','running')`);
    await startHost({ listBots: async () => [collaboratingBot] });
    const restricted = await (await knowledgeGet("/group-repairs?workflowId=wf&signature=sig", "collab-user")).json() as
      { tasks: Array<{ taskId: string }> };
    // Only the selection wholly inside the viewer's runs survives; the mixed and
    // the other-Bot selections are dropped in full.
    expect(restricted.tasks.map(task => task.taskId)).toEqual(["GR-OWN"]);
    const editor = await (await knowledgeGet("/group-repairs?workflowId=wf&signature=sig", "workflow-editor")).json() as
      { tasks: Array<{ taskId: string }> };
    expect(editor.tasks.map(task => task.taskId).sort()).toEqual(["GR-MIXED", "GR-OTHER", "GR-OWN"]);
  });
});
