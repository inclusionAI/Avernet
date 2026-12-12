import type { Server } from 'node:http';
import express from 'express';
import { afterAll, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { RunRecoveryHttpOptions } from '../../routes/run-baas-routes.js';
import type { FlowRunRepository } from '../../repositories/flow-run-repository.js';
import type { NodeExecutionRepository } from '../../repositories/node-execution-repository.js';
import { createRunReadRouter } from '../run-read-http.js';

const run = { flow_id: 'run', workflow_id: 'wf', origin_bot_id: 'bot:owner', status: 'failed',
  state_json: null, origin_session_key: 'old-session-key' };
const inspect = vi.fn<NonNullable<RunRecoveryHttpOptions['actions']['inspectRetrySource']>>();
const supportsOwner = vi.fn<() => boolean>();
const principal = vi.fn<RunRecoveryHttpOptions['principal']>();
const actions = { inspectRetrySource: inspect, getSource: vi.fn(), prepare: vi.fn(), dispatch: vi.fn() };
let server: Server;
let base: string;

beforeAll(async () => {
  const app = express();
  const runs = { findFullByFlowId: async () => run } as FlowRunRepository;
  const nodes = { findLatestByFlowId: async () => [] } as unknown as NodeExecutionRepository;
  const mount = (recovery?: RunRecoveryHttpOptions) => createRunReadRouter(runs, nodes, null, null, null, null, null, false, recovery);
  app.use('/public', mount());
  app.use('/legacy', mount({ principal, actions }));
  app.use('/opted', mount({ principal, actions: { ...actions, retryInNewSession: true }, retryByRun: { enqueue: vi.fn(), supportsOwner } }));
  await new Promise<void>(resolve => { server = app.listen(0, '127.0.0.1', resolve); });
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});
afterAll(async () => { await new Promise<void>((resolve, reject) => server.close(err => err ? reject(err) : resolve())); });
beforeEach(() => {
  vi.resetAllMocks();
  principal.mockResolvedValue({ actorId: 'operator', isAdmin: true });
  supportsOwner.mockReturnValue(false);
});
const detail = async (mount: string) => {
  const res = await fetch(`${base}/${mount}/run`);
  expect(res.status).toBe(200);
  return res.json();
};

it('gives the owner mailbox precedence without inspecting chat source or dispatching', async () => {
  supportsOwner.mockReturnValue(true);
  expect(await detail('opted')).toMatchObject({ retryDelivery: 'run-id-mailbox' });
  expect(inspect).not.toHaveBeenCalled();
  expect(actions.dispatch).not.toHaveBeenCalled();
});

it('reports fresh delivery even with a source blocker and does not offer legacy intervention retry', async () => {
  inspect.mockResolvedValue('invalid_original_route');
  expect(await detail('opted')).toMatchObject({ retryDelivery: 'new-session-message', retrySourceBlocker: 'invalid_original_route', availableInterventions: ['skip', 'revise'] });
  inspect.mockRejectedValueOnce(new Error('source unavailable'));
  expect(await detail('opted')).toMatchObject({ retryDelivery: 'new-session-message', retrySourceBlocker: 'source_check_unavailable' });
  expect(actions.prepare).not.toHaveBeenCalled();
  expect(actions.dispatch).not.toHaveBeenCalled();
});

it('does not advertise opt-in delivery for legacy/public hosts or an unverified viewer', async () => {
  inspect.mockResolvedValue('unverified_launch');
  const legacy = await detail('legacy');
  expect(legacy).toMatchObject({ retrySourceBlocker: 'unverified_launch', availableInterventions: ['retry', 'skip', 'revise'] });
  expect(legacy).not.toHaveProperty('retryDelivery');
  for (const mount of ['public', 'opted']) {
    principal.mockResolvedValue(null);
    const body = await detail(mount);
    expect(body).not.toHaveProperty('retryDelivery');
    expect(body).not.toHaveProperty('retrySourceBlocker');
  }
  expect(inspect).toHaveBeenCalledTimes(1);
});
