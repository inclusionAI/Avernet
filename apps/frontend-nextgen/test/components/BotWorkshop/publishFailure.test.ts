import { describePublishFailure, resolvePublicationFailure } from '@/components/BotWorkshop/BotCard/publishFailure';
import type { PublishFailure, ServicePublication } from '@/domain/botEditor';

const OCCURRED_AT = '2026-12-14T10:00:00Z';

function projectedFailure(overrides: Partial<PublishFailure> = {}): PublishFailure {
  return {
    code: 'DEPLOYMENT_FAILED',
    message: 'raw provider output token=secret',
    step: 'deploy',
    action: 'publish_online',
    stage: 'online',
    occurredAt: OCCURRED_AT,
    workflowId: '12',
    operationId: 'op-1',
    failedCount: 1,
    devices: [
      {
        instanceId: 'DEVICE-1',
        code: 'FILE_SYNC_FAILED',
        message: 'rsync failed token=secret',
        execution: 'executed',
        exitCode: 1,
      },
    ],
    ...overrides,
  };
}

function publicationWith(
  failure: PublishFailure | null | undefined,
  ext?: Record<string, unknown>,
): Pick<ServicePublication, 'deployment' | 'ext'> {
  return {
    deployment: { action: 'publish_online', target: 'running', status: 'failed', failure: failure ?? undefined },
    ext,
  };
}

describe('resolvePublicationFailure', () => {
  test('消费后端投影的 deployment.failure，并按错误码重写安全文案', () => {
    const failure = resolvePublicationFailure(publicationWith(projectedFailure()));
    expect(failure).not.toBeNull();
    expect(failure?.message).toBe('部署失败，详细原因不可用。');
    expect(failure?.devices[0].message).toBe('发布文件同步失败。');
    expect(JSON.stringify(failure)).not.toContain('secret');
  });

  test('前序阶段快照不能展示为线上失败', () => {
    // 对齐 Avernet test_previous_stage_snapshot_cannot_be_shown_as_online_failure。
    const failure = resolvePublicationFailure(
      publicationWith(projectedFailure({ action: 'publish_staging', stage: 'verify', step: 'build' }), {
        source_status: 'online_pub',
        publish: { online: '12' },
      }),
    );
    expect(failure).toBeNull();
  });

  test('workflow_id 缺少当前工作流或与 ext.publish[stage] 不匹配时判定失效', () => {
    // 对齐 Avernet test_snapshot_with_missing_current_workflow_is_not_current。
    expect(
      resolvePublicationFailure(publicationWith(projectedFailure(), { source_status: 'online_pub', publish: {} })),
    ).toBeNull();
    expect(
      resolvePublicationFailure(
        publicationWith(projectedFailure(), { source_status: 'online_pub', publish: { online: '13' } }),
      ),
    ).toBeNull();
    expect(
      resolvePublicationFailure(
        publicationWith(projectedFailure(), { source_status: 'online_pub', publish: { online: '12' } }),
      ),
    ).not.toBeNull();
  });

  test('重启快照的 workflow_id 必须匹配 ext.restart[stage]', () => {
    const restartFailure = projectedFailure({
      code: 'BACKUP_FAILED',
      action: 'restart_publish',
      stage: 'online',
      step: 'deploy',
    });
    expect(
      resolvePublicationFailure(
        publicationWith(restartFailure, { source_status: 'success', restart: { online: '13' } }),
      ),
    ).toBeNull();
    expect(
      resolvePublicationFailure(
        publicationWith(restartFailure, { source_status: 'success', restart: { online: '12' } }),
      ),
    ).not.toBeNull();
  });

  test('旧响应只暴露原始 ext.failure 时同样执行当前性校验并重写文案', () => {
    const raw = {
      code: 'DEPLOYMENT_FAILED',
      message: 'Authorization: Bearer secret-token /tmp/private.log',
      step: 'deploy',
      action: 'publish_online',
      stage: 'online',
      occurred_at: OCCURRED_AT,
      workflow_id: '12',
      devices: [
        {
          instance_id: 'DEVICE-1',
          code: 'FILE_SYNC_FAILED',
          message: 'rsync failed token=secret-token',
          execution: 'executed',
          exit_code: 1,
        },
      ],
    };
    const failure = resolvePublicationFailure({
      ext: { source_status: 'online_pub', publish: { online: '12' }, failure: raw },
    });
    expect(failure).not.toBeNull();
    expect(failure?.message).toBe('部署失败，详细原因不可用。');
    expect(JSON.stringify(failure)).not.toContain('secret-token');

    expect(
      resolvePublicationFailure({
        ext: { source_status: 'building', publish: { verify: '12' }, failure: raw },
      }),
    ).toBeNull();
  });

  test('未知错误码或损坏快照不展示', () => {
    expect(resolvePublicationFailure(publicationWith(projectedFailure({ code: 'NEW_FAILURE' })))).toBeNull();
    expect(
      resolvePublicationFailure({ ext: { source_status: 'online_pub', failure: { code: 'DEPLOYMENT_FAILED' } } }),
    ).toBeNull();
  });
});

describe('describePublishFailure', () => {
  test('已知错误码输出中文标题、建议与固定安全文案', () => {
    const view = describePublishFailure(projectedFailure());
    expect(view.title).toBe('部署失败');
    expect(view.suggestion).toContain('目标环境');
    expect(view.safeMessage).toBe('部署失败，详细原因不可用。');
    expect(view.stepLabel).toBe('部署阶段');
    expect(view.stageLabel).toBe('线上环境');
    expect(view.actionLabel).toBe('提交正式运行');
  });

  test('未知错误码只使用固定通用文案，不回显 message', () => {
    const view = describePublishFailure(projectedFailure({ code: 'NEW_FAILURE', message: 'secret raw' }));
    expect(view.title).toBe('发布失败');
    expect(view.safeMessage).toBe('发布失败，详细原因不可用。');
    expect(view.safeMessage).not.toContain('secret');
  });
});
