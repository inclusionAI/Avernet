/**
 * bcn test helpers —— port 假实现 + 0.2 事件 fixtures(spec D9:开源核树以
 * port 假实现驱动全量回归;事件语义按 bcnlib SSOT/docs/specs/a2a 手写)。
 * 适用 translate/provider/recovery 各组单测;不进 src(bcn/ 清单钉板不含
 * 测试面,保持核心目录纯度)。
 */
import type {
  A2aCallErrorShape,
  BcnAgentPort,
  BcnHitlReplyInput,
  BcnSendInput,
  BcnStreamHandle,
  JsonValue,
  Metadata,
  StreamEvent,
  TaskSnapshot,
} from '@/adapters/a2a/bcn';

const M: Metadata = {};

// ─── StreamEvent fixtures(投影序对齐 client/projector.ts:text+text_record
// 成对、hitl 先于 status、status 与 status_record 成对)───────────────────

export const evText = (delta: string): StreamEvent => ({ kind: 'text', delta });

export const evTextRecord = (text: string, artifactId = 'art-1'): StreamEvent => ({
  kind: 'text_record',
  record: {
    artifactId,
    text,
    partMetadata: M,
    artifactMetadata: M,
    eventMetadata: M,
    messageMetadata: M,
  },
});

export const evPair = (delta: string, artifactId = 'art-1'): readonly StreamEvent[] => [
  evText(delta),
  evTextRecord(delta, artifactId),
];

export const evThinking = (
  text: string,
  thinkingId = 'think-1',
): StreamEvent => ({
  kind: 'thinking',
  record: {
    thinkingId,
    phase: 'delta',
    text,
    partMetadata: M,
    eventMetadata: M,
    messageMetadata: M,
  },
});

export const evToolStart = (
  toolCallId: string,
  name: string,
  args?: Record<string, JsonValue>,
): StreamEvent => ({
  kind: 'tool',
  record: {
    toolCallId,
    name,
    phase: 'start',
    ...(args ? { args } : {}),
    eventMetadata: M,
    messageMetadata: M,
  },
});

export const evToolResult = (
  toolCallId: string,
  name: string,
  resultText: string,
  isError = false,
): StreamEvent => ({
  kind: 'tool',
  record: {
    toolCallId,
    name,
    phase: 'result',
    result: { content: [{ type: 'text', text: resultText }] },
    isError,
    eventMetadata: M,
    messageMetadata: M,
  },
});

export const evThinkingEnd = (thinkingId = 'think-1'): StreamEvent => ({
  kind: 'thinking',
  record: {
    thinkingId,
    phase: 'end',
    partMetadata: M,
    eventMetadata: M,
    messageMetadata: M,
  },
});

export const evHitlExec = (interactionId = 'itr-1'): StreamEvent => ({
  kind: 'hitl',
  requests: [
    {
      interactionId,
      kind: 'exec',
      command: 'npm install',
      cwd: '/workspace',
      options: [
        { decision: 'allow-once', label: 'Allow once' },
        { decision: 'deny', label: 'Deny' },
      ],
    },
  ],
  statusMessageId: 'msg-hitl-1',
});

export const evHitlAskUser = (interactionId = 'itr-2'): StreamEvent => ({
  kind: 'hitl',
  requests: [
    {
      interactionId,
      kind: 'ask_user',
      questions: [
        { questionId: 'q-1', question: '继续吗?', options: [{ value: 'yes', label: '是' }] },
      ],
    },
  ],
  statusMessageId: 'msg-hitl-2',
});

export const evStatus = (state: TaskSnapshot['state'], text?: string): StreamEvent => ({
  kind: 'status',
  state,
  ...(text !== undefined ? { text } : {}),
});

export const evStatusRecord = (state: TaskSnapshot['state']): StreamEvent => ({
  kind: 'status_record',
  record: { state, eventMetadata: M, messageMetadata: M },
});

export const evData = (value: unknown): StreamEvent => ({
  kind: 'data',
  record: {
    value: value as never,
    partMetadata: M,
    artifactMetadata: M,
    eventMetadata: M,
    messageMetadata: M,
  },
});

// ─── TaskSnapshot fixtures(core/v1.md:14 订阅首帧 = 完整 Task)────────────

export const snapshotOf = (
  taskId: string,
  state: TaskSnapshot['state'],
  fields: Partial<TaskSnapshot> = {},
): TaskSnapshot => ({
  taskId,
  contextId: 'ctx-1',
  state,
  metadata: M,
  ...fields,
});

export const snapshotWithText = (
  taskId: string,
  state: TaskSnapshot['state'],
  text: string,
): TaskSnapshot => ({
  taskId,
  contextId: 'ctx-1',
  state,
  metadata: M,
  artifacts: [
    {
      artifactId: 'art-1',
      parts: [{ kind: 'text', text, effectiveMediaType: 'text/plain', metadata: M }],
      metadata: M,
    },
  ],
});

// ─── A2aCallErrorShape 便捷件(task 9.3 错误码语义表对齐后逐码补断言面)────

export const err = (
  kind: A2aCallErrorShape['kind'],
  reason: string,
): A2aCallErrorShape => ({
  kind,
  reason,
  executionOutcome: 'UNKNOWN',
  retryable: false,
});

export const notFound = (): A2aCallErrorShape => ({
  ...err('REJECTED', 'TASK_NOT_FOUND'),
  remoteCode: 'jsonrpc_-32001',
});

// ─── FakeBcnPort:脚本化假 port(FIFO 脚本队列;stream/subscribe 共池)──────

