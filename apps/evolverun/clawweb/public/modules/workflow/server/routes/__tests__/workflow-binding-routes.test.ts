// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import express from "express";
import Database from "better-sqlite3";
import { once } from "node:events";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db/sqlite-database";
import { BotWorkflowPermissionRepository, type WorkflowBindingTargets } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { getCurrentEnv } from "@avernet/clawweb-shared/server/env";
import { workflowBindingMigrations } from "@avernet/clawweb-shared/server/schema-workflow-binding";
import { WorkflowSpecRepository } from "../../repositories/workflow-spec-repository.js";
import { WorkflowDeployHistoryRepository } from "../../repositories/workflow-deploy-history-repository.js";
import { createWorkflowsRouter } from "../workflows.js";
import { createWorkflowBindingManagementRouter, type WorkflowPermissionPrincipalResolver } from "../workflow-bot-permission-version-config.js";
import { workflowsCache } from "../workflows-list.js";

const schema = `
  CREATE TABLE bot_workflow_permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id TEXT COLLATE NOCASE, bot_owner_id TEXT COLLATE NOCASE, workflow_id TEXT COLLATE NOCASE, env TEXT,
    can_view INTEGER, can_execute INTEGER, can_edit INTEGER, gmt_create INTEGER, gmt_modified INTEGER,
    UNIQUE(bot_id, bot_owner_id, workflow_id, env)
  );
  INSERT INTO bot_workflow_permissions (id, bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit)
    VALUES (1, 'bot-a', 'editor-a', 'wf-a', 'other-env', 1, 1, 1),
      (2, 'viewer-bot', 'viewer-a', 'wf-a', 'other-env', 1, 0, 0),
      (3, NULL, 'editor-a', 'wf-a', 'other-env', 1, 0, 0),
      (4, 'bot-other', 'editor-a', 'wf-b', 'other-env', 1, 0, 1);
  CREATE TABLE workflow_specs (
    id INTEGER PRIMARY KEY, workflow_id TEXT COLLATE NOCASE NOT NULL UNIQUE, pack_id TEXT, version INTEGER,
    spec_json TEXT, title TEXT, owner_id TEXT, gmt_create INTEGER, gmt_modified INTEGER
  );
  INSERT INTO workflow_specs (id, workflow_id, spec_json) VALUES (1, 'wf-a', '{"id":"wf-a","nodes":[]}');
  CREATE TABLE workflow_deploy_history (
    id INTEGER PRIMARY KEY, pack_id TEXT, workflow_id TEXT COLLATE NOCASE, deploy_number INTEGER, version INTEGER, tag_name TEXT,
    action TEXT COLLATE NOCASE, from_deploy_number INTEGER, note TEXT, bot_id TEXT, owner_id TEXT,
    is_active INTEGER, gmt_create INTEGER, gmt_modified INTEGER
  );
  INSERT INTO workflow_deploy_history (id, workflow_id, deploy_number, version, action, is_active, gmt_create)
    VALUES (9007199254740992, 'wf-a', 1, 1, 'deploy', 1, 1),
      (9007199254740993, 'wf-a', 2, 2, 'deploy', 0, 2),
      (9007199254740994, 'wf-a', 3, 3, 'edit', 0, 3),
      (9007199254740995, 'wf-b', 1, 1, 'deploy', 0, 1);
`;

let server: ReturnType<express.Application["listen"]> | undefined;
let db: SqliteDatabase | undefined;
afterEach(async () => {
  if (server) await new Promise<void>(resolve => server!.close(() => resolve()));
  if (db) await db.close();
  server = undefined;
  db = undefined;
});

function json(body: unknown, method = "PUT"): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}
const follow = { bindingEnabled: 1, versionMode: "follow", primaryReleaseId: null, expectedRevision: null };
const pin = (primaryReleaseId: string) => ({ ...follow, versionMode: "lock", primaryReleaseId });
const access = { canView: 1, canExecute: 0, canEdit: 1 };
const editor: WorkflowPermissionPrincipalResolver = async () => ({ actorId: "editor-a", isAdmin: false });
const verifiedAdmin: WorkflowPermissionPrincipalResolver = async () => ({ actorId: "admin-a", isAdmin: true });
const legacyHeaders = { "X-Staff-Id": "editor-a" };
const oldRelease = "9007199254740992";

