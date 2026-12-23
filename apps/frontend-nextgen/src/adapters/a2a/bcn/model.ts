/**
 * bcn/model.ts —— BCN 0.2 方言自持类型镜像(spec D2 依赖倒置核心件)。
 * ============================================================================
 * 权威 SSOT(bcnlib 仓,@alipay/bcn-a2a-agent-sdk@0.2.0-dev.1 同源出品):
 *   规范  docs/specs/a2a/{core,data-model,bcn-profile}/v1.md
 *         docs/specs/a2a/extensions/{thinking/v1, tools/v2, hitl/v1}.md
 *         (扩展 URI 指向 avernet 仓 dev 分支的同名公开文件,见 EXT_* 常量)
 *   类型  lib/a2a-agent-sdk-ts/src/{types,model,errors}.ts
 *
 * 定位:开源核树零 @alipay 依赖(check-open-core 封禁),本文件按 SSOT 手写
 * 镜像 SDK 导出类型;真 SDK 只有内源闭源镜像树 src/internal/ 会 import。
 * 内源树 type-parity 测试钉死本镜像与 SDK 导出类型的结构兼容(任务组 8)。
 *
 * 刻意不镜像的面(见各处注释):
 *   · AgentCard.toPublishedJson/toWireJson 方法面——镜像只承接数据面,
 *     实例化落 SDK 侧由内源适配器完成(卡片字段为后端 slot,spec D6);
 *   · A2aCallError/AgentError 的 class+Symbol.hasInstance 形态——镜像成纯
 *     数据接口(A2aCallErrorShape),类型判别由 port 适配器翻译。
 */

// ─── 1. JSON 基元与信封(types.ts:2-6)──────────────────────────────────
export type JsonPrimitive = string | number | boolean | null;
export type JsonValue =
  | JsonPrimitive
  | readonly JsonValue[]
  | { readonly [key: string]: JsonValue };
export type JsonObject = Readonly<Record<string, JsonValue>>;
/** 通用 metadata 面型:纯 JSON 对象(bc n-profile/v1.md 预算约束见 §9 常量)。 */
export type Metadata = JsonObject;

/**
 * 纳秒与负 epoch 无损 UTC 时间戳(data-model/v1.md:禁止读时用 now() 补值、
 * 偏移规范化 UTC Z、保留 0/3/6/9 位小数;严禁仅用 JS Date 往返)。
 */
export interface A2aTimestamp {
  readonly canonical: string;
  readonly seconds: bigint;
  readonly nanos: number;
}

// ─── 2. 无损 Part 全变体(types.ts:21-44;data-model/v1.md:5)───────────
// 同一互斥 oneof:text 空串、data null 均为合法存在性标记;缺失 MIME 用
// effectiveMediaType 派生(text/plain | application/json | octet-stream)且不写回。
export interface A2aText {
  readonly kind: 'text';
  readonly text: string;
  readonly mediaType?: string;
  readonly effectiveMediaType: string;
  readonly metadata: Metadata;
}
export interface A2aData {
  readonly kind: 'data';
  readonly value: JsonValue;
  readonly mediaType?: string;
  readonly effectiveMediaType: string;
  readonly metadata: Metadata;
}
export interface A2aFile {
  readonly kind: 'file';
  readonly url?: string;
  readonly bytes?: Uint8Array; // 与 url 互斥;禁止长度 0
  readonly mediaType?: string;
  readonly effectiveMediaType: string;
  readonly filename?: string;
  readonly metadata: Metadata;
}
export type A2aPart = A2aText | A2aData | A2aFile;

/** 调用方上下文(types.ts:47-51;入站原样保留,出站仅序列化 userId/agentId)。 */
export interface CallerContext {
  readonly userId?: string;
  readonly agentId?: string;
  readonly attributes: JsonObject;
}

