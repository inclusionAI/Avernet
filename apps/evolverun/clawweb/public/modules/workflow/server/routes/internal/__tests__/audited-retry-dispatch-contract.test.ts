import type { NextFunction, Request, Response } from 'express';
import { expect, it, vi } from 'vitest';
import { createAuditedRetryRouter, type AuditedRetryNodeDelivery } from '../audited-retry.js';

const flowId = 'flow';
const retryId = 'c57f61d4-1478-48d9-ab6e-1f4d1074c433';
const executionId = 'e83ec7bf-fe9e-4e98-ba1a-39d7cfd92c11';
const executionToken = '4a1aa778-f0eb-431c-beed-01cb89d02898';
const path = `/${flowId}/retry-registrations/${retryId}/node-executions/${executionId}/dispatch`;
const body = { type: 'audited-retry.node-dispatch.v2', retry_epoch: 1, execution_token: executionToken, node_execution_id: 9, expected_version: 1 };
const identity = { retryId, retryEpoch: 1, executionId, nodeExecutionId: 9, version: 1 as const };

// Exercise Express route selection and the injected adapter, without a server or the deployment composition root.
function invoke(delivery: AuditedRetryNodeDelivery | undefined, data: unknown, url = path) {
  const router = createAuditedRetryRouter(undefined, undefined, delivery) as ReturnType<typeof createAuditedRetryRouter> & {
    handle(req: Request, res: Response, next: NextFunction): void;
  };
  return new Promise<{ status: number; body: unknown; cache: string }>((resolve, reject) => {
    let status = 200;
    let cache = '';
    const response = {
      status(code: number) { status = code; return this; },
      set(field: string, value: string) { if (field === 'Cache-Control') cache = value; return this; },
      json(payload: unknown) { resolve({ status, body: payload, cache }); return this; },
    };
    router.handle({ url, method: 'PUT', body: data } as Request, response as unknown as Response,
      (error?: unknown) => reject(error ?? new Error('dispatch fell through the router')));
  });
}

it('is unavailable without the explicitly injected node delivery', async () => {
  expect(await invoke(undefined, body)).toEqual({ status: 503, body: { success: false, code: 'audited_retry_unavailable' }, cache: 'no-store' });
});

it('checks path authorization, accepts exactly five body fields, and preserves both receipts', async () => {
  const store = { grant: vi.fn(), registerNode: vi.fn(), authorizeDispatch: vi.fn(), recordUnknownOutcome: vi.fn(), completeNode: vi.fn() };
  const authorize = vi.fn<AuditedRetryNodeDelivery['authorize']>().mockImplementation(async (_req, scope) =>
    scope.flowId === flowId && scope.retryId === retryId ? { engineId: 'verified-engine' } : null);
  const delivery = { store, authorize };
  const badPath = path.replace(retryId, executionId);
  expect(await invoke(delivery, body, badPath)).toMatchObject({ status: 404, body: { code: 'run_not_found' } });
  expect(authorize).toHaveBeenLastCalledWith(expect.anything(), { flowId, retryId: executionId }, 'dispatch_node');
  const malformed = [null, [], { ...body, type: 'audited-retry.node-complete.v2' }, { ...body, flow_id: flowId },
    { ...body, expected_version: '1' }, { ...body, expected_version: 2 }, { ...body, expected_version: null },
    { ...body, node_execution_id: 0 }, { ...body, node_execution_id: 9.5 }, { ...body, node_execution_id: '9' },
    { ...body, node_execution_id: Number.MAX_SAFE_INTEGER + 1 },
    ...Object.keys(body).map(key => Object.fromEntries(Object.entries(body).filter(([k]) => k !== key))),
  ];
  for (const invalid of malformed) {
    expect(await invoke(delivery, invalid)).toEqual({ status: 400, body: { success: false, code: 'invalid_request' }, cache: 'no-store' });
  }
  expect(store.authorizeDispatch).not.toHaveBeenCalled();
  for (const status of ['dispatch_authorized', 'already_authorized'] as const) {
    const receipt = { ...identity, status };
    store.authorizeDispatch.mockResolvedValueOnce(receipt);
    expect(await invoke(delivery, body)).toEqual({ status: 200, body: { success: true, data: receipt }, cache: 'no-store' });
    expect(authorize).toHaveBeenLastCalledWith(expect.anything(), { flowId, retryId }, 'dispatch_node');
    expect(store.authorizeDispatch).toHaveBeenLastCalledWith({ flowId, retryId, retryEpoch: 1, executionId, executionToken,
      engineId: 'verified-engine', nodeExecutionId: 9, expectedVersion: 1 });
  }
  expect(store.grant).not.toHaveBeenCalled();
  expect(store.registerNode).not.toHaveBeenCalled();
  expect(store.completeNode).not.toHaveBeenCalled();
});


it('separates outcome uncertainty from dispatch authorization and requires its own authenticated exact envelope', async () => {
  const receipt = { ...identity, status: 'already_recorded' };
  const store = { grant: vi.fn(), registerNode: vi.fn(), authorizeDispatch: vi.fn(),
    recordUnknownOutcome: vi.fn().mockResolvedValue(receipt), completeNode: vi.fn() };
  const authorize = vi.fn<AuditedRetryNodeDelivery['authorize']>().mockResolvedValue({ engineId: 'verified-engine' });
  const delivery = { store, authorize };
  const unknownUrl = path.replace(/dispatch$/, 'outcome-unknown');
  expect(await invoke(delivery, body, unknownUrl)).toMatchObject({ status: 400, body: { code: 'invalid_request' } });
  expect(store.recordUnknownOutcome).not.toHaveBeenCalled();
  const unknown = { ...body, type: 'audited-retry.node-outcome-unknown.v2' };
  expect(await invoke(delivery, unknown, unknownUrl)).toEqual({ status: 200, body: { success: true, data: receipt }, cache: 'no-store' });
  expect(authorize).toHaveBeenLastCalledWith(expect.anything(), { flowId, retryId }, 'unknown_node_outcome');
  expect(store.recordUnknownOutcome).toHaveBeenLastCalledWith({ flowId, retryId, retryEpoch: 1, executionId, executionToken,
    engineId: 'verified-engine', nodeExecutionId: 9, expectedVersion: 1 });
  expect(store.recordUnknownOutcome).toHaveBeenCalledTimes(1);
  expect(store.authorizeDispatch).not.toHaveBeenCalled();
});
