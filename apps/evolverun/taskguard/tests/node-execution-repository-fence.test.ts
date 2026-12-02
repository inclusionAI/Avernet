import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { setImmediate } from "node:timers/promises";
import { SchemaMigrator } from "../src/db/migrator.js";
import { NodeExecutionRepository } from "../src/db/repositories/node-execution-repository.js";
import { SqliteDatabase } from "../src/db/sqlite-database.js";
import type { IDatabase } from "../src/db/types.js";

const start = (flowId: string, attempt = 1) => ({
  flowId, workflowId: "wf", nodeId: "target", status: "running", attempt, startedAt: 10,
});
const completion = { status: "succeeded", completedAt: 20, outputJson: '{"ok":true}' };
const rejectedInsert = { insertId: -1, affectedRows: 0 };

async function fixture(t: TestContext, mailbox = true, path = ":memory:") {
  const db = new SqliteDatabase({ path });
  await db.connect();
  t.after(() => db.close());
  await new SchemaMigrator(db, "sqlite").migrate();
  // Exercise the shared schema's existing optimistic-locking column in the local fixture.
  await db.exec("ALTER TABLE node_executions ADD COLUMN version BIGINT NOT NULL DEFAULT 1");
  if (mailbox) await db.exec("CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT)");
  return { db, nodes: new NodeExecutionRepository(db) };
}

async function seedParent(db: IDatabase, flowId: string) {
  await db.exec("INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, retry_epoch) VALUES (?, 'wf', 'failed', 10, 2)", [flowId]);
}

async function useCaseInsensitiveParentFlow(db: IDatabase) {
  await db.exec(`CREATE TEMP TABLE flow_runs (
    flow_id TEXT PRIMARY KEY COLLATE NOCASE, workflow_id TEXT, status TEXT, started_at INTEGER, retry_epoch INTEGER
  )`);
}

async function useCaseInsensitiveNodeFlow(db: IDatabase) {
  const [table] = await db.query<{ sql: string }>("SELECT sql FROM sqlite_schema WHERE name = 'node_executions'");
  const flowColumn = "flow_id VARCHAR(255) NOT NULL";
  assert.ok(table.sql.includes(flowColumn));
  await db.exec(table.sql.replace(/^CREATE TABLE/, "CREATE TEMP TABLE").replace(flowColumn, `${flowColumn} COLLATE NOCASE`));
}

for (const withParent of [true, false]) {
  test(`audited ownership blocks every legacy SQLite node write ${withParent ? "with a parent" : "for an orphan"}`, async t => {
    const { db, nodes } = await fixture(t);
    const flowId = "owned";
    if (withParent) await seedParent(db, flowId);
    const { insertId } = await nodes.insert(start(flowId));
    assert.ok(insertId > 0);
    await db.exec("INSERT INTO flow_retry_requests VALUES (?, 'v2_managed')", [flowId]);
    const before = await db.query("SELECT * FROM node_executions");

    assert.deepEqual(await nodes.insert(start(flowId, 2)), rejectedInsert);
    assert.equal(await nodes.updateCompletion(insertId, completion), false);
    assert.equal(await nodes.updateCompletionByFlowNode(flowId, "target", 1, completion), false);
    assert.equal(await nodes.updateProgressMessage(flowId, "target", 1, "should not change"), false);
    assert.equal(await nodes.reconcileStaleRunning(flowId, "failed", undefined, 2), 0);
    assert.deepEqual(await db.query("SELECT * FROM node_executions"), before);
  });
}

test("SQLite alias matches check the canonical parent but preserve the ordinary write target", async t => {
  const { db, nodes } = await fixture(t);
  // Model a collation that lets caller/node spellings alias the parent even
  // when the mailbox and the actual node row use exact flow IDs.
  await useCaseInsensitiveParentFlow(db);
  await seedParent(db, "Canonical-Flow");
  const alias = "canonical-flow";
  const { insertId, affectedRows } = await nodes.insert(start(alias));
  assert.equal(affectedRows, 1);
  assert.equal(await nodes.updateProgressMessage(alias, "target", 1, "ordinary progress"), true);
  const before = await db.query("SELECT * FROM node_executions");
  assert.equal(before[0].flow_id, alias);
  for (const ownedId of [alias, "Canonical-Flow"]) {
    await db.exec("INSERT INTO flow_retry_requests VALUES (?, 'v2_managed')", [ownedId]);
    assert.deepEqual(await nodes.insert(start(alias, 2)), rejectedInsert);
    assert.equal(await nodes.updateCompletion(insertId, completion), false);
    assert.equal(await nodes.updateCompletionByFlowNode(alias, "target", 1, completion), false);
    assert.equal(await nodes.updateProgressMessage(alias, "target", 1, "blocked"), false);
    assert.equal(await nodes.reconcileStaleRunning(alias, "failed", undefined, 2), 0);
    assert.deepEqual(await db.query("SELECT * FROM node_executions"), before);
    await db.exec("DELETE FROM flow_retry_requests WHERE flow_id = ?", [ownedId]);
  }
});

