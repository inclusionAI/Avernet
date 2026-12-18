import { setApiUrlResolver } from '@/services/backendApi/apiBaseUrl';
import { backendRequest, BackendRequestError } from '@/services/backendApi/httpClient';
import { taskEscortWorkflowBindingController } from '@/services/backendApi/workflows/taskEscortWorkflowBindingController';
import { bindingErrorStatus } from '@/services/taskEscortWorkflowBinding';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { useExternalAuthStore } from '@/stores/externalAuthStore';
import { useInviteCodeGateStore } from '@/stores/inviteCodeGateStore';
import { useLoginRedirectStore } from '@/stores/loginRedirectStore';
import { useLoginStrategyStore } from '@/stores/loginStrategyStore';
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, jest } from '@jest/globals';
import { once } from 'node:events';
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';

jest.mock('@/stores/identityStore', () => ({
  useIdentityStore: { getState: () => ({ currentIdentityId: 'human-1' }) },
}));

const path = '/api/workflows/wf/binding-management/permissions';
const target = { botId: 'bot-1', botOwnerId: 'owner-1' };
const user = { userId: 'human-1', displayName: 'Human', provider: 'test' };
const unauthorized = { error: 'Unauthorized', message: 'ClawWeb identity required' };
let responseStatus = 401;
let responseBody: unknown = unauthorized;
const replies: unknown[] = [];
const received: { method?: string; url?: string; body: string }[] = [];
const server = createServer(async (request, response) => {
  let body = '';
  for await (const chunk of request) body += chunk;
  received.push({ method: request.method, url: request.url, body });
  response.writeHead(responseStatus, { 'Content-Type': 'application/json' });
  response.end(JSON.stringify(replies.length ? replies.shift() : responseBody));
});

beforeAll(async () => {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const { port } = server.address() as AddressInfo;
  setApiUrlResolver((url) => `http://127.0.0.1:${port}${url}`);
});

afterAll(async () => {
  setApiUrlResolver(null);
  await new Promise<void>((resolve, reject) => {
    server.close((error) => (error ? reject(error) : resolve()));
  });
});

beforeEach(() => {
  received.length = 0;
  replies.length = 0;
  responseStatus = 401;
  responseBody = unauthorized;
  useLoginStrategyStore.getState().setLoginStrategy('oauth-provider');
  useLoginRedirectStore.getState().reset();
  useInviteCodeGateStore.getState().reset();
  useExternalAuthStore.getState().setAuthenticated(user);
  useErrorNotifyStore.setState({ queue: [] });
});

afterEach(() => {
  jest.restoreAllMocks();
  useLoginRedirectStore.getState().reset();
  useInviteCodeGateStore.getState().reset();
  useExternalAuthStore.getState().reset();
  useErrorNotifyStore.setState({ queue: [] });
});

it('scopes every binding request and confirmation by query, without sending identity, role or Bot type', async () => {
  responseStatus = 200;
  const config = { bindingEnabled: 1, versionMode: 'follow', primaryReleaseId: null } as const;
  const grant = {
    ...target,
    ...config,
    id: 12,
    botType: 'personal',
    canManageBinding: true,
    bindingEnabled: 0,
    bindingRevision: '5',
  };
  replies.push(
    [grant],
    { workflowId: 'wf', active: null, versions: [] },
    { ok: true, permissionId: 12, bindingRevision: '6' },
    [{ ...grant, ...config, bindingRevision: '6' }],
  );
  const signal = new AbortController().signal;
  const api = taskEscortWorkflowBindingController;
  const permission = await api.getPermission('wf', target, signal);
  if (!permission) throw new Error('Expected an exact grant');
  await api.getReleases('wf', target, signal);
  await expect(api.saveConfig('wf', target, permission, config, signal)).resolves.toMatchObject({
    bindingRevision: '6',
  });

  const scope = 'botRef=bot-1%3Aowner-1';
  const read = { method: 'GET', url: `${path}?${scope}`, body: '' };
  expect(received).toEqual([
    read,
    { method: 'GET', url: `/api/workflows/wf/binding-management/releases?limit=100&${scope}`, body: '' },
    {
      method: 'PUT',
      url: `${path}/12/version-config?${scope}`,
      body: JSON.stringify({ ...config, expectedRevision: '5' }),
    },
    read,
  ]);
});

