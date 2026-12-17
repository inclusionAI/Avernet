import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { BotWorkflowPermissionRepository } from '@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository';
import Database from 'better-sqlite3';
import express from 'express';
import type { Server } from 'node:http';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppConfigRepository } from '../../repositories/app-config-repository.js';
import { createAutoAnalysisSettings } from '../../services/task-guard/auto-analysis-settings.js';
import { createWorkflowManagementDeleteRouter } from '../workflow-management-delete.js';
import { createWorkflowRestoreRouter } from '../workflow-restore.js';

const spec = { id: 'flow', title: 'Historical definition', nodes: [{ id: 'n', executor: { type: 'agent' } }] };
const configTables = ['facade_bindings', 'workflow_notification_configs', 'http_callback_configs'];
let db: SqliteDatabase;
let server: Server;
let baseUrl: string;

function request(path: string, actor = 'editor', method = 'GET', data?: unknown, admin = false) {
  return fetch(`${baseUrl}${path}`, { method, headers: {
    'content-type': 'application/json', 'X-User-Id': actor,
    ...(admin ? { 'X-Test-Admin': 'true' } : {}),
  }, body: data === undefined ? undefined : JSON.stringify(data) });
}
const pathFor = (number: number) => `/flow/history/by-deploy/${number}/restore`;
const post = (token: string, number = 20, actor = 'editor') => request(pathFor(number), actor, 'POST', { expectedDraftToken: token });
const history = () => db.query('SELECT deploy_number, version, action, from_deploy_number, is_active FROM workflow_deploy_history WHERE workflow_id = ? ORDER BY deploy_number', ['flow']);
async function readToken(): Promise<string> {
  const response = await request(pathFor(20));
  expect(response.status).toBe(200);
  expect(response.headers.get('cache-control')).toBe('no-store');
  const body = await response.json();
  expect(Object.keys(body).sort()).toEqual(['draftToken', 'restoredFromDeployNumber', 'workflowId']);
  return body.draftToken;
}

beforeEach(async () => {
  db = new SqliteDatabase(new Database(':memory:'));
  await db.exec(`CREATE TABLE workflow_specs (id INTEGER PRIMARY KEY, workflow_id TEXT UNIQUE, pack_id TEXT, spec_json TEXT,
      title TEXT, version INTEGER, owner_id TEXT, gmt_create INTEGER, gmt_modified INTEGER);
    CREATE TABLE cm_app_config (id INTEGER PRIMARY KEY, config_key TEXT UNIQUE COLLATE NOCASE, config_yaml TEXT NOT NULL,
      version INTEGER, enabled INTEGER, description TEXT, updated_by TEXT, gmt_create INTEGER, gmt_modified INTEGER);
    CREATE TABLE flow_runs (workflow_id TEXT);
    CREATE TABLE scheduled_triggers (workflow_id TEXT);
    CREATE TABLE webhook_triggers (workflow_id TEXT);
    CREATE TABLE workflow_deploy_history (id INTEGER PRIMARY KEY, workflow_id TEXT, pack_id TEXT, deploy_number INTEGER, version INTEGER, tag_name TEXT,
      action TEXT, from_deploy_number INTEGER, spec_json TEXT, note TEXT, bot_id TEXT, owner_id TEXT, is_active INTEGER, gmt_create INTEGER, gmt_modified INTEGER);
    INSERT INTO workflow_specs VALUES (1, 'flow', 'pack', '{}', 'Current draft', 7, 'editor', 0, 0), (2, 'draft', NULL, '{}', 'Draft only', 0, 'editor', 0, 0);
    CREATE TABLE bot_workflow_permissions (id INTEGER PRIMARY KEY, bot_id TEXT, bot_owner_id TEXT COLLATE NOCASE, workflow_id TEXT COLLATE NOCASE,
      can_view INTEGER, can_execute INTEGER, can_edit INTEGER, env TEXT, gmt_create INTEGER, gmt_modified INTEGER);
    INSERT INTO bot_workflow_permissions VALUES (1, NULL, 'editor', 'flow', 1, 0, 1, 'test', 0, 0), (2, NULL, 'viewer', 'flow', 1, 0, 0, 'test', 0, 0),
      (3, NULL, 'editor', 'draft', 1, 0, 1, 'test', 0, 0), (4, NULL, 'editor', 'draft', 1, 0, 1, 'other', 0, 0);`);
  for (const table of configTables) await db.exec(`CREATE TABLE ${table} (workflow_id TEXT); INSERT INTO ${table} VALUES ('flow'), ('draft');`);
  for (const [number, workflow, title, active] of [[20, 'flow', spec.title, 0], [21, 'flow', 'Active definition', 1], [30, 'other', 'Unrelated', 0]] as const) {
    await db.exec(`INSERT INTO workflow_deploy_history (workflow_id, pack_id, deploy_number, version, action, spec_json, is_active)
      VALUES (?, 'pack', ?, 7, 'deploy', ?, ?)`, [workflow, number, JSON.stringify({ ...spec, id: workflow, title }), active]);
  }
  const app = express(), permissions = new BotWorkflowPermissionRepository(db);
  app.use((req, _res, next) => {
    if (req.header('X-Test-Admin') === 'true') req.isAdmin = true;
    next();
  });
  // Exercise real repositories and transactions; verified identity/CSRF is tested separately by the OCB host.
  app.use(express.json(), createWorkflowRestoreRouter(db, permissions), createWorkflowManagementDeleteRouter(db, permissions));
  await new Promise<void>(resolve => { server = app.listen(0, '127.0.0.1', resolve); });
  const address = server.address();
  if (!address || typeof address === 'string') throw new Error('Missing server address');
  baseUrl = `http://127.0.0.1:${address.port}`;
});
afterEach(async () => {
  await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
  await db.close();
});

