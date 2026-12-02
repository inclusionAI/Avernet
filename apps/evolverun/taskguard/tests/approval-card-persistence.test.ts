import assert from "node:assert/strict";
import { generateKeyPairSync } from "node:crypto";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import test, { type TestContext } from "node:test";
import { insertApprovalCard, type ApprovalCardInsert } from "../src/card/approval-card-persistence.js";
import { captureApprovalInputSnapshot, sanitizeApprovalSnapshotJson, APPROVAL_INPUT_JSON_MAX_BYTES, APPROVAL_INPUT_JSON_MAX_DEPTH, APPROVAL_INPUT_JSON_MAX_NODES } from "../src/card/approval-input-snapshot.js";
import { ApiClient } from "../src/db/api-client.js";
import { SchemaMigrator } from "../src/db/migrator.js";
import { approvalCardSnapshotMigrations } from "../src/db/migrations/approval-card-snapshot.js";
import { adaptDdl, migrations } from "../src/db/schema.js";
import { SqliteDatabase } from "../src/db/sqlite-database.js";
import type { IDatabase } from "../src/db/types.js";

const version = approvalCardSnapshotMigrations[0].version;
const snapshotColumns = ["params_json", "input_json", "input_snapshot_at", "notification_ids", "notification_names"];
const card = (overrides: Partial<ApprovalCardInsert> = {}): ApprovalCardInsert => ({
  flowId: "flow-test", nodeId: "review", workflowId: "workflow-test",
  workflowTitle: "Launch review", approverIds: ["reviewer"], approverNames: ["Reviewer"],
  notificationIds: ["observer", "watcher"], notificationNames: ["Observer", "Watcher"],
  ...overrides,
});

async function database(t: TestContext, historical = false): Promise<SqliteDatabase> {
  const db = new SqliteDatabase({ path: ":memory:" });
  await db.connect();
  t.after(() => db.close());
  if (historical) {
    await db.exec("CREATE TABLE schema_version (version INTEGER NOT NULL, description TEXT)");
    for (const migration of migrations.filter(m => m.version < version && !m.mysqlOnly)) {
      for (const sql of migration.sql) await db.exec(adaptDdl(sql, "sqlite"));
      await db.exec("INSERT INTO schema_version (version, description) VALUES (?, ?)", [migration.version, migration.description]);
    }
  } else {
    await new SchemaMigrator(db, "sqlite").migrate();
  }
  return db;
}

async function source(db: IDatabase, params: unknown, input: unknown): Promise<void> {
  await db.exec(`INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, params_json, input_json)
    VALUES ('flow-test', 'workflow-test', 'running', 1, ?, ?)`, [params, input]);
}

async function row(db: IDatabase, id: number) {
  const [result] = await db.query("SELECT * FROM approval_cards WHERE id = ?", [id]);
  return { ...result };
}

test("direct creation freezes sanitized launch inputs and separates notification visibility from authority", async t => {
  const db = await database(t);
  const params = JSON.stringify({ ticket_id: "business-ticket", ticketId: "perception-ticket", item: "launch", api_key: "hidden",
    nested: [{ password: "hidden", _clawmind_state: { secret: "state", params: { never: "unwrap" } }, value: 3 }],
    _clawmind_state: { nodeStates: { output: "must not persist" } } });
  const input = JSON.stringify({ files: [{ path: "launch.txt", authToken: "hidden" }], params: { ticketId: "kept", authorization: { bearer: "hidden" } } });
  await source(db, params, input);
  const before = Math.floor(Date.now() / 1000);
  const id = await insertApprovalCard(card(), { mode: "direct", db });
  const stored = await row(db, id);
  assert.deepEqual(JSON.parse(String(stored.params_json)), { ticket_id: "business-ticket", ticketId: "perception-ticket", item: "launch", api_key: "[REDACTED]",
    nested: [{ password: "[REDACTED]", value: 3 }] });
  assert.deepEqual(JSON.parse(String(stored.input_json)), { files: [{ path: "launch.txt", authToken: "[REDACTED]" }], params: { ticketId: "kept", authorization: "[REDACTED]" } });
  assert.equal(stored.notification_ids, "observer,watcher");
  assert.equal(stored.notification_names, "Observer,Watcher");
  assert.equal(stored.approver_ids, "reviewer", "observers must never become approvers");
  assert.equal(stored.approver_names, "Reviewer");
  assert.equal(stored.created_at, stored.input_snapshot_at);
  assert.equal(Number.isSafeInteger(stored.created_at), true);
  assert.ok(Number(stored.created_at) >= before && Number(stored.created_at) <= Math.floor(Date.now() / 1000));
  const [unchanged] = await db.query("SELECT params_json, input_json FROM flow_runs WHERE flow_id = 'flow-test'");
  assert.deepEqual({ ...unchanged }, { params_json: params, input_json: input }, "source inputs must not be modified");
});

