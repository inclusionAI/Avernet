/**
 * bcn/card.ts —— 合成卡拼装器 slot + 声明面校验(spec D6;任务组 6.2/6.4)。
 * ============================================================================
 * D6 决议:不做网络探测(fetchCard 流程砍掉)。卡片由连接信息签发的 URL 经
 * 本拼装器合成:supportedInterfaces[0].url 注入终结地址(0.2 客户端
 * client.agent(card) 的可达面,interface 过滤判据 = JSONRPC/1.0 candidate,
 * bcnlib client/index.ts:369-371);capabilities.extensions 是后端合同
 * slot——9.1 连接信息字段定稿后由下发面填入,定稿前默认值 = 现行已核实的
 * 必需声明(EXT_HITL_V1,declared-only:required:false——required:true 会
 * 触发 SDK EXTENSION_SUPPORT_REQUIRED 拒绝,model.ts:114 头注同源)。
 *
 * 声明面失真的权威裁决在 SDK 扩展协商(Risk 面:connect 期协商失败客户端
 * 拒,合成卡不冒充探测结论),validateBcnCardDeclarations 只保 fail-closed
 * 前置门:所需声明缺位 → 会话留 v3(bootstrap 分叉消费,decide(false))。
 */
import { Scenario, type ScenarioResult } from '@avernet/a2a-chat-client';
import { EXT_HITL_V1, type AgentCard, type AgentExtension } from './model';

/** 合成卡注入 slot:URL 必填(服务端签发 base 派生),声明面缺省走必需声明。 */
export interface BcnCardSlot {
  /** 终结服务地址(9.1 定稿前 = 服务端签发 a2aBaseUrl 派生 rpcUrl)。 */
  readonly rpcUrl: string;
  /** 声明面 slot:后端合同字段定稿后由连接信息接口下发(任务 9.1 填空)。 */
  readonly declaredExtensions?: readonly AgentExtension[];
}

/** 缺省声明 = 现行已知必需面:HITL(审批可中途触发,spec §3 #4 启用前置)。 */
const DEFAULT_DECLARED_EXTENSIONS: readonly AgentExtension[] = [
  { uri: EXT_HITL_V1 },
];

/** 合成卡拼装器(D6:取代 fetchCard 探测的本地合成面)。 */
export function assembleBcnAgentCard(slot: BcnCardSlot): AgentCard {
  return {
    supportedInterfaces: [
      {
        url: slot.rpcUrl,
        protocolBinding: 'JSONRPC',
        protocolVersion: '1.0',
      },
    ],
    capabilities: {
      streaming: true,
      extensions: slot.declaredExtensions ?? DEFAULT_DECLARED_EXTENSIONS,
    },
  };
}

/**
 * 合成卡声明面校验(任务组 6.4,fail-closed 前置门;判据与 SDK agent() 的
 * candidate 过滤面同源,不对齐即本地拒绝、不把坏卡递到 wire):
 *   全场景共通:supportedInterfaces 须有 JSONRPC/1.0 candidate
 *   (无 → no_jsonrpc_interface,原路不达 wire);
 *   STREAM:capabilities.streaming !== true → not_streaming(pkg 同 reason 面);
 *   RECOVERY:subscribe 是 0.2 核心面(core/v1.md),卡面无声明位 → 无可校;
 *   HITL:EXT_HITL_V1 未声明 → missing_hitl_extension。
 */
export function validateBcnCardDeclarations(
  card: AgentCard,
  scenarios: readonly Scenario[] = [
    Scenario.STREAM,
    Scenario.RECOVERY,
    Scenario.HITL,
  ],
): ScenarioResult[] {
  const hasCandidate =
    Array.isArray(card.supportedInterfaces) &&
    card.supportedInterfaces.some(
      (i) => i.protocolBinding === 'JSONRPC' &&
        (!i.protocolVersion || i.protocolVersion === '1.0'),
    );
  const declaredUris = new Set(
    (card.capabilities?.extensions ?? []).map((e) => e.uri),
  );
  return scenarios.map((scenario): ScenarioResult => {
    const fail = (reason: string): ScenarioResult => ({
      scenario,
      ok: false,
      reason,
    });
    if (!hasCandidate) return fail('no_jsonrpc_interface');
    if (scenario === Scenario.STREAM) {
      return card.capabilities?.streaming === true
        ? { scenario, ok: true }
        : fail('not_streaming');
    }
    if (scenario === Scenario.HITL) {
      return declaredUris.has(EXT_HITL_V1)
        ? { scenario, ok: true }
        : fail('missing_hitl_extension');
    }
    return { scenario, ok: true };
  });
}
