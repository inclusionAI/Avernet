/**
 * bcn recovery tests —— 恢复轮循环面钉板(spec D5;任务 4.1-4.3,4.5)。
 * ============================================================================
 * 循环面用本地脚本引擎 + 注入时钟确定性驱动:预算律(5 次/60s/退避 cap
 * 序列 + 抖动区间)、拒订三分诊(-32004 终态 / 活跃转订阅 / 查无)、fatal
 * 双轴早退、per-call 首帧限、活跃流豁免、让位废止。provider 级全链(自动
 * 轮拉起/手工轮收账/信号语)在 provider.test.ts 断流恢复组。
 *
 * 时钟口径与 pkg recovery.test 同规:退避/预算走注入 clock(real 时间零等待),
 * per-call 超时 race 用真实 setTimeout(小 perCallTimeoutMs 实测)。
 */
import { DEFAULT_BACKOFF_CAPS_MS } from '@avernet/a2a-chat-client';
import {
  BcnRecoveryRunner,
  type A2aCallErrorShape,
  type BcnRecoveryClock,
  type BcnRecoveryHooks,
  type BcnRecoveryOutcome,
  type BcnStreamHandle,
  type StreamEvent,
  type TaskSnapshot,
} from '@/adapters/a2a/bcn';
import {
  err,
  evPair,
  evStatus,
  snapshotOf,
  snapshotWithText,
} from './helpers';

const TASK = 'task-1';

// ─── 本地脚本引擎(FakeBcnPort 的循环级最小面:subscribe/getTask 双队列)───

interface SubScript {
  /** 接受订阅:首帧快照(必填,与 refuse 互斥)。 */
  snapshot?: TaskSnapshot;
  /** 首帧即拒(拒订面:-32004 终态 / -32001 查无 / 瞬时错)。 */
  refuse?: A2aCallErrorShape;
  /** 首帧永未兑现(per-call 限测试:时限内无首帧)。 */
  holdFirst?: boolean;
  events?: readonly StreamEvent[];
  completion?: TaskSnapshot;
  /** 流终局拒绝(断流面)。 */
  rejectCompletion?: A2aCallErrorShape;
  /** completion 延迟兑现(活跃流豁免测试:应不受 per-call 限)。 */
  completionDelayMs?: number;
}

interface GTaskScript {
  snapshot?: TaskSnapshot;
  refuse?: A2aCallErrorShape;
}

/** 队列末位重复(预算/退避测试的"一直拒/一直挂"形态)。 */
function pick<T>(queue: readonly T[], index: number): T {
  return queue[Math.min(index, queue.length - 1)];
}

class ScriptedEngine {
  subCalls = 0;
  getTaskCalls = 0;

  constructor(
    private readonly subs: readonly SubScript[],
    private readonly gtasks: readonly GTaskScript[] = [
      { refuse: err('BUSY', 'throttled') },
    ],
  ) {}

  subscribe(
    taskId: string,
    onEvent?: (ev: StreamEvent) => void,
  ): BcnStreamHandle {
    this.subCalls += 1;
    const script = pick(this.subs, this.subCalls - 1);
    const first = script.refuse
      ? Promise.reject<TaskSnapshot>(script.refuse)
      : script.holdFirst
        ? new Promise<TaskSnapshot>(() => {})
        : Promise.resolve(script.snapshot ?? snapshotOf(taskId, 'WORKING'));
    const completion = first.then(async () => {
      // 事件按宏任务节拍转投(helpers.ts FakeBcnPort 同注):firstTask 消费
      // 续链(含 onSnapshot)在微任务里先行,次帧事件随后到达
      await new Promise((r) => {
        setTimeout(r, script.completionDelayMs ?? 0);
      });
      for (const ev of script.events ?? []) onEvent?.(ev);
      if (script.rejectCompletion) throw script.rejectCompletion;
      return script.completion ?? script.snapshot!;
    });
    if (script.refuse) completion.catch(() => undefined); // 拒订面防悬音
    return {
      firstTask: () => first,
      completion: () => completion,
      cancel: () => undefined,
    };
  }

