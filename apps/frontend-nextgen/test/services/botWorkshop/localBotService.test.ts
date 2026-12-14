import * as localApi from '@/services/backendApi/bots/localBotController';
import { localBotService, localCreateRequest } from '@/services/botWorkshop/localBotService';
jest.mock('@/services/backendApi/bots/localBotController');
const input = {
  scenario: 'local' as const,
  name: ' Desk ',
  description: '',
  engine: 'hermes',
  spaceId: '',
  ownership: 'personal' as const,
  serviceMode: 'non-service' as const,
  initialize: true,
  local: { machineId: 'm', mountPath: '/workspace/Desk' },
};
test('local request retains authorization parameters without cloud fields', () => {
  expect(localCreateRequest(input)).toEqual({
    bot_name: 'Desk',
    bot_desc: '',
    engine: 'hermes',
    machine_id: 'm',
    mount_path: '/workspace/Desk',
  });
});
test('unsupported engines and missing local paths are refused', () => {
  expect(() => localCreateRequest({ ...input, engine: 'claude_code' })).toThrow();
  expect(() => localCreateRequest({ ...input, local: undefined })).toThrow();
});

test('pending local authorization preserves machine and path through completion', async () => {
  jest
    .mocked(localApi.createLocalBot)
    .mockResolvedValue({ code: 200000, data: { bot_id: 'b', iframe_url: 'https://example.com/auth' } });
  const created = await localBotService.create(input);
  expect(created.type).toBe('authorization_required');
  if (created.type !== 'authorization_required') throw new Error('expected authorization');
  const request = localCreateRequest(input);
  expect(created.request).toEqual(request);
  jest.mocked(localApi.pollLocalAuthorization).mockResolvedValue({
    code: 200000,
    data: { status: 'ISSUED', bot: { bot_id: 'b', active_engine: 'hermes', status: 'PENDING' } },
  });
  const result = await localBotService.poll('b', request);
  expect(localApi.pollLocalAuthorization).toHaveBeenCalledWith('b', request);
  expect(result.bot?.deployment).toBe('local');
});
test('directory failure does not synthesize a local path', async () => {
  jest.mocked(localApi.getLocalDirectory).mockRejectedValue(new Error('device offline'));
  await expect(localBotService.directory('offline')).rejects.toThrow('device offline');
});

function httpError(status: number, data?: unknown) {
  const error = new Error(`HTTP ${status}`) as Error & { status?: number; data?: unknown };
  error.status = status;
  error.data = data;
  return error;
}

test.each([
  [503, undefined, 'waiting_device', '未启动：等待设备就绪'],
  [504, { detail: { error: 'COMMAND_TIMEOUT' } }, 'waiting_daemon', '等待中：本地服务尚未就绪'],
  [501, { detail: { error: 'PROGRESS_FETCH_FAILED' } }, 'waiting_daemon', '等待中：本地服务尚未就绪'],
  [404, { detail: { error: 'NO_ACTIVE_DEVICES' } }, 'waiting_device', '未启动：等待设备就绪'],
])('start progress status %s falls back to 0%% waiting state', async (status, data, state, message) => {
  jest.mocked(localApi.getLocalStartProgress).mockRejectedValue(httpError(status, data));

  await expect(localBotService.progress('b')).resolves.toEqual({ progress: '0', state, message });
});

test('start progress missing envelope data falls back to daemon waiting', async () => {
  jest.mocked(localApi.getLocalStartProgress).mockResolvedValue({ code: 200000 });

  await expect(localBotService.progress('b')).resolves.toEqual({
    progress: '0',
    state: 'waiting_daemon',
    message: '等待中：本地服务尚未就绪',
  });
});

test.each([
  [404, { detail: { error: 'BOT_RELEASED' } }],
  [500, { detail: { error: 'INTERNAL_ERROR' } }],
  [501, { detail: { error: 'NOT_IMPLEMENTED' } }],
])('start progress terminal status %s still throws', async (status, data) => {
  const error = httpError(status, data);
  jest.mocked(localApi.getLocalStartProgress).mockRejectedValue(error);

  await expect(localBotService.progress('b')).rejects.toBe(error);
});

test('start progress success payload is passed through', async () => {
  jest.mocked(localApi.getLocalStartProgress).mockResolvedValue({
    code: 200000,
    data: { progress: '35', status: 'downloading' },
  });

  await expect(localBotService.progress('b')).resolves.toEqual({ progress: '35', status: 'downloading' });
});
