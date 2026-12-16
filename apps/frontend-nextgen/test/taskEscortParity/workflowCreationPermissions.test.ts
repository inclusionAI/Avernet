import { backendRequest } from '@/services/backendApi/httpClient';
import { workflowCreationPermissionService as service } from '@/services/taskEscortParity/workflowCreationPermissionService';
import { useIdentityStore } from '@/stores/identityStore';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
// Backend ESM imports use .js specifiers; resolve this one to its real TypeScript
// implementation without changing the frontend Jest config or replacing auth behavior.
jest.mock('../../../evolverun/clawweb/public/shared/server/middleware/admin-auth.js', () =>
  jest.requireActual('../../../evolverun/clawweb/public/shared/server/middleware/admin-auth'), { virtual: true });
const request = jest.mocked(backendRequest);
const workflowId = 'workflow/流程 #?%';
const target = { botOwnerId: 'employee-A.42', botId: 'bot/当前 #?%' };
const requester = 'original/user+42';
const path = '/openapi/v1/harnessflow/api/workflows/workflow%2F%E6%B5%81%E7%A8%8B%20%23%3F%25/bot-permissions';
const row = { ...target, canView: 1, canExecute: 1, canEdit: 1 };
const upstreamBody = 'test-only upstream response text';
let cancellation: AbortController;

function grant(
  id: string = workflowId,
  recipient: { botOwnerId: string; botId: string } = target,
  userId: string = requester,
): Promise<void> {
  return service.grant(id, recipient, userId, cancellation.signal);
}
function expectSafe(error: unknown): asserts error is Error {
  expect(error).toBeInstanceOf(Error);
  const failure = error as Error;
  expect(`${failure.message}\n${failure.stack}\n${JSON.stringify(failure)}`).not.toContain(upstreamBody);
  for (const key of ['data', 'response', 'cause', 'apiPath', 'loginUrl', 'toastKey', 'alreadyHandled', 'silent']) {
    expect(failure).not.toHaveProperty(key);
  }
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  cancellation = new AbortController();
  request.mockReset();
  request.mockResolvedValueOnce({ ok: true }).mockResolvedValueOnce([row]);
});

it('PUTs then GETs the encoded same-origin path with the original caller, numeric flags and identical signal', async () => {
  await expect(grant()).resolves.toBeUndefined();
  const options = {
    injectUserId: false,
    retryOnTransient: false,
    suppressErrorNotification: true,
    signal: cancellation.signal,
  };
  expect(request.mock.calls).toEqual([
    [path, {
      ...options, method: 'PUT', data: row,
      headers: { 'X-User-Id': requester, 'Content-Type': 'application/json', 'X-Workflow-Management-CSRF': '1' },
    }],
    [path, { ...options, method: 'GET', headers: { 'X-User-Id': requester } }],
  ]);
});

it('sends neither explicit nor automatically injected identity queries on the grant and its readback', async () => {
  const id = 'wf-grant-42';
  const recipient = { botOwnerId: 'owner-42', botId: 'bot-42' };
  const expectedPath = `/openapi/v1/harnessflow/api/workflows/${id}/bot-permissions`;
  const client = jest.requireActual<typeof import('@/services/backendApi/httpClient')>('@/services/backendApi/httpClient');
  request.mockReset().mockImplementation(client.backendRequest);
  useIdentityStore.getState().setCurrentIdentityId('other-active-user');
  const fetch = jest.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json({ ok: true }))
    .mockResolvedValueOnce(Response.json([{ ...recipient, canView: 1, canExecute: 1, canEdit: 1 }]));
  try {
    await expect(grant(id, recipient, 'requester-42')).resolves.toBeUndefined();
    expect(fetch.mock.calls.map(([url, init]) => [init?.method, url])).toEqual([
      ['PUT', expectedPath],
      ['GET', expectedPath],
    ]);
  } finally {
    fetch.mockRestore();
    useIdentityStore.getState().reset();
  }
});

