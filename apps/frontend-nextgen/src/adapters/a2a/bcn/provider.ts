/**
 * bcn/provider.ts —— BcnA2AProvider:BCN 0.2 方言的单聊 ChatProvider。
 * ============================================================================
 * 对位公共核心 A2AProvider 的宿主契约实现(drop-in 面、鸭子成员全套,照
 * botChatProvider.ts 消费点逐一对齐,spec D3);传输面差异全部收敛在 port
 * (spec D2):无 SSE 拉流、无 card 探测(D6:合成卡注入,不做网络探测),
 * 事件投影由 SDK 侧完成,本层只消费 StreamEvent → translate → parser 管线。
 *
 * 与老 A2AProvider 的语义差异(刻意声明,不逐行复刻):
 *   · 恢复原语:ReplayEvents → port.subscribe 首帧快照 + GetTask 三分诊
 *     (spec D5;预算常量与 pkg recovery.ts 同源,循环落 recovery.ts——
 *     直套 v3 RecoveryRunner 需在游标/拒绝面/事件面三处语义撒谎,不复用类
 *     本体只同源参数,理由见 recovery.ts 头注;锚在 attachFirstTask:服务端
 *     签发的 contextId 一并入锚——hitlReply 续答要求 contextId 与任务
 *     contextId 显式相等,hitl/v1 §5.1);
 *   · 决议面:ResolveInteraction → hitlReply(exec 单脸;ask_user/mode_switch
 *     走 translate 兜底不进 pending);
 *   · 老引擎私面成员零消费(engine_frame/ReplayEvents 私字段,冻结决议 B3)。
 */
import {
  A2A_ATTACHMENTS_UNSUPPORTED_MESSAGE,
  A2A_INJECT_UNSUPPORTED_MESSAGE,
  A2aParserFactoryMissingError,
  createSendBanRegistry,
  DEFAULT_PER_CALL_TIMEOUT_MS,
  OUTCOME_UNKNOWN_MESSAGE,
  RECOVERY_INCOMPLETE_MESSAGE,
  RECOVERY_STOPPED_MESSAGE,
  scopedSendBanContext,
  SendBanRegistry,
  type A2aChatMessage,
  type A2aConnectionStatusEvent,
  type A2aOpenClawInput,
  type CancelOutcome,
  type SdkParseResult,
  type SdkParser,
  type SdkParserFactory,
} from '@avernet/a2a-chat-client';
import type { RecoveryConfig } from '@avernet/a2a-chat-client';
import {
  isTerminalState,
  type A2aCallErrorShape,
  type Metadata,
  type StreamEvent,
  type TaskSnapshot,
} from './model';
import {
  BcnPortFactoryMissingError,
  type BcnAgentPort,
  type BcnAgentPortFactory,
  type BcnHitlReplyInput,
  type BcnPortConfig,
  type BcnSendInput,
  type BcnStreamHandle,
} from './port';
import {
  asBcnCallError,
  BcnRecoveryRunner,
  type BcnRecoveryOutcome,
} from './recovery';
import { assembleBcnMetadata, assertBcnMetadataShippable } from './metadata';
import {
  createBcnTranslateState,
  translateSnapshot,
  translateStreamEvent,
  type BcnTranslateContext,
  type BcnTranslateState,
} from './translate';

const FALLBACK_SESSION_KEY = 'agent:main:main';

/** 模块级共享禁令注册表:禁令生存期独立于 provider 实例(§3.1 同判据) */
const DEFAULT_BCN_SEND_BAN = createSendBanRegistry();

const EMPTY_PARSE_RESULT: SdkParseResult = {
  blocks: [],
  content: '',
  done: false,
  toolCalls: [],
  isApproval: false,
};

/**
 * v3 请求输入里随行载荷的 typed 拒绝(fail-closed,spec D7):fileRefs/
 * panelContext 由 metadata.ts 默认装配器随行(任务组 5);attachments/inject
 * 的承载契约归后端 slot(§9),口径定稿前拒绝是唯一诚实行为。kind 用
 * 'rpc'(客户端造词面,非 wire 硬失败——绝不能进宿主 locked-v3 锁候选分类)。
 */
interface BcnTypedRefusal {
  kind: 'rpc';
  reason: 'attachments_unsupported' | 'inject_unsupported';
}