async function start(principal: WorkflowPermissionPrincipalResolver | null, options: { pre171?: boolean; legacyAdmin?: boolean; targets?: WorkflowBindingTargets } = {}) {
  db = new SqliteDatabase(new Database(":memory:"));
  await db.exec(schema);
  // Create exactly the legacy table first, then (optionally) run the production ALTERs.
  if (!options.pre171) for (const sql of workflowBindingMigrations[0].sql) await db.exec(sql);
  await db.exec("UPDATE bot_workflow_permissions SET env = ? WHERE id = 1", [getCurrentEnv()]);
  const app = express();
  app.use(express.json());
  app.use((req, _res, next) => { req.isAdmin = options.legacyAdmin ?? false; next(); });
  const perms = new BotWorkflowPermissionRepository(db, undefined, undefined, options.targets);
  const history = new WorkflowDeployHistoryRepository(db);
  app.use("/api/workflows", createWorkflowsRouter(new WorkflowSpecRepository(db), null, perms, null, history, null, null));
  app.use("/api/workflows", createWorkflowBindingManagementRouter(perms, history, principal));
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("test server did not bind");
  const root = `http://127.0.0.1:${address.port}/api/workflows`;
  const base = `${root}/wf-a/binding-management`;
  return { db, history, root, base, permissions: `${base}/permissions`, legacy: `${root}/wf-a/bot-permissions` };
}

function save(root: string, workflowId: string, originalWorkflowId?: string, headers = legacyHeaders) {
  const body = json({
    workflowId, originalWorkflowId, botOwnerId: "body-owner", skipDeployHistory: true,
    spec: { id: workflowId, title: "Workflow", version: "1", nodes: [
      { id: "step", title: "Step", executor: { type: "shell", command: "echo test" } },
    ] },
  }, "POST");
  return fetch(`${root}/save`, { ...body, headers: { ...body.headers, ...headers } });
}

async function read(url: string, init?: RequestInit) {
  const response = await fetch(url, init);
  expect(response.status).toBe(200);
  return response.json();
}

const ops: [string, RequestInit][] = [
  ["permissions", {}], ["releases", {}],
  ["permissions", json({ botOwnerId: "new-owner", ...access }, "POST")],
  ["permissions/1", { method: "DELETE" }], ["permissions/1/access", json(access)],
  ["permissions/1/version-config", json(follow)],
];

