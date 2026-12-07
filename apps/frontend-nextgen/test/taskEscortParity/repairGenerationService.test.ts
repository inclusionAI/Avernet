import type { RepairGenerationInput } from '@/domain/taskEscortParity/repairTypes';
import { repairGenerationFailure, repairService } from '@/services/taskEscortParity/repairService';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { useLoginRedirectStore } from '@/stores/loginRedirectStore';

const base = '/openapi/v1/harnessflow/api/workflow-repairs';
const userId = 'selected-user';
const input: RepairGenerationInput = {
  workflowId: 'workflow-1',
  itemIds: ['item-2', 'item-1'],
  inputDigest: 'a'.repeat(64),
  instructions: 'Preserve the original order and text.  ',
  requestId: 'exact/id +1',
  includeHistorical: false,
  targetSnapshotKey: '["deployment","workflow-1",7,23]',
  targetConfigDigest: 'd'.repeat(64),
  selection: { 'item-1': 'b'.repeat(64), 'item-2': 'c'.repeat(64) },
};
const receipt = { workflowId: input.workflowId, requestId: input.requestId, taskId: 'task-1', revision: 1 };
const remoteText = 'raw upstream diagnostics';
const baselineFailure = {
  code: 'CAPABILITY_UNAVAILABLE',
  reasonCode: 'BASELINE_READ_FAILED',
  stage: 'baseline',
  outcome: 'not_created',
};
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
let request: jest.SpiedFunction<typeof fetch>;
let signal: AbortSignal;

beforeEach(() => {
  request = jest.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('Unmocked fetch'));
  signal = new AbortController().signal;
  useErrorNotifyStore.getState().reset();
  useLoginRedirectStore.getState().reset();
});
afterEach(() => jest.restoreAllMocks());

it('posts only the agreed payload once under the explicit same-origin identity, requiring the exact request identity', async () => {
  request.mockResolvedValueOnce(json({ ...receipt, revision: 2 }, 202));
  const withExtraFields = { ...input, actorId: 'not-authority', user_id: 'not-identity', automation: {} };
  await expect(repairService.create(withExtraFields, userId, signal)).resolves.toEqual({
    taskId: 'task-1',
    revision: 2,
  });

  expect(request).toHaveBeenCalledTimes(1);
  const [url, init] = request.mock.calls[0];
  expect(url).toBe(`${base}/reviewed-generation`);
  expect(init).toMatchObject({ method: 'POST', credentials: 'include', signal });
  const headers = new Headers(init?.headers);
  expect(headers.get('X-User-Id')).toBe(userId);
  expect(headers.get('Content-Type')).toBe('application/json');
  expect(init?.body).toBe(JSON.stringify(input));
});

it('only reads the exact workflow/request tuple and honors an explicit null', async () => {
  request.mockResolvedValueOnce(json({ revision: receipt })).mockResolvedValueOnce(json({ revision: null }));
  await expect(repairService.lookup(input.workflowId, input.requestId, userId, signal)).resolves.toEqual({
    taskId: 'task-1',
    revision: 1,
  });
  await expect(repairService.lookup(input.workflowId, input.requestId, userId, signal)).resolves.toBeNull();
  expect(request).toHaveBeenCalledTimes(2);
  for (const [url, init] of request.mock.calls) {
    expect(url).toBe(`${base}/requests/lookup?workflowId=workflow-1&requestId=exact%2Fid+%2B1`);
    expect(init).toMatchObject({ method: 'GET', credentials: 'include', signal });
    expect(init?.body).toBeUndefined();
    const headers = new Headers(init?.headers);
    expect(headers.get('X-User-Id')).toBe(userId);
    expect(headers.get('Cache-Control')).toContain('no-store');
  }
});

