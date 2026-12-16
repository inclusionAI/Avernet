import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import express from "express";
import Database from "better-sqlite3";
import '../../test/setup.js';
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { EvolveRepository } from "../../repositories/evolve-repository.js";
import { EVOLVE_TASK_REGISTRY } from "../../services/evolve/task-registry.js";
import { createEvolveRouter } from "../evolve.js";

let db: SqliteDatabase;
let repo: EvolveRepository;
let server: ReturnType<express.Application["listen"]> | null;
let baseUrl: string;

async function seedTask(taskId: string, taskType: string, createdBy: string): Promise<void> {
  await repo.createTask({
    taskId,
    taskType,
    userId: createdBy,
    botId: `bot-${createdBy}`,
    taskName: taskId,
    configJson: "{}",
    createdBy,
  });
}

beforeEach(async () => {
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
  repo = new EvolveRepository(db);

  const app = express();
  app.use(express.json());
  app.use((req, _res, next) => {
    req.isClawEvolveAdmin = req.header("X-Test-Evolve-Admin") === "true";
    next();
  });
  app.use("/api/evolve", createEvolveRouter(repo, {
    resolveRepairActor: async req => {
      const userId = req.header("X-Test-Verified-User");
      return userId ? { userId, isAdmin: req.header("X-Test-Global-Admin") === "true" } : null;
    },
    artifactUrlStore: { createSignedUrl: vi.fn(async () => "https://oss.example/signed") },
  }));
  const started = await new Promise<ReturnType<express.Application["listen"]>>((resolve) => {
    const instance = app.listen(0, () => resolve(instance));
  });
  server = started;
  baseUrl = `http://127.0.0.1:${(started.address() as { port: number }).port}`;
});

afterEach(async () => {
  const active = server;
  server = null;
  if (active) await new Promise<void>((resolve) => active.close(() => resolve()));
  await db.close();
});

