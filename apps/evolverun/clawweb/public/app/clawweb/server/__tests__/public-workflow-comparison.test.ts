import { afterEach, expect, it, vi } from 'vitest';
import Database from 'better-sqlite3';
import express from 'express';
import type { Server } from 'node:http';
import { once } from 'node:events';
import { SqliteDatabase, runMigrations, type IDatabase } from '@avernet/clawweb-shared/server/db';
import { AdminUserRepository } from '@avernet/clawweb-shared/server/repositories/admin-user-repository';
import type { ClawWebLifecycle } from '../bootstrap.js';
const state = vi.hoisted(() => ({ db: null as IDatabase | null }));
vi.mock('@avernet/clawweb-shared/server/db', async importOriginal => ({
  ...await importOriginal<typeof import('@avernet/clawweb-shared/server/db')>(),
  initDatabase: async () => ({ db: state.db }), closeDatabase: vi.fn(),
}));
// Isolate unrelated engines, schedulers and AIS; use real workflow routes and DB.
vi.mock('@avernet/clawevolve', async () => {
  const { Router } = await import('express');
  return { createClawevolveModule: () => ({ start: async () => {}, stop: async () => {}, publicRouter: Router(), benchRouter: Router() }) };
});
vi.mock('@avernet/clawinsight', async () => {
  const { Router } = await import('express');
  return { createInsightRuntime: () => ({ service: {} }), createInsightManagementRuntime: () => ({ router: Router() }), createInsightRouter: () => Router(), createSessionRecoveryRouter: () => Router() };
});
vi.mock('../repair-ais-execution.js', () => ({ resolveRepairAisConfiguration: async () => null }));
import { createClawWebBootstrap } from '../public-bootstrap.js';
let lifecycle: ClawWebLifecycle | void;
afterEach(async () => {
  await lifecycle?.stop?.(); lifecycle = undefined;
  if (state.db) await state.db.close(); state.db = null;
  vi.restoreAllMocks(); vi.unstubAllEnvs();
});
async function startPublicWorkflowFixture(options: Parameters<typeof createClawWebBootstrap>[0] = {}) {
  vi.stubEnv('PORT', '0');
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap(options).start({ environment: 'dev', profile: 'public', config: { auth: { admins: ['admin'] } }, configSources: [] });
  if (!server!.listening) await once(server!, 'listening');
  return `http://127.0.0.1:${(server!.address() as { port: number }).port}/api/workflows/wf`;
}

it('serves exact deployment comparison and provenance through the actual public bootstrap with workflow authorization', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  raw.exec(`INSERT INTO workflow_deploy_history (workflow_id, pack_id, deploy_number, version, action, is_active, tag_name, spec_json, gmt_create)
    VALUES ('wf','pack',1,1,'deploy',0,'deploy/wf/#1','{}',1000000000),
      ('wf','pack',2,1,'deploy',1,'deploy/wf/#2','{}',1000100000);
    INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, workflow_deploy_number) VALUES
      ('old','wf','failed',1000000001,1),('new','wf','succeeded',1000100001,2);`);
  const resolveVerifiedWorkflowOverviewPrincipal = vi.fn(async () => ({ actorId: 'verified-only', isAdmin: true }));
  const base = await startPublicWorkflowFixture({ resolveVerifiedWorkflowOverviewPrincipal });
  const query = '/version-comparison?baseline=1&current=2';
  expect((await fetch(base + query)).status).toBe(401);
  expect((await fetch(base + query, { headers: { 'X-User-Id': 'outsider' } })).status).toBe(403);
  const response = await fetch(base + query, { headers: { 'X-User-Id': 'admin' } });
  expect(response.status).toBe(200);
  expect((await response.json()).data).toMatchObject({ status: 'ready', differencePercentagePoints: 100,
    baseline: { deployNumber: 1, terminalRuns: 1 }, current: { deployNumber: 2, terminalRuns: 1 } });
  const history = await fetch(base + '/history', { headers: { 'X-User-Id': 'admin' } });
  expect(history.status).toBe(200);
  expect((await history.json()).history[0]).toMatchObject({ deployNumber: 2, source: { kind: 'unknown' } });
  // Public bootstrap has no snapshot reader. It still serves the historical empty series.
  const snapshots = await fetch(base + '/health-trend');
  expect(snapshots.status).toBe(200);
  expect(await snapshots.json()).toEqual({ data: [] });
  expect(resolveVerifiedWorkflowOverviewPrincipal).not.toHaveBeenCalled();
});