describe('verified restore from deployment history', () => {
  it('restores the specified deployment even when versions match, without changing the active deployment', async () => {
    const response = await post(await readToken());
    expect(response.status).toBe(201);
    expect(await response.json()).toEqual({ workflowId: 'flow', restored: true, restoredFromDeployNumber: 20 });
    expect(await db.query("SELECT title, spec_json, version, pack_id FROM workflow_specs WHERE workflow_id = 'flow'"))
      .toEqual([{ title: spec.title, spec_json: JSON.stringify(spec), version: 7, pack_id: 'pack' }]);
    expect(await history()).toEqual([
      { deploy_number: 20, version: 7, action: 'deploy', from_deploy_number: null, is_active: 0 },
      { deploy_number: 21, version: 7, action: 'deploy', from_deploy_number: null, is_active: 1 },
    ]);
  });
  it.each([
    ['', 20, 401, 'UNAUTHENTICATED'], ['viewer', 20, 403, 'FORBIDDEN'], ['Editor', 20, 403, 'FORBIDDEN'],
    ['editor', 30, 404, 'SNAPSHOT_NOT_FOUND'], ['editor', 21, 409, 'SNAPSHOT_ALREADY_ACTIVE'],
  ] as const)('rejects invalid selection or authorization %# before exposing a token', async (actor, number, status, code) => {
    const response = await request(pathFor(number), actor);
    expect(response.status).toBe(status);
    expect(await response.json()).toEqual({ code });
  });
  it.each([
    ["UPDATE workflow_specs SET title = 'Newer draft' WHERE workflow_id = 'flow';", 409, 'DRAFT_CONFLICT'],
    ["UPDATE workflow_deploy_history SET is_active = 0 WHERE workflow_id = 'flow';", 409, 'ACTIVE_DEPLOYMENT_REQUIRED'],
    ["DELETE FROM bot_workflow_permissions WHERE bot_owner_id = 'editor' AND workflow_id = 'flow';", 403, 'FORBIDDEN'],
    ["CREATE TRIGGER reject_restore BEFORE UPDATE ON workflow_specs BEGIN SELECT RAISE(ABORT, 'storage failure'); END;", 500, 'RESTORE_FAILED'],
  ] as const)('preserves history on stale, unauthorized, unsafe, or failed write %#', async (change, status, code) => {
    const token = await readToken();
    await db.exec(change);
    const before = await history();
    const log = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    try {
      const response = await post(token);
      expect(response.status).toBe(status);
      expect(await response.json()).toEqual({ code });
      expect(await history()).toEqual(before);
    } finally { log.mockRestore(); }
  });
});