test("retry reuses the pending row byte-for-byte without refreshing snapshots or recipients", async t => {
  const db = await database(t);
  await source(db, '{"original":true}', '{"files":["first"]}');
  const id = await insertApprovalCard(card(), { mode: "direct", db });
  const original = await row(db, id);
  await db.exec("UPDATE flow_runs SET params_json = '{\"later\":true}', input_json = NULL");
  const retry = card({ notificationIds: ["watcher", "observer"], notificationNames: ["Watcher", "Observer"], approverIds: ["other-reviewer"], message: "changed" });
  assert.equal(await insertApprovalCard(retry, { mode: "direct", db }), id);
  assert.deepEqual(await row(db, id), original);
  await db.exec("ALTER TABLE flow_runs DROP COLUMN params_json");
  assert.equal(await insertApprovalCard(retry, { mode: "direct", db }), id, "pending reuse locks the parent but does not reread snapshot fields");
  await db.exec("DROP TABLE flow_runs");
  await assert.rejects(insertApprovalCard(retry, { mode: "direct", db }), /no such table: flow_runs/);
  assert.deepEqual(await row(db, id), original);
});

test("direct creation never reuses reserved audited cards or writes their delivery mode", async t => {
  const db = await database(t);
  await source(db, '{}', '{}');
  for (const mode of ["audited-retry-card-web", " AUDITED-RETRY-CARD-WEB "]) {
    await assert.rejects(insertApprovalCard(card({ deliveryMode: mode }), { mode: "direct", db }), /AUDITED_RETRY_CARD_MODE_RESERVED/);
    await db.exec(`INSERT INTO approval_cards (flow_id, node_id, workflow_id, approver_ids, delivery_mode, status)
      VALUES ('flow-test', 'review', 'workflow-test', 'reviewer', ?, 'pending')`, [mode]);
  }
  const audited = await db.query("SELECT * FROM approval_cards ORDER BY id");
  const ordinary = await insertApprovalCard(card(), { mode: "direct", db });
  assert.equal(ordinary, 3);
  assert.equal(await insertApprovalCard(card(), { mode: "direct", db }), ordinary);
  assert.deepEqual(await db.query("SELECT * FROM approval_cards WHERE id < 3 ORDER BY id"), audited);
});

for (const parent of [true, false]) {
  test(`direct creation rejects an audited owner ${parent ? "before ordinary pending reuse" : "without a parent row"}`, async t => {
    const db = await database(t);
    if (parent) await source(db, '{}', '{}');
    await insertApprovalCard(card(), { mode: "direct", db });
    await db.exec("CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT)");
    await db.exec("INSERT INTO flow_retry_requests VALUES ('flow-test', 'v2_managed')");
    const before = await db.query("SELECT * FROM approval_cards");
    await assert.rejects(insertApprovalCard(card(), { mode: "direct", db }), /AUDITED_RETRY_OWNED/);
    await assert.rejects(insertApprovalCard(card({ nodeId: 'new-node' }), { mode: "direct", db }), /AUDITED_RETRY_OWNED/);
    assert.deepEqual(await db.query("SELECT * FROM approval_cards"), before);
  });
}

test("direct creation fails closed on a malformed mailbox, including pending reuse", async t => {
  const db = await database(t);
  await insertApprovalCard(card(), { mode: "direct", db });
  await db.exec("CREATE TABLE flow_retry_requests (flow_id TEXT)");
  const before = await db.query("SELECT * FROM approval_cards");
  await assert.rejects(insertApprovalCard(card(), { mode: "direct", db }), /no such column: status/);
  assert.deepEqual(await db.query("SELECT * FROM approval_cards"), before);
});

test("a broader approval_cards collation cannot reuse an ordinary pending card from a different flow", async t => {
  const db = new SqliteDatabase({ path: ":memory:" });
  await db.connect();
  t.after(() => db.close());
  await db.exec("CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY, params_json TEXT, input_json TEXT)");
  await db.exec(`CREATE TABLE approval_cards (
    id INTEGER PRIMARY KEY, flow_id TEXT COLLATE NOCASE, node_id TEXT, workflow_id TEXT, workflow_title TEXT,
    approval_type TEXT, message TEXT, card_fields_json TEXT, approver_ids TEXT, approver_names TEXT, approval_policy TEXT,
    delivery_mode TEXT, notification_ids TEXT, notification_names TEXT, params_json TEXT, input_json TEXT,
    input_snapshot_at INTEGER, approved_by TEXT, rejected_by TEXT, status TEXT, created_at INTEGER
  )`);
  await db.exec("CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT)");
  await db.exec("INSERT INTO flow_runs (flow_id) VALUES ('flow-test'), ('FLOW-TEST')");
  const other = await insertApprovalCard(card({ flowId: "FLOW-TEST" }), { mode: "direct", db });
  await db.exec("INSERT INTO flow_retry_requests VALUES ('FLOW-TEST', 'v2_managed')");
  const newId = await insertApprovalCard(card(), { mode: "direct", db });
  assert.notEqual(newId, other);
  assert.equal((await row(db, newId)).flow_id, "flow-test");
  assert.equal(await insertApprovalCard(card(), { mode: "direct", db }), newId);
});