it('denies scoped abnormal-run reads on the public host even with a loopback dev identity or claimed admin', async () => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); state.db = db;
  await runMigrations(db, 'sqlite');
  raw.exec(`INSERT INTO flow_runs (flow_id, workflow_id, status, started_at) VALUES ('private-run','wf','running',1790000000);
    INSERT INTO node_executions (flow_id, workflow_id, node_id, status, started_at)
      VALUES ('private-run','wf','private-node','running',1790000000);`);
  const base = await startPublicWorkflowFixture();
  const listEnabled = vi.spyOn(AdminUserRepository.prototype, 'listEnabled');
  const hasRole = vi.spyOn(AdminUserRepository.prototype, 'hasRole');
  const identities = [
    new Headers(), new Headers({ cookie: 'staff_id=admin', 'X-User-Id': 'admin' }),
    new Headers({ 'X-ClawWeb-Dev-Mode': '1' }),
  ];
  for (const headers of identities) {
    const response = await fetch(base + '/abnormal-runs', { headers });
    expect(response.status).toBe(401);
    expect(response.headers.get('cache-control')).toBe('no-store');
    expect(await response.json()).toEqual({ error: 'Authentication required' });
  }
  expect(listEnabled).not.toHaveBeenCalled();
  expect(hasRole).not.toHaveBeenCalled();
});

it('keeps binding management unavailable to unverified identities without changing the old permission endpoint', async () => {
  const db = new SqliteDatabase(new Database(':memory:')); state.db = db;
  await runMigrations(db, 'sqlite');
  const base = await startPublicWorkflowFixture();
  const headers = { 'X-User-Id': 'admin', 'X-ClawWeb-Binding-Management': '1' };
  const result = await fetch(base + '/binding-management/permissions', { headers });
  expect(result.status).toBe(401);
  expect(result.headers.get('cache-control')).toBe('no-store');
  expect((await fetch(base + '/bot-permissions', { headers })).status).toBe(200);
});

const overviewPaths = [
  '/success-trend', '/health', '/node-stats', '/node-stats/error-breakdown?nodeId=review',
] as const;
const claimedAdmin = { 'X-User-Id': 'admin', cookie: 'staff_id=admin', 'X-ClawWeb-Dev-Mode': '1' };

async function readOverview(base: string, status: number, headers?: Record<string, string>, days: readonly string[] = []) {
  const urls = overviewPaths.map(path => {
    const url = new URL(base + path);
    for (const value of days) url.searchParams.append('days', value);
    return url;
  });
  const responses = await Promise.all(urls.map(url => fetch(url, { headers })));
  expect(responses.map(response => response.status), urls.join(' | ')).toEqual(overviewPaths.map(() => status));
  const [trend, health, stats, errors] = await Promise.all(responses.map(async (response, i) => {
    const path = overviewPaths[i];
    expect(response.headers.get('cache-control')?.split(/,\s*/), path).toContain('no-store');
    const body = await response.json();
    if (status !== 200) {
      expect(body, path).toEqual({ error: expect.any(String) });
      expect(body.error, path).not.toMatch(/timeout|fixture-private|sqlite|no such table|bot_workflow_permissions|flow_runs|node_executions/i);
    }
    return body.data;
  }));
  return { trend, health, stats, errors };
}

