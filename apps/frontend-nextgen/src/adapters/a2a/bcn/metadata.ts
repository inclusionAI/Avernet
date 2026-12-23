/**
 * bcn/metadata.ts —— 随行载荷拼装器 + 鉴权头工厂(spec D7/D8;任务组 5)。
 * ============================================================================
 * 载荷面(ocb 反馈对齐 B6 决议 §3/§4):promptFileRefs/resourceReferences/
 * panelContext(键名沿 WS 时代字段名,零翻译成本)经本装配器进**请求级**
 * metadata;体积/键名硬约束(bcnlib proto_json.ts:238/240-243,前端已核实)
 * 在出口统一拦:≤ 64 KiB JSON、part 级/message 级/请求级各自独立计(本守卫
 * 只计装配出的请求级对象;text part 的 `{}` 是独立预算,不受此影响)。
 *
 * fail-closed 优先(D7,ws-to-a2a 分析 §2.1.1:能拦住的缺口是安全的,静默
 * 丢才是危险的):host 经 config.metadataAssembler 注入自定义拼装时,产物
 * 同过出口守卫——越界即 typed 拒绝,不静默降级。
 *
 * 附件承载口径未定(bcnlib 反馈遗留项:预上传+引用 vs metadata 上限),
 * provider 侧 typed 拒绝守卫持续生效(provider.ts gateUnsupportedPayload);
 * 后端口径定稿后填 slot(§9)。
 *
 * 鉴权(D8):x-iam-token 按 header 路线走 port 的 headersProvider 逐请求
 * 取鲜通道(createBcnIamHeadersProvider,token 通道与 openclaw 面
 * credentialProvider/iamTokenGetter 同源口径);metadata 承载位是后端改口
 * slot——若定稿改 metadata,只需在本文件装配出口一处加装,header 路线撤
 * 接线即可(单点改装,signature 不动)。
 */
import type { A2aOpenClawInput } from '@avernet/a2a-chat-client';
import type { BcnHeadersProvider } from './port';
import type { JsonValue, Metadata } from './model';

/** 单 metadata 对象体积上限(bcnlib proto_json.ts:238 同源,64 KiB)。 */
export const BCN_METADATA_MAX_BYTES = 65_536;

/** bcnlib proto_json.ts:22 bytes():UTF-8 字节数(非字符数,CJK 面照此计)。 */
const utf8Bytes = (text: string): number => new TextEncoder().encode(text).length;

/**
 * 序列化体积(bcnlib proto_json.ts:30 jsonSize 同源镜像):转义序列按服务
 * 端解码占位归一——`\"`/`\\`/`\/` 保留两字符,b/f/n/r/t 折算 `\u0000`(六字符占位)。阈值判定必须与 wire 侧守卫同公式,不然会出现"本地放行、服务端
 * RESERVED 拒单"的双口径裂缝。
 */
export const bcnJsonSize = (value: unknown): number =>
  utf8Bytes(
    JSON.stringify(value).replace(/\\(?:["\\/]|[bfnrt])/g, (x) =>
      '"\\/'.includes(x[1]) ? x : '\\u0000',
    ),
  );

/** bcnlib proto_json.ts:240-243 保留键规则:`bcn`/`bcn_` 前缀键禁写(outbound)。 */
const RESERVED_KEY = /^bcn(?:_|$)/i;
/** 含 `:` 的键必须是 URI 形态(http(s):// 或 urn: 前缀)。 */
const URI_KEY = /^(?:https?:\/\/|urn:)/i;

export const A2A_METADATA_OVERSIZE_MESSAGE =
  '消息随行元数据超出 64KiB 上限，请精简会话引用或面板上下文后重试';
export const A2A_METADATA_KEY_INVALID_MESSAGE =
  '消息随行元数据键名违反协议保留规则，请检查接入配置后重试';

/** 出站守卫 typed 拒绝面:kind 用 'rpc'(客户端造词面,非 wire 硬失败——
 * 与 provider 侧 attachments/inject 拒绝同构,不进宿主 locked-v3 锁候选)。 */
export interface BcnMetadataFailure {
  readonly kind: 'rpc';
  readonly reason: 'metadata_oversize' | 'metadata_key_invalid';
}

/** 默认拼装器(D7 单一出口的默认实现):v3 参数面三字段按 WS 时代键名搬入
 * 请求级 metadata。空载荷返回空对象(provider 侧不随行 metadata 字段)。
 * 守卫不嵌在装配内——出口统一拦,host 自定义拼装同规。 */
export function assembleBcnMetadata(params: A2aOpenClawInput): Metadata {
  const metadata: Record<string, JsonValue> = {};
  const fileRefs: Array<[string, unknown]> = [
    ['resourceReferences', params.resourceReferences],
    ['promptFileRefs', params.promptFileRefs],
  ];
  for (const [key, refs] of fileRefs) {
    if (Array.isArray(refs) && refs.length > 0) {
      metadata[key] = refs as JsonValue;
    }
  }
  if (typeof params.panelContext === 'object' && params.panelContext !== null) {
    metadata.panelContext = params.panelContext as JsonValue;
  }
  return metadata;
}

/** 出口守卫:超限/键名违规 typed 拒绝(Error.failure 携 BcnMetadataFailure)。
 * provider 在出站前(未占请求槽、零 wire 出站)调用,拒绝经 onError 播报。 */
export function assertBcnMetadataShippable(metadata: Metadata): void {
  if (bcnJsonSize(metadata) > BCN_METADATA_MAX_BYTES) {
    throw Object.assign(new Error(A2A_METADATA_OVERSIZE_MESSAGE), {
      failure: { kind: 'rpc', reason: 'metadata_oversize' } as BcnMetadataFailure,
    });
  }
  for (const key of Object.keys(metadata)) {
    if (RESERVED_KEY.test(key) || (key.includes(':') && !URI_KEY.test(key))) {
      throw Object.assign(new Error(A2A_METADATA_KEY_INVALID_MESSAGE), {
        failure: {
          kind: 'rpc',
          reason: 'metadata_key_invalid',
        } as BcnMetadataFailure,
      });
    }
  }
}

/**
 * x-iam-token 鉴权头工厂(D8 header 路线):逐请求取鲜,**禁止缓存**——
 * token 新鲜性由 getter 通道保证(与 pkg A2AProvider.resolveIamToken 每次
 * 请求重读同源口径);getter 依 host 的 credentialProvider/xIAMToken 通道
 * 注入(botChatProvider 先例)。undefined → 空头集:匿名/未登录出站照常,
 * 鉴权结局由服务端定义。
 */
export function createBcnIamHeadersProvider(
  getToken: () => Promise<string | undefined>,
): BcnHeadersProvider {
  return async (): Promise<Record<string, string>> => {
    const token = await getToken();
    return token === undefined ? {} : { 'x-iam-token': token };
  };
}