// ─── 3. 显式 9 态 TaskState(types.ts:54-63;a2a.proto:47-57)────────────
// 字符串口径为去前缀字面量("WORKING" 非 "TASK_STATE_WORKING",model.ts:141
// slice(11) 同源);UNSPECIFIED 是非有效生命周期态,禁止映射为 WORKING。
export type TaskState =
  | 'UNSPECIFIED'
  | 'SUBMITTED'
  | 'WORKING'
  | 'COMPLETED'
  | 'FAILED'
  | 'CANCELED'
  | 'INPUT_REQUIRED'
  | 'REJECTED'
  | 'AUTH_REQUIRED';

// ─── 4. 状态机判定(model.ts:25-30;core/v1.md 状态表)──────────────────
/** 终态(COMPLETED/FAILED/CANCELED/REJECTED):Send 续交与订阅均被拒(-32004)。 */
export function isTerminalState(state: TaskState): boolean {
  return (
    state === 'COMPLETED' ||
    state === 'FAILED' ||
    state === 'CANCELED' ||
    state === 'REJECTED'
  );
}
/** 中断态(INPUT_REQUIRED/AUTH_REQUIRED):endsStream,HITL/授权后续交。 */
export function isInterruptedState(state: TaskState): boolean {
  return state === 'INPUT_REQUIRED' || state === 'AUTH_REQUIRED';
}
/** 流终止态 = 终态 ∪ 中断态(core/v1.md 状态表 endsStream 列)。 */
export function endsStreamState(state: TaskState): boolean {
  return isTerminalState(state) || isInterruptedState(state);
}

// ─── 5. AgentCard 数据面(types.ts:66-115;a2a.proto:131-176)────────────
export interface AgentProvider {
  readonly organization: string;
  readonly url: string;
}
/** 卡面扩展声明(hitar/thinking required 必须为 false,tools/v2 默认关闭)。 */
export interface AgentExtension {
  readonly uri: string;
  readonly description?: string;
  readonly required?: boolean;
  readonly params?: JsonObject;
}
export interface AgentCapabilities {
  readonly streaming?: boolean;
  readonly pushNotifications?: boolean;
  readonly extendedAgentCard?: boolean;
  readonly extensions?: readonly AgentExtension[];
}
export interface AgentSkill {
  readonly id: string;
  readonly name: string;
  readonly description: string;
  readonly tags: readonly string[];
  readonly examples?: readonly string[];
  readonly inputModes?: readonly string[];
  readonly outputModes?: readonly string[];
  readonly securityRequirements?: readonly JsonObject[];
}
export interface AgentCardInterface {
  readonly url: string;
  readonly protocolBinding: string; // 'JSONRPC' | 'HTTP+JSON' | 'GRPC' | 'SOFA-TRIPLE-BCN' | 'SOFA-GRPC' | custom
  readonly protocolVersion?: string;
  readonly tenant?: string;
}
/**
 * 卡片数据面:合成卡拼装器(spec D6)只填 supportedInterfaces/capabilities
 * 两个决策面字段;刻意不镜像 toPublishedJson()/toWireJson() 方法面——
 * 实例化落 SDK 侧由内源适配器完成。
 */
export interface AgentCard {
  readonly name?: string;
  readonly description?: string;
  readonly version?: string;
  readonly supportedInterfaces: readonly AgentCardInterface[];
  readonly capabilities?: AgentCapabilities;
  readonly defaultInputModes?: readonly string[];
  readonly defaultOutputModes?: readonly string[];
  readonly skills?: readonly AgentSkill[];
  readonly provider?: AgentProvider;
  readonly documentationUrl?: string;
  readonly iconUrl?: string;
  readonly securitySchemes?: Readonly<Record<string, JsonObject>>;
  readonly securityRequirements?: readonly JsonObject[];
  readonly signatures?: readonly JsonObject[];
}