for (const mailboxCollation of ["BINARY", "NOCASE"]) {
  test(`case-insensitive nodes cannot reach a different parent and ${mailboxCollation} mailbox marker`, async t => {
    const { db, nodes } = await fixture(t, false);
    await useCaseInsensitiveNodeFlow(db);
    await db.exec(`CREATE TABLE flow_retry_requests (flow_id TEXT COLLATE ${mailboxCollation}, status TEXT)`);
    await seedParent(db, "CASED");
    await seedParent(db, "cased");
    const protectedNode = await nodes.insert(start("CASED"));
    assert.equal(protectedNode.affectedRows, 1);
    assert.equal((await nodes.insert(start("cased", 2))).affectedRows, 1);
    await db.exec("INSERT INTO flow_retry_requests VALUES ('CASED', 'v2_managed')");
    const readProtected = () => db.query("SELECT * FROM node_executions WHERE id = ?", [protectedNode.insertId]);
    const before = await readProtected();

    assert.equal(await nodes.updateCompletionByFlowNode("cased", "target", 1, completion), false);
    assert.equal(await nodes.updateProgressMessage("cased", "target", 1, "blocked"), false);
    assert.equal(await nodes.updateProgressMessage("cased", "target", 2, "ordinary progress"), true);
    assert.equal(await nodes.reconcileStaleRunning("cased", "failed", undefined, 2), 1);
    assert.deepEqual(await readProtected(), before);
  });
}

test("case-insensitive by-flow writes include the checked canonical ID, not a third spelling", async t => {
  const { db, nodes } = await fixture(t);
  await useCaseInsensitiveNodeFlow(db);
  await useCaseInsensitiveParentFlow(db);
  await seedParent(db, "Canonical-Flow");
  assert.equal((await nodes.insert(start("Canonical-Flow"))).affectedRows, 1);
  const third = await nodes.insert(start("CANONICAL-FLOW", 2));
  assert.equal(third.affectedRows, 1);
  const readThird = () => db.query("SELECT * FROM node_executions WHERE id = ?", [third.insertId]);
  const before = await readThird();

  assert.equal(await nodes.updateProgressMessage("canonical-flow", "target", 1, "ordinary progress"), true);
  assert.equal(await nodes.updateCompletionByFlowNode("canonical-flow", "target", 2, completion), false);
  assert.equal(await nodes.updateProgressMessage("canonical-flow", "target", 2, "blocked"), false);
  assert.equal(await nodes.reconcileStaleRunning("canonical-flow", "failed", undefined, 2), 1);
  assert.deepEqual(await readThird(), before);
});

test("SQLite ID completion rejects a case-only reparenting even to a checked spelling", async t => {
  const { db, nodes } = await fixture(t);
  await useCaseInsensitiveNodeFlow(db);
  await useCaseInsensitiveParentFlow(db);
  await seedParent(db, "Candidate");
  const { insertId, affectedRows } = await nodes.insert(start("candidate"));
  assert.equal(affectedRows, 1);
  const query = db.query.bind(db);
  t.mock.method(db, "query", async (sql: string, params?: unknown[]) => {
    if (sql.includes("FROM flow_runs")) {
      // Simulate a node changing flows after the unlocked candidate read.
      await db.exec("UPDATE node_executions SET flow_id = 'Candidate' WHERE id = ?", [insertId]);
    }
    return query(sql, params);
  });
  assert.equal(await nodes.updateCompletion(insertId, completion), false);
  const [row] = await db.query("SELECT flow_id, status FROM node_executions WHERE id = ?", [insertId]);
  assert.deepEqual({ ...row }, { flow_id: "Candidate", status: "running" });
});

