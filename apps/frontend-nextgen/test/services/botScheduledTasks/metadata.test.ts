import { sendRoutineRequest } from '@/services/botScheduledTasks/http';
import { loadRoutineContext } from '@/services/botScheduledTasks/metadata';
import type { RoutineStage } from '@/services/botScheduledTasks/types';

jest.mock('@/services/botScheduledTasks/http', () => ({ sendRoutineRequest: jest.fn() }));

// /containers 只报告线上容器，且描述的是 Bot 本身的线上运行属性。链接的
// runtime_stage 只是列表筛选/查看上下文（草稿/预发实例没有清单接口），不能据此
// 跳过查询——否则从草稿/预发筛选入口创建线上目标时拿不到实例清单，多实例 Bot
// 无法选择运行实例。
const sendMock = sendRoutineRequest as unknown as jest.Mock;
const botDetail = (overrides: Record<string, unknown>) => ({
  bot_id: 'b1',
  bot_name: 'Bot',
  owner_id: 'u1',
  bot_type: 'service',
  // 目录接口随 Bot 记录下发 call_type；缺省夹具代表当前后端的 owner 模式响应。
  call_type: 'owner',
  engine: 'openclaw',
  status: 'ACTIVE',
  ...overrides,
});
const mockTransport = (bot: Record<string, unknown>) =>
  sendMock.mockImplementation(async (url: string) => {
    if (url.endsWith('/containers')) return { instances: [{ id: 'c1' }, { id: 'c2' }, {}] };
    return bot;
  });
const containerCalled = () =>
  sendMock.mock.calls.some(([url]) => typeof url === 'string' && url.includes('/containers'));
const callerContextCalled = () =>
  sendMock.mock.calls.some(([url]) => typeof url === 'string' && url.endsWith('/caller-context'));
const load = (stage?: RoutineStage) => loadRoutineContext({ botId: 'b1', userId: 'u1', entityId: 'u1', stage });

beforeEach(() => {
  sendMock.mockReset();
});

it.each(['draft', 'verify', undefined] as const)(
  '任何链接阶段（%s）都请求线上容器清单，填充 online 实例',
  async (stage) => {
    mockTransport(botDetail({}));
    const context = await load(stage);
    expect(containerCalled()).toBe(true);
    expect(context.environments[2].instances).toEqual(['c1', 'c2']);
    // 草稿/预发从未获得这份清单：线上 UUID 不得复用给其他环境。
    expect(context.environments[0].instances).toEqual([]);
  },
);

it('线上阶段请求线上容器并填充 online 实例清单', async () => {
  mockTransport(botDetail({}));
  const context = await load('online');
  expect(containerCalled()).toBe(true);
  expect(context.environments[2].instances).toEqual(['c1', 'c2']);
});

it('teclaw 引擎即使线上阶段也不复用该接口', async () => {
  mockTransport(botDetail({ engine: 'teclaw' }));
  await load('online');
  expect(containerCalled()).toBe(false);
});

it('Caller 判定读详情记录列，不再请求 caller-context', async () => {
  mockTransport(botDetail({ call_type: 'caller' }));
  const context = await load('online');
  expect(callerContextCalled()).toBe(false);
  expect(context.caller_mode).toBe(true);
});

it('Caller 模式只开放正式运行环境，且不读取线上容器清单', async () => {
  mockTransport(botDetail({ call_type: 'caller' }));
  const context = await load('online');
  expect(containerCalled()).toBe(false);
  expect(context.environments[0].reason).toBe('Caller 模式仅支持正式运行环境');
  expect(context.environments[2].reason).not.toBe('Caller 模式仅支持正式运行环境');
});

it('call_type 为 owner 或缺省时按 owner 处理并读取线上容器；缺省时给出告警', async () => {
  mockTransport(botDetail({ call_type: 'owner' }));
  const owner = await load('online');
  expect(owner.caller_mode).toBe(false);
  expect(owner.warning).toBeUndefined();
  mockTransport(botDetail({ call_type: undefined }));
  const missing = await load('online');
  expect(missing.caller_mode).toBe(false);
  expect(containerCalled()).toBe(true);
  expect(missing.warning).toContain('Caller 配置缺失');
});

it('非法 call_type 归一为 owner 并给出告警，不阻断上下文', async () => {
  mockTransport(botDetail({ call_type: 'not-a-known-mode' }));
  const context = await load('online');
  expect(context.caller_mode).toBe(false);
  expect(context.warning).toContain('Caller 配置缺失');
  expect(context.supported).toBe(true);
});

it('非服务 Bot 即使记录列为 caller 也按 owner 处理', async () => {
  mockTransport(botDetail({ bot_type: 'personal', call_type: 'caller' }));
  const context = await load('online');
  expect(context.caller_mode).toBe(false);
});

it('仅草稿态时允许空线上清单，仍保留草稿管理能力', async () => {
  mockTransport(botDetail({}));
  sendMock.mockImplementation(async (url: string) => {
    if (url.endsWith('/containers')) return { instances: [] };
    return botDetail({});
  });
  const context = await load('draft');
  expect(sendMock).toHaveBeenCalledWith(expect.stringMatching(/\/containers$/), {
    params: expect.objectContaining({ allow_unpublished: true }),
  });
  expect(context.environments[2].instances).toEqual([]);
  expect(context.warning).toBeUndefined();
  expect(context.can_manage).toBe(true);
  expect(context.supported).toBe(true);
});

it('线上清单的真实读取故障仍显示提示，不中断草稿上下文', async () => {
  sendMock.mockImplementation(async (url: string) => {
    if (url.endsWith('/containers')) throw new Error('provider unavailable');
    return botDetail({});
  });
  const context = await load('draft');
  expect(context.warning).toContain('生产运行实例暂不可读取');
  expect(context.can_manage).toBe(true);
});
