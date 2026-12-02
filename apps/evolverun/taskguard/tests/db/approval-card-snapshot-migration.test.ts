import assert from "node:assert/strict";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test, { type TestContext } from "node:test";
import { SchemaMigrator } from "../../src/db/migrator.js";
import { applyApprovalCardSnapshotMigration, approvalCardSnapshotMigrations } from "../../src/db/migrations/approval-card-snapshot.js";
import { sqliteLaunchOriginMigration } from "../../src/db/migrations/launch-origin.js";
import { adaptDdl, migrations } from "../../src/db/schema.js";
import { SqliteDatabase } from "../../src/db/sqlite-database.js";
import type { IDatabase, Row } from "../../src/db/types.js";

const version = 37;
const ddl = approvalCardSnapshotMigrations[0].sql;
const names = ddl.map((sql) => sql.match(/ADD COLUMN (\w+)/)![1]);
const sqlFile = (dialect: string) => readFile(new URL(`../../scripts/sql/migrate_v${version}_${dialect}.sql`, import.meta.url), "utf8");

async function memory(t: TestContext, previous = true) {
  const db = new SqliteDatabase({ path: ":memory:" });
  await db.connect();
  t.after(() => db.close());
  if (previous) {
    await db.exec("CREATE TABLE schema_version (version INTEGER NOT NULL, description TEXT)");
    await db.exec("INSERT INTO schema_version (version) VALUES (?)", [version - 1]);
    await db.exec("CREATE TABLE approval_cards (id INTEGER PRIMARY KEY)");
    await db.exec("CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY, retry_epoch INTEGER NOT NULL DEFAULT 0, state_json TEXT)");
    await db.exec("INSERT INTO approval_cards (id) VALUES (1)");
  }
  return db;
}

async function recorded(db: IDatabase) {
  const rows = await db.query<{ count: number }>("SELECT COUNT(*) AS count FROM schema_version WHERE version = ? AND description = ?", [version, approvalCardSnapshotMigrations[0].description]);
  return rows[0].count;
}
async function runTwice(db: IDatabase) {
  await new SchemaMigrator(db, "sqlite").migrate();
  await new SchemaMigrator(db, "sqlite").migrate();
  assert.equal(await recorded(db), 1);
}
async function assertNulls(db: IDatabase) {
  const rows = await db.query<Row>(`SELECT ${names.join(", ")} FROM approval_cards WHERE id = 1`);
  assert.deepEqual({ ...rows[0] }, Object.fromEntries(names.map((name) => [name, null])));
}
function intercept(db: IDatabase, failure: (kind: "query" | "exec", sql: string) => void): IDatabase {
  return {
    dbType: db.dbType,
    query: async <T>(sql: string, params?: unknown[]) => { failure("query", sql); return db.query<T>(sql, params); },
    exec: async (sql, params) => { failure("exec", sql); return db.exec(sql, params); },
    transaction: (fn) => db.transaction((tx) => fn(intercept(tx, failure))),
    close: () => db.close(),
  };
}

test("versions unique, ascending; v37 snapshot scripts match the exact runtime DDL", async () => {
  assert.deepEqual(migrations.filter(m => m.version === version), approvalCardSnapshotMigrations);
  const versions = migrations.map((m) => m.version);
  assert.equal(new Set(versions).size, versions.length);
  assert.deepEqual(versions, [...versions].sort((a, b) => a - b));
  for (const dialect of ["sqlite", "mysql"] as const) {
    const statements = (await sqlFile(dialect)).replace(/--[^\n]*/g, "").split(";").map((s) => s.trim()).filter(Boolean);
    assert.deepEqual(statements, ddl.map((sql) => adaptDdl(sql, dialect)));
  }
});