it.each([
  ['not an envelope', null],
  ['missing revision', {}],
  ['miswrapped error', { revision: null, error: remoteText }],
  ['unwrapped revision', receipt],
  ['different request', { revision: { ...receipt, requestId: 'other-request' } }],
  ['missing request identity', { revision: { ...receipt, requestId: undefined } }],
  ['different workflow', { revision: { ...receipt, workflowId: 'wrong-workflow' } }],
  ['empty task identity', { revision: { ...receipt, taskId: '' } }],
  ['nonpositive revision', { revision: { ...receipt, revision: 0 } }],
])('rejects an exact lookup response with %s', async (_label, body) => {
  request.mockResolvedValueOnce(json(body));
  await expect(repairService.lookup(input.workflowId, input.requestId, userId, signal)).rejects.toThrow('无法核对');
  expect(request).toHaveBeenCalledTimes(1);
});

it.each([
  ['different workflow', { ...receipt, workflowId: 'wrong-workflow' }],
  ['different request', { ...receipt, requestId: 'other-request' }],
  ['missing request identity', { ...receipt, requestId: undefined }],
  ['unsafe task identity', { ...receipt, taskId: '../wrong' }],
  ['nonpositive revision', { ...receipt, revision: 0 }],
  ['string revision', { ...receipt, revision: '1' }],
  ['unsafe integer revision', { ...receipt, revision: Number.MAX_SAFE_INTEGER + 1 }],
])('treats a successful create with %s as uncertain without retrying', async (_label, body) => {
  request.mockResolvedValueOnce(json(body, 202));
  await expect(repairService.create(input, userId, signal)).rejects.toMatchObject({ outcome: 'unknown' });
  expect(request).toHaveBeenCalledTimes(1);
});

it.each([
  [400, { code: 'INVALID_INPUT' }],
  [401, {}],
  [403, { code: 'FORBIDDEN' }],
  [404, { code: 'ITEM_NOT_FOUND' }],
  [409, { code: 'SOURCE_CHANGED' }],
  [409, { code: 'ITEM_BUSY' }],
  [413, { code: 'PAYLOAD_TOO_LARGE' }],
])('classifies a known %s rejection without exposing the raw error', async (status, details) => {
  request.mockResolvedValueOnce(json({ ...details, error: remoteText }, status));
  const failure = await repairService.create(input, userId, signal).catch(repairGenerationFailure);
  expect(failure).toMatchObject({ outcome: 'rejected' });
  expect(JSON.stringify(failure)).not.toContain(remoteText);
  expect(useErrorNotifyStore.getState().queue).toEqual([]);
  expect(request).toHaveBeenCalledTimes(1);
});

it('explains a proven baseline failure without exposing the raw error', async () => {
  request.mockResolvedValueOnce(json({ ...baselineFailure, error: remoteText }, 503));
  await expect(repairService.create(input, userId, signal)).rejects.toMatchObject({
    outcome: 'rejected',
    message: expect.stringContaining('草稿未创建'),
  });
  expect(request).toHaveBeenCalledTimes(1);
});

it.each([
  [404, { code: 'REVISION_NOT_FOUND' }],
  [404, {}],
  [409, { code: 'IDEMPOTENCY_MISMATCH' }],
  [409, { code: 'CONTENT_MISMATCH', reasonCode: 'FROZEN_MATERIAL_INVALID' }],
  [500, baselineFailure],
  [503, { ...baselineFailure, outcome: undefined }],
  [503, { ...baselineFailure, stage: 'dispatch' }],
  [503, { code: 'CAPABILITY_UNAVAILABLE' }],
])('keeps an ambiguous %s outcome unresolved', async (status, details) => {
  request.mockResolvedValueOnce(json({ ...details, error: remoteText }, status));
  const error = await repairService.create(input, userId, signal).catch((cause: unknown) => cause);
  expect(error).toBeInstanceOf(Error);
  expect(error).not.toHaveProperty('data');
  expect(repairGenerationFailure(error)).toEqual({
    message: '生成结果尚未确认，请先核对本次请求。',
    outcome: 'unknown',
  });
  expect(request).toHaveBeenCalledTimes(1);
});

