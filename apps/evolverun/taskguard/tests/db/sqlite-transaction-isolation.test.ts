import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { setImmediate } from "node:timers/promises";
import { SqliteDatabase } from "../../src/db/sqlite-database.js";
import type { IDatabase } from "../../src/db/types.js";

async function fixture(t: TestContext) {
  const db = new SqliteDatabase({ path: ":memory:" });
  t.after(() => db.close());
  await db.connect();
  await db.exec("CREATE TABLE items (value TEXT NOT NULL)");
  const insert = (target: IDatabase, value: string) => target.exec("INSERT INTO items VALUES (?)", [value]);
  const values = async (target: IDatabase = db) => (await target.query<{ value: string }>(
    "SELECT value FROM items ORDER BY rowid",
  )).map(row => row.value);
  return { db, insert, values };
}

for (const rollback of [false, true]) {
  test(`unrelated SQLite queries, writes, and transactions wait for an async ${rollback ? "rollback" : "commit"}`, async t => {
    const { db, insert, values } = await fixture(t);
    const entered = Promise.withResolvers<void>(), release = Promise.withResolvers<void>();
    const first = db.transaction(async tx => {
      await insert(tx, "inside");
      // A repository that holds the root DB still joins its owning transaction.
      assert.deepEqual(await values(), ["inside"]);
      entered.resolve();
      await release.promise;
      if (rollback) throw Error("first failed");
      return "committed";
    });
    const settled = rollback ? assert.rejects(first, /first failed/) : first;
    await entered.promise;
    const order: string[] = [];
    const read = values().then(result => { order.push("read"); return result; });
    const write = insert(db, "outside").then(() => { order.push("write"); });
    const transaction = db.transaction(async tx => {
      order.push("second transaction");
      await insert(tx, "second");
    });
    const outside = Promise.allSettled([read, write, transaction]);
    try {
      await setImmediate();
      assert.deepEqual(order, []);
    } finally {
      release.resolve();
      await Promise.all([settled, outside]);
    }
    if (!rollback) assert.equal(await first, "committed");
    assert.deepEqual(await read, rollback ? [] : ["inside"]);
    await write;
    await transaction;
    assert.deepEqual(order, ["read", "write", "second transaction"]);
    assert.deepEqual(await values(), rollback ? ["outside", "second"] : ["inside", "outside", "second"]);
  });
}

test("nested SQLite savepoints isolate rollback from outer and sibling work", async t => {
  const { db, insert, values } = await fixture(t);
  const entered = Promise.withResolvers<void>(), release = Promise.withResolvers<void>();
  await db.transaction(async outer => {
    await insert(outer, "outer");
    const nested = outer.transaction(async inner => {
      await insert(inner, "nested");
      await insert(outer, "ancestor facade inside nested");
      await insert(db, "root database inside nested");
      entered.resolve();
      await release.promise;
      throw Error("nested failed");
    });
    const failed = assert.rejects(nested, /nested failed/);
    await entered.promise;
    let outerWrote = false, siblingStarted = false;
    const outerWrite = insert(db, "outer survives").then(() => { outerWrote = true; });
    const sibling = db.transaction(async tx => { siblingStarted = true; await insert(tx, "sibling survives"); });
    const outcomes = Promise.allSettled([failed, outerWrite, sibling]);
    try {
      await setImmediate();
      assert.equal(outerWrote, false);
      assert.equal(siblingStarted, false);
    } finally {
      release.resolve();
      await outcomes;
    }
    await Promise.all([failed, outerWrite, sibling]);
  });
  assert.deepEqual(await values(), ["outer", "outer survives", "sibling survives"]);
});

test("outer SQLite rollback drains admitted nested work and undoes its released savepoint", async t => {
  const { db, insert, values } = await fixture(t);
  const entered = Promise.withResolvers<void>(), release = Promise.withResolvers<void>();
  let nested!: Promise<void>, finished = false;
  const transaction = db.transaction(async tx => {
    nested = tx.transaction(async inner => {
      entered.resolve();
      await release.promise;
      await insert(inner, "discard");
    });
    throw Error("outer failed");
  });
  const failed = assert.rejects(transaction, /outer failed/).then(() => { finished = true; });
  await entered.promise;
  try {
    await setImmediate();
    assert.equal(finished, false);
  } finally {
    release.resolve();
    await Promise.all([failed, nested]);
  }
  assert.deepEqual(await values(), []);
});

test("SQLite transaction facade cannot be borrowed or reused after its scope expires", async t => {
  const { db, insert, values } = await fixture(t);
  const entered = Promise.withResolvers<IDatabase>(), release = Promise.withResolvers<void>();
  const runDetached = Promise.withResolvers<void>();
  let detached!: Promise<unknown>;
  const work = db.transaction(async tx => {
    detached = runDetached.promise.then(() => insert(db, "expired async scope"));
    entered.resolve(tx);
    await release.promise;
    await assert.rejects(tx.close(), /cannot close during a transaction/);
    await insert(tx, "valid");
  });
  const escaped = await entered.promise;
  try {
    await assert.rejects(insert(escaped, "borrowed"), /transaction.*scope/i);
  } finally {
    release.resolve();
    await work;
  }
  const detachedFailure = assert.rejects(detached, /transaction.*scope.*no longer active/i);
  runDetached.resolve();
  await detachedFailure;
  await assert.rejects(values(escaped), /transaction.*scope/i);
  await assert.rejects(insert(escaped, "escaped"), /transaction.*scope/i);
  await assert.rejects(escaped.transaction(async () => {}), /transaction.*scope/i);
  await assert.rejects(escaped.close(), /transaction.*scope/i);
  assert.deepEqual(await values(), ["valid"]);
});

test("failed SQLite commit rolls back before the next unrelated write", async t => {
  const { db, insert, values } = await fixture(t);
  await db.exec("CREATE TABLE parents (id INTEGER PRIMARY KEY)");
  await db.exec("CREATE TABLE children (parent_id INTEGER REFERENCES parents(id) DEFERRABLE INITIALLY DEFERRED)");
  const failed = assert.rejects(db.transaction(async tx => {
    await tx.exec("INSERT INTO children VALUES (?)", [99]);
  }), /FOREIGN KEY constraint failed/);
  await Promise.all([failed, insert(db, "after rollback")]);
  assert.deepEqual(await db.query("SELECT * FROM children"), []);
  assert.deepEqual(await values(), ["after rollback"]);
});

test("SQLite close waits behind accepted work and blocks later operations", async t => {
  const { db, insert } = await fixture(t);
  const entered = Promise.withResolvers<void>(), release = Promise.withResolvers<void>();
  const work = db.transaction(async tx => {
    entered.resolve();
    await release.promise;
    await insert(tx, "transaction");
  });
  await entered.promise;
  const write = insert(db, "queued");
  let closed = false;
  const closing = db.close().then(() => { closed = true; });
  const refused = assert.rejects(db.query("SELECT 1"), /not open|closed/i);
  const outcomes = Promise.allSettled([work, write, closing, refused]);
  try {
    await setImmediate();
    assert.equal(closed, false);
  } finally {
    release.resolve();
    await outcomes;
  }
  await Promise.all([work, write, closing, refused]);
  await assert.rejects(db.connect(), /cannot reconnect/);
});