for (const status of ["approved", "rejected"]) {
  test(`new creation keeps ${status} history intact and captures its own inputs`, async t => {
    const db = await database(t);
    await source(db, '{"attempt":1}', '{}');
    const first = await insertApprovalCard(card(), { mode: "direct", db });
    await db.exec("UPDATE approval_cards SET status = ?, approved_by = ?, rejected_by = ?, resolved_at = 10 WHERE id = ?",
      [status, status === "approved" ? "reviewer" : "", status === "rejected" ? "reviewer" : "", first]);
    const history = await row(db, first);
    await db.exec("UPDATE flow_runs SET params_json = '{\"attempt\":2}'");
    const second = await insertApprovalCard(card({ notificationIds: ["new-observer"], notificationNames: ["New observer"] }), { mode: "direct", db });
    assert.ok(second > first);
    assert.deepEqual(await row(db, first), history, "terminal audit history must never be deleted or rewritten");
    assert.equal((await row(db, second)).params_json, '{"attempt":2}');
    assert.equal((await row(db, second)).notification_ids, "new-observer");
    assert.equal((await db.query("SELECT id FROM approval_cards")).length, 2);
  });
}

test("a newer terminal row does not hide an older pending card", async t => {
  const db = await database(t);
  const pending = await insertApprovalCard(card(), { mode: "direct", db });
  await db.exec(`INSERT INTO approval_cards (flow_id, node_id, workflow_id, approver_ids, status)
    VALUES ('flow-test', 'review', 'workflow-test', 'reviewer', 'rejected')`);
  assert.equal(await insertApprovalCard(card(), { mode: "direct", db }), pending);
  assert.equal((await db.query("SELECT id FROM approval_cards")).length, 2);
});

test("a missing run stores explicit NULLs, never caller or runtime-state inputs", async t => {
  const db = await database(t);
  const supplied = { ...card(), params_json: '{"untrusted":true}', input_json: '{}', input_snapshot_at: 1,
    params: { untrusted: true }, state_json: '{"runtime":true}' };
  const id = await insertApprovalCard(supplied, { mode: "direct", db });
  const stored = await row(db, id);
  assert.deepEqual(snapshotColumns.slice(0, 3).map(key => stored[key]), [null, null, null]);
});

test("present run with rejected fields still records the source-observation timestamp", async t => {
  const db = await database(t);
  await source(db, "not-json", JSON.stringify("x".repeat(APPROVAL_INPUT_JSON_MAX_BYTES)));
  const id = await insertApprovalCard(card(), { mode: "direct", db });
  const stored = await row(db, id);
  assert.equal(stored.params_json, null);
  assert.equal(stored.input_json, null);
  assert.equal(stored.input_snapshot_at, stored.created_at);
});

test("omitted notification IDs stay unknown NULL on creation and pending retry, never inferred approvers", async t => {
  const db = await database(t);
  const legacyCard = card({ notificationIds: undefined, notificationNames: undefined });
  const legacy = await insertApprovalCard(legacyCard, { mode: "direct", db });
  const original = await row(db, legacy);
  assert.equal(original.notification_ids, null);
  assert.equal(original.notification_names, null);
  assert.equal(await insertApprovalCard(legacyCard, { mode: "direct", db }), legacy);
  await assert.rejects(insertApprovalCard(card(), { mode: "direct", db }), /NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED/);
  assert.deepEqual(await row(db, legacy), original, "unknown history cannot be backfilled while resending new targets");
  const unnamed = await insertApprovalCard(card({ nodeId: "unnamed", notificationIds: ["observer"], notificationNames: undefined }), { mode: "direct", db });
  assert.equal((await row(db, unnamed)).notification_names, "observer", "missing names use corresponding notification IDs only");
  let payload: Record<string, unknown> = {};
  const client = { post: async (_path: string, body: Record<string, unknown>) => {
    payload = body;
    return { ok: true, status: 200, data: { id: 77 } };
  } } as Pick<ApiClient, "post">;
  assert.equal(await insertApprovalCard(legacyCard, { mode: "api", client }), 77);
  assert.equal(Object.hasOwn(payload, "notification_ids"), false);
  assert.equal(Object.hasOwn(payload, "notification_names"), false);
});

