import { afterEach, expect, it, vi } from 'vitest';
import Database from 'better-sqlite3';
import express from 'express';
import type { Server } from 'node:http';
import { once } from 'node:events';
import { SqliteDatabase, runMigrations, type IDatabase } from '@avernet/clawweb-shared/server/db';
import { GuardianRsiRepository } from '@avernet/workflow/server/repositories/guardian-rsi-repository';
import type { GuardianRepairEpisode } from '@avernet/workflow/server/contracts/guardian-rsi';
import type { ClawWebLifecycle } from '../bootstrap.js';

const state = vi.hoisted(() => ({ db: null as IDatabase | null }));
vi.mock('@avernet/clawweb-shared/server/db', async importOriginal => ({
  ...await importOriginal<typeof import('@avernet/clawweb-shared/server/db')>(),
  initDatabase: async () => ({ db: state.db }),
  closeDatabase: vi.fn(),
}));
vi.mock('@avernet/clawevolve', async () => {
  const { Router } = await import('express');
  return { createClawevolveModule: () => ({ start: async () => {}, stop: async () => {}, publicRouter: Router(), benchRouter: Router() }) };
});
vi.mock('@avernet/clawinsight', async () => {
  const { Router } = await import('express');
  return {
    createInsightRuntime: () => ({ service: {} }),
    createInsightManagementRuntime: () => ({ router: Router() }),
    createInsightRouter: () => Router(),
    createSessionRecoveryRouter: () => Router(),
  };
});
vi.mock('../repair-ais-execution.js', () => ({ resolveRepairAisConfiguration: async () => null }));

import { createClawWebBootstrap } from '../public-bootstrap.js';

let lifecycle: ClawWebLifecycle | void;

function episode(): GuardianRepairEpisode {
  return {
    episodeId: 'bootstrap-episode', phase: 'settled', resolution: 'rescued', flowId: 'flow-1', workflowId: 'wf',
    runId: 'run-1', nodeId: 'node-1', executorType: 'http', attempt: 1, maxAttempts: 1,
    failureSignature: 'timeout:v1', observedFailureMode: 'timeout', proposedFailureReason: null, action: 'retry',
    lessonIdHit: null, analysisStatus: 'succeeded', applied: true, succeeded: true, analysisLatencyMs: 12,
    createdAt: 1_700_000_000_000, source: 'clawmind-guardian', scope: 'attempt', evidence: {
      experimentArm: 'candidate', artifactRefs: ['sha256:bootstrap'],
    },
  };
}

async function startPublicHost(): Promise<string> {
  vi.stubEnv('PORT', '0');
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap().start({
    environment: 'dev', profile: 'public', config: { auth: { admins: ['admin'] } }, configSources: [],
  });
  if (!server!.listening) await once(server!, 'listening');
  return `http://127.0.0.1:${(server!.address() as { port: number }).port}`;
}

afterEach(async () => {
  await lifecycle?.stop?.(); lifecycle = undefined;
  if (state.db) await state.db.close();
  state.db = null;
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

it('uses the real public bootstrap for scoped and global Guardian RSI evidence authorization', async () => {
  const raw = new Database(':memory:');
  state.db = new SqliteDatabase(raw);
  await runMigrations(state.db, 'sqlite');
  raw.exec(`INSERT INTO bot_workflow_permissions
    (bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit)
    VALUES (NULL, 'viewer', 'wf', 'dev', 1, 0, 0)`);
  await new GuardianRsiRepository(state.db).recordRepairEpisode(episode());

  const base = await startPublicHost();
  const scoped = await fetch(`${base}/api/workflows/wf/guardian-rsi/experiments`, {
    headers: { 'X-User-Id': 'viewer' },
  });
  expect(scoped.status).toBe(200);
  expect((await scoped.json()).experiment).toMatchObject({ scope: { workflowId: 'wf' }, overall: { sampleSize: 1 } });

  const manifest = await fetch(`${base}/api/workflows/wf/guardian-rsi/experiments/export?format=manifest`, {
    headers: { 'X-User-Id': 'viewer' },
  });
  expect(manifest.status).toBe(200);
  expect((await manifest.json()).artifacts).toEqual([{ ref: 'sha256:bootstrap', kind: 'artifact-ref' }]);

  expect((await fetch(`${base}/api/workflows/wf/guardian-rsi/experiments`, {
    headers: { 'X-User-Id': 'outsider' },
  })).status).toBe(403);
  expect((await fetch(`${base}/api/workflows/guardian-rsi/experiments`)).status).toBe(400);
  expect((await fetch(`${base}/api/workflows/guardian-rsi/experiments?scope=all`, {
    headers: { 'X-User-Id': 'viewer' },
  })).status).toBe(403);

  const global = await fetch(`${base}/api/workflows/guardian-rsi/experiments?scope=all`, {
    headers: { 'X-User-Id': 'admin' },
  });
  expect(global.status).toBe(200);
  expect((await global.json()).experiment.scope).toEqual({ workflowId: null, fromMs: null, toMs: null });
});