test("real SQLite full historical schema -> manual script -> two runtime restarts records once, preserves NULL/history", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "approval-snapshot-migration-"));
  const path = join(dir, "engine.sqlite");
  let db = new SqliteDatabase({ path });
  t.after(async () => { await db.close(); await rm(dir, { recursive: true, force: true }); });
  await db.connect();
  await db.exec("CREATE TABLE schema_version (id INTEGER PRIMARY KEY AUTOINCREMENT, version INTEGER NOT NULL, description TEXT)");
  for (const migration of migrations.filter((m) => m.version < version && !m.mysqlOnly)) {
    for (const sql of migration.sql) await db.exec(adaptDdl(sql, "sqlite"));
    await db.exec("INSERT INTO schema_version (version, description) VALUES (?, ?)", [migration.version, migration.description]);
  }
  await db.exec("INSERT INTO approval_cards (id, flow_id, node_id, workflow_id, approver_ids, message) VALUES (1, 'old-flow', 'old-node', 'old-workflow', '123', 'keep')");
  const history = await db.query("SELECT * FROM schema_version ORDER BY id");
  await db.exec(await sqlFile("sqlite"));
  assert.equal(await recorded(db), 0, "manual script must not blindly stamp the engine ledger");
  for (let attempt = 0; attempt < 2; attempt++) {
    await db.close();
    db = new SqliteDatabase({ path });
    await db.connect();
    await new SchemaMigrator(db, "sqlite").migrate();
    assert.equal(await recorded(db), 1);
    await assertNulls(db);
  }
  assert.deepEqual((await db.query("SELECT * FROM schema_version ORDER BY id")).slice(0, history.length), history);
  assert.equal((await db.query<{ message: string }>("SELECT message FROM approval_cards WHERE id = 1"))[0].message, "keep");
});

test("snapshot follows the published retry fence without relabelling its ledger or state", async (t) => {
  const db = await memory(t);
  const publishedDescription = "Add flow retry epoch closeout fence and optional state snapshot";
  await db.exec("UPDATE schema_version SET description = ? WHERE version = ?", [publishedDescription, version - 1]);
  await db.exec("INSERT INTO flow_runs (flow_id, retry_epoch, state_json) VALUES ('fenced', 7, 'keep published state')");
  const fence = await db.query("SELECT * FROM schema_version WHERE version = ?", [version - 1]);
  const nativeSchema = await db.query<Row>("PRAGMA table_info(flow_runs)");
  const nativeColumns = nativeSchema.map(row => row.name);
  const nativeState = await db.query("SELECT flow_id, retry_epoch, state_json FROM flow_runs");
  const registeredFence = migrations.find(m => m.version === version - 1);
  if (registeredFence) {
    assert.equal(registeredFence.description, publishedDescription);
    assert.ok(registeredFence.sql.every(sql => !sql.includes("approval_cards")));
  }
  await runTwice(db);
  assert.deepEqual(await db.query("SELECT * FROM schema_version WHERE version = ?", [version - 1]), fence);
  assert.deepEqual((await db.query<Row>("PRAGMA table_info(flow_runs)")).filter(row => nativeColumns.includes(row.name)), nativeSchema);
  assert.deepEqual(await db.query("SELECT flow_id, retry_epoch, state_json FROM flow_runs"), nativeState);
  assert.deepEqual((await db.query<{ version: number }>("SELECT version FROM schema_version ORDER BY version")).map(row => row.version), [version - 1, version, sqliteLaunchOriginMigration.version]);
});

test("fresh SQLite runs the complete registered migration chain twice", async (t) => {
  const db = await memory(t, false);
  await runTwice(db);
  const info = await db.query<Row>("PRAGMA table_xinfo(approval_cards)");
  for (const name of names) {
    const column = info.find((row) => row.name === name)!;
    assert.ok(column);
    assert.equal(column.type, name === "input_snapshot_at" ? "INTEGER" : "TEXT");
    assert.equal(column.notnull, 0);
  }
});

for (const existing of [[0], [1, 3], [2, 4], [0, 1, 2, 3, 4]]) {
  test(`SQLite partial/owner-first ${existing.join(",")} -> runtime twice, preserving existing values and NULL`, async (t) => {
    const db = await memory(t);
    for (const i of existing) await db.exec(adaptDdl(ddl[i], "sqlite"));
    await db.exec("INSERT INTO approval_cards (id) VALUES (2)");
    for (const i of existing) await db.exec(`UPDATE approval_cards SET ${names[i]} = ? WHERE id = 2`, [i === 2 ? 123 : `keep-${i}`]);
    // Separate owner's extra column/ledger are not a license to rewrite either.
    await db.exec("ALTER TABLE approval_cards ADD COLUMN comment TEXT");
    await db.exec("CREATE TABLE other_owner_version (version INTEGER)");
    await db.exec("INSERT INTO other_owner_version VALUES (153)");
    await runTwice(db);
    await assertNulls(db);
    const [row] = await db.query<Row>(`SELECT ${names.join(", ")} FROM approval_cards WHERE id = 2`);
    for (let i = 0; i < names.length; i++) assert.equal(row[names[i]], existing.includes(i) ? i === 2 ? 123 : `keep-${i}` : null);
    assert.equal((await db.query<{ version: number }>("SELECT version FROM other_owner_version"))[0].version, 153);
  });
}