for (const [label, overrides] of [
  ["different IDs", { notificationIds: ["replacement"], notificationNames: ["Replacement"] }],
  ["different names", { notificationNames: ["Changed", "Watcher"] }],
  ["misaligned name slots", { notificationNames: ["Watcher", "Observer"] }],
  ["known to unknown", { notificationIds: undefined, notificationNames: undefined }],
  ["substring is not identity", { notificationIds: ["server-observer", "watcher"] }],
  ["leading zeros are not guessed", { notificationIds: ["0observer", "watcher"] }],
] as const) {
  test(`pending rejects ${label}, leaving snapshots, recipients and history byte-for-byte intact`, async t => {
    const db = await database(t);
    await source(db, '{"original":true}', '{}');
    const id = await insertApprovalCard(card(), { mode: "direct", db });
    const original = await row(db, id);
    await db.exec("ALTER TABLE flow_runs DROP COLUMN params_json");
    await assert.rejects(insertApprovalCard(card(overrides as Partial<ApprovalCardInsert>), { mode: "direct", db }), /NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED/);
    assert.deepEqual(await row(db, id), original);
    assert.equal((await db.query("SELECT id FROM approval_cards")).length, 1);
  });
}

for (const columns of [
  { notification_ids: "observer,watcher", notification_names: null },
  { notification_ids: "observer,watcher", notification_names: "Observer" },
  { notification_ids: null, notification_names: "Observer" },
]) {
  test(`pending incomplete legacy pairing ${JSON.stringify(columns)} requires reconciliation`, async t => {
    const db = await database(t);
    const id = await insertApprovalCard(card(), { mode: "direct", db });
    await db.exec("UPDATE approval_cards SET notification_ids = ?, notification_names = ? WHERE id = ?", [columns.notification_ids, columns.notification_names, id]);
    const original = await row(db, id);
    for (const reported of [card(), card({ notificationIds: undefined, notificationNames: undefined })]) {
      await assert.rejects(insertApprovalCard(reported, { mode: "direct", db }), /NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED/);
      assert.deepEqual(await row(db, id), original);
    }
  });
}


for (const ids of [[], [""], [" ", "\t"]]) {
  test(`new card-web rejects explicit empty notification IDs ${JSON.stringify(ids)} in both modes`, async t => {
    const db = await database(t);
    const invalid = card({ notificationIds: ids, notificationNames: [] });
    await assert.rejects(insertApprovalCard(invalid, { mode: "direct", db }), /card-web requires nonempty notificationIds/);
    assert.equal((await db.query("SELECT id FROM approval_cards")).length, 0);
    const client = { post: async () => { assert.fail("invalid recipients must not be sent to the API"); } } as Pick<ApiClient, "post">;
    await assert.rejects(insertApprovalCard(invalid, { mode: "api", client }), /card-web requires nonempty notificationIds/);
  });
}

test("orphan notification names reject on creation in both modes", async t => {
  const db = await database(t);
  const invalid = card({ notificationIds: undefined, notificationNames: ["Observer"] });
  await assert.rejects(insertApprovalCard(invalid, { mode: "direct", db }), /notificationNames requires notificationIds/);
  const client = { post: async () => { assert.fail("orphan names must not be sent to the API"); } } as Pick<ApiClient, "post">;
  await assert.rejects(insertApprovalCard(invalid, { mode: "api", client }), /notificationNames requires notificationIds/);
});

test("pending retry validates recipients but skips new-card serialization and input reads", async t => {
  const db = await database(t);
  const id = await insertApprovalCard(card(), { mode: "direct", db });
  const original = await row(db, id);
  const cyclic: Record<string, unknown> = {};
  cyclic.self = cyclic;
  assert.equal(await insertApprovalCard(card({ cardFields: cyclic }), { mode: "direct", db }), id);
  await assert.rejects(insertApprovalCard(card({ notificationIds: [], cardFields: cyclic }), { mode: "direct", db }), /card-web requires nonempty notificationIds/);
  await assert.rejects(insertApprovalCard(card({ notificationIds: undefined, notificationNames: ["orphan"] }), { mode: "direct", db }), /notificationNames requires notificationIds/);
  assert.deepEqual(await row(db, id), original);
});

for (const overrides of [
  { notificationIds: ["observer,forged"] }, { notificationNames: ["Observer,forged"] },
  { notificationIds: "observer" }, { notificationIds: [42] }, { notificationNames: [42] },
]) {
  test(`both modes reject malformed recipient serialization ${JSON.stringify(overrides)}`, async t => {
    const db = await database(t);
    const invalid = card(overrides as unknown as Partial<ApprovalCardInsert>);
    const client = { post: async () => { assert.fail("malformed recipients cannot cross API boundary"); } } as Pick<ApiClient, "post">;
    await assert.rejects(insertApprovalCard(invalid, { mode: "direct", db }), /string arrays without CSV delimiters/);
    await assert.rejects(insertApprovalCard(invalid, { mode: "api", client }), /string arrays without CSV delimiters/);
    assert.deepEqual(await db.query("SELECT id FROM approval_cards"), []);
  });
}

