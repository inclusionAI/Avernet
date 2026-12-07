// @vitest-environment node
import express from 'express';
import type { Server } from 'node:http';
import { once } from 'node:events';
import { afterEach, expect, it, vi } from 'vitest';
import type { RunViewScope } from '@avernet/clawweb-shared/server/services/run-view-permissions';
import { createRunActionGuard } from '../run-action-guard.js';
import { runActionSecurity, withoutRunActionBodyParsing } from '../run-action-security.js';
import type { RunActionPrincipal } from '../../contracts/run-actions.js';

const origin = 'https://browser.example';
let server: Server;
afterEach(async () => { if (server) await new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }); });
async function fixture(diagnosisAvailable = true) {
  let actor: RunActionPrincipal | null = { actorId: 'owner' };
  let scope: RunViewScope = { bots: [{ botId: 'bot', ownerId: 'owner' }] };
  const readRun = vi.fn(async (id: string) => id === 'selected' ? {
    flow_id: 'selected', workflow_id: 'workflow', origin_bot_id: 'bot:owner', status: 'failed',
  } : id === 'alias' ? { flow_id: 'ALIAS', workflow_id: 'workflow', origin_bot_id: 'bot:owner', status: 'failed' } : null);
  const permissions = { resolveRunViewScope: vi.fn(async () => scope), hasExecutePermission: vi.fn(async () => true), hasEditPermission: vi.fn(async () => true) };
  const canAnalyze = vi.fn(async () => true);
  const recoveryCapabilities = vi.fn(async () => ({ canRetry: true, canRerun: true, retryProtocol: 'new-session-message' as const }));
  const downstream = vi.fn((req, res) => res.json({ actor: req.header('X-Staff-Id'), admin: req.isAdmin, body: req.body, ok: true }));
  const app = express();
  app.use(runActionSecurity([origin]));
  app.use(withoutRunActionBodyParsing(express.json()));
  app.use((req, _res, next) => { req.isAdmin = true; next(); });
  app.use(createRunActionGuard({ principal: async () => actor, readRun, permissions, canAnalyze, diagnosisAvailable,
    recoveryCapabilities, diagnosisScope: id => id === 'diagnosis' ? { flowId: 'selected', actorId: 'owner' } : null }));
  app.use(downstream);
  server = app.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  const call = (path: string, method = 'GET', body?: unknown, headers: Record<string, string> = {}) => fetch(base + path, {
    method, headers: { Origin: origin, 'Content-Type': 'application/json', 'X-Run-Action-CSRF': '1', ...headers },
    ...(body !== undefined && { body: JSON.stringify(body) }),
  });
  return { call, readRun, permissions, canAnalyze, recoveryCapabilities, downstream,
    actor: (value: RunActionPrincipal | null) => { actor = value; }, scope: (value: RunViewScope) => { scope = value; } };
}
it('projects metadata without entering a legacy handler or resolving a sender', async () => {
  const f = await fixture(); const response = await f.call('/api/runs/selected/action-capabilities');
  expect(response.status).toBe(200); expect(response.headers.get('cache-control')).toBe('no-store');
  expect(await response.json()).toEqual({ flowId: 'selected', workflowId: 'workflow', canView: true,
    canAnalyze: true, canAutoHeal: true, canAutoHealRun: false, canDelete: false, canRetry: true, canRerun: true,
    retryProtocol: 'new-session-message', approvalPolicy: 'assigned-only', reasons: { delete: 'ADMIN_REQUIRED', autoHealRun: 'USE_VERIFIED_RERUN' } });
  expect(f.downstream).not.toHaveBeenCalled();
});
it('does not trust display identity/admin and authenticates before reading a JSON body', async () => {
  const f = await fixture(); f.actor(null);
  expect((await f.call('/api/evolve/runs/selected/analyze', 'POST', {}, { 'X-Staff-Id': 'administrator' })).status).toBe(401);
  expect(f.readRun).not.toHaveBeenCalled(); expect(f.downstream).not.toHaveBeenCalled();
});
it('enforces exact Run and owner-qualified Bot scope before any downstream side effect', async () => {
  const f = await fixture();
  for (const id of ['missing', 'selected-other', 'alias']) expect((await f.call(`/api/evolve/runs/${id}/analyze`, 'POST', {})).status).toBe(404);
  f.scope({ bots: [{ botId: 'bot', ownerId: 'different-owner' }] });
  expect((await f.call('/api/evolve/runs/selected/analyze', 'POST', {})).status).toBe(404);
  f.scope({ bots: [{ botId: 'bo', ownerId: '*' }] });
  expect((await f.call('/api/auto-heal/diagnose', 'POST', { flowId: 'selected' })).status).toBe(404);
  expect(f.canAnalyze).not.toHaveBeenCalled(); expect(f.downstream).not.toHaveBeenCalled();
});
it('overwrites every legacy identity candidate with the verified actor', async () => {
  const f = await fixture(); const response = await f.call('/api/evolve/runs/selected/analyze', 'POST', { force: false }, { 'X-Staff-Id': 'victim' });
  expect(response.status).toBe(200); expect(await response.json()).toMatchObject({ actor: 'owner', admin: false });
});
it('protects result and progress reads even when no analysis exists', async () => {
  const f = await fixture(); f.scope('deny');
  for (const route of ['analysis-result', 'analysis-progress']) expect((await f.call(`/api/evolve/runs/selected/${route}`)).status).toBe(404);
  expect(f.downstream).not.toHaveBeenCalled();
});
it('requires edit for diagnosis, binds poll to requester, and rejects provider switches', async () => {
  const f = await fixture(); f.permissions.hasEditPermission.mockResolvedValue(false);
  expect((await f.call('/api/auto-heal/diagnose', 'POST', { flowId: 'selected' })).status).toBe(403);
  f.permissions.hasEditPermission.mockResolvedValue(true);
  expect((await f.call('/api/auto-heal/diagnose', 'POST', { flowId: 'selected', useBaas: false })).status).toBe(400);
  expect((await f.call('/api/auto-heal/diagnoses/unknown')).status).toBe(404);
  f.actor({ actorId: 'another', isAdmin: true });
  expect((await f.call('/api/auto-heal/diagnoses/diagnosis')).status).toBe(404); expect(f.downstream).not.toHaveBeenCalled();
});
it('rejects workflow substitution on auto-heal execution', async () => {
  const f = await fixture(); expect((await f.call('/api/auto-heal/run', 'POST', { workflowId: 'other', sourceFlowId: 'selected' })).status).toBe(403);
  expect(f.downstream).not.toHaveBeenCalled();
});
it('accepts a bodyless JSON DELETE only for the verified administrator', async () => {
  const f = await fixture(); expect((await f.call('/api/runs/selected', 'DELETE')).status).toBe(403);
  f.actor({ actorId: 'admin', isAdmin: true }); expect((await f.call('/api/runs/selected', 'DELETE')).status).toBe(200);
  expect(f.downstream).toHaveBeenCalledOnce();
});
it('rejects missing CSRF and untrusted/missing Origin before authentication or parsing', async () => {
  const f = await fixture();
  for (const headers of [{ 'X-Run-Action-CSRF': '' }, { Origin: 'https://attacker.example' }, { Origin: '' }, { 'Content-Type': 'text/plain' }]) {
    expect((await f.call('/api/evolve/runs/selected/analyze', 'POST', {}, headers)).status).toBe(403);
  }
  expect(f.readRun).not.toHaveBeenCalled(); expect(f.downstream).not.toHaveBeenCalled();
});
it('answers only exact trusted preflights and leaves internal plugin routes untouched', async () => {
  const f = await fixture();
  expect((await f.call('/api/runs/selected', 'OPTIONS', undefined, {
    'Access-Control-Request-Method': 'DELETE', 'Access-Control-Request-Headers': 'content-type,x-run-action-csrf',
  })).status).toBe(204);
  expect((await f.call('/api/runs/selected', 'OPTIONS', undefined, { 'Access-Control-Request-Method': 'PATCH' })).status).toBe(403);
  expect((await f.call('/api/evolve/internal/tasks/task/steps/step/bot-callback', 'POST', {})).status).toBe(200);
  expect(f.readRun).not.toHaveBeenCalled();
});
it('fails closed on permission outages without echoing private errors', async () => {
  const f = await fixture(); f.permissions.resolveRunViewScope.mockRejectedValue(new Error('private-service-error'));
  const response = await f.call('/api/runs/selected/action-capabilities');
  expect(response.status).toBe(503); expect(await response.text()).not.toContain('private-service-error'); expect(f.downstream).not.toHaveBeenCalled();
});

