import { BackendRequestError, backendRequest } from '@/services/backendApi/httpClient';
import { taskEscortWorkflowBindingController as controller } from '@/services/backendApi/workflows/taskEscortWorkflowBindingController';
import { bindingRejectionHint } from '@/services/taskEscortWorkflowBinding';

jest.mock('@/services/backendApi/httpClient', () => ({
  ...jest.requireActual('@/services/backendApi/httpClient'),
  backendRequest: jest.fn(),
}));

const request = jest.mocked(backendRequest);
const target = { botId: 'bot', botOwnerId: 'owner' };
const grant = {
  ...target,
  workflowId: 'wf',
  id: 4,
  botType: 'service',
  canManageBinding: true,
  bindingEnabled: 1,
  versionMode: 'lock',
  primaryReleaseId: '28',
  bindingRevision: '7',
} as const;
const config = { bindingEnabled: 1, versionMode: 'lock', primaryReleaseId: '32' } as const;
const staged = { ...grant, pendingReleaseId: '32' };
const receipt = { ok: true, permissionId: grant.id, ...staged };
const signal = new AbortController().signal;

beforeEach(() => request.mockReset());

test('a fixed service lock is staged and verified without advancing the live revision', async () => {
  request.mockResolvedValueOnce(receipt).mockResolvedValueOnce([staged]);
  await expect(controller.saveConfig('wf', target, grant, config, signal)).resolves.toMatchObject(staged);
  expect(request.mock.calls.map(([, options]) => [options?.method, options?.params])).toEqual([
    ['PUT', { botRef: 'bot:owner' }],
    ['GET', { botRef: 'bot:owner' }],
  ]);
  expect(request.mock.calls[0][1]?.data).toEqual({ ...config, expectedRevision: '7' });
});

test('never sends an untouched live lock or an unchanged pending selection', async () => {
  await expect(
    controller.saveConfig('wf', target, grant, { ...config, primaryReleaseId: '28' }, signal),
  ).rejects.toThrow();
  await expect(controller.saveConfig('wf', target, staged, config, signal)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
});

test('selecting the live release clears a draft only after a scoped read-back', async () => {
  const cancelled = { ...grant, pendingReleaseId: null };
  request.mockResolvedValueOnce({ ...receipt, pendingReleaseId: null }).mockResolvedValueOnce([cancelled]);
  await expect(
    controller.saveConfig('wf', target, staged, { ...config, primaryReleaseId: '28' }, signal),
  ).resolves.toMatchObject(cancelled);
});

test.each([
  ['missing draft receipt', { pendingReleaseId: undefined }],
  ['wrong target', { pendingReleaseId: '31' }],
  ['wrong live release', { primaryReleaseId: '32' }],
  ['different revision', { bindingRevision: '8' }],
  ['different grant', { permissionId: 5 }],
])('rejects a %s before reading back', async (_, change) => {
  request.mockResolvedValueOnce({ ...receipt, ...change });
  await expect(controller.saveConfig('wf', target, grant, config, signal)).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(1);
});

test.each([
  { pendingReleaseId: null },
  { pendingReleaseId: '33' },
  { pendingReleaseId: 32 },
  { primaryReleaseId: '31' },
  { bindingRevision: '8' },
  { id: 5 },
  { botOwnerId: 'other' },
  { botType: 'personal' },
  { bindingEnabled: 0 },
  { versionMode: 'follow' },
])('rejects a mismatched draft confirmation: %j', async (change) => {
  request.mockResolvedValueOnce(receipt).mockResolvedValueOnce([{ ...staged, ...change }]);
  await expect(controller.saveConfig('wf', target, grant, config, signal)).rejects.toThrow();
});

test('does not accept a concurrent replacement as a cancellation', async () => {
  request.mockResolvedValueOnce({ ...receipt, pendingReleaseId: null }).mockResolvedValueOnce([staged]);
  await expect(
    controller.saveConfig('wf', target, staged, { ...config, primaryReleaseId: '28' }, signal),
  ).rejects.toThrow();
});

test('cannot change the enabled flag and stage another lock in one request', async () => {
  await expect(controller.saveConfig('wf', target, grant, { ...config, bindingEnabled: 0 }, signal)).rejects.toThrow();
  await expect(controller.saveConfig('wf', target, { ...grant, bindingEnabled: 0 }, config, signal)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
});

test.each([
  ['服务 Bot 固定版本需要通过 BOT 发布切换；请先启用现有绑定', '检查 ClawWeb'],
  ['Locked release is not selectable for this workflow', '重新选择已发布版本'],
  ['unknown upstream details', '绑定配置被拒绝'],
])('maps HTTP 400 to safe guidance: %s', (message, hint) => {
  const error = new BackendRequestError('fallback', { apiPath: '/save', status: 400, data: { message } });
  expect(bindingRejectionHint(error)).toContain(hint);
  expect(bindingRejectionHint(error)).not.toContain('unknown upstream details');
});