describe("verified binding management", () => {
  it.each([
    ["no resolver", null, 401],
    ["unverified login", async () => null, 401],
    ["viewer", async () => ({ actorId: "viewer-a", isAdmin: false }), 403],
    ["collation-equivalent actor", async () => ({ actorId: "EDITOR-A", isAdmin: false }), 403],
  ] as const)("rejects every operation for %s without falling back to legacy identity", async (_name, principal, status) => {
    const { base, db } = await start(principal, { legacyAdmin: true });
    const before = await db.query("SELECT * FROM bot_workflow_permissions ORDER BY id");
    for (const [path, init] of ops) {
      const response = await fetch(`${base}/${path}`, { ...init, headers: { ...init.headers, ...legacyHeaders, cookie: "staff_id=editor-a" } });
      expect(response.status, path).toBe(status);
      expect(response.headers.get("cache-control")).toBe("no-store");
    }
    expect(await db.query("SELECT * FROM bot_workflow_permissions ORDER BY id")).toEqual(before);
  });

  it("does not authorize a workflow spelling alias, or target an alias's rows by ID", async () => {
    const { db, base, permissions } = await start(editor);
    await db.exec(`INSERT INTO bot_workflow_permissions (id, bot_id, bot_owner_id, workflow_id, env, can_edit)
      VALUES (5, 'bot-a', 'editor-a', 'WF-A', 'alias-env', 0)`);
    for (const [path, init] of ops) expect((await fetch(`${base.replace('/wf-a/', '/WF-A/')}/${path}`, init)).status, path).toBe(403);
    const rows = await read(permissions);
    expect(rows.map((row: { id: number }) => row.id).sort()).toEqual([1, 2, 3]);
    for (const id of [4, 5]) {
      expect((await fetch(`${permissions}/${id}/access`, json(access))).status).toBe(404);
      expect((await fetch(`${permissions}/${id}/version-config`, json(follow))).status).toBe(404);
      expect((await fetch(`${permissions}/${id}`, { method: "DELETE" })).status).toBe(404);
    }
  });

  it("keeps an older row's binding visible and editable after a legacy grant save in another env", async () => {
    const { db, permissions, legacy } = await start(editor);
    await db.exec("UPDATE bot_workflow_permissions SET env = 'other-env' WHERE id = 1");
    await read(`${permissions}/1/version-config`, json(pin(oldRelease)));
    const legacyWrite = json({ botId: 'bot-a', botOwnerId: 'editor-a', ...access });
    await read(legacy, { ...legacyWrite, headers: { ...legacyWrite.headers, ...legacyHeaders } });
    const listed = await read(permissions);
    expect(listed.filter((row: { botId: string }) => row.botId === 'bot-a')).toEqual([
      expect.objectContaining({ env: getCurrentEnv(), versionMode: null, bindingRevision: null }),
      expect.objectContaining({ id: 1, env: 'other-env', versionMode: 'lock', primaryReleaseId: oldRelease, bindingRevision: '1' }),
    ]);
    expect(await read(`${permissions}/1/version-config`, json({ ...follow, expectedRevision: '1' })))
      .toMatchObject({ id: 1, env: 'other-env', versionMode: 'follow', bindingRevision: '2' });
  });

  it("creates once across envs, edits and deletes by displayed ID and invalidates the legacy workflow cache", async () => {
    const { permissions, history } = await start(verifiedAdmin);
    const payload = { botOwnerId: "viewer-a", botId: "viewer-bot", ...access };
    const probes = vi.spyOn(history, 'findPublishedReleaseIds');
    const initial = await read(permissions);
    expect(probes).not.toHaveBeenCalled();
    // A grant already visible from another env is a conflict, not an ACL update in this env.
    expect((await fetch(permissions, json(payload, "POST"))).status).toBe(409);
    expect(await read(permissions)).toEqual(initial);
    workflowsCache.set("test", []);
    const created = await fetch(permissions, json({ ...payload, botId: "other-bot", ...pin(oldRelease) }, "POST"));
    expect(created.status).toBe(201);
    const { permissionId } = await created.json();
    expect(workflowsCache.get("test")).toBeUndefined();
    expect(await read(permissions)).toContainEqual({ id: permissionId, botOwnerId: "viewer-a", botId: "other-bot", env: getCurrentEnv(), ...access,
      bindingEnabled: null, versionMode: null, primaryReleaseId: null, bindingRevision: null });
    workflowsCache.set("test", []);
    expect(await read(`${permissions}/2/access`, json({ ...access, ...pin(oldRelease) }))).toEqual({ ok: true });
    expect(workflowsCache.get("test")).toBeUndefined();
    expect(await read(permissions)).toContainEqual(expect.objectContaining({ id: 2, ...access, versionMode: null }));
    workflowsCache.set("test", []);
    expect(await read(`${permissions}/${permissionId}`, { method: "DELETE" })).toEqual({ ok: true });
    expect(workflowsCache.get("test")).toBeUndefined();
    expect((await fetch(`${permissions}/${permissionId}`, { method: "DELETE" })).status).toBe(404);
  });

  it("rejects invalid releases, wildcard targets, invalid IDs and malformed inputs", async () => {
    const { base, permissions } = await start(editor);
    for (const invalid of [pin("9007199254740994"), pin("9007199254740995"), { ...follow, expectedRevision: undefined },
      { ...follow, primaryReleaseId: "1" }, { ...follow, versionMode: "canary" }, { ...follow, bindingEnabled: true }]) {
      expect((await fetch(`${permissions}/1/version-config`, json(invalid))).status).toBe(400);
    }
    expect((await fetch(`${permissions}/3/version-config`, json(follow))).status).toBe(400);
    expect((await fetch(`${permissions}/9007199254740993/access`, json(access))).status).toBe(400);
    expect((await fetch(`${permissions}/0`, { method: "DELETE" })).status).toBe(400);
    expect((await fetch(permissions, json({ ...access, botOwnerId: ["editor-a"] }, "POST"))).status).toBe(400);
    expect((await fetch(permissions, json({ ...access, botOwnerId: "editor-a", botId: "  " }, "POST"))).status).toBe(400);
    expect((await fetch(`${base}/releases?limit=0`)).status).toBe(400);
  });

  it("reads no history for unlocked lists and batches distinct pins across the entire management list", async () => {
    const { db, permissions } = await start(editor);
    const queries = vi.spyOn(db, "query");
    const historyReads = () => queries.mock.calls.filter(([sql]) => sql.includes("workflow_deploy_history"));
    await read(permissions);
    expect(historyReads()).toHaveLength(0);
    // 600 locks reference just 300 distinct pins. The lower half is published
    // here; the rest belongs to a differently spelled workflow under NOCASE.
    await db.exec(`WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i < 300)
      INSERT INTO workflow_deploy_history (id, workflow_id, action) SELECT i, CASE WHEN i <= 150 THEN 'wf-a' ELSE 'WF-A' END, 'deploy' FROM n;
      WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i < 600)
      INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, version_mode, primary_release_id)
        SELECT 'pinned-' || i, 'owner', 'wf-a', 'dev', 'lock', (i-1)%300+1 FROM n;`);
    const rows = await read(permissions);
    expect(historyReads()).toHaveLength(2);
    expect(rows).toHaveLength(603);
    for (const row of rows) {
      if (Number(row.primaryReleaseId) > 150) expect(row.lockUnavailable).toBe(true);
      else expect(row).not.toHaveProperty('lockUnavailable');
    }
  });

  it("returns exact release IDs, the independent active summary and epoch seconds", async () => {
    const { db, base } = await start(editor);
    await db.exec(`UPDATE workflow_deploy_history SET gmt_create = '2025-01-01 00:00:00' WHERE version = 2`);
    const page = await read(`${base}/releases?limit=1`);
    expect(page).toEqual({ workflowId: 'wf-a', active: { deployNumber: 1, version: 1, tagName: null },
      versions: [{ version: 2, deployNumber: 2, tagName: null, releaseId: '9007199254740993', isActive: false, gmtCreate: 1735689600 }] });
  });

  it("two clients sharing a revision cannot overwrite each other; ACL and version saves stay independent", async () => {
    const { permissions } = await start(editor);
    const clients = await Promise.all([read(permissions), read(permissions)]);
    const snapshots = clients.map(rows => rows.find((r: { id: number }) => r.id === 1));
    const configs = [pin(oldRelease), follow];
    const url = `${permissions}/1/version-config`;
    const writes = await Promise.all(configs.map((config, i) => fetch(url, json({ ...config, canExecute: 0, expectedRevision: snapshots[i].bindingRevision }))));
    expect(writes.map(r => r.status).sort()).toEqual([200, 409]);
    const winner = writes.findIndex(r => r.status === 200);
    expect(await writes[winner].json()).toMatchObject({ ok: true, permissionId: 1, canExecute: 1, versionMode: configs[winner].versionMode, bindingRevision: "1" });
    expect(await writes[1 - winner].json()).toMatchObject({ code: "BINDING_CHANGED" });
    expect(await read(`${permissions}/1/access`, json({ ...access, ...configs[1 - winner] }))).toEqual({ ok: true });
    expect(await read(permissions)).toContainEqual(expect.objectContaining({ id: 1, ...access, versionMode: configs[winner].versionMode, bindingRevision: "1" }));
    expect(await read(url, json({ ...configs[1 - winner], expectedRevision: "1" }))).toMatchObject({ ...access, bindingRevision: "2", versionMode: configs[1 - winner].versionMode });
    expect((await fetch(url, json({ ...configs[winner], expectedRevision: "1" }))).status).toBe(409);
  });
});