// ─── 6. 任务消息层(types.ts:118-143;a2a.proto:83-101)───────────────────
export type MessageRole = 'UNSPECIFIED' | 'USER' | 'AGENT';
export interface TaskMessage {
  readonly messageId: string;
  readonly role: MessageRole;
  readonly parts: readonly A2aPart[];
  readonly taskId?: string;
  readonly contextId?: string;
  readonly referenceTaskIds?: readonly string[];
  readonly extensions?: readonly string[];
  readonly metadata: Metadata;
}
export interface TaskArtifact {
  readonly artifactId: string;
  readonly name?: string;
  readonly description?: string;
  readonly parts: readonly A2aPart[];
  readonly extensions?: readonly string[];
  readonly metadata: Metadata;
}
/** 显式 artifact 追加语义(append:false = 全量替换,见 thinking/tools 扩展约束)。 */
export interface ExplicitArtifactUpdate {
  readonly artifact: TaskArtifact;
  readonly append?: boolean;
  readonly lastChunk?: boolean;
  readonly eventMetadata?: Metadata;
}
export type SuspensionMode = 'STRUCTURED_HITL' | 'PLAIN_TEXT_INPUT_REQUIRED';

/**
 * Task 快照(types.ts:147-158;core/v1.md:14 订阅首帧保证):订阅首帧必须
 * 是完整 Task(孤儿 statusUpdate 作首帧即协议违规);statusTimestamp 缺省保持
 * undefined,禁止读时补 now()。
 */
export interface TaskSnapshot {
  readonly taskId: string;
  readonly contextId?: string;
  readonly state: TaskState;
  readonly statusMessage?: TaskMessage;
  readonly statusTimestamp?: A2aTimestamp;
  readonly history?: readonly TaskMessage[]; // 不允许含 EXT_HITL_V1/EXT_THINKING_V1
  readonly artifacts?: readonly TaskArtifact[];
  readonly metadata: Metadata;
  readonly suspensionMode?: SuspensionMode;
}

// ─── 7. 投影 Record 族(types.ts:160-196)─────────────────────────────────
export interface TextRecord {
  readonly artifactId?: string;
  readonly name?: string;
  readonly description?: string;
  readonly text: string;
  readonly mediaType?: string;
  readonly partMetadata: Metadata;
  readonly artifactMetadata: Metadata;
  readonly eventMetadata: Metadata;
  readonly messageMetadata: Metadata;
}
export interface DataRecord {
  readonly artifactId?: string;
  readonly name?: string;
  readonly value: JsonValue;
  readonly mediaType?: string;
  readonly partMetadata: Metadata;
  readonly artifactMetadata: Metadata;
  readonly eventMetadata: Metadata;
  readonly messageMetadata: Metadata;
}
export interface FileRecord {
  readonly artifactId?: string;
  readonly name?: string;
  readonly file: A2aFile;
  readonly artifactMetadata: Metadata;
  readonly eventMetadata: Metadata;
  readonly messageMetadata: Metadata;
}
export interface StatusRecord {
  readonly state: TaskState;
  readonly text?: string;
  readonly message?: TaskMessage;
  readonly timestamp?: A2aTimestamp;
  readonly eventMetadata: Metadata;
  readonly messageMetadata: Metadata;
}

// ─── 8. 扩展 URI 常量(types.ts:198-203;三者规范禁止互相混入同一 Message)──
export const EXT_TOOLS_V2 =
  'https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/tools/v2.md';
export const EXT_THINKING_V1 =
  'https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/thinking/v1.md';
export const EXT_HITL_V1 =
  'https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/hitl/v1.md';

// ─── 9. metadata 预算与键名守卫(proto_json.ts:236-246;bcn-profile/v1.md:31,43)──
/** 每对象(请求级/part 级/message 级各自独立)64 KiB JSON 硬限。 */
export const METADATA_MAX_BYTES = 65_536;
/**
 * 出站保留键守卫:bcn/bcn_* 一律拒;含 ':' 的键仅当 http(s):// 或 urn: 前缀。
 * typed 拒绝(fail-closed 回 v3)落在 assembler(任务组 5),本处仅承协议事实。
 */
export function isMetadataKeyAllowed(key: string): boolean {
  return (
    !/^bcn(?:_|$)/i.test(key) &&
    (!key.includes(':') || /^(?:https?:\/\/|urn:)/i.test(key))
  );
}

