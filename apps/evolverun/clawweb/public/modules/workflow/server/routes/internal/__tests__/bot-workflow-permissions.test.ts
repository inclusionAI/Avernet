// @vitest-environment node
import { once } from "node:events";
import type { Server } from "node:http";
import type { AddressInfo } from "node:net";
import Database from "better-sqlite3";
import express from "express";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { runMigrations, SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { workflowBindingMigrations } from "@avernet/clawweb-shared/server/schema-workflow-binding";
import { apiLog } from "@avernet/workflow/server/routes/internal-logger";
import { ExecutableWorkflowPermissionRepository } from "../../../repositories/executable-workflow-repository.js";
import { FlowRunRepository } from "../../../repositories/flow-run-repository.js";
import { createExecutableWorkflowService } from "../../../services/executable-workflows-service.js";
import { createInternalBotWorkflowPermissionsRouter } from "../bot-workflow-permissions.js";
import { createInternalRunsRouter } from "../runs.js";

vi.mock("@avernet/workflow/server/routes/internal-logger", async importOriginal => ({
  ...await importOriginal<typeof import("../../internal-logger.js")>(), apiLog: vi.fn(), apiLogBody: vi.fn(),
}));

const scope = { botId: "Bot", botOwnerId: "Owner", workflowId: "Flow" };
const deny = { allowed: false, hasRecords: true };
const unavailable = { ...deny, code: "EXECUTE_PERMISSION_UNAVAILABLE" };
const allow = { allowed: true, hasRecords: true };
let db: SqliteDatabase;
let repo: BotWorkflowPermissionRepository;
let server: Server;
let base: string;

beforeEach(async () => {
  vi.stubEnv("SERVER_ENV", "prepub");
  db = new SqliteDatabase(new Database(":memory:"));
  repo = new BotWorkflowPermissionRepository(db);
  const app = express();
  app.use(express.json());
  app.use("/bot-workflow-permissions", createInternalBotWorkflowPermissionsRouter(repo));
  app.use("/registration", createInternalBotWorkflowPermissionsRouter(repo, 'registration'));
  app.use("/admission", createInternalBotWorkflowPermissionsRouter(repo, 'admission'));
  app.use("/unconfigured", createInternalBotWorkflowPermissionsRouter(null));
  app.use("/runs", createInternalRunsRouter(new FlowRunRepository(db)));
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});

afterEach(async () => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  await new Promise<void>(resolve => server.close(() => resolve()));
  await db.close();
});

