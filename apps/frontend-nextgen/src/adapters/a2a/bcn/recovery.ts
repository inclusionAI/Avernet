/**
 * bcn/recovery.ts —— BCN 0.2 断流恢复轮(spec D5;预算语义与 pkg recovery.ts
 * 同源)。复用口径,刻意声明如下:
 * ============================================================================
 * 预算律四常量直接 import 自 @avernet/a2a-chat-client(同源,不在本目录重定义):
 *   · 总量:max 5 attempts AND 总 60s,先到即停;
 *   · 退避:第 1 次立即;此后 sleep ∈ [cap/2, cap] 抖动,cap 序列
 *     [1000, 2000, 4000, 8000](越界取末位),剩余预算不足截断本次 sleep;
 *   · 单连接/GetTask per-call 10s 上限(不越过剩余预算):**首帧到达即活跃,
 *     此后事件等待不受 per-call 限**(活跃流豁免同款——流终局由 completion
 *     兑现面收);
 *   · 一次 attempt = subscribe + (被拒后) GetTask + 可能的转订阅竞态补看
 *     整链,预算共享不重复计数(v3 同律)。
 *
 * 为何不复用 RecoveryRunner 类本体:runner 的引擎契约是 v3 专属面——
 *   1. 主原语 ReplayEvents 游标重放(BCN 0.2 无标准事件游标,快照对账替代);
 *   2. 拒绝分诊键面 cache_limit/not_found_or_expired(BCN 拒订自带状态轴:
 *     终态任务 begin() 即拒 -32004、查无 -32001,core/v1.md 状态表);
 *   3. 事件面 WireEvent + statusUpdate/final 字面(BCN 是 StreamEvent 九类
 *     投影,翻译管线在 provider 的 run 状态袋)。
 * 三处强行适配 = 三处语义撒谎;故本文件按 BCN 方言对齐状态轴重写循环,
 * 仅预算参数面同源 import(任务组 4 的"预算参数与旧实现同源"承诺)。
 *
 * 拒订分诊(firstTask() 拒绝触发,GetTask 三分诊,D5):
 *   found + 终态 → 'resumed-incomplete'(完整 TaskSnapshot 随行,帧合成
 *     归 provider——本层纯账不伪造事件);
 *   found + 活跃 → 同 attempt 内转订阅竞态补看(不悬等:再拒/零终局即
 *     attempt 失败,退避后重走全链);
 *   查无(TASK_NOT_FOUND)→ 'unknown'(结果未知)。
 *
 * F4 fatal 双轴(kind+reason,镜像 LOCK_CANDIDATE_KINDS 的 auth/protocol 同集
 * ——BCN 无独立 auth kind,auth 门走 REJECTED + reason 轴):
 *   kind='PROTOCOL_VIOLATION' 或 kind='REJECTED' + reason ∈ {UNAUTHENTICATED,
 *   PERMISSION_DENIED} → 非可重试早退(退避不会自愈,重试只是空烧预算)。
 *
 * 测试可同步观察性:时钟注入(now/sleep/random);per-call 超时 race 用真实
 * setTimeout(小 perCallTimeoutMs 实测,勿用 jest fake timers——pkg 同口径)。
 */
import {
  DEFAULT_BACKOFF_CAPS_MS,
  DEFAULT_MAX_ATTEMPTS,
  DEFAULT_PER_CALL_TIMEOUT_MS,
  DEFAULT_TOTAL_BUDGET_MS,
  type RecoveryConfig,
} from '@avernet/a2a-chat-client';
import {
  isTerminalState,
  type A2aCallErrorShape,
  type StreamEvent,
  type TaskSnapshot,
} from './model';
import type { BcnAgentPort, BcnStreamHandle } from './port';

/** 恢复原语缝:port 的两操作面(subscribe 续流 + GetTask 三分诊)。 */
export type BcnRecoveryEngine = Pick<BcnAgentPort, 'subscribe' | 'getTask'>;