export interface BcnProviderConfig {
  /** port 注入缝:D2 依赖倒置,开源核树由测试注入假实现,内源树接 SDK 适配器 */
  portFactory: BcnAgentPortFactory;
  /** port 装配配置:合成卡(D6)+ 逐请求鉴权头通道(D8) */
  portConfig: BcnPortConfig;
  /** 宿主 parser 工厂(同老 A2AProvider 缝;缺注入 typed 拒绝) */
  parserFactory: SdkParserFactory;
  /** send-ban 挂禁/核销键(endpointBase 形状;宿主按传输选择注入) */
  sendBanEndpoint: string;
  /** context 级 send-ban 注册表(缺省模块级共享) */
  sendBan?: SendBanRegistry;
  /** 禁令的 bot/runtime 作用域(R6:防异 bot 同名 sessionKey 串联) */
  sendBanScopeId?: string;
  sessionKey?: string;
  enableThinkingTag?: boolean;
  fallbackMessage?: string;
  /**
   * 静态 IAM token 存储位(任务组 6.4):宿主 botChatProvider 的
   * updateProviderIamToken 按老 A2AProvider 同款 duck-write 直写本成员
   * (mutable.config.xIAMToken),headersProvider 闭包逐请求重读——本类自身
   * 不消费,是 token 通道的可变承载面。装配点在 transport.ts(BCN 六态接线)。
   */
  xIAMToken?: string;
  /** 动态 IAM 凭证(每请求取鲜,覆盖静态 xIAMToken;pkg resolveIamToken 同口径) */
  iamTokenGetter?: () => Promise<string | undefined>;
  /**
   * metadata 拼装覆盖缝(spec D7,任务组 5):缺省走 bcn/metadata.ts 默认
   * 拼装器(promptFileRefs/resourceReferences/panelContext 键名沿 WS 时代);
   * host 自定义拼装产物仍过出口守卫(64KiB/键名规则 typed 拒绝——单一出口
   * fail-closed,守卫见 assertBcnMetadataShippable)。
   */
  metadataAssembler?: (params: A2aOpenClawInput) => Metadata;
  /** 恢复预算覆盖(预算常量与 pkg recovery.ts 同源;循环见 bcn/recovery.ts) */
  recovery?: RecoveryConfig;
}

/** run 状态袋:跨 handle 生命周期存活的翻译管线状态(主 run/审批续答/恢复轮共用) */
export interface BcnRunState {
  readonly parser: SdkParser;
  readonly ctx: BcnTranslateContext;
  readonly translate: BcnTranslateState;
  /**
   * 恢复锚(D5):首帧 Task 兑现即落。contextId 是**服务端签发**值
   * (TaskSnapshot.contextId)——hitlReply 续答与 subscribe 续流都按它
   * 寻址,绝不可用本地 sessionKey 顶替(hitl/v1 §5.1 显式相等校验)。
   */
  anchor: { taskId: string; contextId: string; sessionKey: string } | null;
  /** 终局已收账(挂起 INPUT_REQUIRED 与中断流都保持 false) */
  settled: boolean;
}

// ─── 模块内纯函数件(类前定义:no-use-before-define 规约)──────────────────

/**
 * 恢复轮止损信号语的 typed 承载(kind 走 rpc 桶——客户端造词面,非 wire
 * 硬失败;reason 与 v3 A2aRecoverySignalFailure 三值同表)。
 */
interface BcnRecoverySignalFailure {
  kind: 'rpc';
  reason: 'recovery_incomplete' | 'recovery_outcome_unknown' | 'recovery_stopped';
  /** F4:fatal 收口时附录的原始 A2aCallErrorShape。 */
  cause?: A2aCallErrorShape;
}

/**
 * BCN kind+reason 双轴 → pkg WireFailure kind 面:宿主 locked-v3 锁检测
 * 消费 auth/protocol 词面(LOCK_CANDIDATE_KINDS 同集);其余不造词,统一
 * 落 transport 侧宿主自判。
 */
function toHostFailure(
  shape: A2aCallErrorShape,
): { kind: 'auth' | 'protocol' | 'transport'; reason: string } {
  if (shape.kind === 'PROTOCOL_VIOLATION') {
    return { kind: 'protocol', reason: shape.reason };
  }
  if (
    shape.kind === 'REJECTED' &&
    (shape.reason === 'UNAUTHENTICATED' || shape.reason === 'PERMISSION_DENIED')
  ) {
    return { kind: 'auth', reason: shape.reason };
  }
  return { kind: 'transport', reason: shape.reason };
}

/**
 * 裸 A2aCallErrorShape 包 Error(port 契约失败面非 Error;上浮 request()
 * rejection / notifyHardFailure 时须带 message + 宿主分类面)。Error 原样
 * 透传不二次包装。
 */
function wrapBcnError(err: unknown): Error {
  if (err instanceof Error) return err;
  const shape = asBcnCallError(err);
  if (shape) {
    return Object.assign(new Error(shape.reason), { failure: toHostFailure(shape) });
  }
  return new Error(String(err));
}

