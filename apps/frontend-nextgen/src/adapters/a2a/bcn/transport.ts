/**
 * bcn/transport.ts —— BCN 0.2 六态接线(spec D6;任务组 6.3/6.4)。
 * ============================================================================
 * 由宿主 bootstrap.ts 的子开关缝隙分叉调用(不新增宿主文件,工厂分叉是
 * 本 change 存量改动的唯一授权面)。六态口径与老路同源复用:
 *   · 选择缓存/页级键:同一 TransportChoiceCache,A2A_CHOICE_SESSION_KEY
 *     页级决策 + rpcUrl(endpointBase)键位上下文口径逐字复用——宿主
 *     rollbackTransportForNewRun 的发送边界重估、isSendBannedForSession 的
 *     禁令查询都按同一 rpcUrl 寻址,键位漂移即断禁令/锁面;
 *   · locked-v3:唯一来源仍是运行期 wire 级 typed 硬失败(provider
 *     notifyHardFailure → 本处 isLockCandidateError 收敛 markLocked);
 *   · 灰度否决:a2aWithheld → 稳定 v3(缓存不动,refused 非探测结论);
 *   · probe-v3 = 「校验未过,下次构建重估」:BCN 无网络探测,决策是同步面
 *     ——不搞 legacy 两段式 prewarm(那是 fetchCard 异步探测的产物),
 *     单次调用完成校验+构造,配置修正后下一轮构建天然翻案。
 *
 * 与老路的刻意差异(声明,非疏漏):
 *   · 只认服务端签发 a2aBaseUrl——BCN 0.2 服务是独立部署面,v3 WS host 的
 *     /rpc 是老方言终结点,拿 ws url 推导会造出「把 0.2 帧发给老端点」的
 *     假地址,推导兜底砍掉,缺签发即留 v3(fail-closed,不落缓存);
 *   · port factory 注册缝(spec D2 内源适配器落点,任务组 8):开源核树无
 *     真 SDK,registerBcnPortFactory 未注册即留 v3——实现缺位不是 endpoint
 *     结论,不落缓存;注册后下一轮构建立达。
 */
import {
  isLockCandidateError,
  resolveA2aUrls,
  Scenario,
  type A2aBootstrapConfig,
  type SendBanRegistry,
  type SdkParserFactory,
  type TransportChoiceCache,
} from '@avernet/a2a-chat-client';
import {
  assembleBcnAgentCard,
  validateBcnCardDeclarations,
  type BcnCardSlot,
} from './card';
import { createBcnIamHeadersProvider } from './metadata';
import { BcnA2AProvider, type BcnProviderConfig } from './provider';
import type { BcnAgentPortFactory } from './port';

// ─── port factory 注册缝(内源覆盖树 boot 注入;开源核默认无) ────────────

let registeredPortFactory: BcnAgentPortFactory | null = null;

/**
 * 注册真 SDK 的 port 工厂(内源镜像树由 bcnSdkAdapter boot 时调,任务组 8)。
 * 传 null = 注销(测试隔离清理位;生产面注册一次后不撤)。
 */
export function registerBcnPortFactory(factory: BcnAgentPortFactory | null): void {
  registeredPortFactory = factory;
}

// ─── 六态接线(bootstrap 工厂缝隙的消费体) ────────────────────────────────

/** bootstrap 缝隙传入的宿主单例池(值由宿主注入口供给,bcn/ 不上引)。 */
export interface BcnTransportParams {
  readonly providerConfig: A2aBootstrapConfig;
  readonly choiceCache: TransportChoiceCache;
  /** 页级选择缓存键(老路口径:A2A_CHOICE_SESSION_KEY;会话真实键另走 cfg) */
  readonly sessionKey: string;
  readonly parserFactory: SdkParserFactory;
  /** app 级共享禁令注册表(与 getSendBanRegistry() 同实例,键位互通) */
  readonly sendBan: SendBanRegistry;
  /**
   * 合成卡声明面 slot(任务 9.1 填空位):缺省走 bcn/card.ts 默认声明;
   * 后端合同字段定稿后由连接信息接口下发面注入。
   */
  readonly cardSlot?: BcnCardSlot;
}

