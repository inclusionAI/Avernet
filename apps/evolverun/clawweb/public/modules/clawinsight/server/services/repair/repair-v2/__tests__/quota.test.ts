import Database from "better-sqlite3";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, expect, it, vi } from "vitest";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
const close: Array<() => Promise<void>> = [];
afterEach(async () => {
  vi.restoreAllMocks();
  for (const end of close.splice(0)) await end();
});
import type { RepairTask } from "../contracts.js";
import { RuntimeRepairRepository } from "../../../../repositories/repair/runtime-repair-repository.js";
function task(id: string, bot = "bot"): RepairTask {
  return {
    taskId: id,
    resultVersion: 1,
    level: "approval",
    status: "running",
    phase: "assess",
    version: 1,
    controlPlaneEnvironment: "pre",
    request: {
      event_id: id,
      delivery_key: id,
      inputDigest: id,
      description: "修复环境",
      session_key: "",
      target: { entity_id: "owner", bot_id: bot, env: "prod", engine: "OC" },
    },
    runtimeTarget: { fingerprint: "runtime" },
    current: { stepId: id + "-1" },
    authorizationScopeDigest: id,
    observationDeadlineAt: null,
    ownerDeadlineAt: null,
    plan: null,
    judgment: null,
    evidence: [],
    timeline: [],
  } as RepairTask;
}
async function fixture() {
  const directory = mkdtempSync(join(tmpdir(), "cw-quota-"));
  const raw = new Database(join(directory, "tasks.sqlite"));
  raw.pragma("journal_mode = WAL");
  const otherRaw = new Database(join(directory, "tasks.sqlite"));
  otherRaw.pragma("journal_mode = WAL");
  // Both connections run on the same JS thread. Yield immediately on a competing BEGIN.
  raw.pragma("busy_timeout = 0");
  otherRaw.pragma("busy_timeout = 0");
  const db = new SqliteDatabase(raw),
    other = new SqliteDatabase(otherRaw);
  await runMigrations(db, "sqlite");
  const objects = new Map<string, Buffer>();
  const artifacts = {
    putObject: vi.fn(async (key: string, content: Buffer) => {
      objects.set(key, Buffer.from(content));
      return { etag: null };
    }),
    getObject: vi.fn(async (key: string) => ({ content: objects.get(key)!, etag: null, contentType: "application/json" })),
  };
  const tasks = new RuntimeRepairRepository(db, new EvolveRepository(db), artifacts, "pre");
  const worker = new RuntimeRepairRepository(other, new EvolveRepository(other), artifacts, "pre");
  const configure = async (value: unknown = { bot: 5, total: 1000 }, enabled = 1) => {
    await db.exec("DELETE FROM ce_app_config WHERE config_key = ?", ["runtime_repair_quota"]);
    await db.exec("INSERT INTO ce_app_config (config_key, config_json, enabled, version) VALUES (?, ?, ?, 1)", [
      "runtime_repair_quota",
      JSON.stringify(value),
      enabled,
    ]);
  };
  const count = async () =>
    Number((await db.query<{ n: number }>("SELECT COUNT(*) AS n FROM ce_tasks WHERE task_type = 'runtime_repair'"))[0].n);
  close.push(async () => {
    await db.close();
    await other.close();
    rmSync(directory, { recursive: true, force: true });
  });
  return {
    db,
    other,
    artifacts,
    tasks,
    worker,
    configure,
    count,
    create: (value: RepairTask, store = tasks) => store.create(value),
  };
}
it("counts only Repair and rejects the sixth concurrent task per bot, preserving replays", async () => {
  const { db, tasks, worker, configure, count } = await fixture();
  await configure();
  await db.exec(
    "INSERT INTO insight_session_recovery_schedule (task_type,task_id,owner_id,bot_id,target_env,control_plane_env,capacity_state,maintenance_kind,version) VALUES ('session_recovery','sr','owner','bot','prod','pre','held','normal',1)",
  );
  for (let i = 1; i < 5; i++) expect(await tasks.create(task("rr" + i))).toBe(true);
  const results = await Promise.allSettled([tasks.create(task("rr5")), worker.create(task("rr6"))]);
  expect(results.filter((r) => r.status === "fulfilled")).toHaveLength(1);
  expect(results.find((r) => r.status === "rejected")).toMatchObject({ reason: { status: 429 } });
  expect(await worker.create(task("rr1"))).toBe(false);
  await expect(
    tasks.create({ ...task("rr1"), request: { ...task("rr1").request, inputDigest: "different" } }),
  ).rejects.toMatchObject({ status: 409 });
  expect(await count()).toBe(5);
  expect(await tasks.find("sr")).toBeNull();
});
it("enforces the 1000 global limit across control planes and stops new admissions without config", async () => {
  const { db, tasks, configure } = await fixture();
  await expect(tasks.create(task("one"))).rejects.toMatchObject({ status: 503 });
  await configure();
  await db.exec(
    "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i < 999) INSERT INTO insight_session_recovery_schedule (task_type,task_id,owner_id,bot_id,target_env,control_plane_env,capacity_state,maintenance_kind,version) SELECT 'runtime_repair','old-'||i,'other','bot-'||i,'prod','prod','releasing','cleanup',1 FROM n",
  );
  expect(await tasks.create(task("one"))).toBe(true);
  await expect(tasks.create(task("two", "different"))).rejects.toMatchObject({ status: 429 });
  await configure({ bot: 0, total: 1000 });
  await expect(tasks.create(task("other"))).rejects.toMatchObject({ status: 503 });
  expect(await tasks.update("one", 1, (t) => ({ ...t, status: "completed", version: 2 }))).toMatchObject({
    status: "completed",
  });
});
