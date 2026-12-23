/**
 * bcn transport —— BCN 0.2 六态接线钉板(spec D6;任务组 6.3/6.4)。
 * ============================================================================
 * 决策表(头注口径逐条对应):注册缝缺位/灰度否决/无签发 url/非法 url
 * → null 缓存不动;locked-v3 → null(锁吸收);声明面缺项 → probe-v3
 * + null(下轮重估翻案);全过 → decide(true) + provider 注入锁订阅/禁令
 * 单例/token 通道。锁写路径用 wire 级 auth 硬失败全链(provider.request
 * → notifyHardFailure → isLockCandidateError → markLocked)驱动。
 */
import {
  A2A_CHOICE_SESSION_KEY,
  TransportChoiceCache,
  createSendBanRegistry,
  type A2aBootstrapConfig,
} from '@avernet/a2a-chat-client';
import {
  buildBcnTransportChoice,
  registerBcnPortFactory,
  type AgentExtension,
  type BcnA2AProvider,
  type BcnPortConfig,
} from '@/adapters/a2a/bcn';
import { createTcChatParserFactory } from '@/adapters/a2a/tcChatParser';
import {
  err,
  FakeBcnPort,
  snapshotOf,
  type FakeStreamScript,
} from './helpers';

const RPC_URL = 'https://bcn.example.com/rpc';

function baseConfig(over: Partial<A2aBootstrapConfig> = {}): A2aBootstrapConfig {
  return {
    url: 'wss://host.example.com/api/bot/ws',
    a2aBaseUrl: 'https://bcn.example.com',
    sessionKey: 's1',
    ...over,
  } as A2aBootstrapConfig;
}

interface Fixture {
  choiceCache: TransportChoiceCache;
  portConfigs: BcnPortConfig[];
  build: (
    cfg: A2aBootstrapConfig,
    opts?: { cardslot?: { declaredExtensions: readonly AgentExtension[] } },
  ) => ReturnType<typeof buildBcnTransportChoice>;
}

/** 注册捕获面 port 工厂(开源核树的内源注入缝挡板)+ 独立面单例池。 */
function makeFixture(scripts: readonly FakeStreamScript[] = []): Fixture {
  const choiceCache = new TransportChoiceCache();
  const portConfigs: BcnPortConfig[] = [];
  registerBcnPortFactory((config) => {
    portConfigs.push(config);
    return new FakeBcnPort(scripts);
  });
  const build = (
    cfg: A2aBootstrapConfig,
    opts: { cardslot?: { declaredExtensions: readonly AgentExtension[] } } = {},
  ) =>
    buildBcnTransportChoice({
      providerConfig: cfg,
      choiceCache,
      sessionKey: A2A_CHOICE_SESSION_KEY,
      parserFactory: createTcChatParserFactory(),
      sendBan: createSendBanRegistry(),
      ...(opts.cardslot !== undefined ? { cardSlot: { rpcUrl: RPC_URL, ...opts.cardslot } } : {}),
    });
  return { choiceCache, portConfigs, build };
}

afterEach(() => {
  registerBcnPortFactory(null); // 模块级注册缝:测试间隔离清位
});