  async getTask(taskId: string): Promise<TaskSnapshot> {
    this.getTaskCalls += 1;
    const script = pick(this.gtasks, this.getTaskCalls - 1);
    if (script.refuse) throw script.refuse;
    return script.snapshot ?? snapshotOf(taskId, 'WORKING');
  }
}

/** 注入时钟:退避零真实等待;sleep 全记录;抖动固定 0.5(sleep = 0.75 × cap)。 */
function fakeClock(): BcnRecoveryClock & { sleeps: number[] } {
  let t = 1_000;
  const sleeps: number[] = [];
  return {
    now: () => t,
    sleep: async (ms) => {
      sleeps.push(ms);
      t += ms;
    },
    random: (): number => 0.5,
    sleeps,
  };
}

function spyHooks(): BcnRecoveryHooks & {
  snapshots: TaskSnapshot[];
  events: StreamEvent[];
  handles: BcnStreamHandle[];
} {
  const out = {
    snapshots: [] as TaskSnapshot[],
    events: [] as StreamEvent[],
    handles: [] as BcnStreamHandle[],
    onSnapshot(snap: TaskSnapshot) {
      out.snapshots.push(snap);
    },
    onEvent(ev: StreamEvent) {
      out.events.push(ev);
    },
    onHandle(handle: BcnStreamHandle) {
      out.handles.push(handle);
    },
  };
  return out;
}

function runWith(
  engine: ScriptedEngine,
  hooks: BcnRecoveryHooks,
  config: ConstructorParameters<typeof BcnRecoveryRunner>[2] = {},
  clock: BcnRecoveryClock = fakeClock(),
  isCancelled?: () => boolean,
): Promise<BcnRecoveryOutcome> {
  const runner = new BcnRecoveryRunner(engine, hooks, config, clock);
  return runner.run(TASK, isCancelled ? { isCancelled } : {});
}

// ─── 主回路:订阅续流 ────────────────────────────────────────────────────

describe('恢复主回路(subscribe 首帧快照 + 活事件衔接)', () => {
  it('接受的订阅:快照落账 + 事件透传 + 终局 terminal;预算零消耗', async () => {
    const engine = new ScriptedEngine([
      {
        snapshot: snapshotWithText(TASK, 'WORKING', '断流窗口全文'),
        events: [...evPair('续段'), evStatus('COMPLETED')],
        completion: snapshotWithText(TASK, 'COMPLETED', '断流窗口全文续段'),
      },
    ]);
    const hooks = spyHooks();
    const clock = fakeClock();
    const outcome = await runWith(engine, hooks, {}, clock);
    expect(outcome).toMatchObject({
      outcome: 'terminal',
      snapshot: { state: 'COMPLETED' },
    });
    expect(hooks.snapshots).toHaveLength(1);   // 首帧快照 = 断流窗口第一现场
    expect(hooks.events.map((e) => e.kind)).toEqual([
      'text', 'text_record', 'status',
    ]);
    expect(engine.getTaskCalls).toBe(0);       // 未拒订,零分诊开销
    expect(clock.sleeps).toEqual([]);          // 一发即中,零退避
  });

  it('净收尾无终态(INPUT_REQUIRED 类中断流只释放本次流):resumed 不悬等', async () => {
    const engine = new ScriptedEngine([
      {
        snapshot: snapshotOf(TASK, 'WORKING'),
        completion: snapshotOf(TASK, 'INPUT_REQUIRED'),
      },
    ]);
    const outcome = await runWith(engine, spyHooks());
    expect(outcome).toEqual({ outcome: 'resumed' });
  });

  it('活跃流豁免:首帧已到,completion 兑现等待不受 per-call 限', async () => {
    const engine = new ScriptedEngine([
      {
        snapshot: snapshotOf(TASK, 'WORKING'),
        completionDelayMs: 30, // 远超 perCall 5ms——无超时即豁免成立
        completion: snapshotOf(TASK, 'COMPLETED'),
      },
    ]);
    const outcome = await runWith(engine, spyHooks(), { perCallTimeoutMs: 5 });
    expect(outcome).toMatchObject({ outcome: 'terminal' });
  });
});

// ─── 拒订三分诊(D5)────────────────────────────────────────────────────