it.each(['oauth-provider', 'ace-gateway'] as const)(
  'binding HTTP 401 is typed and local, but ordinary HTTP 401 still prompts (%s)',
  async (strategy) => {
    useLoginStrategyStore.getState().setLoginStrategy(strategy);
    const fetchSpy = jest.spyOn(globalThis, 'fetch'); // Calls through to the actual HTTP server.
    const signal = new AbortController().signal;
    const binding = taskEscortWorkflowBindingController.getPermission('wf', target, signal);
    await expect(binding).rejects.toBeInstanceOf(BackendRequestError);
    await expect(binding).rejects.toMatchObject({
      status: 401,
      data: unauthorized,
      apiPath: `${path}?botRef=bot-1%3Aowner-1`,
      silent: true,
    });
    expect(fetchSpy).toHaveBeenCalledWith(
      expect.stringMatching(`${path}\\?botRef=bot-1%3Aowner-1$`),
      expect.objectContaining({
        method: 'GET',
        credentials: 'include',
        signal,
        headers: expect.objectContaining({ 'X-ClawWeb-Binding-Management': '1', 'Cache-Control': 'no-store' }),
      }),
    );
    expect(useLoginRedirectStore.getState().pendingLogin).toBeUndefined();
    expect(useExternalAuthStore.getState()).toMatchObject({ status: 'authenticated', user });
    expect(useErrorNotifyStore.getState().queue).toHaveLength(0);

    await expect(backendRequest(path, { injectUserId: false, suppressErrorNotification: true })).rejects.toMatchObject({
      name: 'AceLoginRedirectError',
    });
    expect(useLoginRedirectStore.getState().pendingLogin).toEqual({
      mode: strategy === 'oauth-provider' ? 'prompt' : 'redirect',
    });
  },
);

it.each([403, 200])('preserves the invite gate on HTTP %i for the binding request', async (status) => {
  responseStatus = status;
  responseBody = { code: 40300, data: { error_code: 'invite_code_required' } };
  await expect(
    taskEscortWorkflowBindingController.getPermission('wf', target, new AbortController().signal),
  ).rejects.toBeInstanceOf(BackendRequestError);
  const releases = taskEscortWorkflowBindingController.getReleases('wf', target, new AbortController().signal);
  await expect(releases.catch(bindingErrorStatus)).resolves.toBe(403);
  expect(useInviteCodeGateStore.getState().pendingPrompt).toBe(true);
  expect(useLoginRedirectStore.getState().pendingLogin).toBeUndefined();
  expect(useErrorNotifyStore.getState().queue).toHaveLength(0);
});

it.each([
  [200, { code: 40100, data: { error_code: 'unauthenticated' } }],
  [403, { code: 401000, data: { error_code: 'unauthenticated' } }],
  [200, { actionType: 'LOGIN', buserviceErrorCode: 'USER_NOT_LOGIN', decisionBy: 'ACE' }],
])('retains global login for non-401 auth responses (HTTP %i)', async (status, body) => {
  responseStatus = status;
  responseBody = body;
  await expect(
    taskEscortWorkflowBindingController.getPermission('wf', target, new AbortController().signal),
  ).rejects.toMatchObject({ name: 'AceLoginRedirectError' });
  const releases = taskEscortWorkflowBindingController.getReleases('wf', target, new AbortController().signal);
  await expect(releases.catch(bindingErrorStatus)).resolves.toBe(401);
  expect(useLoginRedirectStore.getState().pendingLogin).toEqual({ mode: 'prompt' });
});