/** 恢复轮回调:快照/事件的落账归 provider(同一 translate→parser 管线)。 */
export interface BcnRecoveryHooks {
  /** 首帧完整 Task 快照:经 translate 幂等对账覆盖断流窗口(D5)。 */
  onSnapshot(snapshot: TaskSnapshot): void;
  /** 后续活事件(pump 侧自带代次栅栏,本层不重复设栅)。 */
  onEvent(event: StreamEvent): void;
  /** 恢复流句柄上抛(abort/disconnect 的网前取消挂线;一次性调用)。 */
  onHandle?(handle: BcnStreamHandle): void;
}

export type BcnRecoveryOutcome =
  | { outcome: 'resumed' }
  | { outcome: 'resumed-incomplete'; snapshot: TaskSnapshot }
  | { outcome: 'terminal'; snapshot: TaskSnapshot }
  | { outcome: 'unknown' }
  | { outcome: 'budget-exhausted' }
  /** F4:非可重试硬失败(auth/protocol)首见即早退,原始 shape 随行。 */
  | { outcome: 'fatal'; failure: A2aCallErrorShape }
  /** 让位扩展位(abort/disconnect/新请求 generation fence):provider 静默收尾。 */
  | { outcome: 'cancelled' };

export interface BcnRecoveryClock {
  now(): number;
  sleep(ms: number): Promise<void>;
  /** backoff 抖动源;缺省 Math.random。 */
  random?(): number;
}

const defaultClock = (): BcnRecoveryClock => ({
  now: () => Date.now(),
  sleep: (ms) => new Promise<void>((resolve) => { setTimeout(resolve, ms); }),
  random: () => Math.random(),
});

// ─── typed shape 识别(裸 A2aCallErrorShape 与 Error 包裹双认)────────────

/** BCN 失败面判读:port 契约"任意方法失败以 A2aCallErrorShape 上抛"。
 * 裸 shape 对象与 Object.assign(new Error, {failure}) 形包都认(provider 侧
 * request catch / resolveApproval 收包同用)。 */
export function asBcnCallError(err: unknown): A2aCallErrorShape | null {
  const direct = err as Partial<A2aCallErrorShape> | null;
  if (direct && typeof direct === 'object' && typeof direct.kind === 'string'
    && typeof direct.reason === 'string') {
    return direct as A2aCallErrorShape;
  }
  const wrapped = (err as { failure?: unknown } | null | undefined)?.failure;
  if (wrapped && typeof wrapped === 'object') {
    const shape = wrapped as Partial<A2aCallErrorShape>;
    if (typeof shape.kind === 'string' && typeof shape.reason === 'string') {
      return shape as A2aCallErrorShape;
    }
  }
  return null;
}

/** F4 硬失败判读:auth/protocol 门首见即非可重试(镜像 LOCK_CANDIDATE 同集)。 */
export function bcnFatalErrorOf(err: unknown): A2aCallErrorShape | null {
  const shape = asBcnCallError(err);
  if (!shape) return null;
  if (shape.kind === 'PROTOCOL_VIOLATION') return shape;
  if (shape.kind === 'REJECTED'
    && (shape.reason === 'UNAUTHENTICATED' || shape.reason === 'PERMISSION_DENIED')) {
    return shape;
  }
  return null;
}

/** 订阅/查询面查无判据(reason 主轴,remoteCode 附录)。 */
function isTaskNotFound(err: unknown): boolean {
  const shape = asBcnCallError(err);
  return shape !== null && shape.reason === 'TASK_NOT_FOUND';
}

/** per-call 超时面:折算 A2aCallErrorShape 的 TIMEOUT 形(retryable)。 */
function callTimeoutShape(): A2aCallErrorShape {
  return {
    kind: 'TIMEOUT',
    reason: 'deadline_exceeded',
    executionOutcome: 'UNKNOWN',
    retryable: true,
  };
}

// ─── 恢复轮主体 ─────────────────────────────────────────────────────────

/** 单次订阅消费结果(三分:终局/拒订→分诊/中断→可重试失败)。 */
type ConsumeResult =
  | { kind: 'settled'; outcome: Extract<BcnRecoveryOutcome,
      { outcome: 'resumed' | 'terminal' }> }
  | { kind: 'refused'; error: unknown }
  | { kind: 'broken'; error: unknown }
  | { kind: 'cancelled' };