describe('拒订三分诊(firstTask 拒绝 → GetTask)', () => {
  const refusedTerminal = Object.assign(err('REJECTED', 'UNSUPPORTED_OPERATION'), {
    remoteCode: 'jsonrpc_-32004',
  });

  it('found+终态 → resumed-incomplete(快照随行,本层不伪造事件)', async () => {
    const engine = new ScriptedEngine(
      [{ snapshot: snapshotOf(TASK, 'WORKING'), refuse: refusedTerminal }],
      [{ snapshot: snapshotWithText(TASK, 'COMPLETED', '服务端终稿') }],
    );
    const hooks = spyHooks();
    const outcome = await runWith(engine, hooks);
    expect(outcome).toMatchObject({
      outcome: 'resumed-incomplete',
      snapshot: { state: 'COMPLETED' },
    });
    expect(hooks.snapshots).toEqual([]);   // 分诊快照是收账面,不是事件面
    expect(engine.getTaskCalls).toBe(1);
  });

  it('查无(TASK_NOT_FOUND)→ unknown(结果未知)', async () => {
    const engine = new ScriptedEngine(
      [{ refuse: err('REJECTED', 'TASK_NOT_FOUND') }], // -32001
      [{ refuse: err('REJECTED', 'TASK_NOT_FOUND') }],
    );
    const outcome = await runWith(engine, spyHooks());
    expect(outcome).toEqual({ outcome: 'unknown' });
  });

  it('found+活跃 → 同 attempt 转订阅竞态补看(预算共享不重计)', async () => {
    const engine = new ScriptedEngine(
      [
        { refuse: err('TIMEOUT', 'deadline_exceeded') }, // 首订超时拒
        { // 补看:直达终局
          snapshot: snapshotWithText(TASK, 'WORKING', '窗口'),
          events: [evStatus('COMPLETED')],
          completion: snapshotOf(TASK, 'COMPLETED'),
        },
      ],
      [{ snapshot: snapshotOf(TASK, 'WORKING') }],
    );
    const clock = fakeClock();
    const outcome = await runWith(engine, spyHooks(), {}, clock);
    expect(outcome).toMatchObject({ outcome: 'terminal' });
    expect(engine.subCalls).toBe(2);
    expect(engine.getTaskCalls).toBe(1);
    expect(clock.sleeps).toEqual([]);   // 整链计 1 attempt:零退避即成
  });

  it('补看再拒(间隙刚转终态)→ attempt 失败,退避后重走全链', async () => {
    const engine = new ScriptedEngine(
      [
        { refuse: err('TIMEOUT', 'deadline_exceeded') }, // 首订超时拒
        { refuse: err('REJECTED', 'UNSUPPORTED_OPERATION') }, // 补看瞬间终态拒
        { // 退避后第二轮:直取回结果(GetTask 终态)
          refuse: err('REJECTED', 'UNSUPPORTED_OPERATION'),
        },
      ],
      [
        { snapshot: snapshotOf(TASK, 'WORKING') },   // 第一轮分诊:活跃
        { snapshot: snapshotWithText(TASK, 'COMPLETED', '退避后终稿') },
      ],
    );
    const clock = fakeClock();
    const outcome = await runWith(engine, spyHooks(), { backoffCapsMs: [] }, clock);
    expect(outcome).toMatchObject({ outcome: 'resumed-incomplete' });
    expect(engine.subCalls).toBe(3);
    expect(engine.getTaskCalls).toBe(2);
    expect(clock.sleeps).toEqual([0]);   // 第二轮前一次退避(cap 序列空 = 0)
  });
});

// ─── 预算律(与 pkg recovery.ts 同源常量)───────────────────────────────

