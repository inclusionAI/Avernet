/**
 * botEditorService.retryFailedDevices 契约分流单测（service-bot-retry-failed-devices）。
 * 覆盖 interaction.md §4 的关键路径：200 受理映射、409 带受理 data（协调异常）、
 * 409 无受理 data（服务端拒绝）、非 409 异常透传（调用方转「结果待确认」）。
 */
import { BackendRequestError } from '@/services/backendApi/httpClient';
import { botEditorService } from '@/services/botWorkshop/botEditorService';

jest.mock('@/services/backendApi/bots/botEditorController', () => ({
  botEditorController: {
    retryFailedDevices: jest.fn(),
    listSkills: jest.fn(),
    listConsumableSpaceSkills: jest.fn(),
  },
}));

const controller = jest.requireMock('@/services/backendApi/bots/botEditorController').botEditorController;
const controllerEnvelope = (data: unknown) => ({ code: 200000, message: 'success', data, request_id: 'req-1' });

beforeEach(() => {
  jest.clearAllMocks();
});

test('200 全受理：DTO→domain 字段映射完整（含 skipped 明细）', async () => {
  controller.retryFailedDevices.mockResolvedValue(
    controllerEnvelope({
      publication_id: 101,
      baas_publish_id: 201,
      requested: 2,
      accepted_count: 2,
      skipped_count: 0,
      max_manual_retries: 3,
      coordination_status: 'pending',
      accepted: [{ record_id: 301, device_uuid: 'DEVICE-a', publish_manual_retry_count: 1 }],
      skipped: [],
    }),
  );
  const result = await botEditorService.retryFailedDevices('bot-1', 101, 'owner-1');
  expect(result).toEqual({
    outcome: 'accepted',
    publicationId: 101,
    baasPublishId: 201,
    requested: 2,
    acceptedCount: 2,
    skippedCount: 0,
    maxManualRetries: 3,
    coordinationStatus: 'pending',
    accepted: [{ recordId: 301, deviceUuid: 'DEVICE-a', publishManualRetryCount: 1 }],
    skipped: [],
  });
  expect(controller.retryFailedDevices).toHaveBeenCalledWith('bot-1', 101, 'owner-1', undefined);
});

test('200 部分受理：skipped 明细保留 errorCode/message', async () => {
  controller.retryFailedDevices.mockResolvedValue(
    controllerEnvelope({
      publication_id: 101,
      accepted_count: 1,
      skipped_count: 1,
      coordination_status: 'pending',
      accepted: [{ record_id: 301, device_uuid: 'DEVICE-a' }],
      skipped: [{ record_id: 302, device_uuid: 'DEVICE-b', error_code: 'MANUAL_RETRY_EXHAUSTED', message: 'budget exhausted' }],
    }),
  );
  const result = await botEditorService.retryFailedDevices('bot-1', 101, 'owner-1', 5);
  expect(result.outcome).toBe('accepted');
  expect(result.skipped).toEqual([
    { recordId: 302, deviceUuid: 'DEVICE-b', errorCode: 'MANUAL_RETRY_EXHAUSTED', message: 'budget exhausted' },
  ]);
  // 显式预算透传 max_manual_retries。
  expect(controller.retryFailedDevices).toHaveBeenCalledWith('bot-1', 101, 'owner-1', 5);
});

test('409 带 accepted>0 data：受理数据不丢失，outcome=coordination-failed', async () => {
  const data = {
    publication_id: 101,
    accepted_count: 1,
    skipped_count: 0,
    coordination_status: 'failed',
    accepted: [{ record_id: 301, device_uuid: 'DEVICE-a', publish_manual_retry_count: 2 }],
    skipped: [],
  };
  controller.retryFailedDevices.mockRejectedValue(
    new BackendRequestError('Publish retry refused', {
      status: 409,
      data: { code: 409000, message: 'Publish retry refused', data },
      apiPath: '/openapi/v1/bots/bot-1/lifecycle/101/devices/retry-failed',
      alreadyHandled: true,
    }),
  );
  const result = await botEditorService.retryFailedDevices('bot-1', 101);
  expect(result.outcome).toBe('coordination-failed');
  expect(result.acceptedCount).toBe(1);
  expect(result.accepted[0].publishManualRetryCount).toBe(2);
});

test('409 无信封 data：outcome=refused（候选入口由服务端裁决）', async () => {
  controller.retryFailedDevices.mockRejectedValue(
    new BackendRequestError('Publish retry refused', {
      status: 409,
      data: { code: 409000, message: 'Publish retry refused', data: null },
      apiPath: '/openapi/v1/bots/bot-1/lifecycle/101/devices/retry-failed',
      alreadyHandled: true,
    }),
  );
  const result = await botEditorService.retryFailedDevices('bot-1', 101);
  expect(result.outcome).toBe('refused');
  expect(result.acceptedCount).toBe(0);
  expect(result.skippedCount).toBe(0);
});

test('409 data 零受理：同样按 refused 处理', async () => {
  controller.retryFailedDevices.mockRejectedValue(
    new BackendRequestError('Publish retry refused', {
      status: 409,
      data: {
        code: 409000,
        message: 'Publish retry refused',
        data: { publication_id: 101, accepted_count: 0, skipped_count: 2, coordination_status: 'failed', accepted: [], skipped: [] },
      },
      apiPath: '/openapi/v1/bots/bot-1/lifecycle/101/devices/retry-failed',
      alreadyHandled: true,
    }),
  );
  const result = await botEditorService.retryFailedDevices('bot-1', 101);
  expect(result.outcome).toBe('refused');
});

test('非 409 异常原样上抛（网络/5xx 由调用方转「结果待确认」）', async () => {
  const boom = new BackendRequestError('server error', {
    status: 502,
    data: undefined,
    apiPath: '/openapi/v1/bots/bot-1/lifecycle/101/devices/retry-failed',
  });
  controller.retryFailedDevices.mockRejectedValue(boom);
  await expect(botEditorService.retryFailedDevices('bot-1', 101)).rejects.toBe(boom);
  const network = new Error('network down');
  controller.retryFailedDevices.mockRejectedValue(network);
  await expect(botEditorService.retryFailedDevices('bot-1', 101)).rejects.toBe(network);
});
