import { mapPublication } from '@/services/botWorkshop/botEditorMappers';
import type { ServicePublicationDto } from '@/services/backendApi/bots/botEditorController';
import { describe, expect, test } from '@jest/globals';

/** 失败卡片是「查看失败详情」的数据源，deployment 时间字段必须贯通（add-servicebot-failed-reset-draft 4.1/4.2）。 */
const failedDto = {
  publication_id: 17,
  card_id: 'service:bot-1:17',
  version: 3,
  status: 'deploying',
  internal_status: 'failed',
  available_actions: ['retry'],
  deployment: {
    action: 'publish_online',
    target: 'running',
    status: 'failed',
    error_message: 'BCS 同步超时',
    started_at: '2026-12-02T10:00:00Z',
    finished_at: '2026-12-02T10:05:00Z',
  },
  created_at: '2026-12-02T09:00:00Z',
  updated_at: '2026-12-02T10:05:00Z',
} as ServicePublicationDto;

describe('mapPublication 失败详情字段', () => {
  test('映射 deployment 的时间字段与失败原因', () => {
    const item = mapPublication(failedDto);
    expect(item.internalStatus).toBe('failed');
    expect(item.deployment?.status).toBe('failed');
    expect(item.deployment?.errorMessage).toBe('BCS 同步超时');
    expect(item.deployment?.startedAt).toBe('2026-12-02T10:00:00Z');
    expect(item.deployment?.finishedAt).toBe('2026-12-02T10:05:00Z');
  });

  test('时间/原因缺失时收敛为 undefined，由 UI 层兜底文案', () => {
    const item = mapPublication({
      ...failedDto,
      deployment: { action: 'publish_online', target: 'running', status: 'failed' },
    });
    expect(item.deployment?.errorMessage).toBeUndefined();
    expect(item.deployment?.startedAt).toBeUndefined();
    expect(item.deployment?.finishedAt).toBeUndefined();
  });

  // 2026-12-15「查看发布单」失败实例列表数据源：failure.devices 逐台 code+message 持久贯通。
  test('映射 deployment.failure 的结构与逐台设备明细', () => {
    const item = mapPublication({
      ...failedDto,
      deployment: {
        action: 'publish_online',
        target: 'running',
        status: 'failed',
        failure: {
          code: 'HOOK_FAILED',
          message: 'The instance startup hook failed.',
          failed_count: 1,
          devices: [
            {
              instance_id: 'DEVICE-a',
              code: 'HOOK_FAILED',
              message: 'The instance startup hook failed.',
              execution: 'executed',
              exit_code: 1,
            },
          ],
        },
      },
    } as ServicePublicationDto);
    expect(item.deployment?.failure?.code).toBe('HOOK_FAILED');
    expect(item.deployment?.failure?.devices).toEqual([
      {
        instanceId: 'DEVICE-a',
        code: 'HOOK_FAILED',
        message: 'The instance startup hook failed.',
      },
    ]);
  });

  test('failure 缺失时收敛为 undefined；failure.devices 非数组时收敛为空列表', () => {
    expect(mapPublication(failedDto).deployment?.failure).toBeUndefined();
    const broken = mapPublication({
      ...failedDto,
      deployment: {
        action: 'publish_online',
        target: 'running',
        status: 'failed',
        failure: { code: 'X', devices: null },
      },
    } as ServicePublicationDto);
    expect(broken.deployment?.failure?.devices).toEqual([]);
  });
});
