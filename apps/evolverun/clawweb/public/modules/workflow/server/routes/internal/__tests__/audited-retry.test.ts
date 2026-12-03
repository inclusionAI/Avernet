import express from 'express';
import { generateKeyPairSync, sign } from 'node:crypto';
import { request as httpRequest, type Server } from 'node:http';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { AuditedRetryDelivery, RetryAuditDelivery } from '../audited-retry.js';
import { createAuditedRetryAuthorizer } from '../audited-retry-canary.js';
import { createInternalRunsRouter } from '../runs.js';
import { retryCheckpointFixture, nextRetryState } from '../../../repositories/__tests__/retry-checkpoint.fixture.js';

const retryId = 'c57f61d4-1478-48d9-ab6e-1f4d1074c433';
const claimToken = '0ef08ef8-cf4a-4191-bfc7-18c32a0b468e';
const targetPath = `/runs/flow/retry-registrations/${retryId}/target-attempts`;
const ledgerCalls = () => ({ register: vi.fn(), claim: vi.fn(), admit: vi.fn(), readTargetAttempts: vi.fn() });
const admission = { type: 'audited-retry.admit.v2', retry_id: retryId, claim_token: claimToken,
  previous_epoch: 2, retry_epoch: 3, state_json: JSON.stringify(nextRetryState), definition_digest: 'a'.repeat(64), native_revision: 'r3' };