function newMessageId(): string {
  return `bcn-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

/** A2aCallErrorShape 形错误(适配器翻译面)与裸失败统一折算 cancel 四态 */
function classifyCancelError(err: unknown): CancelOutcome {
  const shape = err as Partial<A2aCallErrorLike> | null;
  if (shape && typeof shape === 'object' && typeof shape.kind === 'string') {
    if (
      shape.kind === 'REJECTED' &&
      (shape.reason === 'TASK_NOT_CANCELABLE' ||
        shape.reason === 'UNSUPPORTED_OPERATION')
    ) {
      return { kind: 'cancel-rejected-unknown' };
    }
    if (shape.kind === 'REJECTED') {
      return { kind: 'cancel-rejected-unknown' }; // 判定面已知,无停止证明
    }
    // TIMEOUT/BUSY/UNKNOWN_OUTCOME/PROTOCOL_VIOLATION… transport 未知面
    return { kind: 'cancel-unknown' };
  }
  return { kind: 'cancel-unknown' };
}

interface A2aCallErrorLike {
  kind: string;
  reason?: string;
}

/** 控制面超时:折算 A2aCallErrorShape 的 TIMEOUT 形(Promise.race 单飞) */
async function withTimeout(
  promise: Promise<TaskSnapshot>,
  ms: number,
): Promise<TaskSnapshot> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      promise,
      new Promise<never>((_, reject) => {
        timer = setTimeout(
          () =>
            reject({
              kind: 'TIMEOUT',
              reason: 'deadline_exceeded',
              executionOutcome: 'UNKNOWN',
              retryable: true,
            }),
          ms,
        );
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

/** v3 动词(allow-once|deny)→ 0.2 exec options 的 decision 词眼映射 */
function mapExecDecision(
  decision: 'allow-once' | 'deny',
  options: unknown,
): string {
  const decisions = (Array.isArray(options) ? options : [])
    .map((opt) => (opt as { decision?: unknown } | null)?.decision)
    .filter((value): value is string => typeof value === 'string');
  if (decisions.includes(decision)) return decision;
  if (decision === 'allow-once') {
    return decisions.find((d) => d !== 'deny') ?? 'allow-once';
  }
  return decisions.find((d) => d === 'deny') ?? 'deny';
}

function firstStrOf(...values: unknown[]): string {
  for (const value of values) {
    if (typeof value === 'string' && value !== '') return value;
  }
  return '';
}

export class BcnA2AProvider {
  // ─── SDK 契约回调(ChatProvider drop-in 面)────────────────────────────
  onMessage?: (message: A2aChatMessage) => void;
  onComplete?: (messages: A2aChatMessage[]) => void;
  onError?: (error: Error) => void;
  /** BCN 面无传输级 auto-reconnect——字段保留保 drop-in 面 */
  onReconnectFailed?: () => void;
  /** 取消四态播报(单次 CancelTask 控制面落地即回;迟到核销无 generation 门) */
  onCancelOutcome?: (outcome: CancelOutcome) => void;

  private readonly config: BcnProviderConfig;
  private readonly sendBan: SendBanRegistry;
  private readonly sendBanScopeId: string | undefined;
  private port: BcnAgentPort | null = null;
  private parser: SdkParser | null = null;
  private readonly parserReady: Promise<void>;
  private connected = false;
  /** 迟帧栅栏计数:abort/disconnect/新 request 各自 ++ */
  private generation = 0;
  private currentHandle: BcnStreamHandle | null = null;
  private isRequesting = false;
  private currentMessageId = '';
  private activeSessionKey = '';
  /** 已出站请求代次(null=尚无请求出站;abort "是否曾出站"的度线依据) */
  private dispatchedGeneration: number | null = null;
  private run: BcnRunState | null = null;
  private parseResultListeners: Array<(result: SdkParseResult) => void> = [];
  private connectionStatusListeners: Array<(event: A2aConnectionStatusEvent) => void> =
    [];

  constructor(config: BcnProviderConfig) {
    this.config = config;
    this.sendBan = config.sendBan ?? DEFAULT_BCN_SEND_BAN;
    this.sendBanScopeId = config.sendBanScopeId;
    // parser 注入缝(对位老 A2AProvider 构造):同步抛/异步拒都折算 parserReady
    // 拒绝,消费点 await 语义零变化;缺注入(配置空洞)typed 拒绝,绝不手搓 parser
    this.parserReady = (
      config.parserFactory
        ? Promise.resolve().then(() =>
            config.parserFactory!({
              enableThinking: config.enableThinkingTag,
            }),
          )
        : Promise.reject(new A2aParserFactoryMissingError())
    ).then((parser) => {
      this.wireParser(parser);
      this.parser = parser;
    });
    this.parserReady.catch(() => undefined); // 防 unhandled rejection 噪音
  }

  // ─── 宿主可识别标记 + ChatProvider 四方法 ──────────────────────────────

  /** 宿主 duck-typing 判据(botChatProvider 按当下传输选择识别 inner) */
  readonly isA2aProvider = true as const;

  /**
   * 连接面 = port 装配(D6:合成卡注入,不做网络探测/场景探测——声明面
   * fail-closed 校验归还宿主传输选择,task 6.4)。
   */
  async connect(): Promise<void> {
    await this.ensureParser();
    this.notifyConnectionStatus({ status: 'connecting', retryCount: 0 });
    if (!this.port) {
      if (!this.config.portFactory) throw new BcnPortFactoryMissingError();
      this.port = this.config.portFactory(this.config.portConfig);
    }
    this.connected = true;
    this.notifyConnectionStatus({ status: 'connected', retryCount: 0 });
  }

  disconnect(): void {
    this.generation += 1; // 栅栏:在途 handle 随后事件全废
    const wasConnected = this.connected;
    this.currentHandle?.cancel(); // 断流非失败:handle 静默收尾
    this.isRequesting = false;
    this.connected = false;
    if (wasConnected) {
      this.notifyConnectionStatus({ status: 'disconnected', retryCount: 0 });
    }
  }

  get isConnected(): boolean {
    return this.connected;
  }

  /** 本次/最近请求的会话键(abort/recovery 关联锚,对位 v3 currentSessionKey) */
  get currentSessionKey(): string {
    return this.activeSessionKey;
  }

  /**
   * B11 恢复游标锚的 BCN 等价物:0.2 无标准事件游标,首帧快照语义天然覆盖
   * 断流窗口(translate 幂等对账)——恒 null,保留成员钉死宿主消费面。
   */
  get lastAppliedSeq(): number | null {
    return null;
  }

  /** 未终结任务判据(宿主 parkOrDisposeRetiredA2a 的只读镜像) */
  get hasUnterminatedRecovery(): boolean {
    return (
      this.run !== null &&
      this.run.anchor !== null &&
      !this.run.settled &&
      !this.isRequesting
    );
  }

  // ─── request:主 run ───────────────────────────────────────────────────

  async request(params: A2aOpenClawInput, messageId?: string): Promise<void> {
    this.gateUnsupportedPayload(params);
    // 出站前装配+守卫(pre-flight,与 gate 同作用域面):拒绝未占请求槽、
    // 零 wire 出站;守卫同拦 host 自定义拼装的越界产物(D7 单一出口)
    const metadata = this.assembleRequestMetadata(params);
    // 入口栅栏快照:init await(ensureParser/connect)的宏任务间隙若发生
    // abort/disconnect/新请求让位,本请求尚未持代次车票、出站未发生——
    // 栅栏核对后静默返回,不得再开流(零实例写,让位方全权)
    const entryGeneration = this.generation;
    const parser = await this.ensureParser();
    if (entryGeneration !== this.generation) return;
    if (this.isRequesting) {
      throw new Error('A request is already in progress');
    }
    if (!this.connected) {
      await this.connect();
      if (entryGeneration !== this.generation) return;
    }
    const sessionKey =
      params.sessionKey || this.config.sessionKey || FALLBACK_SESSION_KEY;
    this.isRequesting = true;
    this.currentMessageId = messageId ?? newMessageId();
    this.activeSessionKey = sessionKey;
    const generation = ++this.generation; // 本代请求车票
    parser.reset();
    parser.setSessionKey(sessionKey);
    const run: BcnRunState = {
      parser,
      ctx: { sessionKey },
      translate: createBcnTranslateState(),
      anchor: null,
      settled: false,
    };
    this.run = run;
    this.dispatchedGeneration = generation;
    const input: BcnSendInput = {
      parts: [
        {
          kind: 'text',
          text: params.query,
          effectiveMediaType: 'text/plain',
          metadata: {},
        },
      ],
      contextId: sessionKey,
      messageId: this.currentMessageId,
      ...(metadata !== undefined ? { metadata } : {}),
    };
    const handle = this.requirePort().stream(
      input,
      (ev) => this.pumpEvent(ev, generation, run),
    );
    this.attachFirstTask(handle, generation, run);
    this.currentHandle = handle;
    try {
      const completion = await handle.completion();
      if (generation !== this.generation) return; // 让位:槽与播报归让位方
      await this.settleSnapshot(completion, run, generation);
    } catch (err) {
      // abort()/disconnect()/新 request 让位:M1 静默收尾(零实例写,R2-1)
      if (generation !== this.generation) return;
      const shape = asBcnCallError(err);
      if (run.anchor !== null && !run.settled && shape !== null) {
        // B11 同源:known-task 中断流自动恢复轮(spec D5)。恢复期请求槽
        // 仍在位(abort 的 in-flight 门须视之为在途,取消播报语义完整);
        // 只有让位才放槽。恢复事件走同一 pump 管线与代次栅栏。
        const recovered = await this.runRecoveryRound(generation, run);
        if (generation !== this.generation) return; // 恢复中让位:槽归让位方
        this.isRequesting = false;
        await this.applyRecoveryOutcome(run, recovered, generation, {
          throwSignals: true,
        });
        return;
      }
      this.isRequesting = false;
      // wire 级失败先播报宿主(locked-v3 分类用;裸 shape 包 Error 携带
      // toHostFailure 映射后的 pkg kind 面)
      this.notifyHardFailure(wrapBcnError(err));
      if (run.anchor === null) {
        // 首 Task 前失败 = 结果未知(零重发,永不 auto-recover)
        const error = Object.assign(new Error(OUTCOME_UNKNOWN_MESSAGE), {
          failure: { kind: 'transport', reason: 'prior_to_task_event' },
        } as { failure: { kind: 'transport'; reason: string } });
        this.onError?.(error);
        throw error;
      }
      // 非兜底面(未 typed / run 已收账)的 known-task 中断流:结果未知信号
      // 语 + 原样上浮(wrap 后 failure 侧不丢);run 保持未终结,宿主可经
      // manualRecover/cancelUnterminatedTask 处置
      this.onError?.(new Error(OUTCOME_UNKNOWN_MESSAGE));
      throw wrapBcnError(err);
    }
  }

  // ─── abort:四态播报入口(v3 同形:abort = onComplete([]),无 onError)────

  abort(): void {
    const inFlightGen = this.generation;
    const dispatched = this.dispatchedGeneration === inFlightGen;
    this.generation += 1;
    this.currentHandle?.cancel();
    const wasInFlight = this.isRequesting;
    this.isRequesting = false;
    if (!wasInFlight) {
      return; // 空闲 abort 纯 no-op
    }
    const run = this.run;
    if (run?.anchor && !run.settled) {
      // known-task 在途:+ CancelTask 控制面;run 就地封账(host park 判据不再挂)
      run.settled = true;
      this.fireWireCancel(run.anchor.taskId, run.ctx.sessionKey);
    } else if (dispatched) {
      // 首帧前中止但请求已出站:taskId 无从构造——按结果未知播报(非 clean 谎报)
      this.onCancelOutcome?.({ kind: 'task-outcome-unknown' });
    } else {
      // 出站前中止:服务端零 run,clean 终局
      this.onCancelOutcome?.({ kind: 'cancelled-clean' });
    }
    this.onComplete?.([]); // v3 钉板:即时完成播报语义
  }

  // ─── 取消控制面(§4.3 四态 + §3.1 send-ban 核销)───────────────────────

  /** 未终结任务的取消入口(宿主 parked 位驱动);与 abort 的锚定分流同面 */
  cancelUnterminatedTask(): void {
    const run = this.run;
    if (!run?.anchor || run.settled || this.isRequesting) return;
    this.generation += 1; // 废止在飞中的事件回灌
    run.settled = true;
    this.fireWireCancel(run.anchor.taskId, run.ctx.sessionKey);
  }

  /** dispatch 即乐观挂禁 + fire-and-forget;控制面落地后核销(迟到规则同老面) */
  private fireWireCancel(taskId: string, sessionKey: string): void {
    this.sendBan.begin(this.config.sendBanEndpoint, this.banContext(sessionKey));
    void this.runCancelControl(taskId, sessionKey);
  }

  /** 单次 CancelTask 控制面:0.2 快照态/错误 reason 双轴折算进 CancelOutcome */
  private async runCancelControl(taskId: string, sessionKey: string): Promise<void> {
    let outcome: CancelOutcome;
    try {
      const snap = await withTimeout(
        this.requirePort().cancelTask(taskId),
        DEFAULT_PER_CALL_TIMEOUT_MS,
      );
      if (snap.state === 'CANCELED') {
        outcome = { kind: 'cancelled-clean', terminalState: 'CANCELED' };
      } else if (isTerminalState(snap.state)) {
        outcome = { kind: 'cancel-rejected', terminalState: snap.state };
      } else {
        outcome = { kind: 'cancel-unknown' }; // 防御:非终态回包无取消证明
      }
    } catch (err) {
      outcome = classifyCancelError(err);
    }
    // 迟到核销(§3.1):无 generation 门——teardown 后本写必须仍发生
    this.applyCancelBanDisposition(outcome, sessionKey);
    this.onCancelOutcome?.(outcome);
    if (outcome.kind === 'cancel-unknown') {
      void this.probeUnknownCancel(taskId, sessionKey);
    }
  }

  /**
   * 四态 → 禁令核销表(§3.1,与老面同表):
   *   cancelled-clean → releaseOnConfirmedAbort(唯自动解禁位)
   *   cancelled-unconfirmed / cancel-unknown / cancel-rejected-unknown → 保持挂禁
   *   cancel-rejected → releaseOnTerminal(状态已知,无悬空的底层执行面)
   */
  private applyCancelBanDisposition(outcome: CancelOutcome, sessionKey: string): void {
    const endpoint = this.config.sendBanEndpoint;
    switch (outcome.kind) {
      case 'cancelled-clean':
        this.sendBan.releaseOnConfirmedAbort(endpoint, this.banContext(sessionKey));
        break;
      case 'cancelled-unconfirmed':
      case 'cancel-unknown':
      case 'cancel-rejected-unknown':
        this.sendBan.begin(endpoint, this.banContext(sessionKey));
        break;
      case 'cancel-rejected':
        this.sendBan.releaseOnTerminal(endpoint, this.banContext(sessionKey));
        break;
    }
  }

  /** F8:cancel-unknown 单发 GetTask 探测;只认非 CANCELED 终态才解禁 */
  private async probeUnknownCancel(taskId: string, sessionKey: string): Promise<void> {
    try {
      const snap = await withTimeout(
        this.requirePort().getTask(taskId),
        DEFAULT_PER_CALL_TIMEOUT_MS,
      );
      if (snap.state === 'COMPLETED' || snap.state === 'FAILED') {
        this.sendBan.releaseOnTerminal(
          this.config.sendBanEndpoint,
          this.banContext(sessionKey),
        );
      }
    } catch {
      /* best-effort:无新证据不解禁(无停止证明不释放) */
    }
  }

  private releaseBanOnNonCancelTerminal(sessionKey: string): void {
    this.sendBan.releaseOnTerminal(
      this.config.sendBanEndpoint,
      this.banContext(sessionKey),
    );
  }

  /** R6:禁令 context 键(挂禁/核销/宿主查询三口径同键) */
  private banContext(sessionKey: string): string {
    return scopedSendBanContext(this.sendBanScopeId, sessionKey);
  }

  // ─── 恢复轮(spec D5:预算同源 + subscribe 续流 + GetTask 三分诊)──────

  /**
   * 手工恢复入口(宿主 parked 位驱动;自动轮由 request catch 内联拉起,
   * 同轮同预算参数)。null = 无事可恢复(无恢复锚/run 已收账/在途请求
   * 占用)或恢复中被让位(新请求/abort/disconnect——UI 播报归让位方,
   * 本层静默废止)。
   */
  async manualRecover(): Promise<BcnRecoveryOutcome | null> {
    const run = this.run;
    if (!run?.anchor || run.settled || this.isRequesting) return null;
    const generation = this.generation; // 当前代即取消锚
    const recovered = await this.runRecoveryRound(generation, run);
    if (recovered.outcome === 'cancelled') return null;
    if (generation !== this.generation) return null;
    await this.applyRecoveryOutcome(run, recovered, generation, {
      throwSignals: false,
    });
    return recovered;
  }

  /** 单恢复轮:runner 驱动 port 的 subscribe/getTask 双面;回调落同一 run 状态袋 */
  private runRecoveryRound(
    generation: number,
    run: BcnRunState,
  ): Promise<BcnRecoveryOutcome> {
    const runner = new BcnRecoveryRunner(
      this.requirePort(),
      {
        // 首帧快照:幂等对账覆盖断流窗口(terminalApplied 去重保证不双终)
        onSnapshot: (snap) => {
          for (const frame of translateSnapshot(snap, run.translate, run.ctx)) {
            run.parser.handleMessage(frame);
          }
        },
        onEvent: (ev) => this.pumpEvent(ev, generation, run),
        // abort/disconnect 的网前取消挂线:恢复流也接 cancel 面
        onHandle: (handle) => {
          this.currentHandle = handle;
        },
      },
      this.config.recovery,
    );
    return runner.run(run.anchor!.taskId, {
      isCancelled: () => generation !== this.generation,
    });
  }

  /**
   * 恢复轮终局收账。止损信号语双面(v3 同形):onError 上浮 + 自动轮附带
   * typed 拒绝(request() 调用方分诊用;手工轮不抛,结局返回调用方)。
   * resumed/terminal/cancelled 走正常收账——UI 面已由 parser 钩子驱动。
   */
  private async applyRecoveryOutcome(
    run: BcnRunState,
    recovered: BcnRecoveryOutcome,
    generation: number,
    opts: { throwSignals: boolean },
  ): Promise<void> {
    switch (recovered.outcome) {
      case 'resumed-incomplete': {
        // 结果可取回但断流:快照落账(收敛到服务端权威终稿 + 终帧合成),
        // 再按终局收账 + 不完整信号
        for (const frame of translateSnapshot(
          recovered.snapshot,
          run.translate,
          run.ctx,
        )) {
          run.parser.handleMessage(frame);
        }
        await this.settleSnapshot(recovered.snapshot, run, generation);
        this.signalRecovery('recovery_incomplete', RECOVERY_INCOMPLETE_MESSAGE, opts);
        return;
      }
      case 'terminal':
        // 续流见终态:parser 已驱动 UI,此处只收账(settled/禁令核销/挂起面)
        await this.settleSnapshot(recovered.snapshot, run, generation);
        return;
      case 'unknown':
        this.signalRecovery('recovery_outcome_unknown', OUTCOME_UNKNOWN_MESSAGE, opts);
        return;
      case 'budget-exhausted':
        this.signalRecovery('recovery_stopped', RECOVERY_STOPPED_MESSAGE, opts);
        return;
      case 'fatal': {
        // F4:硬失败先对宿主播报(locked-v3 锁检测起点;BCN kind+reason 双轴
        // 经 toHostFailure 映射进 pkg 的 auth/protocol kind 面),再按预算
        // 耗尽等价信号语收口(原始 shape 经 cause 随行)
        this.notifyHardFailure(
          Object.assign(new Error(recovered.failure.reason), {
            failure: toHostFailure(recovered.failure),
          }),
        );
        this.signalRecovery(
          'recovery_stopped',
          RECOVERY_STOPPED_MESSAGE,
          opts,
          recovered.failure,
        );
        return;
      }
      default:
        // resumed(有进展无终态,run 保持可恢复)/cancelled(让位,调用方过滤)
        return;
    }
  }

  /** 止损信号语双面:onError 上浮 + (自动轮)typed 拒绝;cause 仅 fatal 收口随行 */
  private signalRecovery(
    reason: BcnRecoverySignalFailure['reason'],
    message: string,
    opts: { throwSignals: boolean },
    cause?: A2aCallErrorShape,
  ): void {
    this.onError?.(new Error(message));
    if (!opts.throwSignals) return;
    throw Object.assign(new Error(message), {
      failure: {
        kind: 'rpc',
        reason,
        ...(cause !== undefined ? { cause } : {}),
      } as BcnRecoverySignalFailure,
    });
  }

  // ─── HITL 决议(§5:hitlReply 续答 + 两步 parser 释放)─────────────────

  /**
   * 同 run 决策提交(v3 面:allow-once|deny):
   *  1. 受理面:pending.approvalData 的 interactionId 优先(parser approvalId
   *     源自 v3 形 payload.id = translate 的 interactionId,双键都认);
   *  2. BCN 续答:port.hitlReply(exec 单脸;task9.3 后扩 kind 词面)——
   *     decision 词眼映射 pending options 的 decision 集(v3 动词与 0.2
   *     exec options 词面按字串对齐,不在集内按语义兜底映射);
   *  3. 受理成功(firstTask 兑现)→ 两步 parser 释放(B8 钉板:审批只此
   *     API 释放);续答事件流走同一 pump 管线,终局归 settle 收账;
   *  4. 受理失败 → pending 保持原样上浮(引擎未接受决议:不假完成)。
   */
  async resolveApproval(id: string, decision: 'allow-once' | 'deny'): Promise<void> {
    const parser = await this.ensureParser();
    const pending = parser.getPendingApproval();
    if (!pending) {
      throw new Error('bcn approval not pending');
    }
    const data = (pending.approvalData ?? {}) as Record<string, unknown>;
    const interactionId = firstStrOf(
      data.interactionId,
      data.id,
      pending.approvalId,
      id,
    );
    if (
      interactionId !== id &&
      ![pending.approvalId, data.interactionId, data.id].includes(id)
    ) {
      throw new Error(`bcn approval mismatch: ${id}`);
    }
    const run = this.run;
    if (!run?.anchor) {
      throw new Error('bcn approval run not anchored');
    }
    if (this.isRequesting) {
      throw new Error('A request is already in progress');
    }
    this.isRequesting = true;
    const generation = this.generation;
    const input: BcnHitlReplyInput = {
      taskId: run.anchor.taskId,
      contextId: run.anchor.contextId, // hitl/v1 §5.1:与任务 contextId 显式相等
      responses: [
        {
          interactionId,
          kind: 'exec',
          decision: mapExecDecision(decision, data.options),
        },
      ],
    };
    const handle = this.requirePort().hitlReply(
      input,
      (ev) => this.pumpEvent(ev, generation, run),
    );
    this.attachFirstTask(handle, generation, run);
    this.currentHandle = handle;
    try {
      await handle.firstTask(); // 受理面:服务端已接受续答(任务重入)
    } catch (err) {
      this.isRequesting = false;
      if (generation === this.generation) this.notifyHardFailure(err);
      throw err instanceof Error ? err : new Error(String(err));
    }
    // 两步释放(v3 同形):状态更新播报在前,allow 面按序重喂被阻塞帧
    const status = decision === 'allow-once' ? 'approved' : 'rejected';
    parser.updateApprovalStatus(id, status);
    this.onMessage?.(this.resultToMessage(parser.getResult()));
    const blocked = parser.clearPendingApproval();
    if (decision === 'allow-once') {
      for (const message of blocked) {
        parser.handleMessage(message);
      }
    }
    // 续答流生命周期后台收账(settle/错误播报同 request 主回路语义)
    void handle
      .completion()
      .then((snap) => {
        if (generation !== this.generation) return;
        void this.settleSnapshot(snap, run, generation);
      })
      .catch((err) => {
        if (generation !== this.generation) return;
        this.isRequesting = false;
        this.notifyHardFailure(err);
        this.onError?.(new Error(OUTCOME_UNKNOWN_MESSAGE));
      });
  }

  getPendingApproval() {
    return this.parser?.getPendingApproval() ?? null;
  }

  // ─── 状态订阅 + parse 结果面(对位 OpenClawProvider 面成员)───────────────

  subscribeToParseResult(listener: (result: SdkParseResult) => void): () => void {
    this.parseResultListeners.push(listener);
    return () => {
      this.parseResultListeners = this.parseResultListeners.filter(
        (l) => l !== listener,
      );
    };
  }

  getParseResult(): SdkParseResult {
    return this.parser ? this.parser.getResult() : EMPTY_PARSE_RESULT;
  }

  subscribeToConnectionStatus(
    listener: (event: A2aConnectionStatusEvent) => void,
  ): () => void {
    this.connectionStatusListeners.push(listener);
    return () => {
      this.connectionStatusListeners = this.connectionStatusListeners.filter(
        (l) => l !== listener,
      );
    };
  }

  // ─── 内部:事件泵/收账/播报 ────────────────────────────────────────────

  /** 迟帧栅栏 + translate → parser 单管线(主 run/审批续答共用) */
  private pumpEvent(ev: StreamEvent, generation: number, run: BcnRunState): void {
    if (generation !== this.generation) return;
    for (const frame of translateStreamEvent(ev, run.translate, run.ctx)) {
      run.parser.handleMessage(frame);
    }
  }

  /** 首帧 Task 兑现:runId/锚落位 + 快照对账(它在任何投影事件前 resolve) */
  private attachFirstTask(
    handle: BcnStreamHandle,
    generation: number,
    run: BcnRunState,
  ): void {
    handle
      .firstTask()
      .then((snap) => {
        if (generation !== this.generation) return;
        run.ctx.runId = snap.taskId;
        if (!run.anchor) {
          run.anchor = {
            taskId: snap.taskId,
            contextId: snap.contextId ?? run.ctx.sessionKey,
            sessionKey: run.ctx.sessionKey,
          };
        }
        for (const frame of translateSnapshot(snap, run.translate, run.ctx)) {
          run.parser.handleMessage(frame);
        }
      })
      .catch(() => {
        /* 首帧拒绝:completion 拒绝线兜底传播,锚不落位 */
      });
  }

  /** handle 兑现面收账:终态核销/挂起保持;槽位归还按当下代次 */
  private async settleSnapshot(
    snap: TaskSnapshot,
    run: BcnRunState,
    generation: number,
  ): Promise<void> {
    if (isTerminalState(snap.state)) {
      run.settled = true;
      if (snap.state === 'CANCELED' || snap.state === 'REJECTED') {
        // 非用户中止的服务端终局:对齐 v3 cancel 语义(空完成,无错误播报)
        this.onComplete?.([]);
      } else {
        this.releaseBanOnNonCancelTerminal(run.ctx.sessionKey);
      }
    }
    // INPUT_REQUIRED/AUTH_REQUIRED 挂起:锚保持、settled=false(恢复面承继)
    if (generation === this.generation) {
      this.isRequesting = false;
    }
  }

  /** 随行载荷 fail-closed 门(fail-closed 优先,spec D7):attachments 口径
   * 未定(B6 遗留项)、inject 无承载语义,缺能力即诚实拒绝不静默降级 */
  private gateUnsupportedPayload(params: A2aOpenClawInput): void {
    const refusal = (message: string, reason: BcnTypedRefusal['reason']): never => {
      const error = Object.assign(new Error(message), {
        failure: { kind: 'rpc', reason } as BcnTypedRefusal,
      });
      this.onError?.(error);
      throw error;
    };
    if (Array.isArray(params.attachments) && params.attachments.length > 0) {
      refusal(A2A_ATTACHMENTS_UNSUPPORTED_MESSAGE, 'attachments_unsupported');
    }
    if (params.isInject === true) {
      refusal(A2A_INJECT_UNSUPPORTED_MESSAGE, 'inject_unsupported');
    }
  }

  /**
   * 请求级 metadata 装配出口(任务组 5):缺省走 assembleBcnMetadata,
   * host 覆盖缝经 config.metadataAssembler;产物统一过守卫(64KiB/键名
   * 规则,typed 拒绝经 onError 播报)。空载荷不随行 metadata 字段。
   */
  private assembleRequestMetadata(
    params: A2aOpenClawInput,
  ): Metadata | undefined {
    const assembled = this.config.metadataAssembler
      ? this.config.metadataAssembler(params)
      : assembleBcnMetadata(params);
    if (assembled === undefined || Object.keys(assembled).length === 0) {
      return undefined;
    }
    try {
      assertBcnMetadataShippable(assembled);
    } catch (err) {
      this.onError?.(err as Error);
      throw err;
    }
    return assembled;
  }

  private async ensureParser(): Promise<SdkParser> {
    await this.parserReady;
    return this.parser!;
  }

  private requirePort(): BcnAgentPort {
    if (!this.port) throw new BcnPortFactoryMissingError();
    return this.port;
  }

  /** parser 回调桥(对位老 A2AProvider.wireParser,行为逐条镜像) */
  private wireParser(parser: SdkParser): void {
    parser.onUpdate = (result) => {
      this.onMessage?.(this.resultToMessage(result));
      this.notifyParseResult(result);
    };
    parser.onComplete = (result) => {
      this.isRequesting = false;
      this.onComplete?.([this.resultToMessage(result)]);
      this.notifyParseResult(result);
    };
    parser.onError = (err) => {
      this.isRequesting = false;
      const errorMessage =
        err.message || this.config.fallbackMessage || 'Unknown error';
      this.onMessage?.({
        id: this.currentMessageId,
        role: 'assistant',
        content: errorMessage,
        status: err.name === 'AbortError' ? 'aborted' : 'error',
        blocks: [{ type: 'text', content: errorMessage }],
      });
      this.onError?.(err);
    };
  }

  /** ParseResult → ChatMessage(v3 同形;BCN 无 inject 作用域,runId 直用) */
  private resultToMessage(result: SdkParseResult): A2aChatMessage {
    const message: A2aChatMessage = {
      id: this.currentMessageId,
      role: 'assistant',
      content: result.content,
      blocks: result.blocks,
      status: result.done ? 'done' : 'streaming',
      sessionKey: result.sessionKey,
    };
    if (result.isApproval && result.approvalRequest) {
      message.extra = {
        isApproval: true,
        approvalRequest: result.approvalRequest,
      };
    }
    return message;
  }

  private notifyParseResult(result: SdkParseResult): void {
    for (const listener of [...this.parseResultListeners]) {
      try {
        listener(result);
      } catch {
        /* 镜像 v3:单 listener 异常不中断其余 */
      }
    }
  }

  private notifyConnectionStatus(event: A2aConnectionStatusEvent): void {
    for (const listener of [...this.connectionStatusListeners]) {
      try {
        listener(event);
      } catch {
        /* 同上 */
      }
    }
  }

  /** wire 级失败对宿主播报(locked-v3 分类面归宿主,本层只报不判) */
  private notifyHardFailure(err: unknown): void {
    this.notifyConnectionStatus({
      status: 'error',
      retryCount: 0,
      ...(err instanceof Error ? { error: err } : {}),
    });
  }
}
