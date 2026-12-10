/**
 * trialPublishPreflight 纯函数测试（spec: servicebot-trial-publish-file-check-nextgen）
 * 四结局：direct-publish / remind / failed / not-deployed（双降级支线）。
 * 阈值口径：取最大单实例计数 > 6000（workspace 副本不相加）；partial 下界 ≤ 6000
 * 并入数量合理确认弹窗，> 6000 才提醒（拍板 2026-12-12；阈值 3000→6000 需求变更 2026-12-10）。
 */
import type {
  BotFileCountData,
  BotFileCountInstance,
} from '@/services/backendApi/bots/botFileCountController';
import {
  PUBLISH_RESOURCE_ROOT_DIR,
  normalizeTrialPublishPreflight,
  TRIAL_FILE_WARNING_THRESHOLD,
} from '@/services/botWorkshop/trialPublishPreflight';
import { describe, expect, it } from '@jest/globals';

function successInstance(overrides: Partial<BotFileCountInstance> = {}): BotFileCountInstance {
  return {
    provider: 'baas',
    binding_id: 1,
    instance_id: 'instance-a',
    status: 'success',
    file_count: 10,
    skills_local_file_count: 2,
    complete: true,
    timed_out: false,
    ...overrides,
  };
}

function failedInstance(overrides: Partial<BotFileCountInstance> = {}): BotFileCountInstance {
  return {
    provider: 'baas',
    instance_id: 'instance-b',
    status: 'timeout',
    file_count: null,
    skills_local_file_count: null,
    error_code: 'timeout',
    ...overrides,
  };
}

function data(results: BotFileCountInstance[], overrides: Partial<BotFileCountData> = {}): BotFileCountData {
  return {
    success: true,
    stage: 'draft',
    path: PUBLISH_RESOURCE_ROOT_DIR,
    request_id: 'req-1',
    timeout_seconds: 2,
    results,
    count_mode: 'effective',
    rule_source: 'build_ignore',
    ignore_revision: 3,
    ...overrides,
  } as BotFileCountData;
}

const request404 = Object.assign(new Error('not found'), { status: 404 });
const request500 = Object.assign(new Error('server error'), { status: 500 });
const request403 = Object.assign(new Error('Forbidden'), { status: 403, message: '无权限执行该操作' });

describe('trialPublishPreflight — 阈值边界', () => {
  it('阈值常量 = 6000（用户确认门槛，需求变更 2026-12-10）', () => {
    expect(TRIAL_FILE_WARNING_THRESHOLD).toBe(6000);
  });

  it('全部实例完整且数量 ≤ 阈值 → direct-publish', () => {
    const outcome = normalizeTrialPublishPreflight({ data: data([successInstance({ file_count: 1000 })]) });
    expect(outcome.kind).toBe('direct-publish');
  });

  it('任一实例数量 = 阈值+1 → remind', () => {
    const outcome = normalizeTrialPublishPreflight({
      data: data([
        successInstance({ file_count: 999 }),
        successInstance({ instance_id: 'instance-c', file_count: TRIAL_FILE_WARNING_THRESHOLD + 1 }),
      ]),
    });
    expect(outcome.kind).toBe('remind');
  });

  it('direct-publish 结局保留逐实例行与数量', () => {
    const outcome = normalizeTrialPublishPreflight({ data: data([successInstance({ file_count: 5 })]) });
    if (outcome.kind !== 'direct-publish') throw new Error('expected direct-publish');
    expect(outcome.rows).toHaveLength(1);
    expect(outcome.rows[0]).toMatchObject({ instanceId: 'instance-a', kind: 'complete', count: 5 });
  });
});

describe('trialPublishPreflight — partial 语义', () => {
  const partialInstance = successInstance({ complete: false, timed_out: true, file_count: 20738 });

  it('partial 超阈值 → remind 且行 kind=partial', () => {
    const outcome = normalizeTrialPublishPreflight({ data: data([partialInstance]) });
    expect(outcome.kind).toBe('remind');
    if (outcome.kind !== 'remind') return;
    expect(outcome.rows[0]).toMatchObject({ kind: 'partial', count: 20738 });
  });

  it('partial 已统计 0：下界 ≤ 阈值并入确认弹窗（0/0 是部分结果，非完整零）', () => {
    const outcome = normalizeTrialPublishPreflight({
      data: data([successInstance({ complete: false, timed_out: true, file_count: 0, skills_local_file_count: 0 })]),
    });
    expect(outcome.kind).toBe('direct-publish');
    if (outcome.kind !== 'direct-publish') throw new Error('expected direct-publish');
    expect(outcome.rows[0].kind).toBe('partial');
  });

  it('partial 下界 ≤ 阈值并入确认弹窗（风险由用户点确认兜住，拍板 2026-12-12）', () => {
    const outcome = normalizeTrialPublishPreflight({
      data: data([successInstance({ complete: false, timed_out: true, file_count: 724 })]),
    });
    expect(outcome.kind).toBe('direct-publish');
  });

  it('partial 下界 > 阈值仍触发提醒', () => {
    const outcome = normalizeTrialPublishPreflight({
      data: data([successInstance({ complete: false, timed_out: true, file_count: TRIAL_FILE_WARNING_THRESHOLD + 1 })]),
    });
    expect(outcome.kind).toBe('remind');
  });
});