// ─── 10. tools/v2 事件面(types.ts:205-224;tools/v2.md)──────────────────
export interface ToolResultContentItem {
  readonly type: 'text';
  readonly text: string;
}
export interface ToolResult {
  readonly content: readonly ToolResultContentItem[];
}
/** 两相(start/result)同一 toolCallId;仅观察性记录,不得据此执行工具。 */
export interface ToolEvent {
  readonly toolCallId: string;
  readonly name: string;
  readonly phase: 'start' | 'result';
  readonly args?: JsonObject;
  readonly result?: ToolResult;
  readonly isError?: boolean;
  readonly partMetadata?: Metadata;
}
export interface ToolRecord extends ToolEvent {
  readonly eventMetadata: Metadata;
  readonly messageMetadata: Metadata;
}

// ─── 11. thinking/v1 事件面(types.ts:226-238;thinking/v1.md §3)───────
/** 单 Task 同刻仅 1 个活动段;已 end 的 thinkingId 不可重开;end/redacted 时禁 text。 */
export interface ThinkingEvent {
  readonly thinkingId: string; // 1..=128B,全 Task 唯一
  readonly phase: 'delta' | 'end';
  readonly text?: string; // delta 且非 redacted 时必填非空
  readonly summary?: string; // latest-value-wins
  readonly redacted?: boolean;
  readonly truncated?: boolean; // 来自 Part.metadata.truncated === true
}
export interface ThinkingRecord extends ThinkingEvent {
  readonly partMetadata: Metadata;
  readonly eventMetadata: Metadata;
  readonly messageMetadata: Metadata;
}

// ─── 12. hitl/v1 交互与决议面(types.ts:240-331;hitl/v1.md §4/§5)────────
export type HitlKind = 'ask_user' | 'exec' | 'mode_switch';

export interface HitlQuestionOption {
  readonly value: string;
  readonly label: string;
  readonly description?: string;
}
export interface HitlQuestion {
  readonly questionId: string; // 1..=128B,批内唯一
  readonly question: string;
  readonly header?: string;
  readonly multiSelect?: boolean;
  readonly allowOther?: boolean;
  readonly options?: readonly HitlQuestionOption[]; // 1..=4
}
export interface HitlDecisionOption {
  readonly decision: string;
  readonly label: string;
  readonly description?: string;
}
export interface HitlModeSwitchOption extends HitlDecisionOption {
  readonly targetMode?: string;
  readonly recommended?: boolean;
}
export interface HitlInteractionBase {
  readonly interactionId: string; // 1..=128B,不可变权威 ID
  readonly kind: HitlKind;
  readonly title?: string;
  readonly description?: string;
  readonly toolCallId?: string;
  readonly expiresAtMs?: number;
  readonly partMetadata?: Metadata;
}
export interface HitlAskUserInteraction extends HitlInteractionBase {
  readonly kind: 'ask_user';
  readonly questions: readonly HitlQuestion[]; // 1..=4
}
export interface HitlExecInteraction extends HitlInteractionBase {
  readonly kind: 'exec';
  readonly command?: string; // command/toolName 至少一个非空
  readonly cwd?: string;
  readonly toolName?: string;
  readonly args?: JsonObject;
  readonly argsSha256?: string;
  readonly options: readonly HitlDecisionOption[]; // 1..=8
}
export interface HitlModeSwitchInteraction extends HitlInteractionBase {
  readonly kind: 'mode_switch';
  readonly fromMode?: string;
  readonly targetMode?: string;
  readonly options: readonly HitlModeSwitchOption[]; // 1..=8
}
export type HitlInteraction =
  | HitlAskUserInteraction
  | HitlExecInteraction
  | HitlModeSwitchInteraction;

/**
 * HITL 决议(hitl/v1.md §5):同 taskId+contextId 的 Send 续答,parts 含
 * hitl_reply DataPart(1..=16 个、各自 ≤64KiB)+ EXT_HITL_V1 双声明
 * (message.extensions 与 A2A-Extensions 头);单批失败整组拒。
 */