for (const definition of ["params_json INTEGER", "params_json TEXT NOT NULL DEFAULT ''", "params_json TEXT DEFAULT 'NULL'", "input_snapshot_at TEXT", "params_json TEXT GENERATED ALWAYS AS ('x') VIRTUAL"]) {
  test(`SQLite rejects incompatible preinstalled ${definition} without version or other DDL`, async (t) => {
    const db = await memory(t);
    await db.exec(`ALTER TABLE approval_cards ADD COLUMN ${definition}`);
    for (let attempt = 0; attempt < 2; attempt++) await assert.rejects(new SchemaMigrator(db, "sqlite").migrate(), /Incompatible approval_cards/);
    assert.equal(await recorded(db), 0);
    assert.equal((await db.query<Row>("PRAGMA table_xinfo(approval_cards)")).length, 2);
  });
}

for (const stage of ["CREATE TABLE IF NOT EXISTS schema_version", "SELECT MAX(version)", "PRAGMA table_xinfo", "ADD COLUMN input_json", "INSERT INTO schema_version"]) {
  test(`SQLite propagates permission/DDL/read/ledger failure at ${stage}; no version`, async (t) => {
    const needsCreate = stage === "CREATE TABLE IF NOT EXISTS schema_version";
    const db = await memory(t, !needsCreate);
    const error = new Error(`permission denied: ${stage}`);
    const failing = intercept(db, (_kind, sql) => { if (sql.includes(stage)) throw error; });
    for (let attempt = 0; attempt < 2; attempt++) await assert.rejects(new SchemaMigrator(failing, "sqlite").migrate(), (e: unknown) => e === error);
    if (needsCreate) {
      assert.deepEqual(await db.query("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"), [], "denied necessary CREATE must leave no ledger");
    } else {
      assert.equal(await recorded(db), 0);
      assert.equal((await db.query<Row>("PRAGMA table_xinfo(approval_cards)")).length, 1, "SQLite DDL must roll back");
    }
  });
}

test("unknown DDL is rejected before adoption; unrelated duplicate errors propagate", async (t) => {
  const db = await memory(t);
  await assert.rejects(applyApprovalCardSnapshotMigration(db, "sqlite", [...ddl.map((sql) => adaptDdl(sql, "sqlite")), "ALTER TABLE approval_cards ADD COLUMN unknown TEXT"]), /Unexpected approval snapshot DDL/);
  const error = new Error("duplicate column name: unknown");
  await assert.rejects(new SchemaMigrator(intercept(db, (_kind, sql) => { if (sql.includes("ADD COLUMN params_json")) throw error; }), "sqlite").migrate(), (e: unknown) => e === error);
  assert.equal(await recorded(db), 0);
});