it('binds both requests to the real backend actor resolver, never the edited employee or fallback cookie', async () => {
  const { resolveWorkflowActorId } = jest.requireActual<{
    resolveWorkflowActorId: (request: object) => string | null;
  }>('../../../evolverun/clawweb/public/shared/server/services/workflow-access');
  const editedTarget = { ...target, botOwnerId: 'edited-employee' };
  request.mockReset().mockResolvedValueOnce({ ok: true }).mockResolvedValueOnce([{ ...row, ...editedTarget }]);
  await expect(grant(workflowId, editedTarget)).resolves.toBeUndefined();
  for (const [, options] of request.mock.calls) {
    const headers = Object.fromEntries(Object.entries(options?.headers ?? {}).map(([key, value]) => [key.toLowerCase(), value]));
    const header = (name: string) => headers[name.toLowerCase()];
    const backendRequest = {
      header, get: header, headers, cookies: { staff_id: 'cookie-actor' },
      query: options?.params ?? {}, body: options?.data,
    };
    expect(resolveWorkflowActorId(backendRequest)).toBe(requester);
    expect(resolveWorkflowActorId(backendRequest)).not.toBe(editedTarget.botOwnerId);
    // The grant target is not an actor credential.
    expect(resolveWorkflowActorId({
      ...backendRequest, header: () => undefined, get: () => undefined, headers: {}, cookies: {},
    })).toBeNull();
  }
});

it('trims the form target without mutating it or replacing the caller', async () => {
  const form = { botOwnerId: '  employee-A.42\u3000', botId: '\u00a0bot/当前 #?%  ' };
  const original = { ...form };
  await expect(grant(workflowId, form)).resolves.toBeUndefined();
  expect(request.mock.calls[0][1]?.data).toEqual(row);
  expect(request.mock.calls[0][1]?.headers).toEqual({
    'X-User-Id': requester, 'Content-Type': 'application/json', 'X-Workflow-Management-CSRF': '1',
  });
  expect(request.mock.calls[1][1]?.headers).toEqual({ 'X-User-Id': requester });
  expect(form).toEqual(original);
});

it('keeps the normalized target snapshot even if the caller changes its form during the write', async () => {
  const write = deferred<unknown>();
  const form = { ...target };
  request.mockReset().mockReturnValueOnce(write.promise).mockResolvedValueOnce([row]);
  const pending = grant(workflowId, form);
  form.botOwnerId = 'different-owner';
  form.botId = 'different-bot';
  write.resolve({ ok: true });
  await expect(pending).resolves.toBeUndefined();
  expect(request.mock.calls[0][1]?.data).toEqual(row);
});

it.each(['.', '..'])(
  'rejects workflow path segment %p before IO rather than allowing URL dot normalization',
  async (id) => {
    await expect(grant(id)).rejects.toThrow(/工作流 ID.*无效/);
    expect(request).not.toHaveBeenCalled();
  },
);

it('waits for a positive write acknowledgement before starting readback, and waits for readback before resolving', async () => {
  const write = deferred<unknown>(),
    read = deferred<unknown>();
  request.mockReset().mockReturnValueOnce(write.promise).mockReturnValueOnce(read.promise);
  const completed = jest.fn();
  const pending = grant().then(completed);
  expect(request).toHaveBeenCalledTimes(1);
  expect(completed).not.toHaveBeenCalled();
  write.resolve({ ok: true });
  await Promise.resolve();
  expect(request).toHaveBeenCalledTimes(2);
  expect(completed).not.toHaveBeenCalled();
  read.resolve([row]);
  await pending;
  expect(completed).toHaveBeenCalledTimes(1);
});

it.each([
  null,
  undefined,
  false,
  true,
  'ok',
  [],
  [{ ok: true }],
  {},
  { ok: false },
  { ok: 1 },
  { ok: 'true' },
  { data: { ok: true } },
  { error: upstreamBody },
  { ok: true, error: upstreamBody },
])('rejects malformed/negative write acknowledgement %p without GET or leaked response text', async (receipt) => {
  request.mockReset().mockResolvedValueOnce(receipt);
  const error = await grant().catch((failure: unknown) => failure);
  expectSafe(error);
  expect(error.message).toMatch(/工作流已创建.*授权未完成.*重试/);
  expect(request).toHaveBeenCalledTimes(1);
});

it.each([
  null,
  undefined,
  false,
  'permissions',
  {},
  { ok: true },
  { data: [row] },
  { error: upstreamBody },
  [],
  [null, 'bad', 1, []],
  [{ ...row, botOwnerId: 'someone-else' }],
  [{ ...row, botId: 'another-bot' }],
  [{ ...row, botOwnerId: 'EMPLOYEE-A.42' }],
  [{ ...row, botId: ` ${target.botId}` }],
  [{ ...row, botId: null }],
  [{ ...row, botId: '' }],
  [{ ...row, botId: '*' }],
  [{ ...row, botOwnerId: '*' }],
  [{ ...row, botOwnerId: requester }],
  [{ botOwnerId: target.botOwnerId, canView: 1, canExecute: 1, canEdit: 1 }],
  [
    { ...row, botOwnerId: 'someone-else' },
    { ...row, botId: 'another-bot' },
  ],
])('rejects missing, owner-only, wildcard, malformed or different-target readback %p', async (permissions) => {
  request.mockReset().mockResolvedValueOnce({ ok: true }).mockResolvedValueOnce(permissions);
  const error = await grant().catch((failure: unknown) => failure);
  expectSafe(error);
  expect(error.message).toMatch(/工作流已创建.*授权未完成.*重试/);
  expect(request).toHaveBeenCalledTimes(2);
});