test("resolved notification IDs retain name slot alignment when blank IDs are filtered", async t => {
  const db = await database(t);
  const id = await insertApprovalCard(card({ notificationIds: [" ", " observer ", "watcher"], notificationNames: ["discard", " Observer "] }), { mode: "direct", db });
  const stored = await row(db, id);
  assert.equal(stored.notification_ids, "observer,watcher");
  assert.equal(stored.notification_names, "Observer,watcher");
  assert.equal(stored.approver_ids, "reviewer");
});

for (const table of ["approval_cards", "flow_runs"]) {
  test(`failed ${table} read rejects rather than inserting an unavailable snapshot`, async t => {
    const db = await database(t);
    await db.exec(`DROP TABLE ${table}`);
    await assert.rejects(insertApprovalCard(card(), { mode: "direct", db }), /no such table/);
    if (table === "flow_runs") assert.equal((await db.query("SELECT id FROM approval_cards")).length, 0);
  });
}

test("failed write rejects and does not erase terminal history", async t => {
  const db = await database(t);
  const first = await insertApprovalCard(card(), { mode: "direct", db });
  await db.exec("UPDATE approval_cards SET status = 'approved' WHERE id = ?", [first]);
  const history = await row(db, first);
  await db.exec("CREATE TRIGGER reject_card BEFORE INSERT ON approval_cards BEGIN SELECT RAISE(ABORT, 'controlled write failure'); END");
  await assert.rejects(insertApprovalCard(card(), { mode: "direct", db }), /controlled write failure/);
  assert.deepEqual(await row(db, first), history);
  assert.equal((await db.query("SELECT id FROM approval_cards")).length, 1);
});

test("missing database rejects explicitly", async () => {
  await assert.rejects(insertApprovalCard(card(), { mode: "direct", db: null }), /Database not available/);
});

test("direct MySQL SQL locks parent and mailbox before reconciliation and uses bound epoch seconds", async t => {
  const db = await database(t);
  await source(db, '{}', '{}');
  await db.exec("CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT)");
  // A MySQL-shaped facade delegates statements to real SQLite, but rejects the
  // former SQLite-only INSERT expression. This is not a live MySQL test.
  const queries: string[] = [];
  const facade: IDatabase = {
    dbType: "mysql",
    query: <T>(sql: string, params?: unknown[]) => {
      queries.push(sql);
      return db.query<T>(sql.replace(/ FOR UPDATE$/, "").replaceAll("BINARY flow_id = BINARY ?", "flow_id COLLATE BINARY = ?"), params);
    },
    exec: async (sql, params) => {
      queries.push(sql);
      assert.doesNotMatch(sql, /unixepoch/);
      assert.match(sql, /^INSERT INTO approval_cards/);
      assert.ok(Number.isSafeInteger(params?.at(-1)));
      return db.exec(sql, params);
    },
    transaction: fn => db.transaction(() => fn(facade)),
    close: async () => {},
  };
  assert.ok(await insertApprovalCard(card(), { mode: "direct", db: facade }) > 0);
  assert.match(queries[0], /^SELECT flow_id FROM flow_runs WHERE flow_id = \? FOR UPDATE$/);
  assert.match(queries[1], /FROM flow_retry_requests .*BINARY flow_id = BINARY \?[\s\S]* FOR UPDATE$/);
  assert.match(queries[2], /FROM approval_cards/);
  assert.match(queries[3], /SELECT params_json, input_json FROM flow_runs/);
  assert.match(queries[4], /^INSERT INTO approval_cards/);
  assert.equal(queries.length, 5);
});

test("API wire payload sends resolved recipients but NEVER caller snapshots or launch inputs", async t => {
  let payload: Record<string, unknown> | undefined;
  const server = createServer(async (req, res) => {
    assert.equal(req.url, "/approval-cards");
    assert.equal(req.method, "POST");
    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(Buffer.from(chunk));
    payload = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end('{"success":true,"data":{"id":77}}');
  });
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve())));
  const address = server.address();
  assert.ok(address && typeof address !== "string");
  const client = new ApiClient({ baseUrl: `http://127.0.0.1:${address.port}`, maxRetries: 1,
    privateKeyB64: Buffer.from(generateKeyPairSync("ed25519").privateKey.export({ type: "pkcs8", format: "pem" })).toString("base64") });
  const supplied = { ...card(), params_json: "untrusted", input_json: "untrusted", input_snapshot_at: 1,
    params: { business: "untrusted" }, input: {}, state_json: "runtime", notification_ids: "forged" };
  assert.equal(await insertApprovalCard(supplied, { mode: "api", client }), 77);
  assert.ok(payload);
  assert.deepEqual(payload, {
    flow_id: "flow-test", node_id: "review", workflow_id: "workflow-test", workflow_title: "Launch review",
    approver_ids: "reviewer", approver_names: "Reviewer",
    approval_policy: "any", delivery_mode: "card-web", notification_ids: "observer,watcher", notification_names: "Observer,Watcher",
  });
  for (const field of ["params_json", "input_json", "input_snapshot_at", "params", "input", "state_json"]) {
    assert.equal(Object.hasOwn(payload, field), false);
  }
});