it('accepts native bodyless reset without weakening JSON or principal requirements', async () => {
  const f = await fixture();
  expect((await f.call('/api/evolve/runs/selected/reset-analysis', 'POST')).status).toBe(200);
  expect(f.canAnalyze).toHaveBeenCalledOnce(); expect(f.downstream).toHaveBeenCalledOnce();
});
it('disables diagnosis when its adapter is unmounted, without polling providers', async () => {
  const f = await fixture(false);
  expect(await (await f.call('/api/runs/selected/action-capabilities')).json()).toMatchObject({ canAutoHeal: false, reasons: { autoHeal: 'DIAGNOSIS_UNAVAILABLE' } });
  expect((await f.call('/api/auto-heal/diagnose', 'POST', { flowId: 'selected' })).status).toBe(403);
  expect(f.downstream).not.toHaveBeenCalled();
});
it('verifies eligible-Bot directory actor rather than trusting display headers', async () => {
  const f = await fixture();
  expect(await (await f.call('/api/evolve/runs/eligible-bots?workflowId=workflow')).json()).toMatchObject({ actor: 'owner', admin: false });
  f.actor(null); expect((await f.call('/api/evolve/runs/eligible-bots?workflowId=workflow')).status).toBe(401);
  expect(f.downstream).toHaveBeenCalledOnce();
});