for (const mailbox of [true, false]) {
  test(`ordinary SQLite node writes keep their existing semantics ${mailbox ? "with a mailbox" : "before the mailbox existed"}`, async t => {
    const { db, nodes } = await fixture(t, mailbox);
    const flowId = "ordinary";
    await seedParent(db, flowId);
    if (mailbox) {
      await db.exec("INSERT INTO flow_retry_requests VALUES (?, 'v2_rejected'), (?, 'claimed'), ('other', 'v2_managed')", [flowId, flowId]);
    }
    const { insertId, affectedRows } = await nodes.insert(start(flowId));
    assert.equal(affectedRows, 1);
    assert.equal((await nodes.insert(start(flowId))).affectedRows, 0);
    assert.equal(await nodes.updateProgressMessage(flowId, "target", 1, "working"), true);
    assert.equal(await nodes.updateCompletion(insertId, completion), true);
    assert.equal(await nodes.updateCompletion(-1, completion), false);
    const [row] = await nodes.findByFlowAndNode(flowId, "target");
    assert.equal(row.status, "succeeded");
    assert.equal(row.output_json, completion.outputJson);
    assert.equal(row.progress_message, "working");
    assert.equal(await nodes.updateCompletionByFlowNode(flowId, "target", 1, {
      ...completion, status: "running", startedAt: 15, expectedVersion: row.version,
    }), true);
    assert.equal(await nodes.updateCompletionByFlowNode(flowId, "target", 1, {
      ...completion, expectedVersion: row.version,
    }), false);
    assert.equal(await nodes.reconcileStaleRunning(flowId, "failed", "reconciled", 1), 0);
    assert.equal(await nodes.reconcileStaleRunning(flowId, "failed", "reconciled", 2), 1);
    const [reconciled] = await nodes.findByFlowAndNode(flowId, "target");
    assert.equal(reconciled.version, row.version + 1);
    assert.equal(reconciled.started_at, 15);
    assert.equal(reconciled.status, "failed");
    assert.equal(reconciled.error_text, "reconciled");

    const orphan = await nodes.insert(start("historical-orphan"));
    assert.equal(orphan.affectedRows, 1);
    assert.equal(await nodes.updateProgressMessage("historical-orphan", "target", 1, "working"), true);
    assert.equal(await nodes.updateCompletionByFlowNode("historical-orphan", "target", 1, completion), true);
    assert.equal(await nodes.updateCompletion(orphan.insertId, { ...completion, status: "failed" }), true);
    assert.equal(await nodes.reconcileStaleRunning("historical-orphan", "failed"), 0);
  });
}

test("SQLite legacy node writes fail closed on a malformed mailbox or an unrelated missing table", async t => {
  const { db, nodes } = await fixture(t, false);
  const flowId = "malformed";
  await seedParent(db, flowId);
  const { insertId } = await nodes.insert(start(flowId));
  const before = await db.query("SELECT * FROM node_executions");
  await db.exec("CREATE TABLE flow_retry_requests (flow_id TEXT)");

  assert.deepEqual(await nodes.insert(start(flowId, 2)), rejectedInsert);
  assert.equal(await nodes.updateProgressMessage(flowId, "target", 1, "not written"), false);
  await assert.rejects(nodes.updateCompletion(insertId, completion), /no such column: status/);
  await assert.rejects(nodes.updateCompletionByFlowNode(flowId, "target", 1, completion), /no such column: status/);
  await assert.rejects(nodes.reconcileStaleRunning(flowId, "failed", undefined, 2), /no such column: status/);
  await db.exec("DROP TABLE flow_retry_requests");
  await db.exec("CREATE VIEW flow_retry_requests AS SELECT * FROM unrelated_missing_table");
  await assert.rejects(nodes.updateCompletion(insertId, completion), /no such table: .*unrelated_missing_table/);
  assert.deepEqual(await db.query("SELECT * FROM node_executions"), before);
});

test("concurrent ordinary SQLite node writes serialize on the shared connection", async t => {
  const { db, nodes } = await fixture(t);
  await seedParent(db, "parallel");
  const secondRepo = new NodeExecutionRepository(db);
  const [first, second] = await Promise.all([nodes.insert(start("parallel")), secondRepo.insert(start("parallel", 2))]);
  assert.equal(first.affectedRows, 1);
  assert.equal(second.affectedRows, 1);
  assert.deepEqual(await Promise.all([
    secondRepo.updateCompletion(first.insertId, completion),
    nodes.updateProgressMessage("parallel", "target", 2, "working"),
  ]), [true, true]);
});

