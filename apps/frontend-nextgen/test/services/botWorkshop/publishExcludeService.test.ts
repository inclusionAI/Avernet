/**
 * publishExcludeService 测试（node 环境）
 * 覆盖：双信封解析（内部 ops success 方言 vs OpenAPI code 方言）、错误映射
 * （409 透传 message / 403 / 422 / 网络兜底）、目录 raw 计数归一与 query 断言。
 * Controller 层 jest-mock，不触网。
 */
import { BackendRequestError } from '@/services/backendApi/httpClient';
import {
  fetchBuildIgnoreRules,
  fetchDirectoryRawFileCount,
  postBuildIgnoreOperation,
} from '@/services/botWorkshop/publishExcludeService';

jest.mock('@/services/backendApi/bots/serviceBotOpsController', () => ({
  serviceBotOpsController: { getBuildIgnoreRules: jest.fn() },
}));
jest.mock('@/services/backendApi/bots/botBuildIgnoreController', () => ({
  botBuildIgnoreController: { updateBuildIgnore: jest.fn() },
}));
jest.mock('@/services/backendApi/bots/botFileCountController', () => ({
  botFileCountController: { getBotFileCount: jest.fn() },
}));

// eslint-disable-next-line @typescript-eslint/no-var-requires
const { serviceBotOpsController } = require('@/services/backendApi/bots/serviceBotOpsController') as {
  serviceBotOpsController: { getBuildIgnoreRules: jest.Mock };
};
// eslint-disable-next-line @typescript-eslint/no-var-requires
const { botBuildIgnoreController } = require('@/services/backendApi/bots/botBuildIgnoreController') as {
  botBuildIgnoreController: { updateBuildIgnore: jest.Mock };
};
// eslint-disable-next-line @typescript-eslint/no-var-requires
const { botFileCountController } = require('@/services/backendApi/bots/botFileCountController') as {
  botFileCountController: { getBotFileCount: jest.Mock };
};

const OPERATIONS_ENVELOPE = (data: unknown) => ({
  success: true,
  message: 'OK',
  data,
});

const OPENAPI_ENVELOPE = (data: unknown) => ({
  code: 200000,
  message: 'OK',
  data,
  request_id: 'req-1',
});

describe('fetchBuildIgnoreRules（内部 ops 信封）', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('success + data → 快照归一为规则键空间（裸路径补前缀，已带前缀幂等）', async () => {
    serviceBotOpsController.getBuildIgnoreRules.mockResolvedValue(
      OPERATIONS_ENVELOPE({
        success: true,
        scope: 'build',
        bot_id: 'bot-1',
        engine_type: 'openclaw',
        paths: ['workspace/cache', 'bin', './logs/'],
        revision: 7,
        changed: false,
        request_id: 'req-1',
      }),
    );
    const snapshot = await fetchBuildIgnoreRules('bot-1', 'entity-1');
    expect(serviceBotOpsController.getBuildIgnoreRules).toHaveBeenCalledWith('bot-1', 'entity-1');
    expect(snapshot).toEqual({
      paths: ['workspace/cache', 'workspace/bin', 'workspace/logs'],
      revision: 7,
      engineType: 'openclaw',
    });
  });

  it('HTTP 200 但 success=false → 抛后端 message（内部接口业务失败方言）', async () => {
    serviceBotOpsController.getBuildIgnoreRules.mockResolvedValue({
      success: false,
      message: '无权限访问该 Bot',
      data: null,
    });
    await expect(fetchBuildIgnoreRules('bot-1', 'entity-1')).rejects.toThrow('无权限访问该 Bot');
  });

  it('success 但 data 缺失 → 抛兜底文案', async () => {
    serviceBotOpsController.getBuildIgnoreRules.mockResolvedValue({ success: true, data: null });
    await expect(fetchBuildIgnoreRules('bot-1', 'entity-1')).rejects.toThrow('查询排除规则失败，请重试');
  });

  it('传输层异常（HTTP 500）→ 收敛为一次友好文案', async () => {
    serviceBotOpsController.getBuildIgnoreRules.mockRejectedValue(
      new BackendRequestError('internal error', {
        status: 500,
        apiPath: '/api/service-bot/publish/ops/build-ignore',
      }),
    );
    await expect(fetchBuildIgnoreRules('bot-1', 'entity-1')).rejects.toThrow();
  });
});