describe('draft-only workflow deletion', () => {
  it('refuses an active deployment and keeps its configuration', async () => {
    const response = await request('/flow', 'editor', 'DELETE');
    expect(response.status).toBe(409);
    expect(await response.json()).toEqual({ code: 'WORKFLOW_RETIREMENT_REQUIRED' });
    expect(await db.query('SELECT workflow_id FROM facade_bindings ORDER BY workflow_id')).toEqual([{ workflow_id: 'draft' }, { workflow_id: 'flow' }]);
  });
  it('does not infer administrator authority from an actor identifier', async () => {
    await db.exec("DELETE FROM bot_workflow_permissions WHERE workflow_id = 'draft'");
    const response = await request('/draft', 'platform-admin', 'DELETE');
    expect(response.status).toBe(403);
    expect(await response.json()).toEqual({ code: 'FORBIDDEN' });
    expect(await db.query('SELECT 1 AS present FROM workflow_specs WHERE workflow_id = ?', ['draft'])).toEqual([{ present: 1 }]);
  });
  it('allows a platform administrator to delete an ACL-less draft', async () => {
    await db.exec("DELETE FROM bot_workflow_permissions WHERE workflow_id = 'draft'");
    const response = await request('/draft', 'platform-admin', 'DELETE', undefined, true);
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ ok: true, workflowId: 'draft' });
    for (const table of ['facade_bindings', 'bot_workflow_permissions', 'workflow_notification_configs', 'http_callback_configs', 'workflow_specs']) {
      expect(await db.query(`SELECT 1 AS present FROM ${table} WHERE workflow_id = ?`, ['draft'])).toEqual([]);
    }
  });
  it('removes only the targeted draft and associated configs and permissions', async () => {
    const response = await request('/draft', 'editor', 'DELETE');
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ ok: true, workflowId: 'draft' });
    for (const table of [...configTables, 'bot_workflow_permissions', 'workflow_specs']) {
      expect(await db.query(`SELECT DISTINCT workflow_id FROM ${table}`)).toEqual([{ workflow_id: 'flow' }]);
    }
  });
  it('rolls back all cleanup when the final write fails', async () => {
    await db.exec("CREATE TRIGGER reject_delete BEFORE DELETE ON workflow_specs BEGIN SELECT RAISE(ABORT, 'storage failure'); END;");
    const log = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    try {
      const response = await request('/draft', 'editor', 'DELETE');
      expect(response.status).toBe(500);
      for (const table of [...configTables, 'bot_workflow_permissions', 'workflow_specs']) {
        expect(await db.query(`SELECT DISTINCT workflow_id FROM ${table} ORDER BY workflow_id`)).toEqual([{ workflow_id: 'draft' }, { workflow_id: 'flow' }]);
      }
    } finally { log.mockRestore(); }
  });
});