it.each(['canView', 'canExecute', 'canEdit'] as const)(
  'requires numeric 1 in %s, not coercion or a missing flag',
  async (flag) => {
    for (const value of [0, false, true, '1', null, undefined, 2, -1, NaN]) {
      request
        .mockReset()
        .mockResolvedValueOnce({ ok: true })
        .mockResolvedValueOnce([{ ...row, [flag]: value }]);
      await expect(grant()).rejects.toThrow(/授权未完成/);
      expect(request).toHaveBeenCalledTimes(2);
    }
    const missing: Record<string, unknown> = { ...row };
    delete missing[flag];
    request.mockReset().mockResolvedValueOnce({ ok: true }).mockResolvedValueOnce([missing]);
    await expect(grant()).rejects.toThrow(/授权未完成/);
  },
);

it('finds one exact fully configured row without combining permissions from other rows or inferring effective ACL', async () => {
  request
    .mockReset()
    .mockResolvedValueOnce({ ok: true })
    .mockResolvedValueOnce([
      { ...row, botOwnerId: '*', canView: 0 },
      { ...row, botId: 'other-bot' },
      { ...row, canEdit: 0 },
      row,
    ]);
  await expect(grant()).resolves.toBeUndefined();
  expect(request).toHaveBeenCalledTimes(2);
});

it('does not combine incomplete matching rows into a successful grant', async () => {
  request
    .mockReset()
    .mockResolvedValueOnce({ ok: true })
    .mockResolvedValueOnce([
      { ...row, canEdit: 0 },
      { ...row, canView: 0 },
    ]);
  await expect(grant()).rejects.toThrow(/授权未完成/);
});

const invalidIdentifiers: unknown[] = [
  '',
  ' ',
  '\u3000',
  null,
  undefined,
  42,
  {},
  [],
  '*',
  '  *  ',
  'prefix*suffix',
  '\nvalid',
  'valid\t',
  'valid\r',
  'valid\0id',
  'valid\u001fid',
  'valid\u007fid',
  'valid\u0085id',
  'valid\u200bid',
  'valid\u202eid',
  'valid\u2028id',
];
it.each(invalidIdentifiers)('rejects invalid identifier %p in every input before any IO', async (invalid) => {
  const value = invalid as string;
  const inputs: [string, { botOwnerId: string; botId: string }, string][] = [
    [value, target, requester],
    [workflowId, { ...target, botOwnerId: value }, requester],
    [workflowId, { ...target, botId: value }, requester],
    [workflowId, target, value],
  ];
  for (const [id, recipient, user] of inputs) {
    const error = await service.grant(id, recipient, user, cancellation.signal).catch((failure: unknown) => failure);
    expectSafe(error);
    expect(request).not.toHaveBeenCalled();
  }
});

it.each([null, undefined, {}, { botOwnerId: target.botOwnerId }, { botId: target.botId }])(
  'rejects incomplete or owner-only target %p before IO',
  async (recipient) => {
    const error = await service
      .grant(workflowId, recipient as unknown as typeof target, requester, cancellation.signal)
      .catch((failure: unknown) => failure);
    expectSafe(error);
    expect(request).not.toHaveBeenCalled();
  },
);

it.each(['PUT', 'GET'])(
  '%s errors retain only safe status and recovery text, never upstream details',
  async (method) => {
    for (const status of [401, 403, 409, 500, 503]) {
      const upstream = Object.assign(new Error(upstreamBody), {
        status,
        data: { message: upstreamBody },
        response: { status, data: upstreamBody },
        cause: new Error(upstreamBody),
        apiPath: upstreamBody,
        toastKey: upstreamBody,
        alreadyHandled: true,
        silent: true,
      });
      request.mockReset();
      if (method === 'GET') request.mockResolvedValueOnce({ ok: true });
      request.mockRejectedValueOnce(upstream);
      const error = await grant().catch((failure: unknown) => failure);
      expectSafe(error);
      expect(error).not.toBe(upstream);
      expect(error).toMatchObject({ status });
      expect(error.message).toMatch(/工作流已创建.*授权未完成/);
      expect(error.message).toMatch(status === 401 ? /重新登录/ : status === 403 ? /联系管理员/ : /重试/);
      expect(request).toHaveBeenCalledTimes(method === 'PUT' ? 1 : 2);
    }
  },
);