for (const id of [undefined, null, 0, -1, 1.5, Infinity, NaN, "7"]) {
  test(`API rejects malformed card ID ${String(id)}`, async () => {
    const client = { post: async () => ({ ok: true, status: 200, data: { id }, error: null }) } as unknown as Pick<ApiClient, "post">;
    await assert.rejects(insertApprovalCard(card(), { mode: "api", client }), /invalid response/);
  });
}

test("API errors propagate, including transport rejection", async () => {
  const client = { post: async () => ({ ok: false, status: 503, data: null, error: "controlled API failure" }) } as Pick<ApiClient, "post">;
  await assert.rejects(insertApprovalCard(card(), { mode: "api", client }), /controlled API failure/);
  const failure = new Error("controlled transport failure");
  const transport = { post: async () => { throw failure; } } as Pick<ApiClient, "post">;
  await assert.rejects(insertApprovalCard(card(), { mode: "api", client: transport }), error => error === failure);
});

test("API pending recipient conflicts propagate HTTP 409 without snapshot payloads or a second request", async () => {
  let requests = 0;
  const client = { post: async (_path: string, body: Record<string, unknown>) => {
    requests++;
    for (const field of ["params_json", "input_json", "input_snapshot_at"]) assert.equal(Object.hasOwn(body, field), false);
    return { ok: false, status: 409, data: null, error: "NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED" };
  } } as Pick<ApiClient, "post">;
  await assert.rejects(insertApprovalCard(card(), { mode: "api", client }), /NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED/);
  assert.equal(requests, 1);
});

test("sanitizer removes nested runtime envelopes, redacts known credential values, preserves business tickets", () => {
  const clean = sanitizeApprovalSnapshotJson(JSON.stringify({
    ticketId: "perception-ticket", ticket_id: "business-ticket", ticket: { value: "business" },
    credentials: { anything: "hidden" }, "API-KEY": ["hidden"], modelKey: "hidden", authCode: "hidden",
    values: [{ _clawmind_state: { state: "hidden" }, okay: true, CLIENT_SECRET: "hidden" }],
    _clawmind_state: { params: { never: "unwrap" } },
  }));
  assert.deepEqual(JSON.parse(clean!), {
    ticketId: "perception-ticket", ticket_id: "business-ticket", ticket: { value: "business" },
    credentials: "[REDACTED]", "API-KEY": "[REDACTED]", modelKey: "[REDACTED]", authCode: "[REDACTED]",
    values: [{ okay: true, CLIENT_SECRET: "[REDACTED]" }],
  });
  assert.equal(sanitizeApprovalSnapshotJson('{"__proto__":{"ticketId":"kept"},"constructor":"kept"}'), '{"__proto__":{"ticketId":"kept"},"constructor":"kept"}');
});

for (const value of ["null", "true", "42", '"text"', '[1,{"ticketId":"business"}]']) {
  test(`sanitizer preserves valid JSON ${value}`, () => assert.equal(sanitizeApprovalSnapshotJson(value), value));
}

for (const [label, raw] of [
  ["missing", undefined], ["not string", {}], ["empty", "  "], ["invalid", "{"], ["non-finite", "1e400"],
  ["oversize", JSON.stringify("x".repeat(APPROVAL_INPUT_JSON_MAX_BYTES))],
  ["multibyte oversize", JSON.stringify("界".repeat(Math.ceil(APPROVAL_INPUT_JSON_MAX_BYTES / 3)))],
  ["deep", "[".repeat(66) + "0" + "]".repeat(66)],
  ["too many nodes", JSON.stringify(Array(16_385).fill(0))],
] as const) {
  test(`sanitizer returns NULL for ${label} without storing partial JSON`, () => assert.equal(sanitizeApprovalSnapshotJson(raw), null));
}