it('leaves network failures and malformed JSON unconfirmed, with no retry or automatic lookup', async () => {
  request
    .mockRejectedValueOnce(new TypeError(remoteText))
    .mockResolvedValueOnce(
      new Response(`invalid ${remoteText}`, { status: 202, headers: { 'Content-Type': 'application/json' } }),
    );
  for (let calls = 1; calls <= 2; calls++) {
    await expect(repairService.create(input, userId, signal)).rejects.toMatchObject({
      message: '生成结果尚未确认，请先核对本次请求。',
      outcome: 'unknown',
    });
    expect(request).toHaveBeenCalledTimes(calls);
  }
});

it('does not treat a failed lookup as absence and never retries it', async () => {
  request.mockResolvedValueOnce(json({ error: remoteText, code: 'INTERNAL_ERROR' }, 503));
  await expect(repairService.lookup(input.workflowId, input.requestId, userId, signal)).rejects.toMatchObject({
    message: '无法核对本次生成请求，请稍后再次核对。',
    outcome: 'unknown',
  });
  expect(request).toHaveBeenCalledTimes(1);
  expect(useErrorNotifyStore.getState().queue).toEqual([]);
});

it('does not send a request when the explicit identity is missing or the signal is already aborted', async () => {
  const stopped = new AbortController();
  stopped.abort();
  await expect(repairService.create(input, ' ', signal)).rejects.toMatchObject({ outcome: 'rejected' });
  await expect(repairService.create(input, userId, stopped.signal)).rejects.toThrow();
  await expect(repairService.lookup(input.workflowId, input.requestId, userId, stopped.signal)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
});

it('retains the optional selection digest from the repair item read', async () => {
  const item = {
    workflowId: input.workflowId,
    itemId: 'item-1',
    groupKey: 'group-1',
    proposalKey: 'proposal-1',
    contentRevision: 1,
    previousItemId: null,
    proposal: null,
    instruction: '',
    sources: [],
    selectionDigest: 'b'.repeat(64),
  };
  request.mockResolvedValueOnce(json(item));
  await expect(repairService.item(input.workflowId, item.itemId, userId, signal)).resolves.toEqual(item);
});

const original = {
  workflowId: input.workflowId,
  itemId: 'item-1',
  groupKey: 'group-1',
  proposalKey: 'proposal-1',
  contentRevision: 1,
  previousItemId: null,
  proposal: null,
  instruction: '',
  sources: [],
  state: 'pending',
  sourceAvailable: true,
  selectionDigest: 'b'.repeat(64),
};
const candidates = (items: unknown[]) => ({
  schemaVersion: 'workflow-repair/v2',
  workflowId: input.workflowId,
  inputDigest: input.inputDigest,
  items,
  tasks: [],
  includeHistorical: false,
  canEdit: true,
  capabilities: { generation: true, diff: false, publication: false, reason: null },
  facets: { nodes: [], failureModes: [] },
  counts: {},
  page: { page: 1, pageSize: 20, total: 1, totalPages: 1 },
  limits: { maxItems: 100, maxRequestBytes: 65536 },
});

it('decodes each original independently without exposing aggregate metadata as selection data', async () => {
  const other = { ...original, itemId: 'item-2', selectionDigest: 'c'.repeat(64) };
  request.mockResolvedValueOnce(
    json(candidates([{ ...original, aggregation: { itemIds: ['item-1', 'item-2'], originals: [original, other] } }])),
  );
  const result = await repairService.candidates(input.workflowId, userId, {}, signal);
  expect(result.items[0].aggregation).toEqual({ originals: [original, other] });
});

it.each([
  ['missing originals', {}],
  ['empty originals', { originals: [] }],
  ['non-array originals', { originals: 'invalid' }],
  ['missing representative', { originals: [{ ...original, itemId: 'item-2' }] }],
  ['cross-workflow original', { originals: [{ ...original, workflowId: 'other' }] }],
  ['invalid availability', { originals: [{ ...original, sourceAvailable: 'true' }] }],
  ['duplicate original', { originals: [original, original] }],
  ['nested aggregation', { originals: [{ ...original, aggregation: { originals: [original] } }] }],
])('fails closed on an aggregation with %s', async (_label, aggregation) => {
  request.mockResolvedValueOnce(json(candidates([{ ...original, aggregation }])));
  await expect(repairService.candidates(input.workflowId, userId, {}, signal)).rejects.toThrow();
});
