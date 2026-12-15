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
    failure: {
      code: 'TIMEOUT',
      message: 'The operation timed out; the detailed cause is unavailable.',
      step: 'deploy',
      action: 'publish_online',
      stage: 'online',
      occurred_at: '2026-12-02T10:05:00Z',
      workflow_id: '71',
      operation_id: 'op-71',
      failed_count: 2,
      devices: [
        {
          instance_id: 'DEVICE-one',
          code: 'TIMEOUT',
          message: 'The operation timed out; the detailed cause is unavailable.',
          execution: 'unknown',
          exit_code: null,
        },
      ],
    },
    started_at: '2026-12-02T10:00:00Z',
    finished_at: '2026-12-02T10:05:00Z',
  },
  ext: { aicoding: { restart: { status: 'RUNNING' } } },
  created_at: '2026-12-02T09:00:00Z',
  updated_at: '2026-12-02T10:05:00Z',
} as ServicePublicationDto;

describe('mapPublication 失败详情字段', () => {
  test('映射 deployment 的时间字段与失败原因', () => {
    const item = mapPublication(failedDto);
    expect(item.internalStatus).toBe('failed');
    expect(item.deployment?.status).toBe('failed');
    expect(item.deployment?.errorMessage).toBe('BCS 同步超时');
    expect(item.deployment?.failure).toMatchObject({
      code: 'TIMEOUT',
      step: 'deploy',
      action: 'publish_online',
      stage: 'online',
      occurredAt: '2026-12-02T10:05:00Z',
      workflowId: '71',
      operationId: 'op-71',
      failedCount: 2,
    });
    expect(item.deployment?.failure?.devices[0]).toMatchObject({
      instanceId: 'DEVICE-one',
      code: 'TIMEOUT',
      execution: 'unknown',
      exitCode: null,
    });
    expect(item.ext).toEqual({ aicoding: { restart: { status: 'RUNNING' } } });
    expect(item.deployment?.startedAt).toBe('2026-12-02T10:00:00Z');
    expect(item.deployment?.finishedAt).toBe('2026-12-02T10:05:00Z');
  });

  test('时间/原因缺失时收敛为 undefined，由 UI 层兜底文案', () => {
    const item = mapPublication({
      ...failedDto,
      deployment: { action: 'publish_online', target: 'running', status: 'failed' },
    });
    expect(item.deployment?.errorMessage).toBeUndefined();
    expect(item.deployment?.failure).toBeUndefined();
    expect(item.deployment?.startedAt).toBeUndefined();
    expect(item.deployment?.finishedAt).toBeUndefined();
  });
});