export interface FakeStreamScript {
  /** firstTask() 兑现值;默认随后的 completion 也回落到它。 */
  firstTask: TaskSnapshot;
  /**
   * firstTask() 以该错误拒绝(= 订阅/续答在 begin() 即被拒的真实面:
   * 终态拒订 -32004 / 查无 -32001);completion 同源拒绝。恢复三分诊
   * (任务组 4)的拒订脚本位。
   */
  rejectFirstWith?: A2aCallErrorShape;
  /** 转投给监听者的投影事件(按序同步重放)。 */
  events?: readonly StreamEvent[];
  /** completion() 兑现值;缺省回落 firstTask。 */
  completion?: TaskSnapshot;
  /** completion() 以该错误拒绝(恢复/取消/错误路由测试用)。 */
  rejectWith?: A2aCallErrorShape;
  /** completion() 永不兑现(在途/挂起态测试)。 */
  hold?: boolean;
  /** firstTask() 永不兑现(首帧前中止测试)。 */
  holdFirst?: boolean;
  /** 手动泵:不自动重放 events,由测试经 emitManual 驱动(代次栅栏测试)。 */
  manual?: boolean;
}

export class FakeBcnPort implements BcnAgentPort {
  readonly streamInputs: BcnSendInput[] = [];
  readonly subscribedTaskIds: string[] = [];
  readonly cancelledTaskIds: string[] = [];
  readonly hitlReplies: BcnHitlReplyInput[] = [];
  private readonly queue: FakeStreamScript[];

  constructor(scripts: readonly FakeStreamScript[] = []) {
    this.queue = [...scripts];
  }

  /** 测试内追加脚本(恢复轮等多脚本场景)。 */
  enqueue(script: FakeStreamScript): void {
    this.queue.push(script);
  }

  private take(): FakeStreamScript {
    if (this.queue.length === 0) throw notFound();
    return this.queue.shift()!;
  }

  /** 手动泵句柄(manual 脚本):晚到事件驱动的测试口 */
  private manualPumps: Array<(ev: StreamEvent) => void> = [];

  /** 向 manual 脚本的监听者手动转投事件(广播形态) */
  emitManual(ev: StreamEvent): void {
    for (const pump of [...this.manualPumps]) pump(ev);
  }

  /** 定向泵:只向第 index 个 manual 监听者转投(代次隔离测试用) */
  emitManualAt(index: number, ev: StreamEvent): void {
    this.manualPumps[index]?.(ev);
  }

  private replay(script: FakeStreamScript, onEvent?: (ev: StreamEvent) => void): BcnStreamHandle {
    // 契约序:firstTask 在任何事件转投前兑现(port.ts 头注);拒订面首帧即拒
    const first = script.rejectFirstWith
      ? Promise.reject<TaskSnapshot>(script.rejectFirstWith)
      : script.holdFirst
        ? new Promise<TaskSnapshot>(() => {})
        : Promise.resolve(script.firstTask);
    if (script.manual && onEvent) {
      this.manualPumps.push(onEvent);
      script.events = undefined; // 手动泵下自动重放关闭
    }
    let release: ((value: TaskSnapshot) => void) | undefined;
    const completion = script.hold
      ? new Promise<TaskSnapshot>((resolve) => {
          release = resolve;
        })
      : first.then(async () => {
          // 线序保真(任务组 4 实证):事件按宏任务节拍转投——真实 SSE 帧
          // 逐帧跨事件循环轮次到达,firstTask 的消费续链(onSnapshot 对账)
          // 先于次帧在微任务队列里跑完。构造期微任务直灌会让事件先于消费方
          // 的首帧对账到达,制造真实适配器造不出来的乱序。
          await new Promise<void>((resolveTick) => {
            setTimeout(resolveTick, 0);
          });
          for (const ev of script.events ?? []) onEvent?.(ev);
          if (script.rejectWith) throw script.rejectWith;
          return script.completion ?? script.firstTask;
        });
    if (script.rejectFirstWith) {
      // 拒订面 completion 与首帧同源拒绝,SUT 走 refused 分支不 await 它——
      // 无人接的 rejected promise 会炸 node,此处主动消音(多订阅者不受影响)
      completion.catch(() => undefined);
    }
    // abort/disconnect 网前取消的真 fetch 语义:断流非失败,completion 兑现
    // 当前已持有的快照(provider 侧代次栅栏拒收随后 settle),绝不悬挂。
    const settledValue = script.completion ?? script.firstTask;
    return {
      firstTask: () => first,
      completion: () => completion,
      cancel: () => release?.(settledValue),
    };
  }

  stream(input: BcnSendInput, onEvent?: (ev: StreamEvent) => void): BcnStreamHandle {
    this.streamInputs.push(input);
    return this.replay(this.take(), onEvent);
  }

  subscribe(
    taskId: string,
    onEvent?: (ev: StreamEvent) => void,
  ): BcnStreamHandle {
    this.subscribedTaskIds.push(taskId);
    return this.replay(this.take(), onEvent);
  }

  getTask(): Promise<TaskSnapshot> {
    const script = this.take();
    if (script.rejectWith) return Promise.reject(script.rejectWith);
    return Promise.resolve(script.completion ?? script.firstTask);
  }

  cancelTask(taskId: string): Promise<TaskSnapshot> {
    this.cancelledTaskIds.push(taskId);
    const script = this.take();
    if (script.rejectWith) return Promise.reject(script.rejectWith);
    return Promise.resolve(script.completion ?? script.firstTask);
  }

  hitlReply(
    input: BcnHitlReplyInput,
    onEvent?: (ev: StreamEvent) => void,
  ): BcnStreamHandle {
    this.hitlReplies.push(input);
    return this.replay(this.take(), onEvent);
  }
}