describe('postBuildIgnoreOperation（OpenAPI 信封）', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('信封成功 → 返回权威快照（paths 整表替换、changed=false 仍成功）', async () => {
    botBuildIgnoreController.updateBuildIgnore.mockResolvedValue(
      OPENAPI_ENVELOPE({
        success: true,
        scope: 'build',
        bot_id: 'bot-1',
        engine_type: 'openclaw',
        paths: ['workspace/cache'],
        revision: 8,
        changed: false,
        request_id: 'req-2',
      }),
    );
    const snapshot = await postBuildIgnoreOperation({
      botId: 'bot-1',
      entityId: 'entity-1',
      ownerId: 'owner-1',
      operation: 'add',
      path: 'workspace/cache',
    });
    expect(botBuildIgnoreController.updateBuildIgnore).toHaveBeenCalledWith(
      'bot-1',
      { operation: 'add', path: 'workspace/cache' },
      { entity_id: 'entity-1', owner_id: 'owner-1' },
    );
    expect(snapshot).toEqual({ paths: ['workspace/cache'], revision: 8, engineType: 'openclaw' });
  });

  it('HTTP 2xx 但信封失败段 → 抛信封 message', async () => {
    botBuildIgnoreController.updateBuildIgnore.mockResolvedValue({
      code: 409000,
      message: 'concurrent_update：配置已被其他会话更新，请重试',
      data: null,
    });
    await expect(
      postBuildIgnoreOperation({ botId: 'bot-1', operation: 'add', path: 'workspace/cache' }),
    ).rejects.toThrow(/concurrent_update/);
  });

  it('HTTP 409 业务拒绝（required_build_path 等）→ 透传响应体 message', async () => {
    botBuildIgnoreController.updateBuildIgnore.mockRejectedValue(
      new BackendRequestError('409 Conflict', {
        status: 409,
        data: { message: '必需构建路径不能排除：openclaw.json' },
        apiPath: '/openapi/v1/bots/bot-1/build-ignore',
      }),
    );
    await expect(
      postBuildIgnoreOperation({ botId: 'bot-1', operation: 'add', path: 'workspace/config' }),
    ).rejects.toThrow('必需构建路径不能排除：openclaw.json');
  });

  it('HTTP 403 / 422 → 友好文案（不透传原始 message）', async () => {
    botBuildIgnoreController.updateBuildIgnore.mockRejectedValueOnce(
      new BackendRequestError('403', { status: 403, apiPath: '/openapi/v1/bots/bot-1/build-ignore' }),
    );
    await expect(
      postBuildIgnoreOperation({ botId: 'bot-1', operation: 'add', path: 'workspace/cache' }),
    ).rejects.toThrow('当前身份无操作权限');

    botBuildIgnoreController.updateBuildIgnore.mockRejectedValueOnce(
      new BackendRequestError('422', { status: 422, apiPath: '/openapi/v1/bots/bot-1/build-ignore' }),
    );
    await expect(
      postBuildIgnoreOperation({ botId: 'bot-1', operation: 'add', path: 'workspace/cache' }),
    ).rejects.toThrow('请求参数异常，请刷新后重试。');
  });

  it('前置校验拦截非法路径（穿越/绝对路径），不发请求', async () => {
    await expect(
      postBuildIgnoreOperation({ botId: 'bot-1', operation: 'add', path: '/abs/path' }),
    ).rejects.toThrow('无效的排除路径');
    await expect(
      postBuildIgnoreOperation({ botId: 'bot-1', operation: 'remove', path: 'workspace/../x' }),
    ).rejects.toThrow('无效的排除路径');
    expect(botBuildIgnoreController.updateBuildIgnore).not.toHaveBeenCalled();
  });
});

