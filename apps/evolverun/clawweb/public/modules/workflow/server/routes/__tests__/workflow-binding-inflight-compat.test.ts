// @vitest-environment node
import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import Database from 'better-sqlite3';
import express from 'express';
import { expect, it, vi } from 'vitest';
import { SqliteDatabase, runMigrations } from '@avernet/clawweb-shared/server/db';
import * as migrations from '@avernet/clawweb-shared/server/db/migrations-registry';
import { BotWorkflowPermissionRepository } from '@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository';
import { WorkflowSnapshotRepository, workflowConfigurationDigest } from '@avernet/clawweb-shared/server/services/workflow-snapshot';
import { FlowRunRepository } from '../../repositories/flow-run-repository.js';
import { WorkflowDeployHistoryRepository } from '../../repositories/workflow-deploy-history-repository.js';
import { createInternalRunsRouter } from '../internal/runs.js';
import { createWorkflowBindingManagementRouter } from '../workflow-bot-permission-version-config.js';

vi.mock('../internal-logger.js', async importOriginal => ({
  ...await importOriginal<typeof import('../internal-logger.js')>(), apiLog: vi.fn(), apiLogBody: vi.fn(),
}));

async function installLegacySchema(db: SqliteDatabase) {
  // Bootstrap with the pre-binding catalog. Restore it before registration and the actual upgrade.
  const legacy = migrations.collectMigrations().filter(migration => migration.version < 171);
  const registry = vi.spyOn(migrations, 'collectMigrations').mockReturnValue(legacy);
  try { await runMigrations(db, 'sqlite'); } finally { registry.mockRestore(); }
  expect(await db.query('SELECT version FROM schema_version WHERE version = 171')).toEqual([]);
  expect(await db.query(`SELECT name FROM pragma_table_info('bot_workflow_permissions')
    WHERE name IN ('binding_enabled', 'version_mode', 'primary_release_id', 'binding_revision')`)).toEqual([]);
}

it('completes the original in-flight run after v171 and a different release lock (ClawWeb + SQLite)', async ({ onTestFinished }) => {
  const db = new SqliteDatabase(new Database(':memory:'));
  onTestFinished(() => db.close());
  await installLegacySchema(db);

  const workflowId = 'invoice-review';
  const oldSpec = { id: workflowId, title: 'Invoice review', version: '2', nodes: [
    { id: 'review', title: 'Review', executor: { type: 'shell', command: 'echo approved' } },
  ] };
  const otherSpec = { ...oldSpec, version: '1', nodes: [
    { id: 'review', title: 'Manual review', executor: { type: 'shell', command: 'echo pending' } },
  ] };
  await db.exec(`INSERT INTO workflow_deploy_history
    (id, pack_id, workflow_id, version, deploy_number, spec_json, action, is_active) VALUES
    (101, 'pack', ?, 1, 3, ?, 'deploy', 0), (102, 'pack', ?, 2, 5, ?, 'deploy', 1)`,
    [workflowId, JSON.stringify(otherSpec), workflowId, JSON.stringify(oldSpec)]);
  await db.exec(`INSERT INTO bot_workflow_permissions (id, workflow_id, bot_id, bot_owner_id, can_view, can_execute, can_edit)
    VALUES (42, ?, 'bot-a', 'owner-a', 1, 1, 1)`, [workflowId]);

  const app = express();
  app.use(express.json());
  app.use('/api/internal/runs', createInternalRunsRouter(new FlowRunRepository(db)));
  const server = app.listen(0, '127.0.0.1');
  onTestFinished(() => new Promise<void>((resolve, reject) => server.close(err => err ? reject(err) : resolve())));
  await once(server, 'listening');
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const send = (method: 'POST' | 'PUT', path: string, body: unknown) => fetch(base + path, {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });

  const run = {
    flow_id: 'inflight-run', workflow_id: workflowId, workflow_version: 2, workflow_deploy_number: 5,
    origin_bot_id: 'bot-a', user_id: 'owner-a', identity_key: 'bot-a:owner-a', started_at: 100, node_count: 1,
    state_json: JSON.stringify({ workflowId, nodeStates: {}, workflowSnapshot: oldSpec }),
  };
  const registered = await send('POST', '/api/internal/runs', { ...run, status: 'running' });
  expect(registered.status).toBe(201);
  const storedRuns = () => db.query<{ id: number; workflow_snapshot_json: string }>('SELECT * FROM flow_runs');
  const before = await storedRuns();
  expect(before).toEqual([expect.objectContaining({ ...run, status: 'running', completed_at: null, id: expect.any(Number) })]);
  const original = before[0];
  const selected = JSON.parse(original.workflow_snapshot_json);
  expect(selected).toEqual({ status: 'resolved', snapshot: {
    kind: 'deployment', workflowId, workflowVersion: 2, deployNumber: 5, configDigest: workflowConfigurationDigest(oldSpec),
  } });

  await runMigrations(db, 'sqlite');
  expect(await db.query('SELECT version FROM schema_version WHERE version = 171')).toEqual([{ version: 171 }]);
  app.use('/api/workflows', createWorkflowBindingManagementRouter(
    new BotWorkflowPermissionRepository(db), new WorkflowDeployHistoryRepository(db),
    async () => ({ actorId: 'owner-a', isAdmin: false }),
  ));
  const locked = await send('PUT', `/api/workflows/${workflowId}/binding-management/permissions/42/version-config`, {
    bindingEnabled: 1, versionMode: 'lock', primaryReleaseId: '101', expectedRevision: null,
  });
  expect(locked.status).toBe(200);
  expect(await locked.json()).toMatchObject({ permissionId: 42, botId: 'bot-a', botOwnerId: 'owner-a',
    bindingEnabled: 1, versionMode: 'lock', primaryReleaseId: '101', bindingRevision: '1' });
  expect(await db.query(`SELECT h.version, h.deploy_number FROM bot_workflow_permissions p
    JOIN workflow_deploy_history h ON h.id = p.primary_release_id AND h.workflow_id = p.workflow_id
    WHERE p.id = 42 AND p.version_mode = 'lock'`)).toEqual([{ version: 1, deploy_number: 3 }]);
  expect(await storedRuns()).toEqual(before);

  // Legacy callers omit retry_epoch and binding fields. A redelivery may update gmt_modified;
  // it must still target the one original row, not register another run or replace its snapshot.
  const completion = {
    status: 'succeeded', completed_at: 200, succeeded_count: 1, failed_count: 0,
    result_json: JSON.stringify({ nodeId: 'review', output: 'approved' }),
  };
  for (let delivery = 0; delivery < 2; delivery++) {
    const completed = await send('PUT', `/api/internal/runs/${run.flow_id}/completion`, completion);
    const response = await completed.text();
    expect(completed.status, response).toBe(200);
    expect(JSON.parse(response)).toEqual({ success: true, data: true });
    expect(await storedRuns()).toEqual([expect.objectContaining({
      ...run, ...completion, id: original.id, workflow_snapshot_json: original.workflow_snapshot_json,
    })]);
  }
  const snapshot = await new WorkflowSnapshotRepository(db).read(selected.snapshot);
  expect(snapshot.workflowSpec).toEqual(oldSpec);
});