export class BcnRecoveryRunner {
  private readonly engine: BcnRecoveryEngine;
  private readonly hooks: BcnRecoveryHooks;
  private readonly maxAttempts: number;
  private readonly totalBudgetMs: number;
  private readonly backoffCaps: readonly number[];
  private readonly perCallTimeoutMs: number;
  private readonly clock: BcnRecoveryClock;

  constructor(
    engine: BcnRecoveryEngine,
    hooks: BcnRecoveryHooks,
    config: RecoveryConfig = {},
    clock: BcnRecoveryClock = defaultClock(),
  ) {
    this.engine = engine;
    this.hooks = hooks;
    this.maxAttempts = config.maxAttempts ?? DEFAULT_MAX_ATTEMPTS;
    this.totalBudgetMs = config.totalBudgetMs ?? DEFAULT_TOTAL_BUDGET_MS;
    this.backoffCaps = config.backoffCapsMs ?? DEFAULT_BACKOFF_CAPS_MS;
    this.perCallTimeoutMs = config.perCallTimeoutMs ?? DEFAULT_PER_CALL_TIMEOUT_MS;
    this.clock = clock;
  }

  /** 恢复收敛主回路(预算/退避/取消检查逐条对齐 pkg RecoveryRunner.run)。 */
  async run(
    taskId: string,
    opts: { isCancelled?: () => boolean } = {},
  ): Promise<BcnRecoveryOutcome> {
    const cancelled = opts.isCancelled ?? (() => false);
    const deadline = this.clock.now() + this.totalBudgetMs;
    const remaining = () => deadline - this.clock.now();
    let attempt = 0;
    for (;;) {
      if (cancelled()) return { outcome: 'cancelled' };
      if (remaining() <= 0) return { outcome: 'budget-exhausted' };
      if (attempt >= this.maxAttempts) return { outcome: 'budget-exhausted' };
      if (attempt > 0) {
        // 退避:cap 按上一 attempt 序取,越界取末位;sleep ∈ [cap/2, cap];
        // 剩余预算不足即截断本次 sleep(v3 同律)
        const cap =
          this.backoffCaps[Math.min(attempt - 1, this.backoffCaps.length - 1)] ?? 0;
        const jitter = this.clock.random?.() ?? Math.random();
        const sleepMs = Math.min(
          Math.floor(cap / 2 + jitter * (cap / 2)),
          Math.max(remaining(), 0),
        );
        await this.clock.sleep(sleepMs);
        if (cancelled()) return { outcome: 'cancelled' };
        if (remaining() <= 0) return { outcome: 'budget-exhausted' };
      }
      attempt += 1;
      const settled = await this.attempt(taskId, remaining, cancelled);
      if (settled !== null) return settled;  // 否则:attempt 失败 → 下一轮
    }
  }

  // ─── 内部 ─────────────────────────────────────────────────────────────

  /** 一次 attempt:subscribe 主路;首帧被拒 → GetTask 三分诊(同 attempt 预算)。 */
  private async attempt(
    taskId: string,
    remaining: () => number,
    cancelled: () => boolean,
  ): Promise<BcnRecoveryOutcome | null> {
    const consumed = await this.consumeSubscribe(taskId, remaining, cancelled);
    switch (consumed.kind) {
      case 'settled':
        return consumed.outcome;
      case 'cancelled':
        return { outcome: 'cancelled' };
      case 'broken': {
        // 流中断(快照已交,下轮首帧快照幂等续幂零重复):
        const fatal = bcnFatalErrorOf(consumed.error);
        return fatal ? { outcome: 'fatal', failure: fatal } : null;
      }
      case 'refused': {
        const fatal = bcnFatalErrorOf(consumed.error);
        if (fatal) return { outcome: 'fatal', failure: fatal };
        return await this.refuseTriage(taskId, remaining, cancelled);
      }
    }
  }