export type HitlResponse =
  | {
      readonly interactionId: string;
      readonly kind: 'ask_user';
      readonly action: 'submit';
      readonly answers: Readonly<
        Record<string, { readonly values: readonly string[] }>
      >;
      readonly partMetadata?: Metadata;
    }
  | {
      readonly interactionId: string;
      readonly kind: 'ask_user';
      readonly action: 'cancel';
      readonly partMetadata?: Metadata;
    }
  | {
      readonly interactionId: string;
      readonly kind: 'exec';
      readonly decision: string;
      readonly reason?: string;
      readonly partMetadata?: Metadata;
    }
  | {
      readonly interactionId: string;
      readonly kind: 'mode_switch';
      readonly decision: string; // 仅允许 decision,禁止 reason(hitl/v1.md §5.3)
      readonly partMetadata?: Metadata;
    };

// ─── 13. 流事件九类联合(types.ts:523-540)───────────────────────────────
// wire 面只有 4 种帧(a2a.proto StreamResponse oneof:task/message/
// status_update/artifact_update),九类全部是 SDK 校验后的投影;bcn core
// 的 translate 层(任务组 2)按本联合枚举分发。
export type StreamEvent =
  | { readonly kind: 'text'; readonly delta: string }
  | { readonly kind: 'text_record'; readonly record: TextRecord }
  | { readonly kind: 'thinking'; readonly record: ThinkingRecord }
  | { readonly kind: 'tool'; readonly record: ToolRecord }
  | {
      readonly kind: 'hitl';
      readonly requests: readonly HitlInteraction[];
      readonly statusMessageId?: string;
    }
  | { readonly kind: 'data'; readonly record: DataRecord }
  | { readonly kind: 'file'; readonly record: FileRecord }
  | { readonly kind: 'status'; readonly state: TaskState; readonly text?: string }
  | { readonly kind: 'status_record'; readonly record: StatusRecord };

// ─── 14. 错误词汇面(errors.ts:12-131;core/v1.md §5.4)───────────────────
// 语义分类插槽(task 9.3):码位语义表后端补齐前,恢复/取消/锁定判定按 kind
// + reason 双轴;auth 类(UNAUTHENTICATED/PERMISSION_DENIED)与 protocol 类
// (PROTOCOL_VIOLATION)即 spec 的 locked-v3 硬失败面。
export type A2aCallErrorKind =
  | 'BUSY'
  | 'REJECTED'
  | 'CARD_INVALID'
  | 'TIMEOUT'
  | 'UNKNOWN_OUTCOME'
  | 'PROTOCOL_VIOLATION'
  | 'CANCELLED';

export type ExecutionOutcome = 'NOT_SENT' | 'NOT_EXECUTED' | 'UNKNOWN';

/** A2aCallError(errors.ts:83-107)数据面镜像:class/Symbol 形态不镜像。 */
export interface A2aCallErrorShape {
  readonly kind: A2aCallErrorKind;
  readonly reason: string;
  readonly executionOutcome: ExecutionOutcome;
  readonly retryable: boolean;
  readonly remoteCode?: string; // jsonrpc_*/http_*/grpc_* 前缀
  readonly traceId?: string;
}

/** -32001 家族九码位 + JSON-RPC 协议码 + BCN auth 码(errors.ts codes 注册表)。 */
export const ERROR_CODES: Readonly<Record<string, number>> = Object.freeze({
  PARSE_ERROR: -32700,
  INVALID_UTF8: -32700,
  INVALID_REQUEST: -32600,
  METHOD_NOT_FOUND: -32601,
  INVALID_PARAMS: -32602,
  INTERNAL: -32603,
  UNAUTHENTICATED: 10401,
  PERMISSION_DENIED: 10403,
  TASK_NOT_FOUND: -32001,
  TASK_NOT_CANCELABLE: -32002,
  PUSH_NOTIFICATION_NOT_SUPPORTED: -32003,
  UNSUPPORTED_OPERATION: -32004,
  CONTENT_TYPE_NOT_SUPPORTED: -32005,
  INVALID_AGENT_RESPONSE: -32006,
  EXTENDED_AGENT_CARD_NOT_CONFIGURED: -32007,
  EXTENSION_SUPPORT_REQUIRED: -32008,
  VERSION_NOT_SUPPORTED: -32009,
});