for (const rollback of [false, true]) {
  test(`ordinary SQLite node insert waits for an unrelated ${rollback ? "rollback" : "commit"} on the same connection`, async t => {
    const { db, nodes } = await fixture(t);
    await seedParent(db, "ordinary");
    const entered = Promise.withResolvers<void>(), release = Promise.withResolvers<void>();
    const transaction = db.transaction(async tx => {
      await tx.exec("INSERT INTO flow_retry_requests VALUES ('ordinary', 'v2_managed')");
      entered.resolve();
      await release.promise;
      if (rollback) throw Error("roll back unrelated mailbox write");
    });
    const finished = rollback ? assert.rejects(transaction, /roll back unrelated mailbox write/) : transaction;
    await entered.promise;
    let settled = false;
    const insert = nodes.insert(start("ordinary")).then(result => { settled = true; return result; });
    try {
      await setImmediate();
      assert.equal(settled, false, "ordinary insert must wait instead of rejecting or seeing the uncommitted marker");
    } finally {
      release.resolve();
      await Promise.all([finished, insert]);
    }
    if (rollback) {
      assert.equal((await insert).affectedRows, 1);
    } else {
      assert.deepEqual(await insert, rejectedInsert);
    }
    assert.equal((await nodes.findByFlowAndNode("ordinary", "target")).length, rollback ? 1 : 0);
    assert.equal((await db.query("SELECT * FROM flow_retry_requests")).length, rollback ? 0 : 1);
  });
}

test("SQLite holds the writer lock between the ownership check and the node insert", async t => {
  const dir = await mkdtemp(join(tmpdir(), "taskguard-node-fence-"));
  const path = join(dir, "taskguard.db");
  const { db, nodes } = await fixture(t, true, path);
  await seedParent(db, "contended");
  const registrar = new DatabaseSync(path);
  t.after(async () => {
    registrar.close();
    await db.close();
    await rm(dir, { recursive: true, force: true });
  });
  const persistOwner = () => registrar.exec("INSERT INTO flow_retry_requests VALUES ('contended', 'v2_managed')");
  const exec = db.exec.bind(db);
  const write = t.mock.method(db, "exec", async (sql: string, params?: unknown[]) => {
    assert.match(sql, /^INSERT OR IGNORE INTO node_executions/);
    assert.throws(persistOwner, /database is locked/);
    return exec(sql, params);
  });

  assert.equal((await nodes.insert(start("contended"))).affectedRows, 1);
  persistOwner();
  assert.deepEqual(await nodes.insert(start("contended", 2)), rejectedInsert);
  assert.equal(write.mock.callCount(), 1);
});

test("MySQL ID completion resolves the candidate before locking and pins the update to that flow", async () => {
  const calls: string[] = [];
  let ownedFlowId: string | undefined;
  const tx: IDatabase = {
    dbType: "mysql",
    async query<T>(sql: string, params: unknown[]): Promise<T[]> {
      if (sql.includes("FROM node_executions")) {
        calls.push("candidate");
        assert.equal(sql, "SELECT flow_id FROM node_executions WHERE id = ?");
        assert.deepEqual(params, [42]);
        return [{ flow_id: "candidate" }] as T[];
      }
      assert.match(sql, / FOR UPDATE$/);
      if (sql.includes("FROM flow_runs")) {
        assert.deepEqual(params, ["candidate"]);
        calls.push("parent");
        return [{ flow_id: "Candidate" }] as T[];
      }
      const [flowId] = params;
      assert.deepEqual(params, [flowId, flowId]);
      calls.push(`mailbox:${flowId}`);
      assert.match(sql, /FROM flow_retry_requests WHERE flow_id = \? AND status = 'v2_managed' AND BINARY flow_id = BINARY \?/);
      return (flowId === ownedFlowId ? [{ present: 1 }] : []) as T[];
    },
    async exec(sql, params) {
      calls.push("write");
      assert.match(sql, /WHERE id = \? AND BINARY flow_id = BINARY \?$/);
      assert.deepEqual(params?.slice(-2), [42, "candidate"]);
      // A row that was reparented since the candidate lookup doesn't match.
      return { affectedRows: 0 };
    },
    async transaction() { throw new Error("unexpected nested transaction"); },
    async close() {},
  };
  const db: IDatabase = {
    ...tx,
    async query() { throw new Error("unexpected read outside transaction"); },
    async exec() { throw new Error("unexpected write outside transaction"); },
    async transaction<T>(fn: (db: IDatabase) => Promise<T>) { return fn(tx); },
  };
  const nodes = new NodeExecutionRepository(db);
  assert.equal(await nodes.updateCompletion(42, completion), false);
  const checked = ["candidate", "parent", "mailbox:candidate", "mailbox:Candidate"];
  assert.deepEqual(calls.splice(0), [...checked, "write"]);
  ownedFlowId = "Candidate";
  assert.equal(await nodes.updateCompletion(42, completion), false);
  assert.deepEqual(calls, checked);
});
