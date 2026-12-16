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
  );
}

function issueGroups(workflowId: string, actor: string) {
  return fetch(`${baseUrl}/issue-groups?workflowId=${encodeURIComponent(workflowId)}&page=1&pageSize=20&versionScope=current`, {
    headers: { "X-User-Id": actor },
  });
}

describe("ClawEvolve browser view union on /api/evolve/issue-groups", () => {
  it("inherits exact-Bot view grants from the host Bot directory", async () => {
    grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await startHost({ listBots: async () => [collaboratingBot] });
    const response = await issueGroups("wf", "collab-user");
    expect(response.status).toBe(200);
    const body = await response.json() as { groups: unknown[] };
    expect(Array.isArray(body.groups)).toBe(true);
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("keeps inherited-only requests 403 when the module has no host directory", async () => {
    grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await startHost();
    const response = await issueGroups("wf", "collab-user");
    expect(response.status).toBe(403);
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("confers nothing for directory Bots without a matching exact grant row", async () => {
    grantWorkflowAccess("wf", "bot-1", "bot-owner-b", 1);
    await startHost({ listBots: async () => [unrelatedBot] });
    const response = await issueGroups("wf", "collab-user");
    expect(response.status).toBe(403);
  });

  it("keeps serving direct owner grants without a host directory", async () => {
    grantWorkflowAccess("wf", null, "direct-owner", 1);
    await startHost();
    const response = await issueGroups("wf", "direct-owner");
    expect(response.status).toBe(200);
    const body = await response.json() as { groups: unknown[] };
    expect(Array.isArray(body.groups)).toBe(true);
  });
});