test("sanitizer counts every credential value in the entire source-tree node budget", () => {
  const atLimit = Object.fromEntries(Array.from({ length: APPROVAL_INPUT_JSON_MAX_NODES - 1 }, (_, index) => [`token_${index}`, "hidden"]));
  const sanitized = sanitizeApprovalSnapshotJson(JSON.stringify(atLimit));
  assert.ok(sanitized !== null, "root plus N-1 credential values fit exactly");
  assert.equal(Object.keys(JSON.parse(sanitized)).length, APPROVAL_INPUT_JSON_MAX_NODES - 1);
  assert.equal(JSON.parse(sanitized).token_0, "[REDACTED]");
  assert.equal(sanitizeApprovalSnapshotJson(JSON.stringify({ ...atLimit, token_extra: "hidden" })), null,
    "hiding credential values must not bypass the source node limit");
});

for (const key of ["password", "_clawmind_state"]) {
  test(`sanitizer validates hidden ${key} depth, non-finite numbers and nodes before redaction`, () => {
    const depth = APPROVAL_INPUT_JSON_MAX_DEPTH;
    const expected = key === "password" ? '{"password":"[REDACTED]"}' : '{}';
    assert.equal(sanitizeApprovalSnapshotJson(`{"${key}":${"[".repeat(depth - 1)}0${"]".repeat(depth - 1)}}`), expected,
      "depth exactly at the bound is valid, even for a hidden subtree");
    assert.equal(sanitizeApprovalSnapshotJson(`{"${key}":${"[".repeat(depth)}0${"]".repeat(depth)}}`), null,
      "hidden subtree depth must not bypass validation");
    assert.equal(sanitizeApprovalSnapshotJson(`{"${key}":1e400}`), null);
    assert.equal(sanitizeApprovalSnapshotJson(`{"${key}":{"nested":[1e400]}}`), null);
    assert.equal(sanitizeApprovalSnapshotJson(JSON.stringify({ [key]: Array(APPROVAL_INPUT_JSON_MAX_NODES - 2).fill(0) })), expected,
      "root + array + N-2 leaves fits exactly");
    assert.equal(sanitizeApprovalSnapshotJson(JSON.stringify({ [key]: Array(APPROVAL_INPUT_JSON_MAX_NODES - 1).fill(0) })), null,
      "one excess node rejects the entire field before it can be hidden");
  });

  test(`direct snapshot rejects hidden invalid ${key} fields while preserving the other launch field and timestamp`, async t => {
    const db = await database(t);
    const params = `{"${key}":${"[".repeat(APPROVAL_INPUT_JSON_MAX_DEPTH)}0${"]".repeat(APPROVAL_INPUT_JSON_MAX_DEPTH)}}`;
    await source(db, params, '{"ticketId":"business-ticket","token":"hidden"}');
    const id = await insertApprovalCard(card(), { mode: "direct", db });
    const stored = await row(db, id);
    assert.equal(stored.params_json, null);
    assert.equal(stored.input_json, '{"ticketId":"business-ticket","token":"[REDACTED]"}');
    assert.equal(stored.input_snapshot_at, stored.created_at);
    assert.ok(Number(stored.input_snapshot_at) > 0);
  });
}

test("sanitizer's UTF-8 boundary fits MySQL MEDIUMTEXT (16,777,215 bytes) per field", () => {
  assert.equal(APPROVAL_INPUT_JSON_MAX_BYTES, 16_777_215);
  const atLimit = JSON.stringify("x".repeat(APPROVAL_INPUT_JSON_MAX_BYTES - 2));
  assert.equal(Buffer.byteLength(atLimit), APPROVAL_INPUT_JSON_MAX_BYTES);
  assert.equal(sanitizeApprovalSnapshotJson(atLimit), atLimit);
  assert.equal(sanitizeApprovalSnapshotJson(atLimit + " "), null);
  assert.deepEqual(captureApprovalInputSnapshot(undefined, 123), { params_json: null, input_json: null, input_snapshot_at: null });
  assert.deepEqual(captureApprovalInputSnapshot({ params_json: "null", input_json: "invalid" }, 123), { params_json: "null", input_json: null, input_snapshot_at: 123 });
});

test("sanitizer rechecks the serialized budget after credential redaction expands a valid raw field", () => {
  const empty = JSON.stringify({ padding: "", token: "" });
  const atRawLimit = JSON.stringify({ padding: "x".repeat(APPROVAL_INPUT_JSON_MAX_BYTES - Buffer.byteLength(empty)), token: "" });
  assert.equal(Buffer.byteLength(atRawLimit), APPROVAL_INPUT_JSON_MAX_BYTES);
  assert.equal(sanitizeApprovalSnapshotJson(atRawLimit), null, "expanded JSON must be NULL, never truncated");
});

