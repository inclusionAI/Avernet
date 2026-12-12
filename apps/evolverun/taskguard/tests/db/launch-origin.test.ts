import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import { SchemaMigrator } from "../../src/db/migrator.js";
import { sqliteLaunchOriginMigration } from "../../src/db/migrations/launch-origin.js";
import { FlowRunRepository, type FlowRunInsert } from "../../src/db/repositories/flow-run-repository.js";
import { SqliteDatabase } from "../../src/db/sqlite-database.js";
import type { IDatabase } from "../../src/db/types.js";

const sessionId = "44bcd30f-fb31-4e91-89b5-28d5470f48e7";
const sessionKey = `agent:main:default:${sessionId}:user:owner1`;
const launch: FlowRunInsert = {
  flowId: "ordinary-root", workflowId: "workflow1", startedAt: 1, status: "running", triggeredBy: "workflow",
  originSessionId: sessionId, originSessionKey: sessionKey, originBotId: "bot1:owner1",
  credentialsJson: '{"token":"fake-secret"}', inputJson: '{"secret":"not part of the snapshot"}',
};
const snapshot = JSON.stringify({ botId: launch.originBotId, sessionId, sessionKey });

async function fixture(t: TestContext) {
  const db = new SqliteDatabase({ path: ":memory:" });
  await db.connect();
  t.after(() => db.close());
  const migrator = new SchemaMigrator(db, "sqlite");
  await migrator.migrate();
  return { db, migrator, runs: new FlowRunRepository(db) };
}

async function origin(db: IDatabase, flowId: string) {
  const [row] = await db.query<{ launch_origin_json: string | null }>("SELECT launch_origin_json FROM flow_runs WHERE flow_id = ?", [flowId]);
  return row?.launch_origin_json;
}

test("direct SQLite registration stores only original Bot/session and never rewrites it", async t => {
  const { db, runs } = await fixture(t);
  assert.equal(await runs.insert(launch), true);
  assert.equal(await origin(db, launch.flowId), snapshot);
  const detail = await runs.findByFlowId(launch.flowId);
  assert.ok(detail);
  assert.ok(!Object.hasOwn(detail, "launch_origin_json"));
  assert.ok(!Object.hasOwn((await runs.findRuns())[0], "launch_origin_json"));
  assert.equal(await runs.updateCompletion(launch.flowId, { status: "failed", completedAt: 2, inputJson: "{}" }), true);
  assert.equal(await runs.resumeForRetry(launch.flowId, 1, '{"retryEpoch":1,"runtime":"new"}'), "resumed");
  await db.exec("UPDATE flow_runs SET origin_session_id = ?, origin_session_key = ?, origin_bot_id = ? WHERE flow_id = ?", ["other", "other", "other:owner1", launch.flowId]);
  assert.equal(await origin(db, launch.flowId), snapshot);

  const cases: Array<[Partial<FlowRunInsert>, string | null]> = [
    [{ triggeredBy: "facade:launch-it" }, snapshot],
    [{ triggeredBy: "cron" }, null],
    [{ originSessionKey: `agent:main:session:invalid:user:owner1` }, null],
    [{ originSessionId: "agent:main:dashboard:user1", originSessionKey: "agent:main:dashboard:user1" }, null],
  ];
  for (const [i, [overrides, expected]] of cases.entries()) {
    const flowId = `another-launch-${i}`;
    assert.equal(await runs.insert({ ...launch, ...overrides, flowId }), true);
    assert.equal(await origin(db, flowId), expected);
  }
});

test("v38 upgrades standalone v37 without backfill and enables new direct registrations", async t => {
  const { db, runs, migrator } = await fixture(t);
  await db.exec("DELETE FROM schema_version WHERE version = ?", [sqliteLaunchOriginMigration.version]);
  for (const name of ["credentials_json", "origin_bot_id", "user_id", "launch_origin_json"]) {
    await db.exec(`ALTER TABLE flow_runs DROP COLUMN ${name}`);
  }
  await db.exec("INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, origin_session_id) VALUES ('historical', 'workflow1', 'failed', 1, ?)", [sessionId]);
  await migrator.migrate();
  await migrator.migrate();
  assert.equal(await migrator.getCurrentVersion(), sqliteLaunchOriginMigration.version);
  assert.equal(await origin(db, "historical"), null);
  assert.equal(await runs.insert(launch), true);
  assert.equal(await origin(db, launch.flowId), snapshot);
});

test("direct SQLite repository accepts ordinary registration on a ClawWeb schema without v163", async t => {
  const { db, runs } = await fixture(t);
  await db.exec("ALTER TABLE flow_runs DROP COLUMN launch_origin_json");
  assert.equal(await runs.insert(launch), true);
  assert.equal((await runs.findByFlowId(launch.flowId))?.origin_session_id, sessionId);
});

test("v38 adopts an externally provisioned column without replacing persisted evidence", async t => {
  const { db, runs, migrator } = await fixture(t);
  assert.equal(await runs.insert(launch), true);
  await db.exec("DELETE FROM schema_version WHERE version = ?", [sqliteLaunchOriginMigration.version]);
  await migrator.migrate();
  assert.equal(await migrator.getCurrentVersion(), sqliteLaunchOriginMigration.version);
  assert.equal(await origin(db, launch.flowId), snapshot);
});

test("direct MySQL repository writes the v163 field; only its missing-column error falls back", async () => {
  const writes: Array<{ sql: string; params?: unknown[] }> = [];
  let failure: Error | undefined;
  const db: IDatabase = {
    dbType: "mysql", query: async () => [], transaction: fn => fn(db), close: async () => {},
    async exec(sql, params) {
      writes.push({ sql, params });
      if (failure && sql.includes("launch_origin_json")) throw failure;
      return { affectedRows: 1 };
    },
  };
  const runs = new FlowRunRepository(db);
  assert.equal(await runs.insert(launch), true);
  assert.equal(writes.length, 1);
  assert.match(writes[0].sql, /launch_origin_json/);
  assert.equal(writes[0].params?.at(-1), snapshot);

  writes.length = 0;
  failure = Object.assign(new Error("Unknown column 'launch_origin_json' in 'field list'"), { code: "ER_BAD_FIELD_ERROR", errno: 1054 });
  assert.equal(await runs.insert(launch), true);
  assert.equal(writes.length, 2);
  assert.doesNotMatch(writes[1].sql, /launch_origin_json/);

  writes.length = 0;
  failure = Object.assign(new Error("Unknown column 'origin_session_id' in 'field list'"), { code: "ER_BAD_FIELD_ERROR", errno: 1054 });
  assert.equal(await runs.insert(launch), false);
  assert.equal(writes.length, 1);
});
