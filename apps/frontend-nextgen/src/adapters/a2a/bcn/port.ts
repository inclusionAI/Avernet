/**
 * bcn/port.ts —— 窄 port BcnAgentPort + 注入缝(spec D2 依赖倒置)。
 * ============================================================================
 * bcn/ 核心逻辑(provider/translate/recovery/assembler)全部对着本 port 写,
 * 开源核树以 port 假实现驱动全量单测(零 @alipay 依赖);真 SDK
 * (@alipay/bcn-a2a-agent-sdk)只存在于内源闭源镜像树 src/internal/
 * bcnSdkAdapter.ts,把 A2aAgentClient 适配到本面(任务组 8)。
 *
 * 方法面沿 RemoteAgent 固定方法子集(types.ts:625-654):
 *   stream/subscribe/getTask/cancelTask 四操作 + hitlReply 决议续答
 *   (hitl/v1.md §5) + headersProvider 逐请求鉴权头(D8)。
 * subscribe 语义恢复三分诊(spec D5)由 provider 侧消费:
 *   首帧 = 完整 Task 快照(core/v1.md:14),终态任务订阅被拒(-32004)。
 */
import type {
  A2aPart,
  AgentCard,
  HitlResponse,
  Metadata,
  StreamEvent,
  TaskSnapshot,
} from './model';

/**
 * 鉴权头逐请求取鲜通道(D8:x-iam-token 走 header,credentialProvider 同源
 * 口径,禁止缓存过期值)。metadata 承载位是后端改口的 slot——落定后只改
 * 内源适配器一处,本面签名不动。
 */
export type BcnHeadersProvider = () => Promise<Record<string, string>>;

/** 发送入参(AgentRequestInput types.ts:471-483 的 bcn 子集;caller 槽后开)。 */
export interface BcnSendInput {
  readonly parts: readonly A2aPart[];
  readonly contextId?: string;
  readonly taskId?: string;
  readonly messageId?: string;
  readonly referenceTaskIds?: readonly string[];
  /** 请求级 metadata:assembler(任务组 5)装配随行载荷的单一注入点。 */
  readonly metadata?: Metadata;
  /** 消息级 metadata:messageMetadata 独立预算(types.ts:478 注释)。 */
  readonly messageMetadata?: Metadata;
}

/**
 * HITL 决议续答入参(hitl/v1.md §5.1):taskId/contextId 必须显式相等
 * (自动回填前校验);port 适配器负责 EXT_HITL_V1 双声明(message.extensions
 * + A2A-Extensions 头)。
 */
export interface BcnHitlReplyInput {
  readonly taskId: string;
  readonly contextId: string;
  readonly responses: readonly HitlResponse[];
  readonly metadata?: Metadata;
}

/** 流事件监听:translate(任务组 2)消费 StreamEvent 九类联合。 */
export type BcnStreamListener = (event: StreamEvent) => void;

/**
 * 流句柄:completion() 在流终态(endsStreamState)或喂完首帧快照后兑现
 * TaskSnapshot;firstTask() 兑现**首帧 Task 快照**(core/v1.md:14 订阅/发送
 * 流首帧为完整 Task 的保证)——断流恢复(D5)覆盖断流窗口的数据源,适配器
 * 须保证它在转投任何投影事件给监听者之前 resolve;cancel() 网前取消(对齐
 * AgentStreamHandle types.ts:558-561 取消语义——已开始执行的任务由
 * cancelTask 走 CancelTask 面)。
 */
export interface BcnStreamHandle {
  firstTask(): Promise<TaskSnapshot>;
  completion(): Promise<TaskSnapshot>;
  cancel(): void;
}

/**
 * BcnAgentPort —— A2aAgentClient 的窄投影。任意方法的失败面一律以
 * A2aCallErrorShape(model.ts §14 数据面)上抛:内源适配器负责把 SDK 的
 * A2aCallError 翻译成该形状,核心层按 kind/reason 双轴消费(spec D6/任务组
 * 9.3 错误插槽)。
 */
export interface BcnAgentPort {
  /** 发送并开流(SendStreamingMessage 等价物):新的一轮对话走这里。 */
  stream(input: BcnSendInput, onEvent?: BcnStreamListener): BcnStreamHandle;
  /** 订阅既有任务续流(SubscribeToTask):断流恢复(B1 决议)走这里。 */
  subscribe(taskId: string, onEvent?: BcnStreamListener): BcnStreamHandle;
  /** 单次快照查询(GetTask):三分诊兜底(core/v1.md:18 historyLength 语义)。 */
  getTask(taskId: string): Promise<TaskSnapshot>;
  /** 取消(CancelTask):四态核销映射 provider 侧做(CancelOutcome 面)。 */
  cancelTask(taskId: string): Promise<TaskSnapshot>;
  /** HITL 决议续答:恢复挂起任务(hitl/v1.md §5)。 */
  hitlReply(
    input: BcnHitlReplyInput,
    onEvent?: BcnStreamListener,
  ): BcnStreamHandle;
}

/** port 装配配置:合成卡(spec D6,后端 URL 经拼装器注入)+ 鉴权头通道。 */
export interface BcnPortConfig {
  readonly card: AgentCard;
  readonly headersProvider: BcnHeadersProvider;
}

/** 注入缝(照 parserFactory 先例):宿主构造 provider 时必须提供工厂。 */
export type BcnAgentPortFactory = (config: BcnPortConfig) => BcnAgentPort;

/**
 * 缺注入 typed 拒绝(照 A2aParserFactoryMissingError 先例):开源核树默认
 * 无 SDK,工厂缺失即协议级失败,不上浮成隐式 undefined 静默退化。
 */
export class BcnPortFactoryMissingError extends Error {
  readonly failure = { kind: 'protocol', reason: 'port_factory_missing' } as const;
  constructor() {
    super('BcnAgentPort factory 未注入(内源树由 bcnSdkAdapter 提供)');
    this.name = 'BcnPortFactoryMissingError';
  }
}