async function seedOverview() {
  const raw = new Database(':memory:');
  state.db = new SqliteDatabase(raw);
  await runMigrations(state.db, 'sqlite');
  const run = raw.prepare(`INSERT INTO flow_runs (flow_id, workflow_id, origin_bot_id, status, started_at) VALUES (?, ?, ?, ?, ?)`);
  const node = raw.prepare(`INSERT INTO node_executions
    (flow_id, workflow_id, node_id, status, started_at, completed_at, duration_ms, token_usage_json, error_text)
    VALUES (?, ?, 'review', ?, ?, ?, ?, ?, ?)`);
  // Use UTC noon yesterday so all timestamps stay inside their expected trend buckets even across midnight.
  const day = 86400;
  const start = (Math.floor(Date.now() / (day * 1000)) - 1) * day + day / 2;
  function measurement(id: string, workflow: string, origin: string, at: number, tokens: number, error: string | null) {
    const status = error ? 'failed' : 'succeeded';
    run.run(id, workflow, origin, status, at);
    node.run(id, workflow, status, at, at + 1, tokens * 10, JSON.stringify({ total_tokens: tokens }), error);
  }
  measurement('ok', 'wf', 'bot:reader', start, 10, null);
  measurement('failed', 'wf', 'bot:reader', start + 1, 20, 'Visible timeout');
  run.run('without-node', 'wf', 'bot:reader', 'succeeded', start);
  // Same node ID and error category: a missing scope can distort both counts and the separate sample query.
  measurement('wrong-owner', 'wf', 'bot:another', start + 2, 100, 'Owner-private timeout');
  measurement('wrong-bot', 'wf', 'other:reader', start - day, 200, 'Bot-private timeout');
  measurement('wrong-workflow', 'another-wf', 'bot:reader', start + 3, 400, 'Workflow-private timeout');
  raw.exec(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit)
    VALUES ('bot', 'reader', 'wf', 'dev', 1, 0, 0), (NULL, 'wide-reader', 'wf', 'dev', 1, 0, 0)`);
  const date = (seconds: number) => new Date(seconds * 1000).toISOString().slice(0, 10);
  return { raw, date: date(start), previousDate: date(start - day) };
}

it('requires a verifier for all four live overview reads, including loopback and legacy admin requests', async () => {
  await seedOverview();
  const base = await startPublicWorkflowFixture();
  const identities: Array<Record<string, string> | undefined> = [undefined, { 'X-User-Id': 'reader' }, { cookie: 'staff_id=admin' }, claimedAdmin];
  for (const headers of identities) {
    await readOverview(base, 401, headers);
  }
});

it.each([
  ['null', null], ['blank admin actor', { actorId: ' ', isAdmin: true }], ['wildcard actor', { actorId: '*', isAdmin: true }],
] as const)('rejects %s from the verifier rather than using the legacy admin identity', async (_name, principal) => {
  await seedOverview();
  const base = await startPublicWorkflowFixture({ resolveVerifiedWorkflowOverviewPrincipal: async () => principal });
  await readOverview(base, 401, claimedAdmin);
});

it('rejects a malformed verifier role even for an actor with a real grant', async () => {
  await seedOverview();
  const base = await startPublicWorkflowFixture({
    // @ts-expect-error A runtime host can return a non-boolean role despite the TypeScript contract.
    resolveVerifiedWorkflowOverviewPrincipal: async () => ({ actorId: 'reader', isAdmin: 'true' }),
  });
  await readOverview(base, 401, claimedAdmin);
});

it('uses the verified Bot/Owner pair for every measurement and denies all four reads immediately after revocation', async () => {
  const { raw, date } = await seedOverview();
  let actorId = 'wide-reader';
  const verifier = vi.fn(async (_req: express.Request) => ({ actorId }));
  const base = await startPublicWorkflowFixture({ resolveVerifiedWorkflowOverviewPrincipal: verifier });
  const wide = await readOverview(base, 200, claimedAdmin);
  expect(wide.errors.categories[0].count).toBe(3);
  expect(new Set(verifier.mock.calls.map(([req]) => req.originalUrl))).toEqual(
    new Set(overviewPaths.map(path => new URL(base).pathname + path)),
  );

  // Keep the same host, workflow and client headers. Only the verified identity changes.
  actorId = 'reader';
  const { trend, health, stats, errors } = await readOverview(base, 200, claimedAdmin);
  expect(trend).toEqual([{ date, totalRuns: 3, succeededRuns: 2, failedRuns: 1, successRate: 66.7 }]);
  expect(health).toMatchObject({ successRate: 66.7, nodeFailureRate: 50, totalTokens: 30, p95DurationMs: 200 });
  expect(stats).toMatchObject({ workflowId: 'wf', totalRuns: 2, nodes: [{ nodeId: 'review', totalExecutions: 2,
    succeededCount: 1, failedCount: 1, totalTokens: 30, lastErrorText: 'Visible timeout',
    errorCategories: [{ category: 'Timeout', count: 1, sampleError: 'Visible timeout' }] }] });
  expect(errors).toEqual({ nodeId: 'review', categories: [{ category: 'Timeout', count: 1, samples: ['Visible timeout'] }] });

  await readOverview(new URL('another-wf', base).href, 403, claimedAdmin);
  expect(raw.prepare("DELETE FROM bot_workflow_permissions WHERE bot_id='bot' AND bot_owner_id='reader' AND workflow_id='wf'").run().changes).toBe(1);
  await readOverview(base, 403, claimedAdmin);
});

it.each([
  ['workflow-wide grant', { actorId: 'wide-reader' }], ['trusted admin without a grant', { actorId: 'verified-only', isAdmin: true }],
] as const)('serves the whole requested workflow, but no other workflow, for a %s', async (_name, principal) => {
  const { date, previousDate } = await seedOverview();
  const base = await startPublicWorkflowFixture({ resolveVerifiedWorkflowOverviewPrincipal: async () => principal });
  const { trend, health, stats, errors } = await readOverview(base, 200);
  expect(trend).toEqual([
    { date: previousDate, totalRuns: 1, succeededRuns: 0, failedRuns: 1, successRate: 0 },
    { date, totalRuns: 4, succeededRuns: 2, failedRuns: 2, successRate: 50 },
  ]);
  expect(health).toMatchObject({ successRate: 40, nodeFailureRate: 75, totalTokens: 330, p95DurationMs: 2000 });
  expect(stats).toMatchObject({ workflowId: 'wf', totalRuns: 4, nodes: [{ nodeId: 'review', totalExecutions: 4,
    succeededCount: 1, failedCount: 3, totalTokens: 330, errorCategories: [{ category: 'Timeout', count: 3 }] }] });
  expect(errors).toEqual({ nodeId: 'review', categories: [{ category: 'Timeout', count: 3,
    samples: ['Owner-private timeout', 'Visible timeout', 'Bot-private timeout'] }] });
});

it.each(['verifier', 'permission database', 'analytics database'] as const)('returns a sanitized 503 when the %s fails', async failure => {
  const { raw } = await seedOverview();
  const base = await startPublicWorkflowFixture({ resolveVerifiedWorkflowOverviewPrincipal: async () => {
    if (failure === 'verifier') throw new Error('fixture-private verifier detail');
    return { actorId: 'reader' };
  } });
  // Fail actual SQLite reads after startup; neither authorization nor analytics is mocked.
  if (failure === 'permission database') raw.exec('ALTER TABLE bot_workflow_permissions RENAME TO unavailable_permissions');
  if (failure === 'analytics database') raw.exec('ALTER TABLE flow_runs RENAME TO unavailable_runs');
  await readOverview(base, 503, claimedAdmin);
});

it('windows all four live reads by parent run start, even when its failed node ran yesterday', async () => {
  const { raw, date } = await seedOverview();
  const oldStart = Math.floor(Date.now() / 1000) - 9 * 86400;
  // Move only the authorized failed parent. Its recent node and error sample stay untouched.
  raw.prepare("UPDATE flow_runs SET started_at = ? WHERE flow_id = 'failed'").run(oldStart);
  const base = await startPublicWorkflowFixture({ resolveVerifiedWorkflowOverviewPrincipal: async () => ({ actorId: 'reader' }) });

  const week = await readOverview(base, 200);
  expect(week).toMatchObject({
    trend: [{ date, totalRuns: 2, succeededRuns: 2, failedRuns: 0 }],
    health: { successRate: 100, nodeFailureRate: 0, totalTokens: 10 },
    stats: { totalRuns: 1, nodes: [{ nodeId: 'review', failedCount: 0, lastErrorText: null }] },
    errors: { nodeId: 'review', categories: [] },
  });
  expect(await readOverview(base, 200, undefined, ['7'])).toEqual(week);
  expect(await readOverview(base, 200, undefined, ['10'])).toMatchObject({
    trend: [{ date: new Date(oldStart * 1000).toISOString().slice(0, 10), totalRuns: 1, failedRuns: 1 },
      { date, totalRuns: 2, succeededRuns: 2 }],
    health: { successRate: 66.7, nodeFailureRate: 50, totalTokens: 30 },
    stats: { totalRuns: 2, nodes: [{ nodeId: 'review', failedCount: 1, lastErrorText: 'Visible timeout' }] },
    errors: { nodeId: 'review', categories: [{ category: 'Timeout', count: 1, samples: ['Visible timeout'] }] },
  });
});

it.each([[{ actorId: 'reader' }, 400], [null, 401], [{ actorId: 'ungranted' }, 403]] as const)(
  'checks authorization before invalid or repeated days: principal %j receives %i', async (principal, status) => {
    await seedOverview();
    const base = await startPublicWorkflowFixture({ resolveVerifiedWorkflowOverviewPrincipal: async () => principal });
    for (const days of [[''], ['7x'], ['1.5'], ['0'], ['-1'], ['7', '10'], ['7', '7']]) {
      await readOverview(base, status, claimedAdmin, days);
    }
  },
);

it('rejects invalid days before applying the 900-Bot read limit to an authorized reader', async () => {
  const { raw } = await seedOverview();
  const grant = raw.prepare(`INSERT INTO bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit)
    VALUES (?, 'many-bots-reader', 'wf', 'dev', 1, 0, 0)`);
  raw.transaction(() => {
    for (let i = 1; i <= 901; i++) grant.run(`bot-${i}`);
  })();
  const base = await startPublicWorkflowFixture({ resolveVerifiedWorkflowOverviewPrincipal: async () => ({ actorId: 'many-bots-reader' }) });
  await readOverview(base, 503, undefined, ['7']);
  await readOverview(base, 400, undefined, ['7x']);
});