describe("legacy ACL / save remain independent", () => {
  it.each([false, true])("works on the pre-v171 schema (binding resolver configured: %s)", async configured => {
    const resolver = vi.fn(verifiedAdmin);
    const { db, root, legacy } = await start(configured ? resolver : null, { pre171: true });
    // The legacy edit check still uses the caller header and the legacy collation,
    // not the verified principal or the new exact workflow/actor predicates.
    expect((await fetch(legacy)).status).toBe(401);
    expect((await fetch(legacy, { headers: { 'X-Staff-Id': 'viewer-a' } })).status).toBe(403);
    const headers = { 'X-Staff-Id': 'EDITOR-A' };
    const listed = await read(legacy.replace('/wf-a/', '/WF-A/'), { headers });
    expect(listed).toContainEqual({ id: 1, botId: 'bot-a', botOwnerId: 'editor-a', canView: 1, canExecute: 1, canEdit: 1 });
    const versions = await read(`${root}/wf-a/versions`, { headers: legacyHeaders });
    expect(versions).not.toHaveProperty('active');
    expect(versions.versions[0]).not.toHaveProperty('releaseId');
    const data = { botId: 'new-bot', botOwnerId: 'new-owner', ...access };
    const put = (body: unknown) => { const init = json(body); return read(legacy, { ...init, headers: { ...init.headers, ...headers } }); };
    await put(data);
    await put({ ...data, canExecute: 1, ...pin(oldRelease) });
    const newRows = (await read(legacy, { headers })).filter((row: { botId: string }) => row.botId === data.botId);
    expect(newRows).toEqual([{ id: expect.any(Number), ...data, canExecute: 1 }]);
    // Both historical deletion modes must work without even selecting a v171 column.
    expect(await read(`${legacy}?permissionId=${newRows[0].id}`, { method: 'DELETE', headers })).toEqual({ ok: true });
    await put(data);
    expect(await read(`${legacy}?botId=new-bot&botOwnerId=new-owner`, { method: 'DELETE', headers })).toEqual({ ok: true });
    expect((await save(root, 'brand-new')).status).toBe(200);
    expect((await save(root, 'wf-a', 'wf-a')).status).toBe(200);
    expect((await save(root, 'wf-new', 'wf-a')).status).toBe(200);
    expect(await db.query("SELECT owner_id FROM workflow_specs WHERE workflow_id = 'wf-new'")).toEqual([{ owner_id: 'editor-a' }]);
    expect(await db.query('SELECT workflow_id FROM bot_workflow_permissions WHERE id IN (1, 2) ORDER BY id'))
      .toEqual([{ workflow_id: 'wf-new' }, { workflow_id: 'wf-a' }]);
    expect(resolver).not.toHaveBeenCalled();
  });

  it("a host without a verified resolver can still rename and delete a legacy grant with a lock", async () => {
    const { db, root } = await start(null);
    await db.exec(`UPDATE bot_workflow_permissions SET version_mode='lock', primary_release_id=${oldRelease}, binding_revision=8 WHERE id=1;
      DROP TABLE workflow_deploy_history;`);
    expect((await save(root, 'wf-new', 'wf-a')).status).toBe(200);
    expect(await db.query("SELECT workflow_id, version_mode, binding_revision FROM bot_workflow_permissions WHERE id=1"))
      .toEqual([{ workflow_id: 'wf-new', version_mode: 'lock', binding_revision: 8 }]);
    expect(await read(`${root}/wf-new/bot-permissions?permissionId=1`, { method: 'DELETE', headers: legacyHeaders })).toEqual({ ok: true });
    expect(await db.query('SELECT id FROM bot_workflow_permissions WHERE id=1')).toEqual([]);
  });

  it("keeps management-only routes out of the legacy namespace", async () => {
    const { legacy } = await start(editor);
    for (const [suffix, init] of [
      ['/version-config', {}], ['/releases', {}], ['/1/access', json(access)], ['/1/version-config', json(follow)],
      ['', json({ ...access, botOwnerId: 'new-owner' }, 'POST')], ['/1', { method: 'DELETE' }],
    ] as const) expect((await fetch(legacy + suffix, { ...init, headers: { ...init.headers, ...legacyHeaders } })).status).toBe(404);
  });

  it("allows legacy rename with locks; marks only invalid pins without writing; both repair paths work", async () => {
    const { db, root, base, permissions, legacy } = await start(editor);
    const created = await fetch(permissions, json({ botOwnerId: 'editor-a', botId: 'repair-bot', ...access }, 'POST'));
    expect(created.status).toBe(201);
    const second = (await created.json()).permissionId;
    for (const id of [1, second]) await read(`${permissions}/${id}/version-config`, json(pin(oldRelease)));
    await db.exec(`UPDATE workflow_deploy_history SET tag_name='private-old-tag', note='private-old-note' WHERE id = ${oldRelease};
      WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i < 101)
      INSERT INTO workflow_deploy_history (id, workflow_id, deploy_number, version, action) SELECT i, 'wf-a', 10+i, i, 'deploy' FROM n;`);
    expect((await read(`${base}/releases?limit=100`)).versions.map((v: { releaseId: string }) => v.releaseId)).not.toContain(oldRelease);
    const beforeRename = await read(permissions);
    expect(beforeRename).toHaveLength(4);
    for (const row of beforeRename) expect(row).not.toHaveProperty('lockUnavailable');
    // Updating legacy ACL must not issue even an idempotent SET of the binding columns.
    await db.exec(`CREATE TRIGGER guard_legacy_write BEFORE UPDATE OF binding_enabled, version_mode, primary_release_id, binding_revision
      ON bot_workflow_permissions BEGIN SELECT RAISE(ABORT, 'legacy touched binding'); END`);
    expect(await read(legacy, { headers: legacyHeaders })).toContainEqual({ id: 1, botId: 'bot-a', botOwnerId: 'editor-a', canView: 1, canExecute: 1, canEdit: 1 });
    const oldUpdate = json({ botOwnerId: 'editor-a', botId: 'bot-a', ...access, ...follow });
    expect(await read(legacy, { ...oldUpdate, headers: { ...oldUpdate.headers, ...legacyHeaders } })).toEqual({ ok: true });
    expect((await save(root, 'wf-new', 'wf-a')).status).toBe(200);
    await db.exec('DROP TRIGGER guard_legacy_write');
    const moved = permissions.replace('/wf-a/', '/wf-new/');
    const beforeRead = await db.query('SELECT total_changes() AS writes');
    expect(await read(moved)).toEqual(expect.arrayContaining([1, second].map(id => ({
      id, botId: id === 1 ? 'bot-a' : 'repair-bot', botOwnerId: 'editor-a', ...access, env: getCurrentEnv(),
      bindingEnabled: 1, versionMode: 'lock', primaryReleaseId: oldRelease, bindingRevision: '1', lockUnavailable: true,
    }))));
    expect(await read(moved.replace('/permissions', '/releases'))).toEqual({ workflowId: 'wf-new', versions: [], active: null });
    expect(await db.query('SELECT total_changes() AS writes')).toEqual(beforeRead);
    expect((await fetch(`${moved}/1/version-config`, json({ ...pin(oldRelease), expectedRevision: '1' }))).status).toBe(400);
    await db.exec(`INSERT INTO workflow_deploy_history (id, workflow_id, action) VALUES (102, 'wf-new', 'deploy')`);
    await read(`${moved}/1/version-config`, json({ ...follow, expectedRevision: '1' }));
    const partiallyRepaired = await read(moved);
    expect(partiallyRepaired.find((row: { id: number }) => row.id === 1)).not.toHaveProperty('lockUnavailable');
    expect(partiallyRepaired.find((row: { id: number }) => row.id === second)).toHaveProperty('lockUnavailable', true);
    await read(`${moved}/${second}/version-config`, json({ ...pin('102'), expectedRevision: '1' }));
    const repaired = await read(moved);
    expect(repaired).toHaveLength(2);
    for (const row of repaired) {
      expect(row).not.toHaveProperty('lockUnavailable');
      expect(row).toMatchObject({ bindingRevision: '2', primaryReleaseId: row.id === 1 ? null : '102' });
    }
  });
});