// Strict IDatabase contract simulator, not a live MySQL/ZDAS connection.
function mysqlFixture(existing: number[] = [], ledgerExists = true) {
  let hasLedger = ledgerExists;
  let current = version - 1;
  const metadata = new Map<string, Row>([["id", { Field: "id", Type: "bigint", Null: "NO", Default: null, Key: "PRI", Extra: "auto_increment" }]]);
  const column = (i: number) => ({ Field: names[i], Type: i === 2 ? "bigint(20)" : i < 2 ? "mediumtext" : "text", Null: "YES", Default: null, Key: "", Extra: "" });
  for (const i of existing) metadata.set(names[i], column(i));
  const executed: string[] = [];
  const records: number[] = [];
  let fail: string | undefined;
  const db: IDatabase = {
    dbType: "mysql",
    query: async <T>(sql: string): Promise<T[]> => {
      if (sql === "SELECT MAX(version) AS version FROM schema_version") {
        if (!hasLedger) throw Object.assign(new Error("Table 'fixture.schema_version' doesn't exist"), { code: "ER_NO_SUCH_TABLE" });
        return [{ version: current }] as T[];
      }
      if (sql === "SELECT version FROM schema_version WHERE version = ? AND description = ?") return records.map((version) => ({ version })) as T[];
      assert.equal(sql, "SHOW COLUMNS FROM approval_cards");
      return [...metadata.values()] as T[];
    },
    exec: async (sql, params = []) => {
      executed.push(sql);
      if (fail && sql.includes(fail)) throw new Error("simulated MySQL permission denied");
      if (sql.startsWith("CREATE TABLE IF NOT EXISTS schema_version")) {
        hasLedger = true;
        return { affectedRows: 0 };
      }
      const index = ddl.indexOf(sql);
      if (index >= 0) {
        assert.ok(!metadata.has(names[index]), "must not re-add an installed column");
        metadata.set(names[index], column(index));
        return { affectedRows: 0 };
      }
      assert.equal(sql, "INSERT INTO schema_version (version, description) VALUES (?, ?)");
      assert.ok(names.every((name) => metadata.has(name)));
      assert.equal(params[0], version);
      current = version;
      records.push(version);
      return { affectedRows: 1 };
    },
    transaction: async (fn) => fn(db), // DDL survives failed TX, as in MySQL.
    close: async () => {},
  };
  return { db, metadata, executed, records, failAt: (sql?: string) => { fail = sql; } };
}
for (const existing of [[], [0, 2], [0, 1, 2, 3, 4]]) {
  test(`MySQL interface ${existing.join(",") || "none"} installed -> runtime twice, exact missing DDL and one ledger write`, async () => {
    const fixture = mysqlFixture(existing);
    for (let i = 0; i < 2; i++) await new SchemaMigrator(fixture.db, "mysql").migrate();
    assert.deepEqual(fixture.executed.filter((sql) => sql.startsWith("ALTER")), ddl.filter((_sql, i) => !existing.includes(i)));
    assert.deepEqual(fixture.records, [version]);
  });
}

test("MySQL incompatible type/null/default/generated metadata fail before DDL; errors are not swallowed", async () => {
  for (const patch of [{ Type: "text" }, { Type: "longtext" }, { Type: "varchar(255)" }, { Null: "NO" }, { Default: "NULL" }, { Extra: "VIRTUAL GENERATED" }]) {
    const fixture = mysqlFixture([0]);
    Object.assign(fixture.metadata.get("params_json")!, patch);
    await assert.rejects(new SchemaMigrator(fixture.db, "mysql").migrate(), /Incompatible approval_cards.params_json/);
    assert.deepEqual(fixture.records, []);
    assert.ok(!fixture.executed.some((sql) => sql.startsWith("ALTER")));
  }
  const fixture = mysqlFixture();
  fixture.failAt("ADD COLUMN input_json");
  await assert.rejects(new SchemaMigrator(fixture.db, "mysql").migrate(), /permission denied/);
  assert.ok(fixture.metadata.has("params_json"), "first DDL auto-commits");
  assert.deepEqual(fixture.records, []);
  fixture.failAt();
  for (let i = 0; i < 2; i++) await new SchemaMigrator(fixture.db, "mysql").migrate();
  assert.deepEqual(fixture.records, [version]);
  assert.equal(fixture.executed.filter((sql) => sql === ddl[0]).length, 1);
});

test("shared ClawWeb ledger above/colliding engine version still validates and records only its snapshot marker", async (t) => {
  const db = await memory(t);
  for (const sql of ddl) await db.exec(adaptDdl(sql, "sqlite")); // Shared owner uses the same SQLite types.
  await db.exec("ALTER TABLE approval_cards ADD COLUMN comment TEXT");
  await db.exec("INSERT INTO schema_version (version, description) VALUES (?, 'ClawWeb historical migration')", [version]);
  await db.exec("INSERT INTO schema_version (version, description) VALUES (153, 'ClawWeb snapshot migration')");
  await runTwice(db);
  await assertNulls(db);
  assert.equal(await new SchemaMigrator(db, "sqlite").getCurrentVersion(), 153);
  assert.equal((await db.query<{ count: number }>("SELECT COUNT(*) AS count FROM schema_version"))[0].count, 4);
});