describe('discard a database draft while retaining its Git Pack', () => {
  const discard = (actor = 'editor', admin = false) => request('/draft?retainPack=true', actor, 'DELETE', undefined, admin);
  const tables = [...configTables, 'bot_workflow_permissions', 'workflow_specs'];
  beforeEach(async () => {
    // Normal create/clone provisions a same-name Pack before the first release.
    await db.exec("UPDATE workflow_specs SET pack_id = 'draft', version = NULL WHERE workflow_id = 'draft'");
  });

  it('lets a verified administrator remove an ACL-less draft without touching unrelated state', async () => {
    await db.exec("DELETE FROM bot_workflow_permissions WHERE workflow_id = 'draft'");
    expect((await discard('platform-admin')).status).toBe(403);
    const before = await history();
    const response = await discard('platform-admin', true);
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ ok: true, workflowId: 'draft' });
    for (const table of tables) {
      expect(await db.query(`SELECT DISTINCT workflow_id FROM ${table}`)).toEqual([{ workflow_id: 'flow' }]);
    }
    expect(await history()).toEqual(before);
  });

  it('requires explicit retention even for an editor and does not confer edit access', async () => {
    const ordinary = await request('/draft', 'editor', 'DELETE');
    expect(ordinary.status).toBe(409);
    expect(await ordinary.json()).toEqual({ code: 'WORKFLOW_RETIREMENT_REQUIRED' });
    expect((await discard('viewer')).status).toBe(403);
    expect((await discard()).status).toBe(200);
    expect((await discard()).status).toBe(403);
  });

  it.each(['false', '1', 'true&retainPack=true'])('rejects ambiguous retention: %s', async value => {
    expect((await request(`/draft?retainPack=${value}`, 'editor', 'DELETE')).status).toBe(400);
    expect(await db.query("SELECT id FROM workflow_specs WHERE workflow_id = 'draft'")).toHaveLength(1);
  });

  it.each([
    ['custom Pack', "UPDATE workflow_specs SET pack_id = 'custom' WHERE workflow_id = 'draft'"],
    ['shared Pack', "UPDATE workflow_specs SET pack_id = 'draft' WHERE workflow_id = 'flow'"],
    ['release marker', "UPDATE workflow_specs SET version = 1 WHERE workflow_id = 'draft'"],
    ['active history', "INSERT INTO workflow_deploy_history (workflow_id, pack_id, is_active) VALUES ('draft', 'prior', 1)"],
    ['inactive history', "INSERT INTO workflow_deploy_history (workflow_id, pack_id, is_active) VALUES ('draft', 'prior', 0)"],
    ['history under another identity', "INSERT INTO workflow_deploy_history (workflow_id, pack_id) VALUES ('prior', 'draft')"],
    ['run', "INSERT INTO flow_runs VALUES ('draft')"],
    ['schedule', "INSERT INTO scheduled_triggers VALUES ('draft')"],
    ['webhook', "INSERT INTO webhook_triggers VALUES ('draft')"],
  ])('refuses %s even for administrators and leaves configuration intact', async (_reason, change) => {
    await db.exec(change);
    const response = await discard('admin', true);
    expect(response.status).toBe(409);
    expect(await response.json()).toEqual({ code: 'WORKFLOW_RETIREMENT_REQUIRED' });
    for (const table of tables) {
      expect(await db.query(`SELECT DISTINCT workflow_id FROM ${table} ORDER BY workflow_id`)).toEqual([{ workflow_id: 'draft' }, { workflow_id: 'flow' }]);
    }
  });

  it('checks runtime references even for an unbound legacy draft', async () => {
    await db.exec("UPDATE workflow_specs SET pack_id = NULL, version = 0 WHERE workflow_id = 'draft'; INSERT INTO flow_runs VALUES ('draft')");
    expect((await discard()).status).toBe(409);
    await db.exec("DELETE FROM flow_runs WHERE workflow_id = 'draft'");
    expect((await discard()).status).toBe(200);
  });

  it('fails closed if runtime references cannot be read', async () => {
    await db.exec('DROP TABLE webhook_triggers');
    const log = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    try {
      const response = await discard();
      expect(response.status).toBe(500);
      expect(await response.json()).toEqual({ code: 'DRAFT_DELETE_FAILED' });
      expect(await db.query("SELECT id FROM workflow_specs WHERE workflow_id = 'draft'")).toHaveLength(1);
    } finally { log.mockRestore(); }
  });

  async function configureAutomation() {
    const settings = createAutoAnalysisSettings({ repo: new AppConfigRepository(db), environmentDefault: '' });
    const policy = { enabled: true, autoDraft: true, dailyTime: '09:00' };
    await settings.save('draft', { ...policy, expectedVersion: 0 }, 'editor');
    await settings.save('draft', { ...policy, expectedVersion: 1, notificationRecipients: ['reviewer'], expectedNotificationVersion: 0 }, 'editor');
    await settings.set('flow', true, 'editor');
    return settings;
  }

  it('removes only the discarded workflow from policy discovery and repair notifications', async () => {
    const settings = await configureAutomation();
    expect(await settings.get('draft')).toMatchObject({ enabled: true, notificationRecipients: ['reviewer'] });
    expect((await discard()).status).toBe(200);
    expect((await settings.list()).map(item => item.workflowId)).toEqual(['flow']);
    expect(await settings.get('draft')).toMatchObject({ version: 0, notificationVersion: 0, notificationRecipients: [] });
    expect(await settings.isEnabled('flow')).toBe(true);
  });

  it.each([
    ['a failed draft write', "CREATE TRIGGER reject_delete BEFORE DELETE ON workflow_specs BEGIN SELECT RAISE(ABORT, 'storage failure'); END"],
    ['a mismatched identity', `UPDATE cm_app_config SET config_yaml = '{"workflowId":"other"}' WHERE config_key LIKE 'workflow_repair_notify_%'`],
    ['an ignored settings delete', 'CREATE TRIGGER skip_config BEFORE DELETE ON cm_app_config BEGIN SELECT RAISE(IGNORE); END'],
  ])('rolls back draft, grants and automation settings on %s', async (_reason, change) => {
    await configureAutomation();
    await db.exec(change);
    const before = await db.query('SELECT * FROM cm_app_config ORDER BY id');
    const log = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    try {
      expect((await discard()).status).toBe(500);
      expect(await db.query('SELECT * FROM cm_app_config ORDER BY id')).toEqual(before);
      for (const table of tables) expect(await db.query(`SELECT DISTINCT workflow_id FROM ${table} WHERE workflow_id = 'draft'`)).toEqual([{ workflow_id: 'draft' }]);
    } finally { log.mockRestore(); }
  });

  it('does not bypass the legacy operation fence', async () => {
    await db.exec(`CREATE TABLE clawweb_pack_operations (workflow_id TEXT, phase TEXT, lock_workflow_id TEXT, request_id TEXT);
      INSERT INTO clawweb_pack_operations VALUES ('draft', 'pending', 'draft', 'unresolved')`);
    const response = await discard();
    expect(response.status).toBe(409);
    expect(await response.json()).toEqual({ code: 'LEGACY_PACK_OPERATION_UNRESOLVED' });
    expect(await db.query("SELECT id FROM workflow_specs WHERE workflow_id = 'draft'")).toHaveLength(1);
  });
});