describe('Bot-scoped binding management', () => {
  const scope = '?botRef=bot-a%3Aeditor-a';
  const member = async () => ({ actorId: 'collaborator', isAdmin: false });
  const directory = (botType: 'service' | 'personal', canManage = true): WorkflowBindingTargets => ({
    environment: getCurrentEnv(),
    resolveTarget: async ({ actorId, botId, ownerId, env }) =>
      actorId === 'collaborator' && botId === 'bot-a' && ownerId === 'editor-a' && env === getCurrentEnv()
        ? { botType, canManage } : null,
    serviceBots: async () => [],
  });

  it('does not silently enable a newly managed Bot grant or backfill a legacy row', async () => {
    const { permissions, db } = await start(editor, { targets: directory('service') });
    const created = await fetch(permissions, json({
      botId: 'new-bot', botOwnerId: 'owner', canExecute: 1, canView: 1, canEdit: 0,
    }, 'POST'));
    expect(created.status).toBe(201);
    const { permissionId } = await created.json();
    expect(await db.query(`SELECT binding_enabled, version_mode, primary_release_id FROM bot_workflow_permissions
      WHERE id IN (1, ?) ORDER BY id`, [permissionId])).toEqual([
      { binding_enabled: null, version_mode: null, primary_release_id: null },
      { binding_enabled: 0, version_mode: null, primary_release_id: null },
    ]);
  });

  it('allows ordinary members to see just the granted target and its releases, never ACL administration', async () => {
    const { permissions, base, db } = await start(member, { targets: directory('service', false) });
    await db.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_execute)
      VALUES ('bot-a', 'editor-a', 'wf-a', 'foreign', 1)`);
    expect(await read(permissions + scope)).toEqual([
      expect.objectContaining({ id: 1, botType: 'service', canManageBinding: false, env: getCurrentEnv() }),
    ]);
    expect((await read(`${base}/releases${scope}&limit=1`)).versions).toHaveLength(1);
    expect((await fetch(permissions)).status).toBe(403);
    for (const [path, init] of ops.filter(([, init]) => init.method)) {
      expect((await fetch(`${base}/${path}${scope}`, init)).status, path).toBe(403);
    }
    expect(await db.query('SELECT binding_revision FROM bot_workflow_permissions WHERE id = 1')).toEqual([{ binding_revision: null }]);
  });

  it('does not confer Bot control on workflow editors or platform admins, even without a query', async () => {
    const { permissions } = await start(verifiedAdmin, { targets: directory('service') });
    expect((await read(permissions)).length).toBe(3);
    for (const query of ['', scope]) {
      expect((await fetch(`${permissions}/1/version-config${query}`, json({ ...follow, botType: 'personal', isAdmin: true }))).status).toBe(403);
    }
  });

  it('allows a Bot administrator to change its own binding but not other rows, aliases or revoked grants', async () => {
    const { permissions, db, base } = await start(member, { targets: directory('personal') });
    const url = `${permissions}/1/version-config${scope}`;
    expect(await read(url, json(follow))).toMatchObject({ bindingRevision: '1', versionMode: 'follow' });
    expect((await fetch(`${permissions}/2/version-config${scope}`, json(follow))).status).toBe(403);
    expect((await fetch(`${permissions}/1/version-config?botRef=BOT-A:editor-a`, json(follow))).status).toBe(403);
    expect((await fetch(permissions + scope + '&botRef=bot-a:editor-a')).status).toBe(400);
    expect((await fetch(permissions + '?botRef=*%3Aeditor-a')).status).toBe(400);
    await db.exec('UPDATE bot_workflow_permissions SET can_execute=0 WHERE id=1');
    expect((await fetch(`${base}/releases${scope}`)).status).toBe(403);
    expect((await fetch(url, json({ ...follow, expectedRevision: '1' }))).status).toBe(403);
  });

  it('requires trusted target lookup and does not silently return the unscoped editor view', async () => {
    const { permissions } = await start(editor);
    expect((await fetch(permissions + scope)).status).toBe(503);
    expect((await fetch(`${permissions}/1/version-config${scope}`, json(follow))).status).toBe(503);
  });

  it('blocks follow for published service Bots, including a forged type or omitted botRef', async () => {
    const { permissions } = await start(member, { targets: directory('service') });
    const url = `${permissions}/1/version-config`;
    for (const query of ['', scope]) {
      const response = await fetch(url + query, json({ ...follow, botType: 'personal' }));
      expect(response.status).toBe(400);
    }
    expect(await read(url + scope, json(pin(oldRelease)))).toMatchObject({ bindingRevision: '1', primaryReleaseId: oldRelease });
    expect((await fetch(url + scope, json({ ...follow, expectedRevision: '1' }))).status).toBe(400);
  });

  it('allows temporary service follow only while no publication exists', async () => {
    const { permissions, db } = await start(member, { targets: directory('service') });
    await db.exec("DELETE FROM workflow_deploy_history WHERE action='deploy'");
    const url = `${permissions}/1/version-config${scope}`;
    expect(await read(url, json(follow))).toMatchObject({ bindingRevision: '1' });
    await db.exec("INSERT INTO workflow_deploy_history (workflow_id, action, is_active) VALUES ('wf-a','deploy',0)");
    expect((await fetch(url, json({ ...follow, expectedRevision: '1' }))).status).toBe(400);
  });

  it('rechecks target membership before writing and rejects a role lost during save', async () => {
    const targets = directory('personal');
    targets.resolveTarget = vi.fn().mockResolvedValueOnce({ botType: 'personal', canManage: true }).mockResolvedValue(null);
    const { permissions, db } = await start(member, { targets });
    const response = await fetch(`${permissions}/1/version-config${scope}`, json(follow));
    expect(response.status).toBe(403);
    expect(await db.query('SELECT binding_revision FROM bot_workflow_permissions WHERE id=1')).toEqual([{ binding_revision: null }]);
  });
});