describe('fetchDirectoryRawFileCount（raw 口径计数）', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('入参固定 stage=draft、count_mode=raw，副本计数不累加', async () => {
    botFileCountController.getBotFileCount.mockResolvedValue(
      OPENAPI_ENVELOPE({
        success: true,
        results: [
          {
            provider: 'baas',
            instance_id: 'i-1',
            status: 'success',
            file_count: 12,
            skills_local_file_count: null,
            complete: true,
            timed_out: false,
          },
        ],
        request_id: 'req-3',
      }),
    );
    const result = await fetchDirectoryRawFileCount({ botId: 'bot-1', ownerId: 'owner-1', rulePath: 'workspace/logs' });
    expect(botFileCountController.getBotFileCount).toHaveBeenCalledWith('bot-1', {
      owner_id: 'owner-1',
      path: 'workspace/logs',
      stage: 'draft',
      count_mode: 'raw',
      timeout_seconds: 5,
    });
    expect(result).toMatchObject({
      kind: 'counts',
      instances: [{ count: 12, partial: false }],
      requestId: 'req-3',
    });
  });

  it('complete=false 且 timed_out=true → partial 下界标记', async () => {
    botFileCountController.getBotFileCount.mockResolvedValue(
      OPENAPI_ENVELOPE({
        success: true,
        results: [
          {
            provider: 'arca',
            instance_id: 'i-1',
            status: 'success',
            file_count: 9999,
            skills_local_file_count: null,
            complete: false,
            timed_out: true,
          },
        ],
      }),
    );
    const result = await fetchDirectoryRawFileCount({ botId: 'bot-1', rulePath: 'workspace/logs' });
    expect(result).toMatchObject({ kind: 'counts', instances: [{ count: 9999, partial: true }] });
  });

  it('存在失败实例（success 行 count 保留、失败行 null）→ counts 含失败明细', async () => {
    botFileCountController.getBotFileCount.mockResolvedValue(
      OPENAPI_ENVELOPE({
        success: false,
        results: [
          {
            provider: 'baas',
            instance_id: 'i-1',
            status: 'success',
            file_count: 5,
            skills_local_file_count: null,
            complete: true,
            timed_out: false,
          },
          { provider: 'baas', instance_id: 'i-2', status: 'timeout', file_count: null, skills_local_file_count: null, error_code: 'scan_timeout' },
        ],
      }),
    );
    const result = await fetchDirectoryRawFileCount({ botId: 'bot-1', rulePath: 'workspace/logs' });
    expect(result).toMatchObject({
      kind: 'counts',
      instances: [
        { count: 5, partial: false },
        { count: null, errorCode: 'scan_timeout' },
      ],
    });
  });

  it('信封失败（HTTP 2xx + code 失败段）→ failed 且透传信封 message', async () => {
    botFileCountController.getBotFileCount.mockResolvedValueOnce({
      code: 500000,
      message: '内部错误',
      data: null,
    });
    const result = await fetchDirectoryRawFileCount({ botId: 'bot-1', rulePath: 'workspace/logs' });
    expect(result).toMatchObject({ kind: 'failed', errorText: '内部错误' });
  });

  it('无实例可统计 → failed「当前没有可统计的运行实例」', async () => {
    botFileCountController.getBotFileCount.mockResolvedValueOnce(
      OPENAPI_ENVELOPE({ success: true, results: [] }),
    );
    const result = await fetchDirectoryRawFileCount({ botId: 'bot-1', rulePath: 'workspace/logs' });
    expect(result).toMatchObject({ kind: 'failed', errorText: '当前没有可统计的运行实例，请重试' });
  });

  it('success 实例缺完整性字段对（旧形态）→ 计数不可信，判 failed', async () => {
    botFileCountController.getBotFileCount.mockResolvedValueOnce(
      OPENAPI_ENVELOPE({
        success: true,
        results: [
          { provider: 'baas', instance_id: 'i-1', status: 'success', file_count: 5, skills_local_file_count: null },
        ],
      }),
    );
    const result = await fetchDirectoryRawFileCount({ botId: 'bot-1', rulePath: 'workspace/logs' });
    expect(result).toMatchObject({ kind: 'failed', errorText: '统计数据不可用，请确认运行环境版本' });
  });

  it('传输异常 → failed 且保留 HTTP 状态码（504 用于「文件数过多」判定）', async () => {
    botFileCountController.getBotFileCount.mockRejectedValue(
      new BackendRequestError('504 Gateway Timeout', {
        status: 504,
        apiPath: '/openapi/v1/bots/bot-1/file-count',
      }),
    );
    const result = await fetchDirectoryRawFileCount({ botId: 'bot-1', rulePath: 'workspace/huge' });
    expect(result).toMatchObject({ kind: 'failed', httpStatus: 504 });
  });
});


it('默认构建模式原样保留但与用户 paths 分开', async () => {
  serviceBotOpsController.getBuildIgnoreRules.mockResolvedValue({
    success: true, data: { paths: ['workspace/private'], revision: 1,
      engine_type: 'claude_code', default_excludes: ['workspace/*/.git/', '/skills-repo'] },
  });
  const snapshot = await fetchBuildIgnoreRules('bot-1', 'entity-1');
  expect(snapshot.paths).toEqual(['workspace/private']);
  expect(snapshot.defaultExcludes).toEqual(['workspace/*/.git/', '/skills-repo']);
});