it('supports nested transport status and the existing login redirect error without leaking login URLs', async () => {
  for (const upstream of [
    { response: { status: 403, data: upstreamBody }, message: upstreamBody },
    { name: 'AceLoginRedirectError', message: upstreamBody, loginUrl: upstreamBody },
  ]) {
    request.mockReset().mockRejectedValueOnce(upstream);
    const error = await grant().catch((failure: unknown) => failure);
    expectSafe(error);
    expect(error.message).toMatch('response' in upstream ? /联系管理员/ : /重新登录/);
  }
});

it.each([new Error(upstreamBody), upstreamBody, null, { status: upstreamBody }, { status: 200 }, { status: NaN }])(
  'maps network, thrown-value and untrusted status errors %p to a safe retry message',
  async (upstream) => {
    request.mockReset().mockRejectedValueOnce(upstream);
    const error = await grant().catch((failure: unknown) => failure);
    expectSafe(error);
    expect(error.message).toMatch(/授权未完成.*重试/);
    expect(error).not.toHaveProperty('status');
    expect(request).toHaveBeenCalledTimes(1);
  },
);

it('does not read or automatically retry a lost write response; explicit retry repeats only the same grant', async () => {
  request.mockReset().mockRejectedValueOnce(new Error(upstreamBody));
  await expect(grant()).rejects.toThrow(/授权未完成.*重试/);
  expect(request).toHaveBeenCalledTimes(1);
  request.mockResolvedValueOnce({ ok: true }).mockResolvedValueOnce([row]);
  await expect(grant()).resolves.toBeUndefined();
  expect(request.mock.calls.map(([, options]) => options?.method)).toEqual(['PUT', 'PUT', 'GET']);
  expect(request.mock.calls[1]).toEqual(request.mock.calls[0]);
});

it('rejects an already aborted signal without IO or leaking the abort reason', async () => {
  cancellation.abort(new Error(upstreamBody));
  const error = await grant().catch((failure: unknown) => failure);
  expectSafe(error);
  expect(error.name).toBe('AbortError');
  expect(request).not.toHaveBeenCalled();
});

it.each(['resolve', 'reject'] as const)('never GETs if the write settles with %s after abort', async (settlement) => {
  const write = deferred<unknown>();
  request.mockReset().mockReturnValueOnce(write.promise);
  const pending = grant();
  cancellation.abort(new Error(upstreamBody));
  if (settlement === 'resolve') write.resolve({ ok: true });
  else write.reject(Object.assign(new Error(upstreamBody), { status: 403 }));
  const error = await pending.catch((failure: unknown) => failure);
  expectSafe(error);
  expect(error.name).toBe('AbortError');
  expect(request).toHaveBeenCalledTimes(1);
});

it.each(['resolve', 'reject'] as const)(
  'ignores %s readback after abort even if transport ignores the signal',
  async (settlement) => {
    const read = deferred<unknown>();
    request.mockReset().mockResolvedValueOnce({ ok: true }).mockReturnValueOnce(read.promise);
    const pending = grant();
    await Promise.resolve();
    expect(request).toHaveBeenCalledTimes(2);
    cancellation.abort(new Error(upstreamBody));
    if (settlement === 'resolve') read.resolve([row]);
    else read.reject(Object.assign(new Error(upstreamBody), { status: 403 }));
    const error = await pending.catch((failure: unknown) => failure);
    expectSafe(error);
    expect(error.name).toBe('AbortError');
    expect(request).toHaveBeenCalledTimes(2);
  },
);

it.each(['PUT', 'GET'])(
  'sanitizes transport AbortError on %s even before the signal reflects cancellation',
  async (method) => {
    request.mockReset();
    if (method === 'GET') request.mockResolvedValueOnce({ ok: true });
    request.mockRejectedValueOnce(Object.assign(new Error(upstreamBody), { name: 'AbortError', cause: upstreamBody }));
    const error = await grant().catch((failure: unknown) => failure);
    expectSafe(error);
    expect(error.name).toBe('AbortError');
    expect(request).toHaveBeenCalledTimes(method === 'PUT' ? 1 : 2);
  },
);
