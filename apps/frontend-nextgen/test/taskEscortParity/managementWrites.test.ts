import { backendRequest } from '@/services/backendApi/httpClient';
import { managementWrites as writes } from '@/services/taskEscortParity/managementWrites';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
const request = jest.mocked(backendRequest);
const signal = new AbortController().signal;
const base = '/openapi/v1/harnessflow/api';
const wire = {
  injectUserId: false,
  retryOnTransient: false,
  suppressErrorNotification: true,
  signal,
  headers: { 'Content-Type': 'application/json', 'X-User-Id': 'editor', 'X-Workflow-Management-CSRF': '1' },
};
beforeEach(() => request.mockReset());

it('binds the restore preflight and exact deployment write to the same token, without sending a browser snapshot', async () => {
  const token = 'a'.repeat(64);
  const path = `${base}/workflows/wf/history/by-deploy/7/restore`;
  request
    .mockResolvedValueOnce({ workflowId: 'wf', restoredFromDeployNumber: 7, draftToken: token })
    .mockResolvedValueOnce({ workflowId: 'wf', restored: true, restoredFromDeployNumber: 7 });
  expect(await writes.restoreToken('wf', 'editor', 7, signal)).toBe(token);
  await writes.rollback('wf', 'editor', 7, token, signal);
  expect(request).toHaveBeenCalledTimes(2);
  expect(request).toHaveBeenNthCalledWith(1, path, { ...wire, method: 'GET', headers: { 'X-User-Id': 'editor' } });
  expect(request).toHaveBeenNthCalledWith(2, path, { ...wire, method: 'POST', data: { expectedDraftToken: token } });
});

it('deletes by exact resource and sends selectors only where required', async () => {
  request.mockResolvedValue({ ok: true, workflowId: 'wf' });
  await writes.deleteWorkflow('wf', 'editor', signal);
  expect(request).toHaveBeenLastCalledWith(`${base}/workflows/wf`, { ...wire, method: 'DELETE' });
  await writes.removePermission('wf', 'editor', { id: 8, botOwnerId: 'owner', botId: null }, signal);
  expect(request).toHaveBeenLastCalledWith(`${base}/workflows/wf/bot-permissions`, {
    ...wire,
    method: 'DELETE',
    params: { permissionId: 8, botOwnerId: 'owner', botId: '' },
  });
  request.mockResolvedValue({ affected: true });
  await writes.unbindFacade('wf', 'editor', { command: 'workflow-command' }, signal);
  expect(request).toHaveBeenLastCalledWith(`${base}/facades/workflow-command`, {
    ...wire,
    method: 'DELETE',
    params: { workflowId: 'wf' },
  });
});

it('maps permission booleans to the numeric ClawWeb write contract', async () => {
  request.mockResolvedValue({ ok: true });
  await writes.upsertPermission(
    'wf',
    'editor',
    {
      botOwnerId: 'grantee',
      botId: 'one-bot',
      canView: true,
      canExecute: false,
      canEdit: true,
    },
    signal,
  );
  expect(request).toHaveBeenCalledWith(`${base}/workflows/wf/bot-permissions`, {
    ...wire,
    method: 'PUT',
    data: { botOwnerId: 'grantee', botId: 'one-bot', canView: 1, canExecute: 0, canEdit: 1 },
  });
});

it('never interprets a malformed, wrong-scope, or error receipt as success', async () => {
  request.mockResolvedValueOnce('login page').mockResolvedValueOnce({ workflowId: 'other', configId: 'cfg' });
  await expect(writes.deleteWorkflow('wf', 'editor', signal)).rejects.toThrow('未能确认');
  await expect(
    writes.updateCallback('wf', 'editor', { configId: 'cfg', changes: { enabled: false } }, signal),
  ).rejects.toThrow('未能确认');
  request.mockRejectedValueOnce({ status: 409, message: 'do not display', data: { secret: 'do not display' } });
  await expect(writes.deleteWorkflow('wf', 'editor', signal)).rejects.toMatchObject({
    status: 409,
    message: expect.not.stringContaining('do not display'),
  });
});

it('never detects a global identity or retries aborted submissions', async () => {
  const aborted = new AbortController();
  aborted.abort();
  await expect(writes.deleteWorkflow('wf', 'editor', aborted.signal)).rejects.toThrow();
  await expect(writes.deleteWorkflow('wf', '', signal)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
});