function send(path: string, body: unknown, method = "POST") {
  return fetch(base + path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

async function check(extra: Record<string, unknown> = {}, path = "/bot-workflow-permissions/check") {
  const response = await send(path, { ...scope, permission: "execute", ...extra });
  // Legacy ClawMind falls back to YAML on non-2xx as well as hasRecords=false.
  expect(response.status).toBe(200);
  return response.json();
}

async function permissions(pre171 = false) {
  await db.exec(`CREATE TABLE bot_workflow_permissions (
    id INTEGER PRIMARY KEY, bot_id TEXT COLLATE NOCASE, bot_owner_id TEXT NOT NULL COLLATE NOCASE,
    workflow_id TEXT NOT NULL COLLATE NOCASE, env TEXT NOT NULL COLLATE NOCASE,
    can_execute INTEGER DEFAULT 0, can_view INTEGER DEFAULT 0, can_edit INTEGER DEFAULT 0,
    gmt_create INTEGER, gmt_modified INTEGER
  )`);
  if (!pre171) for (const sql of workflowBindingMigrations[0].sql) await db.exec(sql);
}

describe("legacy bot workflow execute checks", () => {
  it('advertises only composed readiness on managed opt-in responses, including denial', async () => {
    await permissions();
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute, binding_enabled, version_mode, binding_revision, primary_release_id)
      VALUES ('Bot','Owner','Flow','pre',1,1,'lock',1,101)`);
    const optIn = { includeLaunchPolicy: true };
    expect(await check(optIn)).toEqual({ ...allow, launchPolicy: 'managed' });
    expect(await check(optIn, '/admission/check')).toEqual({ ...allow, launchPolicy: 'managed', launchProtocol: 'admission' });
    expect(await check(optIn, '/registration/check')).toEqual({ ...allow, launchPolicy: 'managed', launchProtocol: 'registration' });
    expect(await check({ launchProtocol: 'registration', ...optIn })).toEqual({ ...allow, launchPolicy: 'managed' });
    expect(await check({}, '/registration/check')).toEqual(allow);
    await db.exec('UPDATE bot_workflow_permissions SET binding_enabled=0');
    expect(await check(optIn, '/registration/check')).toEqual({ ...deny, launchPolicy: 'managed', launchProtocol: 'registration' });
    await db.exec('UPDATE bot_workflow_permissions SET binding_enabled=NULL, version_mode=NULL, binding_revision=NULL, primary_release_id=NULL');
    expect(await check(optIn, '/registration/check')).toEqual({ ...allow, launchPolicy: 'legacy' });
  });

  it('refuses a stale service follow after publication without affecting personal Bots or unconfigured grants', async () => {
    await permissions();
    await db.exec(`CREATE TABLE workflow_deploy_history (id INTEGER PRIMARY KEY, workflow_id TEXT, action TEXT, is_active INTEGER);
      INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute, binding_enabled, version_mode, binding_revision)
      VALUES ('Bot', 'Owner', 'Flow', 'pre', 1, 1, 'follow', 1)`);
    const canFollowPublished = vi.fn(async () => false);
    const managed = new BotWorkflowPermissionRepository(db, undefined, undefined, {
      environment: 'pre', resolveTarget: async () => null, serviceBots: async () => [], canFollowPublished,
    });
    const decision = () => managed.checkExecutePermission('Bot', 'Owner', 'Flow');
    expect(await decision()).toEqual(allow);
    expect(await managed.checkExecutePermission('Bot', 'Owner', 'Flow', true)).toEqual({ ...allow, launchPolicy: 'managed' });
    await db.exec("INSERT INTO workflow_deploy_history VALUES (1, 'Flow', 'deploy', 1)");
    expect(await decision()).toEqual(deny);
    expect(await managed.checkExecutePermission('Bot', 'Owner', 'Flow', true)).toEqual({ ...deny, launchPolicy: 'managed' });
    expect(canFollowPublished).toHaveBeenCalledWith({ botId: 'Bot', ownerId: 'Owner' });
    canFollowPublished.mockResolvedValueOnce(true);
    expect(await decision()).toEqual(allow);
    await db.exec('UPDATE bot_workflow_permissions SET binding_enabled=NULL,version_mode=NULL,binding_revision=NULL');
    expect(await decision()).toEqual(allow);
    expect(await managed.checkExecutePermission('Bot', 'Owner', 'Flow', true)).toEqual({ ...allow, launchPolicy: 'legacy' });
  });

  it.each([
    ["*", "*"], [null, "*"], ["", "*"], ["*", "Owner"], [null, "Owner"], ["", "Owner"], ["Bot", "Owner"],
  ])("vetoes an additive (%s, %s) grant even when the disabled row lacks execute", async (bot, owner) => {
    await permissions();
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute, binding_enabled)
      VALUES (?, ?, 'Flow', 'prod', 1, 1), ('Bot', 'Owner', 'Flow', 'pre', 0, NULL)`, [bot, owner]);
    expect(await check()).toEqual(allow);
    await db.exec("UPDATE bot_workflow_permissions SET binding_enabled = 0 WHERE env = 'pre'");
    expect(await repo.checkPermission("Bot", "Owner", "Flow", "execute")).toBe(false);
    const query = vi.spyOn(db, "query");
    expect(await check({ env: "prod", flowId: "old-run", retry: true, purpose: "configuration" })).toEqual(deny);
    expect(query).toHaveBeenCalledTimes(1);
    await db.exec("UPDATE bot_workflow_permissions SET binding_enabled = 1 WHERE env = 'pre'");
    expect(await check()).toEqual(allow);
  });

  it("keeps SQL collation aliases, other environments and wildcard flags out of the exact veto", async () => {
    await permissions();
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute, binding_enabled) VALUES
      ('*', '*', 'Flow', 'pre', 1, 0), (NULL, 'Owner', 'Flow', 'pre', 1, 0), ('Bot', '*', 'Flow', 'pre', 1, 0),
      ('bot', 'Owner', 'Flow', 'pre', 0, 0), ('Bot', 'owner', 'Flow', 'pre', 0, 0),
      ('Bot', 'Owner', 'flow', 'pre', 0, 0), ('Bot', 'Owner', 'Flow', 'PRE', 0, 0),
      ('Bot', 'Owner', 'Flow', 'prod', 1, 0)`);
    expect(await check()).toEqual(allow);
    vi.stubEnv("SERVER_ENV", "gray");
    expect(await check()).toEqual(deny);
    expect(await check({ botId: "Other" })).toEqual(allow);
    expect(await check({ botOwnerId: "Other" })).toEqual(allow);
  });

  it("preserves the pre-v171 and NULL ACL rules and only falls back for a genuinely absent policy", async () => {
    await permissions(true);
    expect(await check()).toEqual({ allowed: false, hasRecords: false });
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute) VALUES
      ('Other', 'Someone', 'Flow', 'prod', 1)`);
    expect(await check()).toEqual(deny);
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute) VALUES
      ('Bot', 'Owner', 'Flow', 'pre', 1)`);
    expect(await check()).toEqual(allow);
    for (const sql of workflowBindingMigrations[0].sql) await db.exec(sql);
    expect(await check()).toEqual(allow);
    await db.exec("UPDATE bot_workflow_permissions SET binding_enabled = 1, can_execute = 0 WHERE bot_id = 'Bot'");
    expect(await check()).toEqual(deny);
  });

  it("does not grant execute through a case alias or a specific Bot belonging to a wildcard owner", async () => {
    await permissions();
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute) VALUES
      ('bot', 'Owner', 'Flow', 'pre', 1), ('Bot', 'owner', 'Flow', 'pre', 1), ('Bot', 'Owner', 'flow', 'pre', 1),
      ('Bot', '*', 'Flow', 'pre', 1)`);
    expect(await check()).toEqual(deny);
  });

  it("keeps chat and runtime disables while configuration requires a bindable exact executable grant", async () => {
    await permissions();
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute, can_edit, binding_enabled) VALUES
      ('Shared', 'Someone', 'Flow', 'prod', 1, 1, NULL), (NULL, 'Owner', 'Flow', 'prod', 1, 1, NULL),
      ('Bot', 'Owner', 'Flow', 'pre', 0, 0, 0)`);
    const bindingRepo = new BotWorkflowPermissionRepository(db, undefined, undefined, {
      environment: "pre", resolveTarget: async () => ({ botType: "personal", canManage: true }), serviceBots: async () => [],
    });
    const discovery = createExecutableWorkflowService({
      target: { authorizeTarget: async () => ({ status: "authorized", configurationVerified: true, accessibleBots: [{ botId: "Shared", ownerId: "Someone" }] }) },
      permissions: new ExecutableWorkflowPermissionRepository(db),
      metadata: { listMetadata: async ids => ids.map(workflowId => ({
        workflowId, title: workflowId, updatedAt: 1, packId: null, facadeBindingCommand: null, specFacadeCommand: null,
      })) },
    });
    const input = { principal: { kind: "user" as const, userId: "Member" }, target: { botId: "Bot", ownerId: "Owner" }, page: 1, pageSize: 10 };
    const configuration = () => discovery.list({ ...input, purpose: "configuration" });
    const bindingAccess = () => bindingRepo.bindingAccess("Flow", "Member", input.target);
    // Effective execute/edit access through inheritance and owner grants alone
    // cannot supply the current exact executable row needed by bindingAccess.
    expect((await configuration()).data).toEqual([]);
    expect(await bindingAccess()).toBeNull();
    expect((await discovery.list(input)).data).toEqual([]);
    expect(await check()).toEqual(deny);

    await db.exec("UPDATE bot_workflow_permissions SET can_execute = 1 WHERE bot_id = 'Bot'");
    expect(await bindingAccess()).toMatchObject({ grant: { can_execute: 1, can_edit: 0, binding_enabled: 0 } });
    expect((await configuration()).data.map(row => row.workflowId)).toEqual(["Flow"]);
    expect((await discovery.list(input)).data).toEqual([]);
    expect(await check()).toEqual(deny);

    await db.exec("UPDATE bot_workflow_permissions SET binding_enabled = 1 WHERE bot_id = 'Bot'");
    expect((await configuration()).data.map(row => row.workflowId)).toEqual(["Flow"]);
    expect((await discovery.list(input)).data.map(row => row.workflowId)).toEqual(["Flow"]);
    expect(await check()).toEqual(allow);

    // An ambiguous executable grant (e.g. corrupt legacy data) cannot be
    // addressed by the existing scoped binding API, even with both rights.
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute, binding_enabled)
      VALUES ('Bot', 'Owner', 'Flow', 'pre', 1, 1)`);
    expect(await bindingAccess()).toBeNull();
    expect((await configuration()).data).toEqual([]);
    expect((await discovery.list(input)).data.map(row => row.workflowId)).toEqual(["Flow"]);
    expect(await check()).toEqual(allow);
  });

  it("fails closed on unreadable flags and storage failures without retrying the ACL or exposing errors", async () => {
    await permissions();
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute, binding_enabled) VALUES
      ('*', '*', 'Flow', 'pre', 1, NULL), ('Bot', 'Owner', 'Flow', 'pre', 1, 2)`);
    await expect(repo.checkExecutePermission("Bot", "Owner", "Flow")).rejects.toThrow("Invalid workflow binding flag");
    expect(await check()).toEqual(unavailable);
    await db.exec("UPDATE bot_workflow_permissions SET binding_enabled = NULL");
    const query = vi.spyOn(db, "query").mockRejectedValueOnce(new Error("private database diagnostic"));
    expect(await check()).toEqual(unavailable);
    expect(query).toHaveBeenCalledTimes(1);
    expect(apiLog).toHaveBeenLastCalledWith("READ", "/bot-workflow-permissions/check",
      expect.objectContaining({ status: 500, error: unavailable.code }), undefined, expect.anything());
    expect(await check()).toEqual(allow);
    expect(await check({}, "/unconfigured/check")).toEqual(unavailable);
    expect((await send("/unconfigured/check", { ...scope, permission: "edit" })).status).toBe(503);
  });

  it("never interprets a missing table, noop store, malformed identity or invalid decision as an empty policy", async () => {
    expect(await check()).toEqual(unavailable);
    await permissions();
    expect(await check({ botId: ["Bot"] })).toEqual(unavailable);
    expect(await check({ botOwnerId: "*" })).toEqual(unavailable);
    vi.spyOn(repo, "checkExecutePermission").mockResolvedValueOnce({ allowed: true, hasRecords: false });
    expect(await check()).toEqual(unavailable);
    Object.assign(db, { dbType: "noop" });
    expect(await check()).toEqual(unavailable);
  });

  it("rejects disabled new starts without changing view, edit, Run ACL, retry or completion", async () => {
    await runMigrations(db, "sqlite");
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute, can_view, can_edit)
      VALUES ('Bot', 'Owner', 'Flow', 'pre', 1, 1, 1)`);
    expect(await check()).toEqual(allow);
    const run = { flow_id: "in-flight", workflow_id: "Flow", origin_bot_id: "Bot", user_id: "Owner", identity_key: "Bot:Owner",
      started_at: 100, workflow_version: 2, workflow_deploy_number: 5, state_json: JSON.stringify({ workflowId: "Flow", nodeStates: {} }) };
    expect((await send("/runs", { ...run, status: "running" })).status).toBe(201);
    await db.exec("UPDATE bot_workflow_permissions SET binding_enabled = 0, version_mode = 'follow', binding_revision = 1");
    expect(await check()).toEqual(deny);
    expect(await check({ permission: "view" })).toEqual(allow);
    expect(await check({ permission: "edit" })).toEqual(allow);
    expect(await repo.hasExecutePermission("Flow", "Owner", "Bot")).toBe(true);
    const put = (action: string, body: unknown) => send(`/runs/in-flight/${action}`, body, "PUT");
    expect((await put("completion", { status: "failed", completed_at: 110 })).status).toBe(200);
    expect((await put("retry-resume", { retry_epoch: 1 })).status).toBe(200);
    expect((await put("completion", { status: "succeeded", completed_at: 120, retry_epoch: 1 })).status).toBe(200);
    expect(await db.query("SELECT * FROM flow_runs")).toEqual([expect.objectContaining({ ...run, status: "succeeded", retry_epoch: 1 })]);
    expect(await check()).toEqual(deny);
  });
});