describe("generic Evolve Repair isolation", () => {
  it('excludes workflow repair from generic list rows and counts, even for the administrator', async () => {
    await seedTask('WORKFLOW-PRIVATE', 'workflow_repair', 'owner');
    await seedTask('LEGACY-PUBLIC', 'diagnose', 'owner');
    for (const query of ['scope=mine&category=all', 'scope=all&category=all', 'scope=all&category=not-a-category']) {
      const response = await fetch(`${baseUrl}/api/evolve/tasks?${query}`, { headers: { 'X-User-Id': 'owner', 'X-Test-Evolve-Admin': 'true' } });
      const body = await response.json() as { tasks: Array<{ task_id: string }>; total: number };
      expect(response.status).toBe(200);
      expect(body.tasks.map(task => task.task_id)).toEqual(['LEGACY-PUBLIC']);
      expect(body.total).toBe(1);
    }
  });
  it('rejects all generic workflow repair entrypoints without changing task or step rows', async () => {
    await seedTask('WORKFLOW-PRIVATE', 'workflow_repair', 'owner');
    await db.exec(`INSERT INTO ce_steps (step_id, task_id, step_type, step_no, command, status)
      VALUES ('WORKFLOW-STEP', 'WORKFLOW-PRIVATE', 'workflow_repair_draft', 1, '', 'running')`, []);
    const tasksBefore = await db.query('SELECT * FROM ce_tasks');
    const stepsBefore = await db.query('SELECT * FROM ce_steps');
    for (const [method, path] of [
      ['GET', '/tasks/WORKFLOW-PRIVATE'],
      ['POST', '/tasks/WORKFLOW-PRIVATE/steps/WORKFLOW-STEP/retry'],
      ['POST', '/tasks/WORKFLOW-PRIVATE/steps/WORKFLOW-STEP/cancel'],
      ['GET', '/internal/tasks/WORKFLOW-PRIVATE/steps/WORKFLOW-STEP/input'],
      ['POST', '/internal/tasks/WORKFLOW-PRIVATE/steps/WORKFLOW-STEP/report'],
    ]) {
      const response = await fetch(`${baseUrl}/api/evolve${path}`, { method, headers: { 'Content-Type': 'application/json', 'X-User-Id': 'owner' },
        ...(method === 'POST' ? { body: JSON.stringify({ status: 'succeeded', summary: 'attempted bypass' }) } : {}) });
      expect(response.status, `${method} ${path}`).toBe(404);
    }
    expect(await db.query('SELECT * FROM ce_tasks')).toEqual(tasksBefore);
    expect(await db.query('SELECT * FROM ce_steps')).toEqual(stepsBefore);
  });

  it.each([{ taskType: 'full', input: { type: 'insight_improvement', improvementId: 1 } },
    { taskType: 'runtime_repair' }, { taskType: 'repair' }])('does not turn a repair dispatch into an Evolve task: %j', async body => {
    const response = await fetch(baseUrl + '/api/evolve/tasks', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-User-Id': 'owner' }, body: JSON.stringify(body) });
    expect(response.status).toBe(400);
    expect(await db.query('SELECT * FROM ce_tasks')).toHaveLength(0);
  });

  it("scopes dispatched tasks to the Bot owner before pagination and status counts", async () => {
    for (const [id, user, creator, status] of [
      ["RR-wait", "owner", "service", "waiting_owner"],
      ["RR-observe", "owner", "service", "waiting_effect"],
      ["RR-done", "owner", "service", "settling"],
      ["RR-wrong-owner", "other", "owner", "running"],
    ]) {
      await repo.createTask({ taskId: id, taskType: "runtime_repair", userId: user, botId: "bot",
        taskName: id, configJson: JSON.stringify({ status: status === 'settling' ? 'completed' : status, private: 'internal' }), createdBy: creator });
      await db.exec("UPDATE ce_tasks SET status = ? WHERE task_id = ?", [status, id]);
    }
    await seedTask("OLD", "repair", "owner");
    const read = async (query: string) => {
      const response = await fetch(baseUrl + "/api/evolve/tasks?scope=mine&" + query, { headers: { "X-User-Id": "owner", "X-Test-Verified-User": "owner" } });
      expect(response.status).toBe(200);
      return response.json() as Promise<{ tasks: Array<{ task_id: string }>; total: number }>;
    };
    expect(await read("category=repair&status=running&pageSize=1")).toMatchObject({ total: 2, totalPages: 2 });
    expect(await read("category=repair&status=success")).toMatchObject({ total: 1, tasks: [{ task_id: "RR-done", status: "completed" }] });
    const all = await read("category=all");
    expect(all.tasks.map(t => t.task_id).sort()).toEqual(["RR-done", "RR-observe", "RR-wait"]);
    expect(JSON.stringify(all)).not.toContain('"private"');
  });

  it("uses the same verified identity as Repair details for task lists", async () => {
    await seedTask("LEGACY", "repair", "forged-user");
    await seedTask("REPAIR-OWNER", "runtime_repair", "verified-owner");
    await seedTask("REPAIR-FORGED", "runtime_repair", "forged-user");

    const response = await fetch(`${baseUrl}/api/evolve/tasks?scope=mine&category=repair`, {
      headers: { "X-User-Id": "forged-user", "X-Test-Verified-User": "verified-owner" },
    });
    const body = await response.json() as { tasks: Array<{ task_id: string }>; total: number };

    expect(response.status).toBe(200);
    expect(body.tasks.map(task => task.task_id)).toEqual(["REPAIR-OWNER"]);
    expect(body.total).toBe(1);
  });

  it("applies the same Repair permissions to mixed list counts without changing other Evolve access", async () => {
    await seedTask("RR-mine", "runtime_repair", "module-admin");
    await seedTask("RR-other", "runtime_repair", "other");
    await seedTask("EV-other", "diagnose", "other");
    const headers = { "X-User-Id": "module-admin", "X-Test-Evolve-Admin": "true" };
    const path = baseUrl + "/api/evolve/tasks?scope=all";
    expect(await (await fetch(path, { headers })).json()).toMatchObject({ total: 1, tasks: [{ task_id: "EV-other" }] });
    const verified = { ...headers, "X-Test-Verified-User": "module-admin" };
    expect(await (await fetch(path, { headers: verified })).json()).toMatchObject({ total: 2 });
    expect(await (await fetch(path + "&category=repair", { headers: verified })).json())
      .toMatchObject({ total: 1, tasks: [{ task_id: "RR-mine" }] });
    await seedTask("RR-private", "runtime_repair", "private-owner");
    await seedTask("legacy", "repair", "legacy-owner");
    const owners = baseUrl + "/api/evolve/admin/owners";
    expect(await (await fetch(owners, { headers: verified })).json())
      .toEqual({ ownerUserIds: ["module-admin", "other"] });
    expect(await (await fetch(owners, { headers: { ...verified, "X-Test-Global-Admin": "true" } })).json())
      .toEqual({ ownerUserIds: ["module-admin", "other", "private-owner"] });
  });

  it("lets a global administrator list Repair globally and includes it in all categories", async () => {
    await seedTask("REPAIR-GLOBAL", "runtime_repair", "owner-1");
    await seedTask("EV-GLOBAL", "diagnose", "owner-2");
    const headers = { "X-User-Id": "admin", "X-Test-Evolve-Admin": "true",
      "X-Test-Verified-User": "admin", "X-Test-Global-Admin": "true" };

    const repair = await fetch(`${baseUrl}/api/evolve/tasks?scope=all&category=repair`, { headers });
    const repairBody = await repair.json() as { tasks: Array<{ task_id: string }>; total: number };
    expect(repair.status).toBe(200);
    expect(repairBody.tasks.map(task => task.task_id)).toEqual(["REPAIR-GLOBAL"]);
    expect(repairBody.total).toBe(1);

    for (const category of ["all", "not-a-category"]) {
      const response = await fetch(`${baseUrl}/api/evolve/tasks?scope=all&category=${category}`, { headers });
      const body = await response.json() as { tasks: Array<{ task_id: string }>; total: number };
      expect(response.status).toBe(200);
      expect(body.tasks.map(task => task.task_id)).toEqual(expect.arrayContaining(["EV-GLOBAL", "REPAIR-GLOBAL"]));
      expect(body.total).toBe(2);
    }
  });

  it("returns 404 for every generic detail, retry, cancel, input, and report entry", async () => {
    await seedTask("REPAIR-ISOLATED", "runtime_repair", "verified-owner");
    await repo.createStep({ taskId: "REPAIR-ISOLATED", stepId: "STEP-1", stepType: "runtime_repair_assess", stepNo: 1, command: "runtime_repair" });
    const before = await repo.findStep("STEP-1");
    const requests: Array<[string, string]> = [
      ["POST", "/internal/tasks/REPAIR-ISOLATED/steps/STEP-1/report"],
      ["POST", "/internal/tasks/REPAIR-ISOLATED/steps/STEP-1/claim"],
      ["GET", "/internal/tasks/REPAIR-ISOLATED/steps/STEP-1/output"],
      ["GET", "/tasks/REPAIR-ISOLATED"],
      ["POST", "/tasks/REPAIR-ISOLATED/steps/STEP-1/retry"],
      ["POST", "/tasks/REPAIR-ISOLATED/steps/STEP-1/cancel"],
      ["GET", "/internal/tasks/REPAIR-ISOLATED/steps/STEP-1/input"],
    ];

    for (const [method, path] of requests) {
      const response = await fetch(`${baseUrl}/api/evolve${path}`, {
        method,
        headers: { "Content-Type": "application/json", "X-User-Id": "verified-owner" },
        ...(method === "POST" ? { body: JSON.stringify({ status: "running", summary: "generic report" }) } : {}),
      });
      expect(await repo.findStep("STEP-1")).toEqual(before);
      expect(response.status, `${method} ${path}`).toBe(404);
    }
  });

  it("does not advertise generic retry or cancel for Repair", () => {
    expect(EVOLVE_TASK_REGISTRY).not.toHaveProperty("runtime_repair");
    expect(EVOLVE_TASK_REGISTRY).not.toHaveProperty("repair");
  });
});
