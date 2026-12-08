import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { setImmediate } from "node:timers/promises";
import { SqliteDatabase } from "../../src/db/sqlite-database.js";
import type { IDatabase } from "../../src/db/types.js";
import { SchemaMigrator } from "../../src/db/migrator.js";
import { FlowRunRepository } from "../../src/db/repositories/flow-run-repository.js";

async function database(t: TestContext) {
  const db = new SqliteDatabase({ path: ":memory:" });
  await db.connect();
  t.after(() => db.close());
  return db;
}

test("failed strict retry receipt cannot roll back an acknowledged completion on the same SQLite connection", async t => {
  const db = await database(t);
  await new SchemaMigrator(db, "sqlite").migrate();
  const runs = new FlowRunRepository(db);
  await db.exec(`INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, completed_at)
    VALUES ('retry-flow', 'workflow', 'failed', 1, 2), ('other-flow', 'workflow', 'running', 1, NULL);
    INSERT INTO node_executions (flow_id, workflow_id, node_id, status, started_at)
      VALUES ('retry-flow', 'workflow', 'node', 'failed', 1);
    CREATE TRIGGER reject_receipt BEFORE INSERT ON flow_events
      BEGIN SELECT RAISE(ABORT, 'receipt write failed'); END;`);

  // Both calls race on exactly the same adapter/connection.
  const retry = assert.rejects(runs.resumeRecoveryRetry("retry-flow", 1, '{"workflowId":"workflow","retryEpoch":1}',
    { requestId: "request", nodeId: "node" }), /receipt write failed/);
  const completed = runs.updateCompletion("other-flow", { status: "succeeded", completedAt: 3 });
  assert.equal((await Promise.all([retry, completed]))[1], true);

  const [failed] = await db.query("SELECT status, retry_epoch, completed_at FROM flow_runs WHERE flow_id = ?", ["retry-flow"]);
  const [other] = await db.query("SELECT status, retry_epoch, completed_at FROM flow_runs WHERE flow_id = ?", ["other-flow"]);
  assert.deepEqual({ ...failed }, { status: "failed", retry_epoch: 0, completed_at: 2 });
  assert.deepEqual({ ...other }, { status: "succeeded", retry_epoch: 0, completed_at: 3 });
  assert.deepEqual(await db.query("SELECT event_id FROM flow_events"), []);
});

test("unrelated reads and transactions wait for the owner; a scoped view cannot escape", async t => {
  const db = await database(t);
  await db.exec("CREATE TABLE records (value TEXT)");
  const entered = Promise.withResolvers<IDatabase>();
  const release = Promise.withResolvers<void>();
  const first = db.transaction(async tx => {
    await tx.exec("INSERT INTO records VALUES (?)", ["transaction"]);
    entered.resolve(tx);
    await release.promise;
    await assert.rejects(db.close(), /cannot close inside a transaction/);
    await assert.rejects(tx.close(), /cannot close a transaction view/);
  });
  const view = await Promise.race([entered.promise, first.then(() => { throw new Error("transaction did not start"); })]);
  let readFinished = false;
  let nextEntered = false;
  const read = db.query<{ value: string }>("SELECT value FROM records").then(rows => {
    readFinished = true;
    return rows.map(row => row.value);
  });
  const second = db.transaction(async tx => {
    nextEntered = true;
    await tx.exec("INSERT INTO records VALUES (?)", ["after commit"]);
  });
  const finished = Promise.all([first, read, second]);
  try {
    await assert.rejects(view.query("SELECT value FROM records"), /view is not active in this context/);
    await setImmediate();
    assert.equal(readFinished, false);
    assert.equal(nextEntered, false);
  } finally {
    release.resolve();
    await finished;
  }
  assert.deepEqual(await read, ["transaction"]);
  assert.deepEqual((await db.query("SELECT value FROM records ORDER BY rowid")).map(row => row.value), ["transaction", "after commit"]);
  await assert.rejects(view.exec("INSERT INTO records VALUES (?)", ["stale"]), /view is not active/);
});

test("root facade and nested transaction statements share the owner's rollback", async t => {
  const db = await database(t);
  await db.exec("CREATE TABLE records (value TEXT)");
  await assert.rejects(db.transaction(async tx => {
    await db.exec("INSERT INTO records VALUES (?)", ["facade"]);
    await tx.transaction(inner => inner.exec("INSERT INTO records VALUES (?)", ["nested view"]));
    await db.transaction(inner => inner.exec("INSERT INTO records VALUES (?)", ["nested facade"]));
    assert.equal((await tx.query("SELECT value FROM records")).length, 3);
    throw new Error("abort owner");
  }), /abort owner/);
  assert.deepEqual(await db.query("SELECT value FROM records"), []);
});