describe("opt-in execute launch policy", () => {
  const requested = { includeLaunchPolicy: true };
  const legacy = { launchPolicy: "legacy" };
  const managed = { launchPolicy: "managed" };
  const insertExact = () => db.exec(`INSERT INTO bot_workflow_permissions
    (bot_id, bot_owner_id, workflow_id, env, can_execute, can_view, can_edit)
    VALUES ('Bot', 'Owner', 'Flow', 'pre', 1, 1, 1)`);

  it("distinguishes a confirmed empty policy, pre-v171 schema and untouched v171 grant without writes or a second ACL read", async () => {
    await permissions(true);
    expect(await check(requested)).toEqual({ allowed: false, hasRecords: false, ...legacy });
    await insertExact();
    const query = vi.spyOn(db, "query");
    const exec = vi.spyOn(db, "exec");
    expect(await check(requested)).toEqual({ ...allow, ...legacy });
    expect(query).toHaveBeenCalledTimes(2);
    expect(query.mock.calls[0][0]).toBe("PRAGMA table_info(bot_workflow_permissions)");
    expect(query.mock.calls[1][0]).toMatch(/^SELECT p\.\* FROM /);
    expect(exec).not.toHaveBeenCalled();
    // A partially installed schema is not a confirmed legacy policy.
    await db.exec(workflowBindingMigrations[0].sql[0]);
    expect(await check(requested)).toEqual(unavailable);
    expect(await check()).toEqual(allow);
    for (const sql of workflowBindingMigrations[0].sql.slice(1)) await db.exec(sql);
    expect(await check(requested)).toEqual({ ...allow, ...legacy });
    query.mockClear();
    expect(await check({ includeLaunchPolicy: false })).toEqual(allow);
    expect(query).toHaveBeenCalledTimes(1);
    expect(query.mock.calls[0][0]).toMatch(/^SELECT p\.\* FROM /);
    expect(await check({ includeLaunchPolicy: "true" })).toEqual(allow);
    expect(await check({ ...requested, permission: "view" })).toEqual(allow);
    expect(await check({ ...requested, permission: "edit" })).toEqual(allow);
  });

  it("classifies only the exact current environment, Bot, owner and workflow independently of additive ACLs", async () => {
    await permissions();
    await db.exec(`INSERT INTO bot_workflow_permissions
      (bot_id, bot_owner_id, workflow_id, env, can_execute, binding_enabled, version_mode, binding_revision) VALUES
      ('*', '*', 'Flow', 'pre', 1, 0, NULL, NULL),
      ('Bot', '*', 'Flow', 'pre', 0, 2, NULL, NULL),
      (NULL, 'Owner', 'Flow', 'pre', 0, 2, NULL, NULL),
      ('Bot', 'Owner', 'Flow', 'prod', 1, 0, 'follow', 4),
      ('Bot', 'Owner', 'Flow', 'PRE', 1, 2, NULL, NULL),
      ('bot', 'Owner', 'Flow', 'pre', 1, 2, NULL, NULL),
      ('Bot', 'owner', 'Flow', 'pre', 1, 2, NULL, NULL),
      ('Bot', 'Owner', 'flow', 'pre', 1, 2, NULL, NULL)`);
    expect(await check({ ...requested, env: 'prod' })).toEqual({ ...allow, ...legacy });
    await insertExact();
    expect(await check(requested)).toEqual({ ...allow, ...legacy });
    vi.stubEnv("SERVER_ENV", "gray");
    expect(await check({ ...requested, env: 'pre' })).toEqual({ ...deny, ...managed });
    expect(await check({ ...requested, botId: 'Other' })).toEqual({ ...allow, ...legacy });
  });

  it.each([
    [1, "follow", null, 9, true], [1, "lock", "9223372036854775807", "9007199254740993", true],
    [0, "follow", null, 9, false], [0, "lock", "9007199254740993", 9, false],
    [0, null, null, null, false],
  ])("classifies a valid explicit binding (%s, %s, %s, %s) as managed", async (enabled, mode, release, revision, allowed) => {
    await permissions();
    await insertExact();
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute)
      VALUES ('*', '*', 'Flow', 'prod', 1)`);
    await db.exec(`UPDATE bot_workflow_permissions SET binding_enabled=?, version_mode=?, primary_release_id=?, binding_revision=?
      WHERE bot_id='Bot'`, [enabled, mode, release, revision]);
    const query = vi.spyOn(db, "query");
    expect(await check(requested)).toEqual({ allowed, hasRecords: true, ...managed });
    expect(query).toHaveBeenCalledTimes(2);
    expect(query.mock.calls[1][0]).toContain("CAST(p.primary_release_id AS CHAR)");
    expect(query.mock.calls[1][0]).toContain("CAST(p.binding_revision AS CHAR)");
    expect(query.mock.calls[1][0]).not.toContain("previous_release_id");
    expect(await check()).toEqual({ allowed, hasRecords: true });
    await db.exec("UPDATE bot_workflow_permissions SET can_execute = 0");
    expect(await check(requested)).toEqual({ ...deny, ...managed });
  });

  it.each([
    "binding_enabled=2", "binding_enabled=1", "version_mode='follow'", "binding_revision=1", "primary_release_id=5", "can_execute=2",
    "binding_enabled=1, version_mode='follow', binding_revision=0",
    "binding_enabled=1, version_mode='follow', binding_revision=1, primary_release_id=5",
    "binding_enabled=1, version_mode='lock', binding_revision=1",
    "binding_enabled=1, version_mode='lock', binding_revision=1, primary_release_id=-1",
    "binding_enabled=1, version_mode='lock', binding_revision=1, primary_release_id='garbage'",
    "binding_enabled=1, version_mode='lock', binding_revision=1.5, primary_release_id=1",
    "binding_enabled=0, version_mode='unexpected', binding_revision=1",
  ])("fails closed on inconsistent configuration: %s", async configuration => {
    await permissions();
    await insertExact();
    await db.exec(`UPDATE bot_workflow_permissions SET ${configuration}`);
    expect(await check(requested)).toEqual(unavailable);
  });

  it.each(["primary_release_id", "binding_revision", "previous_release_id"])(
    "reads %s losslessly at the signed SQL limit and rejects out-of-range or non-integer storage", async column => {
      await permissions();
      for (const sql of workflowBindingMigrations[1].sql) await db.exec(sql);
      await insertExact();
      await db.exec(`UPDATE bot_workflow_permissions SET binding_enabled=1, version_mode='lock',
        binding_revision=1, primary_release_id=9007199254740993, previous_release_id=5`);
      await db.exec(`UPDATE bot_workflow_permissions SET ${column}=9223372036854775807`);
      expect(await check(requested)).toEqual({ ...allow, ...managed });
      // SQLite stores max+1 as REAL. The raw JS numbers for max and max+1
      // compare equal, so only the SQL text projection/storage class is safe.
      const [valid] = await db.query<{ value: number }>(`SELECT ${column} AS value FROM bot_workflow_permissions`);
      await db.exec(`UPDATE bot_workflow_permissions SET ${column}=9223372036854775808`);
      const [invalid] = await db.query<{ value: number; kind: string }>(`SELECT ${column} AS value, typeof(${column}) AS kind FROM bot_workflow_permissions`);
      expect(invalid).toEqual({ value: valid.value, kind: "real" });
      expect(await check(requested)).toEqual(unavailable);
      await db.exec(`UPDATE bot_workflow_permissions SET ${column}=CAST('1' AS BLOB)`);
      expect(await check(requested)).toEqual(unavailable);
      expect(await check()).toEqual(allow);
    });

  it.each(["mysql", "zdas"] as const)("selects SQL text for BIGINTs on %s and rejects an exact out-of-range decimal", async dbType => {
    await permissions();
    await insertExact();
    Object.assign(db, { dbType });
    const read = db.query.bind(db);
    const query = vi.spyOn(db, "query").mockImplementation(async (sql, params) => {
      if (sql.includes("information_schema.COLUMNS")) return read("PRAGMA table_info(bot_workflow_permissions)");
      return read(sql, params);
    });
    await db.exec(`UPDATE bot_workflow_permissions SET binding_enabled=1, version_mode='lock',
      binding_revision=9223372036854775807, primary_release_id=9223372036854775807`);
    expect(await check(requested)).toEqual({ ...allow, ...managed });
    expect(query.mock.calls[0][0]).toContain("TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bot_workflow_permissions'");
    expect(query.mock.calls[1][0]).toContain("CAST(p.binding_revision AS CHAR) AS launch_policy_binding_revision");
    expect(query.mock.calls[1][0]).not.toContain("typeof(");
    const columns = await read("PRAGMA table_info(bot_workflow_permissions)");
    // MySQL unsigned/malformed schemas may expose an exact decimal above
    // signed BIGINT max; the returned text, not the rounded raw value, wins.
    query.mockResolvedValueOnce(columns).mockResolvedValueOnce([{
      bot_id: "Bot", bot_owner_id: "Owner", workflow_id: "Flow", env: "pre", can_execute: 1,
      binding_enabled: 1, version_mode: "lock", binding_revision: Number("9223372036854775808"), primary_release_id: Number("9223372036854775807"),
      launch_policy_binding_revision: "9223372036854775808", launch_policy_primary_release_id: "9223372036854775807",
    }]);
    expect(await check(requested)).toEqual(unavailable);
  });

  it("fails closed if v171 arrives between schema inspection and the single ACL snapshot", async () => {
    await permissions(true);
    await insertExact();
    const read = db.query.bind(db);
    const query = vi.spyOn(db, "query").mockImplementationOnce(async (sql, params) => {
      const columns = await read(sql, params);
      for (const ddl of workflowBindingMigrations[0].sql) await db.exec(ddl);
      await db.exec("UPDATE bot_workflow_permissions SET binding_enabled=1, version_mode='follow', binding_revision=1");
      return columns;
    });
    expect(await check(requested)).toEqual(unavailable);
    expect(query).toHaveBeenCalledTimes(2);
    expect(await check(requested)).toEqual({ ...allow, ...managed });
  });

  it("recognizes v173 lock policies without treating contradictory previous-release evidence as legacy", async () => {
    await permissions();
    for (const sql of workflowBindingMigrations[1].sql) await db.exec(sql);
    await insertExact();
    await db.exec("UPDATE bot_workflow_permissions SET previous_release_id=4");
    expect(await check(requested)).toEqual(unavailable);
    await db.exec("UPDATE bot_workflow_permissions SET binding_enabled=1, version_mode='lock', binding_revision=9, primary_release_id=5");
    expect(await check(requested)).toEqual({ ...allow, ...managed });
  });

  it("does not hide duplicate exact rows behind a disabled grant or legacy ACL semantics", async () => {
    await permissions();
    await insertExact();
    await insertExact();
    expect(await check()).toEqual(allow);
    expect(await check(requested)).toEqual(unavailable);
    await db.exec("UPDATE bot_workflow_permissions SET binding_enabled=0 WHERE id=1");
    expect(await check()).toEqual(deny);
    expect(await check(requested)).toEqual(unavailable);
  });

  it("does not leak errors or default a missing/contradictory policy, a failed read, or an unavailable database to legacy", async () => {
    expect(await check(requested)).toEqual(unavailable);
    await permissions();
    await insertExact();
    const decision = vi.spyOn(repo, "checkExecutePermission");
    decision.mockResolvedValueOnce(allow);
    expect(await check(requested)).toEqual(unavailable);
    decision.mockResolvedValueOnce({ allowed: false, hasRecords: false, launchPolicy: "managed" });
    expect(await check(requested)).toEqual(unavailable);
    const read = db.query.bind(db);
    const query = vi.spyOn(db, "query").mockRejectedValueOnce(new Error("private schema information"));
    expect(await check(requested)).toEqual(unavailable);
    expect(query).toHaveBeenCalledTimes(1);
    query.mockClear();
    query.mockImplementationOnce((sql, params) => read(sql, params)).mockRejectedValueOnce(new Error("private query information"));
    expect(await check(requested)).toEqual(unavailable);
    expect(query).toHaveBeenCalledTimes(2);
    expect(await check(requested, "/unconfigured/check")).toEqual(unavailable);
    expect(await check({ ...requested, botId: "*" })).toEqual(unavailable);
    expect(await check(requested)).toEqual({ ...allow, ...legacy });
    Object.assign(db, { dbType: "noop" });
    expect(await check(requested)).toEqual(unavailable);
  });
});