test("SQLite existing ledger and five preinstalled columns need no CREATE on either runtime start", async (t) => {
  const db = await memory(t);
  await db.exec(await sqlFile("sqlite"));
  for (const sql of sqliteLaunchOriginMigration.sql) await db.exec(sql);
  const writes: string[] = [];
  const managed = intercept(db, (kind, sql) => {
    if (kind !== "exec") return;
    writes.push(sql);
    if (/^CREATE\b/i.test(sql)) throw new Error("managed account denied CREATE");
  });
  await runTwice(managed);
  await assertNulls(db);
  assert.deepEqual(writes, Array(2).fill("INSERT INTO schema_version (version, description) VALUES (?, ?)"));
});

test("SQLite existing empty ledger also avoids CREATE while fresh schema upgrades", async (t) => {
  const db = await memory(t, false);
  await db.exec("CREATE TABLE schema_version (version INTEGER NOT NULL, description TEXT)");
  let createsLedger = 0;
  const managed = intercept(db, (kind, sql) => {
    if (kind === "exec" && sql.startsWith("CREATE TABLE IF NOT EXISTS schema_version")) {
      createsLedger++;
      throw new Error("managed account denied CREATE ledger");
    }
  });
  await runTwice(managed);
  assert.equal(createsLedger, 0);
});

test("MySQL existing ledger + deny CREATE + five preinstalled columns migrates twice with one ledger write", async () => {
  const fixture = mysqlFixture([0, 1, 2, 3, 4]);
  fixture.failAt("CREATE");
  for (let attempt = 0; attempt < 2; attempt++) await new SchemaMigrator(fixture.db, "mysql").migrate();
  assert.deepEqual(fixture.records, [version]);
  assert.deepEqual(fixture.executed, ["INSERT INTO schema_version (version, description) VALUES (?, ?)"]);
});

test("MySQL genuinely missing ledger attempts necessary CREATE and propagates denied CREATE without recording", async () => {
  const fixture = mysqlFixture([], false);
  fixture.failAt("CREATE TABLE IF NOT EXISTS schema_version");
  for (let attempt = 0; attempt < 2; attempt++) await assert.rejects(new SchemaMigrator(fixture.db, "mysql").migrate(), /permission denied/);
  assert.deepEqual(fixture.records, []);
  assert.equal(fixture.executed.length, 2);
  assert.ok(fixture.executed.every((sql) => sql.startsWith("CREATE TABLE IF NOT EXISTS schema_version")));
});

test("MySQL ledger read permission/connection errors propagate unchanged, never attempt CREATE or record", async () => {
  for (const code of ["ER_TABLEACCESS_DENIED_ERROR", "ECONNRESET"]) {
    const fixture = mysqlFixture([0, 1, 2, 3, 4]);
    const error = Object.assign(new Error("ledger read failed"), { code });
    const managed = intercept(fixture.db, (kind, sql) => {
      if (kind === "query" && sql === "SELECT MAX(version) AS version FROM schema_version") throw error;
    });
    for (let attempt = 0; attempt < 2; attempt++) await assert.rejects(new SchemaMigrator(managed, "mysql").migrate(), (e: unknown) => e === error);
    assert.deepEqual(fixture.executed, []);
    assert.deepEqual(fixture.records, []);
  }
});


test("MySQL exact ledger marker cannot hide TEXT-capacity inputs or failed schema inspection", async () => {
  for (const name of ["params_json", "input_json"]) {
    const fixture = mysqlFixture();
    await new SchemaMigrator(fixture.db, "mysql").migrate();
    const writes = [...fixture.executed];
    fixture.metadata.get(name)!.Type = "text";
    await assert.rejects(new SchemaMigrator(fixture.db, "mysql").migrate(), /expected ordinary nullable MEDIUMTEXT/);
    assert.deepEqual(fixture.executed, writes, "bad schema must not rewrite an existing marker or add columns");
    assert.deepEqual(fixture.records, [version]);
  }
  const fixture = mysqlFixture();
  await new SchemaMigrator(fixture.db, "mysql").migrate();
  const failure = new Error("metadata permission denied");
  const failing = intercept(fixture.db, (kind, sql) => {
    if (kind === "query" && sql === "SHOW COLUMNS FROM approval_cards") throw failure;
  });
  await assert.rejects(new SchemaMigrator(failing, "mysql").migrate(), (error: unknown) => error === failure);
});