describe('trialPublishPreflight — 双降级支线（not-deployed）', () => {
  it('HTTP 404（新入口不存在）→ not-deployed/openapi-route-missing', () => {
    const outcome = normalizeTrialPublishPreflight({ error: request404 });
    expect(outcome).toMatchObject({ kind: 'not-deployed', reason: 'openapi-route-missing' });
  });

  it('全部 success 实例缺 complete/timed_out（旧引擎统计形态）→ not-deployed/legacy-engine-stat', () => {
    const legacy = (id: string): BotFileCountInstance =>
      successInstance({ instance_id: id, complete: undefined, timed_out: undefined });
    const outcome = normalizeTrialPublishPreflight({
      data: data([legacy('instance-a'), legacy('instance-b')]),
    });
    expect(outcome).toMatchObject({ kind: 'not-deployed', reason: 'legacy-engine-stat' });
  });

  it('混杂形态（部分 success 行缺字段）→ 缺字段行 invalid，整体 remind', () => {
    const outcome = normalizeTrialPublishPreflight({
      data: data([
        successInstance({ file_count: 100 }),
        successInstance({ instance_id: 'instance-old', complete: undefined, timed_out: undefined }),
      ]),
    });
    expect(outcome.kind).toBe('remind');
    if (outcome.kind !== 'remind') return;
    expect(outcome.rows.find((row) => row.instanceId === 'instance-old')?.kind).toBe('invalid');
  });
});

describe('trialPublishPreflight — failed 支线', () => {
  it('data=null（信封失败）→ failed 且带 message 文案', () => {
    const outcome = normalizeTrialPublishPreflight({ data: null, message: 'stage_not_bound' });
    if (outcome.kind !== 'failed') throw new Error('expected failed');
    expect(outcome.errorText).toContain('stage_not_bound');
  });

  it('results 为空 → failed', () => {
    const outcome = normalizeTrialPublishPreflight({ data: data([]) });
    expect(outcome.kind).toBe('failed');
  });

  it('非 404 请求失败（403/500）→ failed 带友好文案', () => {
    const outcome403 = normalizeTrialPublishPreflight({ error: request403 });
    const outcome500 = normalizeTrialPublishPreflight({ error: request500 });
    if (outcome403.kind !== 'failed' || outcome500.kind !== 'failed') throw new Error('expected failed');
    expect(outcome403.errorText.length).toBeGreaterThan(0);
    expect(outcome500.errorText.length).toBeGreaterThan(0);
  });

  it('非法组合 complete=true 且 timed_out=true → 行 invalid；唯一行即非法 → failed', () => {
    const outcome = normalizeTrialPublishPreflight({
      data: data([successInstance({ complete: true, timed_out: true, file_count: 5 })]),
    });
    expect(outcome.kind).toBe('failed');
  });

  it('非法行 + 可信行 → remind 提醒且可信行保留数量', () => {
    const outcome = normalizeTrialPublishPreflight({
      data: data([
        successInstance({ file_count: 100 }),
        successInstance({ instance_id: 'instance-x', complete: true, timed_out: true, file_count: 5 }),
      ]),
    });
    if (outcome.kind !== 'remind') throw new Error('expected remind');
    expect(outcome.rows.find((row) => row.instanceId === 'instance-x')?.kind).toBe('invalid');
    expect(outcome.rows.find((row) => row.instanceId === 'instance-a')?.count).toBe(100);
  });

  it('无任何可信数行（全部失败实例）→ failed', () => {
    const outcome = normalizeTrialPublishPreflight({ data: data([failedInstance()]) });
    expect(outcome.kind).toBe('failed');
  });

  it('混成功失败 → 提醒；成功行保留数量、失败行无数字兜底（外层 success=false 不丢结果）', () => {
    const outcome = normalizeTrialPublishPreflight({
      data: data([successInstance({ file_count: 9 }), failedInstance()], { success: false }),
    });
    if (outcome.kind !== 'remind') throw new Error('expected remind');
    // 失败行 kind=failed 且 count=null（无 0 兜底）；成功行保留 truthful 计数
    expect(outcome.rows.find((row) => row.instanceId === 'instance-b')).toMatchObject({
      kind: 'failed',
      count: null,
    });
    expect(outcome.rows.find((row) => row.instanceId === 'instance-a')?.count).toBe(9);
  });
});