test("direct storage preserves sanitized inputs larger than 64 KiB without truncation and freezes them on retry", async t => {
  const db = await database(t);
  const padding = "界".repeat(30_000);
  const params = JSON.stringify({ ticketId: "business-ticket", padding, apiKey: "hidden" });
  const input = JSON.stringify({ padding, _clawmind_state: { runtime: "remove" } });
  assert.ok(Buffer.byteLength(params) > 65_536);
  assert.ok(Buffer.byteLength(input) > 65_536);
  await source(db, params, input);
  const id = await insertApprovalCard(card(), { mode: "direct", db });
  const stored = await row(db, id);
  assert.equal(stored.params_json, JSON.stringify({ ticketId: "business-ticket", padding, apiKey: "[REDACTED]" }));
  assert.equal(stored.input_json, JSON.stringify({ padding }));
  assert.ok(Number(stored.input_snapshot_at) > 0);
  await db.exec("UPDATE flow_runs SET params_json = '{}', input_json = '{}'");
  assert.equal(await insertApprovalCard(card(), { mode: "direct", db }), id);
  assert.deepEqual(await row(db, id), stored);
});

test("additive migration leaves historical cards NULL and is ordered after the repository's prior max", async t => {
  const db = await database(t, true);
  await db.exec(`INSERT INTO approval_cards (flow_id, node_id, workflow_id, approver_ids, status)
    VALUES ('old', 'review', 'workflow-test', 'reviewer', 'approved')`);
  const before = await row(db, 1);
  const migrator = new SchemaMigrator(db, "sqlite");
  await migrator.migrate();
  await migrator.migrate();
  assert.equal(await migrator.getCurrentVersion(), version);
  const stored = await row(db, 1);
  for (const key of snapshotColumns) assert.equal(stored[key], null);
  assert.deepEqual(Object.fromEntries(Object.keys(before).map(key => [key, stored[key]])), before);
  const info = await db.query<{ name: string; type: string; notnull: number; dflt_value: string | null }>("PRAGMA table_info(approval_cards)");
  for (const key of snapshotColumns) {
    const column = info.find(c => c.name === key)!;
    assert.ok(column);
    assert.equal(column.notnull, 0);
    assert.equal(column.dflt_value, "NULL");
    assert.equal(column.type, key === "input_snapshot_at" ? "INTEGER" : "TEXT");
  }
  assert.equal(migrations.at(-1)?.version, version);
  const versions = migrations.map(m => m.version);
  assert.equal(new Set(versions).size, versions.length);
  assert.deepEqual(versions, [...versions].sort((a, b) => a - b));
  assert.ok(migrations.at(-2)!.version < version, "snapshot follows registered history; reserved published fence versions may be absent from this old checkout");
  const recorded = await db.query("SELECT version FROM schema_version WHERE version = ?", [version]);
  assert.equal(recorded.length, 1);
  for (const sql of approvalCardSnapshotMigrations[0].sql) {
    assert.match(adaptDdl(sql, "mysql"), /^ALTER TABLE approval_cards ADD COLUMN (params_json|input_json|input_snapshot_at|notification_ids|notification_names) (MEDIUMTEXT|TEXT|BIGINT) NULL DEFAULT NULL$/);
  }
});


for (const dialect of ["sqlite", "mysql"] as const) {
  test(`manual ${dialect} snapshot migration matches runtime DDL without rewriting historical data`, async () => {
    const script = await readFile(new URL(`../scripts/sql/migrate_v${version}_${dialect}.sql`, import.meta.url), "utf8");
    const statements = script.replace(/--[^\n]*/g, "").split(";").map(sql => sql.trim()).filter(Boolean);
    assert.deepEqual(statements, approvalCardSnapshotMigrations[0].sql.map(sql => adaptDdl(sql, dialect).trim()));
    assert.doesNotMatch(statements.join(";"), /\b(?:UPDATE|DELETE|DROP|REPLACE|INSERT)\b/);
  });
}

test("manual SQLite snapshot migration runs on the previous schema and leaves history NULL", async t => {
  const db = await database(t, true);
  await db.exec(`INSERT INTO approval_cards (flow_id, node_id, workflow_id, approver_ids, status)
    VALUES ('old-script', 'review', 'workflow-test', 'reviewer', 'rejected')`);
  const original = await row(db, 1);
  await db.exec(await readFile(new URL(`../scripts/sql/migrate_v${version}_sqlite.sql`, import.meta.url), "utf8"));
  const stored = await row(db, 1);
  for (const field of snapshotColumns) assert.equal(stored[field], null);
  assert.deepEqual(Object.fromEntries(Object.keys(original).map(key => [key, stored[key]])), original);
});

test("host callback delegates to the persistence helper instead of keeping a second writer", async () => {
  const index = await readFile(new URL("../src/index.ts", import.meta.url), "utf8");
  const callback = index.slice(index.indexOf("insertApprovalCard: async (card) => {"), index.indexOf("const webResult = await executeApprovalCardWeb"));
  assert.match(callback, /return insertApprovalCard\(card, cfg\.api\.baseUrl/);
  assert.doesNotMatch(callback, /INSERT INTO|DELETE FROM|params_json|input_json/);
});