describe('BCN 六态决策表(单相制:无 prewarm,同步完成校验+构造)', () => {
  it('port factory 未注册 → null 且缓存不动(实现缺位非 endpoint 结论)', () => {
    const choiceCache = new TransportChoiceCache();
    const provider = buildBcnTransportChoice({
      providerConfig: baseConfig(),
      choiceCache,
      sessionKey: A2A_CHOICE_SESSION_KEY,
      parserFactory: createTcChatParserFactory(),
      sendBan: createSendBanRegistry(),
    });
    expect(provider).toBeNull();
    expect(
      choiceCache.get(A2A_CHOICE_SESSION_KEY, RPC_URL),
    ).toBeUndefined();
  });

  it('灰度否决(a2aWithheld)→ null;缺签发 a2aBaseUrl/非法形态 → null 缓存不动', () => {
    const f = makeFixture();
    expect(f.build(baseConfig({ a2aWithheld: true }))).toBeNull();
    expect(f.build(baseConfig({ a2aBaseUrl: undefined }))).toBeNull();
    expect(f.build(baseConfig({ a2aBaseUrl: 'ftp://x/y' }))).toBeNull();
    expect(
      f.choiceCache.get(A2A_CHOICE_SESSION_KEY, RPC_URL),
    ).toBeUndefined();
  });

  it('locked-v3 → null(锁吸收,页内最高优先级)', () => {
    const f = makeFixture();
    f.choiceCache.set(A2A_CHOICE_SESSION_KEY, RPC_URL, 'locked-v3');
    expect(f.build(baseConfig())).toBeNull();
    expect(
      f.choiceCache.get(A2A_CHOICE_SESSION_KEY, RPC_URL)?.kind,
    ).toBe('locked-v3');
  });

  it('声明面缺项 → probe-v3 + null;下轮重估(同步单相制)天然翻案', () => {
    const f = makeFixture();
    // cardSlot 覆盖 = 后端合同下发面失真(9.1 注入位)打击面
    expect(
      f.build(baseConfig(), { cardslot: { declaredExtensions: [] } }),
    ).toBeNull();
    expect(
      f.choiceCache.get(A2A_CHOICE_SESSION_KEY, RPC_URL)?.kind,
    ).toBe('probe-v3');
    // 不再覆盖 → 默认必需声明放行 → decide(true) + 构造(probe-v3 翻案)
    const provider = f.build(baseConfig());
    expect(provider?.isA2aProvider).toBe(true);
    expect(
      f.choiceCache.get(A2A_CHOICE_SESSION_KEY, RPC_URL)?.kind,
    ).toBe('a2a');
  });

  it('全过 → decide(true) + 构造:合成卡 URL 注入/candidates 面/键位落账', async () => {
    const f = makeFixture();
    const provider = f.build(baseConfig());
    expect(provider).not.toBeNull();
    expect(
      f.choiceCache.get(A2A_CHOICE_SESSION_KEY, RPC_URL)?.kind,
    ).toBe('a2a');
    expect(
      (provider as unknown as { config: { sendBanEndpoint: string } }).config
        .sendBanEndpoint,
    ).toBe(RPC_URL);
  });
});

describe('锁面:wire 级 auth 硬失败 → markLocked(与老路同判据面)', () => {
  it('request 全链 auth 拒单后,下一轮构建被锁吸收为 null', async () => {
    const f = makeFixture([
      {
        // 首帧即拒 → 锚不落位(不触发自动恢复轮),completion 同源拒绝:
        // request catch → notifyHardFailure(auth)→ 本处锁订阅收敛 markLocked
        firstTask: snapshotOf('task-1', 'FAILED'),
        rejectFirstWith: err('REJECTED', 'UNAUTHENTICATED'),
      },
    ]);
    const provider = f.build(baseConfig()) as BcnA2AProvider;
    await provider.connect();
    await provider
      .request({ query: 'q' })
      .catch(() => undefined); // 拒单上半浮:request 语义由 provider.test 钉板
    expect(
      f.choiceCache.get(A2A_CHOICE_SESSION_KEY, RPC_URL)?.kind,
    ).toBe('locked-v3');
    expect(f.build(baseConfig())).toBeNull(); // 锁吸收后续构建
  });
});

describe('token 通道(D8:headersProvider 逐请求取鲜,宿主 duck-write 口径)', () => {
  it('构造时注入 x-iam-token;宿主 config.xIAMToken duck-write 后下轮请求取新', async () => {
    const f = makeFixture();
    const provider = f.build(baseConfig({ xIAMToken: 't1' })) as BcnA2AProvider;
    await provider.connect();
    const captured = f.portConfigs[0];
    expect(await captured.headersProvider()).toEqual({ 'x-iam-token': 't1' });
    // 宿主 botChatProvider.updateProviderIamToken 的 duck-write 面:
    // mutable.config.xIAMToken 直写(老 A2AProvider 同款),闭包重读生效
    (provider as unknown as { config: { xIAMToken?: string } }).config.xIAMToken = 't2';
    expect(await captured.headersProvider()).toEqual({ 'x-iam-token': 't2' });
  });
});