/**
 * BCN 传输的同步六态决策(deviation 注记:单相制,无 prewarm):
 *   开关类门(主开关/灰度)在 bootstrap 缝隙已过,本函数从 url 形状面续判——
 *   withheld / 无签发 a2aBaseUrl / url 非法 → null 缓存不动;
 *   locked-v3 → null(锁吸收,页内最高优先级);
 *   port factory 未注册 → null(实现缺位,不落缓存,注册后立达);
 *   声明面缺项(STREAM/RECOVERY/HITL 校验未过)→ decide(false)=probe-v3,
 *     null(配置修正后下轮构建翻案);
 *   全过 → decide(true),返回锁定订阅+禁令单例注入的 BcnA2AProvider。
 */
export function buildBcnTransportChoice(
  params: BcnTransportParams,
): BcnA2AProvider | null {
  const { providerConfig, choiceCache, sessionKey, parserFactory, sendBan, cardSlot } = params;
  if (providerConfig.a2aWithheld) return null;
  // 只认服务端签发 a2aBaseUrl(头注:ws 推导兜底砍掉,fail-closed)
  if (typeof providerConfig.a2aBaseUrl !== 'string' || providerConfig.a2aBaseUrl === '') {
    return null;
  }
  let rpcUrl: string;
  try {
    rpcUrl = resolveA2aUrls(providerConfig).rpcUrl;
  } catch {
    return null;
  }
  if (choiceCache.get(sessionKey, rpcUrl)?.kind === 'locked-v3') return null;
  const portFactory = registeredPortFactory;
  if (portFactory === null) return null; // 实现缺位非 endpoint 结论,不落缓存
  const card = assembleBcnAgentCard(cardSlot ?? { rpcUrl });
  const failed = validateBcnCardDeclarations(card, [
    Scenario.STREAM,
    Scenario.RECOVERY,
    Scenario.HITL,
  ]).filter((r) => !r.ok);
  if (failed.length > 0) {
    choiceCache.decide(sessionKey, rpcUrl, false); // probe-v3(可翻案,永不锁)
    return null;
  }
  choiceCache.decide(sessionKey, rpcUrl, true);
  // token 承载(D8):headersProvider 闭包持 bcnConfig 同一引用——宿主的
  // updateProviderIamToken duck-write 直写 config.xIAMToken,闭包逐请求
  // 重读(动态 iamTokenGetter 优先、回落静态 xIAMToken,pkg 同口径)。
  const bcnConfig: BcnProviderConfig = {
    portFactory,
    portConfig: {
      card,
      headersProvider: createBcnIamHeadersProvider(async () => {
        if (bcnConfig.iamTokenGetter) {
          return (await bcnConfig.iamTokenGetter()) ?? bcnConfig.xIAMToken;
        }
        return bcnConfig.xIAMToken;
      }),
    },
    parserFactory,
    sendBanEndpoint: rpcUrl,
    sendBan,
    ...(providerConfig.sendBanScopeId !== undefined
      ? { sendBanScopeId: providerConfig.sendBanScopeId }
      : {}),
    ...(providerConfig.sessionKey !== undefined
      ? { sessionKey: providerConfig.sessionKey }
      : {}),
    ...(providerConfig.enableThinkingTag !== undefined
      ? { enableThinkingTag: providerConfig.enableThinkingTag }
      : {}),
    ...(providerConfig.fallbackMessage !== undefined
      ? { fallbackMessage: providerConfig.fallbackMessage }
      : {}),
    ...(providerConfig.xIAMToken !== undefined
      ? { xIAMToken: providerConfig.xIAMToken }
      : {}),
    ...(providerConfig.iamTokenGetter !== undefined
      ? { iamTokenGetter: providerConfig.iamTokenGetter }
      : {}),
  };
  const provider = new BcnA2AProvider(bcnConfig);
  // 运行期锁定订阅(与宿主 buildA2AProvider 同一判据面):wire 级 typed
  // 硬失败(auth/protocol)→ locked-v3。BCN kind/reason 双轴已在 provider
  // toHostFailure 折算进 pkg kind 面,本处不再二次翻译。
  provider.subscribeToConnectionStatus((event) => {
    if (event.status === 'error' && isLockCandidateError(event.error)) {
      choiceCache.markLocked(sessionKey, rpcUrl);
    }
  });
  return provider;
}