describe('恢复预算律(5 次 / 60s / 退避 cap 序列 + 抖动)', () => {
  it('持续拒订+分诊瞬时错:maxAttempts 封顶 5,退避 cap 序列含抖动截取', async () => {
    const engine = new ScriptedEngine(
      [{ refuse: err('TIMEOUT', 'deadline_exceeded') }], // 末位重复:每轮都拒
      [{ refuse: err('BUSY', 'throttled') }],           // 分诊也瞬时错 → 可重试
    );
    const clock = fakeClock(); // random 0.5 → sleep = 0.75 × cap
    const outcome = await runWith(engine, spyHooks(), {}, clock);
    expect(outcome).toEqual({ outcome: 'budget-exhausted' });
    expect(engine.subCalls).toBe(5);   // DEFAULT_MAX_ATTEMPTS 同源
    // cap 序列 [1000, 2000, 4000, 8000](attempt 2..5),sleep ∈ [cap/2, cap]
    expect(clock.sleeps).toEqual([750, 1500, 3000, 6000]);
    expect(DEFAULT_BACKOFF_CAPS_MS).toEqual([1000, 2000, 4000, 8000]); // 同源钉
  });

  it('总预算 60s 先到即停:退避截断到剩余预算', async () => {
    const engine = new ScriptedEngine(
      [{ refuse: err('TIMEOUT', 'deadline_exceeded') }],
      [{ refuse: err('BUSY', 'throttled') }],
    );
    const clock = fakeClock();
    const outcome = await runWith(
      engine,
      spyHooks(),
      { totalBudgetMs: 5, backoffCapsMs: [1000] },
      clock,
    );
    expect(outcome).toEqual({ outcome: 'budget-exhausted' });
    expect(engine.subCalls).toBe(1);   // 首轮失败后截断在剩余预算
    expect(clock.sleeps).toEqual([5]); // min(750, 剩余 5)
  });

  it('首帧 per-call 限:时限内无首帧 → attempt 失败(不悬等)', async () => {
    const engine = new ScriptedEngine(
      [{ holdFirst: true }], // 首帧永不到达
      [{ refuse: err('BUSY', 'throttled') }],
    );
    const outcome = await runWith(
      engine,
      spyHooks(),
      { maxAttempts: 1, backoffCapsMs: [], perCallTimeoutMs: 5 },
    );
    expect(outcome).toEqual({ outcome: 'budget-exhausted' }); // 单轮即止损
    expect(engine.subCalls).toBe(1);
  });
});

// ─── fatal 双轴早退(F4:auth/protocol 不烧预算)─────────────────────────

describe('fatal 双轴早退(kind+reason;退避不烧预算)', () => {
  for (const [kind, reason] of [
    ['PROTOCOL_VIOLATION', 'bad_frame'],
    ['REJECTED', 'UNAUTHENTICATED'],
    ['REJECTED', 'PERMISSION_DENIED'],
  ] as const) {
    it(`拒订 ${kind}/${reason} → 首见即 fatal,零重试`, async () => {
      const engine = new ScriptedEngine([{ refuse: err(kind, reason) }]);
      const clock = fakeClock();
      const outcome = await runWith(engine, spyHooks(), {}, clock);
      expect(outcome).toMatchObject({
        outcome: 'fatal',
        failure: { kind, reason },
      });
      expect(engine.subCalls).toBe(1);  // 早退:不退避不重试
      expect(clock.sleeps).toEqual([]);
    });
  }

  it('分诊路上撞 fatal(GetTask auth 门)→ 同样早退', async () => {
    const engine = new ScriptedEngine(
      [{ refuse: err('TIMEOUT', 'deadline_exceeded') }],
      [{ refuse: err('REJECTED', 'UNAUTHENTICATED') }],
    );
    const outcome = await runWith(engine, spyHooks());
    expect(outcome).toMatchObject({
      outcome: 'fatal',
      failure: { reason: 'UNAUTHENTICATED' },
    });
  });
});

// ─── 让位废止(generation fence 的循环面)────────────────────────────────

describe('让位废止(isCancelled → cancelled)', () => {
  it('首帧消费后让位:恢复轮静默收尾,不再吞后续脚本', async () => {
    const engine = new ScriptedEngine([
      {
        snapshot: snapshotOf(TASK, 'WORKING'),
        completion: snapshotOf(TASK, 'COMPLETED'),
      },
    ]);
    const hooks = spyHooks();
    const outcome = await runWith(
      engine,
      hooks,
      {},
      fakeClock(),
      () => hooks.snapshots.length > 0, // 快照落账即让位
    );
    expect(outcome).toEqual({ outcome: 'cancelled' });
  });
});