let fixture: ReturnType<typeof retryCheckpointFixture>;
let server: Server;
beforeEach(() => { fixture = retryCheckpointFixture(); fixture.seed(); });
afterEach(async () => {
  if (server) await new Promise<void>(resolve => { server.closeAllConnections(); server.close(() => resolve()); });
  await fixture.close(); vi.restoreAllMocks();
});
async function listen(delivery?: AuditedRetryDelivery, audit?: RetryAuditDelivery) {
  const app = express(); app.use(express.json());
  app.use('/runs', createInternalRunsRouter(fixture.repo, null, undefined, {}, undefined, delivery, audit));
  server = await new Promise<Server>(resolve => { const s = app.listen(0, '127.0.0.1', () => resolve(s)); });
  return async (method: 'POST' | 'PUT', path: string, body: unknown) => {
    const response = await fetch(`http://127.0.0.1:${(server.address() as { port: number }).port}/runs/flow${path}`,
      { method, headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
    return { status: response.status, body: await response.json() };
  };
}
const url = (path: string) => `http://127.0.0.1:${(server.address() as { port: number }).port}${path}`;

it('keeps the read disabled by default', async () => {
  await listen();
  const response = await fetch(url(targetPath));
  expect(response.status).toBe(503);
  expect(response.headers.get('cache-control')).toBe('no-store');
  expect(await response.json()).toEqual({ success: false, code: 'audited_retry_unavailable' });
});

it('accepts only the exact canary-signed bodyless GET and forwards the signed principal and path IDs', async () => {
  const keys = generateKeyPairSync('ed25519');
  const authorize = createAuditedRetryAuthorizer({ writerFencesReady: true, engineId: 'claim-engine',
    flowIds: ['flow'], publicKeyB64: keys.publicKey.export({ format: 'der', type: 'spki' }).toString('base64') }, '');
  const ledger = ledgerCalls();
  ledger.readTargetAttempts.mockResolvedValue({ retryId, maxAttempt: 17 });
  await listen({ ledger, authorize });
  const proof = (url: string, method = 'GET') => {
    const time = String(Date.now());
    const message = JSON.stringify(['clawweb-audited-retry-v2', time, method, url, '']);
    return { 'x-timestamp': time, 'x-audited-retry-proof': sign(null, Buffer.from(message), keys.privateKey).toString('base64') };
  };
  const wrongFlowPath = targetPath.replace('/runs/flow/', '/runs/other/');
  const wrongRetryPath = targetPath.replace(retryId, claimToken);
  for (const denied of [await fetch(url(targetPath)),
    await fetch(url(targetPath), { headers: proof(targetPath, 'PUT') }),
    await fetch(url(wrongRetryPath), { headers: proof(targetPath) }),
    await fetch(url(wrongFlowPath), { headers: proof(wrongFlowPath) })]) {
    expect(denied.status).toBe(404);
  }
  const queryPath = `${targetPath}?nodeId=other`;
  expect((await fetch(url(queryPath), { headers: proof(queryPath) })).status).toBe(400);
  const bodyStatus = await new Promise<number | undefined>((resolve, reject) => {
    // A content type not parsed by express.json is still a prohibited payload.
    const request = httpRequest(url(targetPath), { method: 'GET', headers: { ...proof(targetPath),
      'content-type': 'text/plain', 'content-length': '1' } }, response => { response.resume(); resolve(response.statusCode); });
    request.on('error', reject);
    request.end('x');
  });
  expect(bodyStatus).toBe(400);
  expect(ledger.readTargetAttempts).not.toHaveBeenCalled();
  const response = await fetch(url(targetPath), { headers: proof(targetPath) });
  expect(response.status).toBe(200);
  expect(response.headers.get('cache-control')).toBe('no-store');
  expect(await response.json()).toEqual({ success: true, data: { retryId, maxAttempt: 17 } });
  expect(ledger.readTargetAttempts).toHaveBeenCalledExactlyOnceWith({ flowId: 'flow', retryId, engineId: 'claim-engine' });

  ledger.readTargetAttempts.mockRejectedValueOnce(new Error('Malformed persisted history'));
  const invalidHistory = await fetch(url(targetPath), { headers: proof(targetPath) });
  expect(invalidHistory.status).toBe(503);
  expect(await invalidHistory.json()).toEqual({ success: false, code: 'retry_persistence_unavailable' });
});

it('is disabled by default, rejects misplaced v2 fields, and preserves the old engine response', async () => {
  const request = await listen();
  expect(await request('PUT', '/retry-resume/v2', admission)).toEqual({ status: 503, body: { success: false, code: 'audited_retry_unavailable' } });
  const legacy = { retry_epoch: 3, state_json: admission.state_json };
  for (const body of [admission, { ...legacy, type: 'audited-retry.future' },
    { ...legacy, type: 'legacy.extension', expected_claim_generation: 0 }, { ...legacy, claim_token: claimToken },
    { ...legacy, retry_id: retryId }, { ...legacy, lease_ms: 60_000 }, { ...legacy, execution_token: producerId }]) {
    expect(await request('PUT', '/retry-resume', body)).toEqual({ status: 400, body: { success: false, code: 'invalid_request' } });
  }
  expect(fixture.row()).toMatchObject({ retry_epoch: 2, status: 'failed' });
  expect(await request('PUT', '/retry-resume', { ...legacy, type: 'legacy.extension' }))
    .toEqual({ status: 200, body: { success: true } });
  expect(fixture.row()).toMatchObject({ retry_epoch: 3, status: 'running' });
});

it('requires authoritative authorization, then preserves the scoped durable v2 receipt', async () => {
  const calls = { ...ledgerCalls(), admit: vi.fn(async () => ({ status: 'already_admitted' as const, retryId, retryEpoch: 3 })) };
  const authorize = vi.fn<AuditedRetryDelivery['authorize']>().mockResolvedValueOnce(null).mockResolvedValue({ engineId: 'bot-a' });
  const request = await listen({ authorize, ledger: calls });
  expect(await request('PUT', '/retry-resume/v2', admission)).toMatchObject({ status: 404 });
  expect(calls.admit).not.toHaveBeenCalled();
  expect(await request('PUT', '/retry-resume/v2', admission)).toEqual({ status: 200, body: { success: true,
    data: { status: 'already_admitted', retryId, retryEpoch: 3 } } });
  expect(calls.admit).toHaveBeenCalledWith({ flowId: 'flow', engineId: 'bot-a', retryId, claimToken, previousEpoch: 2,
    checkpointJson: admission.state_json, definitionDigest: admission.definition_digest, nativeRevision: 'r3' });
  expect(await request('PUT', '/retry-resume/v2', { ...admission, retry_epoch: 4 })).toMatchObject({ status: 400 });
  expect(calls.admit).toHaveBeenCalledTimes(1);
});


it('requires a bounded expected generation and returns scoped claim and register receipts', async () => {
  const registerReceipt = { status: 'received' as const, retryId, retryEpoch: null, claimGeneration: 0 };
  const claimReceipt = { retryId, claimGeneration: 1, leaseExpiresAtMs: 123_456 };
  const calls = { ...ledgerCalls(), register: vi.fn().mockResolvedValue(registerReceipt), claim: vi.fn().mockResolvedValue(claimReceipt) };
  const request = await listen({ authorize: vi.fn().mockResolvedValue({ engineId: 'bot-a' }), ledger: calls });
  expect(await request('POST', '/retry-registrations', { type: 'audited-retry.register.v2', retry_id: retryId, node_id: 'task', reason: null }))
    .toEqual({ status: 200, body: { success: true, data: registerReceipt } });
  const path = `/retry-registrations/${retryId}/claim`;
  const claim = { type: 'audited-retry.claim.v2', claim_token: claimToken, lease_ms: 60_000 };
  for (const invalid of [undefined, null, -1, 1.5, '0', 2_147_483_647]) {
    expect(await request('PUT', path, { ...claim, expected_claim_generation: invalid }))
      .toEqual({ status: 400, body: { success: false, code: 'invalid_request' } });
  }
  expect(calls.claim).not.toHaveBeenCalled();
  expect(await request('PUT', path, { ...claim, expected_claim_generation: 0 }))
    .toEqual({ status: 200, body: { success: true, data: claimReceipt } });
  expect(calls.claim).toHaveBeenCalledWith({ flowId: 'flow', retryId, engineId: 'bot-a', claimToken, leaseMs: 60_000, expectedClaimGeneration: 0 });
  const maxReceipt = { ...claimReceipt, claimGeneration: 2_147_483_647 };
  calls.claim.mockResolvedValueOnce(maxReceipt);
  expect(await request('PUT', path, { ...claim, expected_claim_generation: 2_147_483_646 }))
    .toEqual({ status: 200, body: { success: true, data: maxReceipt } });
  expect(calls.claim).toHaveBeenLastCalledWith({ flowId: 'flow', retryId, engineId: 'bot-a', claimToken, leaseMs: 60_000,
    expectedClaimGeneration: 2_147_483_646 });
});

const producerId = 'db7cb84a-72a4-41cc-924e-aae80f1b2314';
const producerPath = `/retry-registrations/${retryId}/audit-producers/${producerId}`;
const producerEnvelope = { type: 'audited-retry.audit-producer.v2' };

it('keeps audit upload separately disabled even when the admission test adapter is supplied', async () => {
  const authorize = vi.fn().mockResolvedValue({ engineId: 'bot-a' });
  const request = await listen({ authorize, ledger: ledgerCalls() });
  expect(await request('PUT', producerPath, producerEnvelope))
    .toEqual({ status: 503, body: { success: false, code: 'audited_retry_unavailable' } });
  expect(await request('POST', `${producerPath}/events`, { type: 'audited-retry.audit-event.v2', event: {} }))
    .toEqual({ status: 503, body: { success: false, code: 'audited_retry_unavailable' } });
  expect(authorize).not.toHaveBeenCalled();
});

it('uses separately authorized retry and producer scope for the audit routes', async () => {
  const fixtureReceipt = { producerId, durableThrough: 0 };
  const register = vi.fn().mockResolvedValue(fixtureReceipt);
  const ingest = vi.fn();
  const authorize = vi.fn<RetryAuditDelivery['authorize']>()
    .mockResolvedValueOnce(null).mockResolvedValue({ engineId: 'authenticated-engine' });
  const request = await listen(undefined, { authorize, store: { register, ingest } });
  expect(await request('PUT', '/retry-resume/v2', admission)).toMatchObject({ status: 503 });
  expect(await request('PUT', producerPath, producerEnvelope)).toEqual({ status: 404, body: { success: false, code: 'run_not_found' } });
  expect(register).not.toHaveBeenCalled();
  expect(await request('PUT', producerPath, { ...producerEnvelope, engineId: 'forged' })).toMatchObject({ status: 400 });
  expect(register).not.toHaveBeenCalled();
  expect(await request('PUT', producerPath, producerEnvelope)).toEqual({ status: 200, body: { success: true, data: fixtureReceipt } });
  const scope = { flowId: 'flow', retryId, producerId };
  expect(authorize).toHaveBeenLastCalledWith(expect.anything(), scope, 'register');
  expect(register).toHaveBeenCalledWith({ ...scope, engineId: 'authenticated-engine' });
  expect(await request('POST', `${producerPath}/events`, { type: 'audited-retry.audit-event.v2', event: {}, engineId: 'forged' }))
    .toMatchObject({ status: 400 });
  expect(ingest).not.toHaveBeenCalled();
});