  /**
   * 拒订三分诊(D5):GetTask 单信封打头——
   *   终态 → 'resumed-incomplete'(结果可取回,标注不完整);
   *   活跃 → 同 attempt 转订阅竞态补看(再拒/零终局即失败,不悬等);
   *   查无 → 'unknown'。
   */
  private async refuseTriage(
    taskId: string,
    remaining: () => number,
    cancelled: () => boolean,
  ): Promise<BcnRecoveryOutcome | null> {
    let snap: TaskSnapshot;
    try {
      snap = await this.timedCall(this.engine.getTask(taskId), remaining);
    } catch (err) {
      const fatal = bcnFatalErrorOf(err);
      if (fatal) return { outcome: 'fatal', failure: fatal };
      if (isTaskNotFound(err)) return { outcome: 'unknown' };
      return null;   // GetTask 失败/超时:attempt 失败,下一轮重试
    }
    if (cancelled()) return { outcome: 'cancelled' };
    if (isTerminalState(snap.state)) {
      // 终态可取回结果:标注恢复不完整(帧合成归 provider,本层纯账)
      return { outcome: 'resumed-incomplete', snapshot: snap };
    }
    // found + 活跃:任务可能在 GetTask→订阅间隙终结——转订阅竞态补看;
    // 零终局收尾即 attempt 失败(防"等一个永不到来的 final",不悬等)
    const consumed = await this.consumeSubscribe(taskId, remaining, cancelled);
    switch (consumed.kind) {
      case 'settled':
        return consumed.outcome;
      case 'cancelled':
        return { outcome: 'cancelled' };
      case 'refused':   // 补看被拒(如间隙内刚转终态)→ 下轮退避后重走全链
      case 'broken': {
        const fatal = bcnFatalErrorOf(consumed.error);
        return fatal ? { outcome: 'fatal', failure: fatal } : null;
      }
    }
  }

  /**
   * 订阅消费公共回路:首帧受 per-call 限(= v3 流首事件口径);首帧到达即
   * 活跃,completion() 的兑现等待不受 per-call 限(活跃流豁免)。快照经
   * hooks 落账,终局经 completion 兑现面收——事件流无标准游标,D5 快照
   * 对账替代重放。
   */
  private async consumeSubscribe(
    taskId: string,
    remaining: () => number,
    cancelled: () => boolean,
  ): Promise<ConsumeResult> {
    const handle = this.engine.subscribe(taskId, (ev) => {
      if (!cancelled()) this.hooks.onEvent(ev);
    });
    this.hooks.onHandle?.(handle);
    let snap: TaskSnapshot;
    try {
      snap = await this.timedCall(handle.firstTask(), remaining);
    } catch (err) {
      handle.cancel();   // 弃流善后(拒订/首帧超时)
      return { kind: 'refused', error: err };
    }
    if (cancelled()) {
      handle.cancel();
      return { kind: 'cancelled' };
    }
    this.hooks.onSnapshot(snap);   // 首帧快照:覆盖断流窗口的第一现场
    try {
      const done = await handle.completion();
      if (cancelled()) {
        return { kind: 'cancelled' };
      }
      if (isTerminalState(done.state)) {
        return { kind: 'settled', outcome: { outcome: 'terminal', snapshot: done } };
      }
      // 活跃净收尾(INPUT_REQUIRED/AUTH_REQUIRED 断流只释放本次流):
      // 进度已入账,本层就此返——run 端仍有恢复/审批入口
      return { kind: 'settled', outcome: { outcome: 'resumed' } };
    } catch (err) {
      handle.cancel();   // 流中断:弃流善后(v3 iter.return 同位)
      return { kind: 'broken', error: err };
    }
  }

  /** promise 面 per-call 限(不越过剩余预算;预算已由调用方 min 过)。 */
  private async timedCall<T>(promise: Promise<T>, remaining: () => number): Promise<T> {
    const budget = Math.min(this.perCallTimeoutMs, remaining());
    if (budget <= 0) throw callTimeoutShape();
    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => reject(callTimeoutShape()), budget);
      promise.then(
        (value) => { clearTimeout(timer); resolve(value); },
        (err) => { clearTimeout(timer); reject(err); },
      );
    });
  }
}
