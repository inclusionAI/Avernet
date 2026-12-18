import { setApiUrlResolver } from '@/services/backendApi/apiBaseUrl';
import { backendRequest, BackendRequestError } from '@/services/backendApi/httpClient';
import { taskEscortWorkflowBindingController } from '@/services/backendApi/workflows/taskEscortWorkflowBindingController';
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
const server = createServer((_request, response) => {
  response.writeHead(responseStatus, { 'Content-Type': 'application/json' });
  response.end(JSON.stringify(responseBody));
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

it.each(['oauth-provider', 'ace-gateway'] as const)(
  'binding HTTP 401 is typed and local, but ordinary HTTP 401 still prompts (%s)',
  async (strategy) => {
    useLoginStrategyStore.getState().setLoginStrategy(strategy);
    const fetchSpy = jest.spyOn(globalThis, 'fetch'); // Calls through to the actual HTTP server.
    const signal = new AbortController().signal;
    const binding = taskEscortWorkflowBindingController.getPermission('wf', target, signal);
    await expect(binding).rejects.toBeInstanceOf(BackendRequestError);
    await expect(binding).rejects.toMatchObject({ status: 401, data: unauthorized, apiPath: path, silent: true });
    expect(fetchSpy).toHaveBeenCalledWith(
      expect.stringMatching(`${path}$`),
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
  expect(useLoginRedirectStore.getState().pendingLogin).toEqual({ mode: 'prompt' });
});
