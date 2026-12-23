/**
 * bcn provider tests —— BcnA2AProvider 宿主契约钉板(spec D3;任务 3.2-3.5)。
 * ============================================================================
 * 鸭子面成员缺口检查(botChatProvider 消费面逐一对齐)、request 主回路、
 * 取消四态(CancelTask 0.2 快照/错误 reason 双轴 + send-ban 核销表)、
 * HITL 决议续答(hitlReply 输入形状 + 两步 parser 释放)、生成代次栅栏。
 * oracle 真 parser(createTcChatParserFactory)驱动,与 translate.test 的
 * 契约可消费性组成上下两层。
 */
import {
  A2A_ATTACHMENTS_UNSUPPORTED_MESSAGE,
  createSendBanRegistry,
  OUTCOME_UNKNOWN_MESSAGE,
  RECOVERY_INCOMPLETE_MESSAGE,
  RECOVERY_STOPPED_MESSAGE,
  SendBanRegistry,
  type CancelOutcome,
  type SdkPendingApproval,
} from '@avernet/a2a-chat-client';
import {
  BcnA2AProvider,
  BcnPortFactoryMissingError,
  type BcnAgentPort,
  type BcnAgentPortFactory,
  type BcnPortConfig,
  type BcnProviderConfig,
} from '@/adapters/a2a/bcn';
import { createTcChatParserFactory } from '@/adapters/a2a/tcChatParser';
import {
  err,
  FakeBcnPort,
  evHitlExec,
  evPair,
  evStatus,
  notFound,
  snapshotOf,
  snapshotWithText,
  type FakeStreamScript,
} from './helpers';

const SESSION = 'agent:main:main';
const ENDPOINT = 'https://rpc.example/a2a/rpc';

// ─── 异步泵:微任务链 + 宏任务节拍(fake 事件转投窗口)的确定性排空 ────────

async function flushMicrotasks(): Promise<void> {
  for (let i = 0; i < 12; i += 1) {
    await Promise.resolve();
  }
  // fake 事件转投按宏任务节拍(helpers.ts 线序保真注):跨一轮 macrotask 再
  // 排空微任务,断流/恢复链的阶段性落定才可见
  await new Promise<void>((resolveTick) => {
    setTimeout(resolveTick, 0);
  });
  for (let i = 0; i < 12; i += 1) {
    await Promise.resolve();
  }
}

/** 真假混装出 provider:port = FakeBcnPort 脚本队列;parser = 真 oracle。 */
interface Harness {
  provider: BcnA2AProvider;
  port: FakeBcnPort;
  sendBan: SendBanRegistry;
  outcomes: CancelOutcome[];
  completeCount: () => number;
  errors: string[];
}

async function makeHarness(
  scripts: readonly FakeStreamScript[],
  extraConfig: Partial<BcnProviderConfig> = {},
): Promise<Harness> {
  const port = new FakeBcnPort(scripts);
  const factory: BcnAgentPortFactory = () => port as unknown as BcnAgentPort;
  const config: BcnPortConfig = {
    card: {
      supportedInterfaces: [{ url: ENDPOINT, protocolBinding: 'JSONRPC' }],
    },
    headersProvider: async () => ({}),
  };
  const sendBan = createSendBanRegistry();
  const provider = new BcnA2AProvider({
    portFactory: factory,
    portConfig: config,
    parserFactory: createTcChatParserFactory(),
    sendBanEndpoint: ENDPOINT,
    sendBan,
    ...extraConfig,
  });
  const outcomes: CancelOutcome[] = [];
  provider.onCancelOutcome = (outcome) => {
    outcomes.push(outcome);
  };
  let completes = 0;
  provider.onComplete = () => {
    completes += 1;
  };
  const errors: string[] = [];
  provider.onError = (error) => {
    errors.push(error.message);
  };
  await provider.connect();
  return {
    provider,
    port,
    sendBan,
    outcomes,
    completeCount: () => completes,
    errors,
  };
}

function workingScript(
  events: FakeStreamScript['events'],
  fields: Partial<FakeStreamScript> = {},
): FakeStreamScript {
  return {
    firstTask: snapshotOf('task-1', 'WORKING'),
    events,
    completion: snapshotOf('task-1', 'COMPLETED'),
    ...fields,
  };
}

describe('鸭子面成员钉死(任务 3.2:缺任一被宿主消费成员 = 实现缺陷)', () => {
  it('ChatProvider 四方法 + 三回调 + 宿主鸭子消费面成员全套在场', async () => {
    const { provider } = await makeHarness([]);
    expect(provider.isA2aProvider).toBe(true);
    expect(typeof provider.connect).toBe('function');
    expect(typeof provider.disconnect).toBe('function');
    expect(typeof provider.isConnected).toBe('boolean');
    expect(typeof provider.request).toBe('function');
    expect(typeof provider.abort).toBe('function');
    expect(typeof provider.subscribeToConnectionStatus).toBe('function');
    expect(typeof provider.subscribeToParseResult).toBe('function');
    expect(typeof provider.getParseResult).toBe('function');
    expect(typeof provider.getPendingApproval).toBe('function');
    expect(typeof provider.resolveApproval).toBe('function');
    expect(typeof provider.cancelUnterminatedTask).toBe('function');
    expect(typeof provider.manualRecover).toBe('function'); // 任务组 4 恢复面
    // getter 面:0.2 无事件游标(首帧快照语义覆盖断流窗口),恒 null 保留成员
    expect(provider.lastAppliedSeq).toBeNull();
    expect(typeof provider.hasUnterminatedRecovery).toBe('boolean');
    expect(typeof provider.currentSessionKey).toBe('string');
    // 可选回调槽(drop-in 面全保留)
    const duck = provider as unknown as Record<string, unknown>;
    for (const slot of [
      'onMessage',
      'onComplete',
      'onError',
      'onReconnectFailed',
      'onCancelOutcome',
    ]) {
      expect(duck[slot] === undefined || typeof duck[slot] === 'function').toBe(true);
    }
  });

  it('连接状态订阅可收 connected/disconnected 事件(connect 播报)', async () => {
    const { provider } = await makeHarness([]);
    const events: string[] = [];
    provider.subscribeToConnectionStatus((event) => {
      events.push(event.status);
    });
    provider.disconnect();
    await provider.connect();
    expect(events).toEqual(['disconnected', 'connecting', 'connected']);
  });
});

describe('request 主回路(port 注入 + 真 parser 收帧)', () => {
  it('文本全链:输入形状/messageId/onComplete 播报;终局后无挂起恢复面', async () => {
    const { provider, port, completeCount } = await makeHarness([
      workingScript([...evPair('你好'), evStatus('COMPLETED')]),
    ]);
    await provider.request({ query: '问题', sessionKey: SESSION }, 'm-1');
    expect(port.streamInputs).toHaveLength(1);
    expect(port.streamInputs[0].parts[0]).toMatchObject({
      kind: 'text',
      text: '问题',
    });
    expect(port.streamInputs[0].messageId).toBe('m-1');
    expect(provider.getParseResult().content).toBe('你好');
    expect(provider.hasUnterminatedRecovery).toBe(false);
    expect(completeCount()).toBe(1); // parser onComplete 全链驱动恰一次
  });

  it('随行载荷 fail-closed:attachments / inject typed 拒绝(文案面与 pkg 常量同源)', async () => {
    const { provider, port, errors } = await makeHarness([]);
    await expect(
      provider.request({ query: 'q', attachments: [{ url: 'x' }] }),
    ).rejects.toMatchObject({
      failure: { kind: 'rpc', reason: 'attachments_unsupported' },
      message: A2A_ATTACHMENTS_UNSUPPORTED_MESSAGE,
    });
    await expect(provider.request({ query: 'q', isInject: true })).rejects.toMatchObject(
      { failure: { kind: 'rpc', reason: 'inject_unsupported' } },
    );
    // 拒绝未占请求槽:port 零出站;onError 各播报一次
    expect(port.streamInputs).toHaveLength(0);
    expect(errors).toHaveLength(2);
  });

  it('默认拼装器随行(任务 5.1):fileRefs/panelContext 键名沿 WS 时代进请求级 metadata', async () => {
    const { provider, port } = await makeHarness([
      workingScript([...evPair('ok'), evStatus('COMPLETED')]),
    ]);
    await provider.request({
      query: 'q',
      resourceReferences: [{ uri: 'ref://r1' }],
      promptFileRefs: [{ uri: 'file://f1' }],
      panelContext: { open: true },
    });
    expect(port.streamInputs).toHaveLength(1);
    expect(port.streamInputs[0].metadata).toEqual({
      resourceReferences: [{ uri: 'ref://r1' }],
      promptFileRefs: [{ uri: 'file://f1' }],
      panelContext: { open: true },
    });
  });

  it('host 覆盖缝拼装:产物过出口守卫,越界保留键 typed 拒绝 metadata_key_invalid', async () => {
    const { provider, port, errors } = await makeHarness([], {
      // 故意越界:键名撞 bcnlib 保留前缀(bcn_),类型面合法、守卫面须拦
      metadataAssembler: () => ({ bcn_private: 1 }),
    });
    await expect(provider.request({ query: 'q' })).rejects.toMatchObject({
      failure: { kind: 'rpc', reason: 'metadata_key_invalid' },
    });
    // fail-closed:拒绝未占请求槽、零 wire 出站,onError 播报一次
    expect(port.streamInputs).toHaveLength(0);
    expect(errors).toHaveLength(1);
  });

  it('64KiB 超限 typed 拒绝 metadata_oversize:pre-flight 未占槽,后续请求不受污染', async () => {
    const { provider, port, errors } = await makeHarness([
      workingScript([...evPair('ok'), evStatus('COMPLETED')]),
    ]);
    await expect(
      provider.request({
        query: 'q',
        panelContext: { pad: 'x'.repeat(70_000) },
      }),
    ).rejects.toMatchObject({
      failure: { kind: 'rpc', reason: 'metadata_oversize' },
    });
    expect(port.streamInputs).toHaveLength(0);
    expect(errors).toHaveLength(1);
    // 守卫 pre-flight 未占请求槽:拒绝后同 provider 下一请求照常出站
    await provider.request({ query: 'q2' });
    expect(port.streamInputs).toHaveLength(1);
  });
});

describe('取消四态(任务 3.3:CancelTask 0.2 双轴 + send-ban 核销表)', () => {
  it('空闲 abort 纯 no-op:零播报零控制面', async () => {
    const { provider, port, completeCount, outcomes } = await makeHarness([]);
    provider.abort();
    expect(completeCount()).toBe(0);
    expect(outcomes).toHaveLength(0);
    expect(port.cancelledTaskIds).toHaveLength(0);
  });

  it('锚定在途 abort:CancelTask=CANCELED → clean + releaseOnConfirmedAbort', async () => {
    const { provider, port, sendBan, outcomes } = await makeHarness([
      workingScript([evStatus('WORKING')], { hold: true }),
      {
        firstTask: snapshotOf('task-1', 'CANCELED'),
        completion: snapshotOf('task-1', 'CANCELED'),
      },
    ]);
    const pending = provider.request({ query: 'q', sessionKey: SESSION });
    await flushMicrotasks(); // attachFirstTask 落锚
    provider.abort();
    await flushMicrotasks();
    expect(port.cancelledTaskIds).toEqual(['task-1']);
    // 乐观挂禁已被控制面核销(cancelled-clean = 唯一自动解禁位)
    expect(sendBan.isBanned(ENDPOINT, SESSION)).toBe(false);
    expect(outcomes.map((o) => o.kind)).toEqual(['cancelled-clean']);
    await expect(pending).resolves.toBeUndefined();
  });

  it('取消撞终态:CancelTask 返回 COMPLETED → cancel-rejected + releaseOnTerminal', async () => {
    const { provider, port, sendBan, outcomes } = await makeHarness([
      workingScript([evStatus('WORKING')], { hold: true }),
      {
        firstTask: snapshotOf('task-1', 'COMPLETED'),
        completion: snapshotOf('task-1', 'COMPLETED'),
      },
    ]);
    const pending = provider.request({ query: 'q', sessionKey: SESSION });
    await flushMicrotasks();
    provider.abort();
    await flushMicrotasks();
    expect(port.cancelledTaskIds).toEqual(['task-1']);
    expect(sendBan.isBanned(ENDPOINT, SESSION)).toBe(false);
    expect(outcomes.map((o) => o.kind)).toEqual(['cancel-rejected']);
    expect(outcomes[0].terminalState).toBe('COMPLETED');
    await expect(pending).resolves.toBeUndefined();
  });

  it('TASK_NOT_CANCELABLE → cancel-rejected-unknown:禁令保持挂禁', async () => {
    const { provider, sendBan, outcomes } = await makeHarness([
      workingScript([evStatus('WORKING')], { hold: true }),
      {
        firstTask: snapshotOf('task-1', 'WORKING'),
        rejectWith: {
          ...err('REJECTED', 'TASK_NOT_CANCELABLE'),
          remoteCode: 'jsonrpc_-32002',
        },
      },
    ]);
    const pending = provider.request({ query: 'q', sessionKey: SESSION });
    await flushMicrotasks();
    provider.abort();
    await flushMicrotasks();
    expect(outcomes.map((o) => o.kind)).toEqual(['cancel-rejected-unknown']);
    // 无停止证明不解禁(§3.1:cancelled-unconfirmed/unknown/rejected-unknown 恒挂禁)
    expect(sendBan.isBanned(ENDPOINT, SESSION)).toBe(true);
    await expect(pending).resolves.toBeUndefined();
  });

  it('控制面 TIMEOUT → cancel-unknown 挂禁;GetTask 探测 COMPLETED 才解禁(F8)', async () => {
    const { provider, sendBan, outcomes } = await makeHarness([
      workingScript([evStatus('WORKING')], { hold: true }),
      {
        firstTask: snapshotOf('task-1', 'WORKING'),
        rejectWith: { ...err('TIMEOUT', 'deadline_exceeded'), retryable: true },
      },
      { firstTask: snapshotOf('task-1', 'COMPLETED') },
    ]);
    const pending = provider.request({ query: 'q', sessionKey: SESSION });
    await flushMicrotasks();
    provider.abort();
    await flushMicrotasks();
    expect(outcomes.map((o) => o.kind)).toEqual(['cancel-unknown']);
    // F8:探测吞掉第三脚本,认出非 CANCELED 终态 → releaseOnTerminal
    expect(sendBan.isBanned(ENDPOINT, SESSION)).toBe(false);
    await expect(pending).resolves.toBeUndefined();
  });

  it('未终结任务取消入口(cancelUnterminatedTask):宿主 parked 位驱动同面', async () => {
    const { provider, port, outcomes } = await makeHarness([
      workingScript([], { hold: true }),
      {
        firstTask: snapshotOf('task-1', 'CANCELED'),
        completion: snapshotOf('task-1', 'CANCELED'),
      },
    ]);
    const pending = provider.request({ query: 'q', sessionKey: SESSION });
    await flushMicrotasks();
    expect(provider.hasUnterminatedRecovery).toBe(false); // 在途请求占用中
    provider.abort(); // 让出请求槽(播放 cancel 语义)
    await flushMicrotasks(); // cancel 控制面 fire-and-forget 落地
    expect(provider.hasUnterminatedRecovery).toBe(false); // abort 已 settled 钉账
    // anchored abort 已吞掉 cancel 脚本 → 二次入口为守护 no-op
    provider.cancelUnterminatedTask();
    expect(port.cancelledTaskIds).toEqual(['task-1']);
    expect(outcomes.map((o) => o.kind)).toEqual(['cancelled-clean']);
    await expect(pending).resolves.toBeUndefined();
  });
});

describe('HITL 决议续答(任务 3.4:hitlReply 输入形状 + 两步释放)', () => {
  async function makePendingHarness() {
    const harness = await makeHarness([
      {
        firstTask: snapshotOf('task-1', 'WORKING', { contextId: 'ctx-server' }),
        events: [
          ...evPair('先干点活'),
          evHitlExec('apr-1'),
          evStatus('INPUT_REQUIRED'),
        ],
        completion: snapshotOf('task-1', 'INPUT_REQUIRED', { contextId: 'ctx-server' }),
      },
      {
        firstTask: snapshotOf('task-1', 'WORKING', { contextId: 'ctx-server' }),
        events: [...evPair('决议后续'), evStatus('COMPLETED')],
        completion: snapshotOf('task-1', 'COMPLETED', { contextId: 'ctx-server' }),
      },
    ]);
    await harness.provider.request({ query: 'q', sessionKey: SESSION });
    return harness;
  }

  it('挂起链路:pending 建立 → 续答形状(服务端 contextId)→ 释放与续流收账', async () => {
    const { provider, port, sendBan } = await makePendingHarness();
    const pending = provider.getPendingApproval() as SdkPendingApproval | null;
    expect(pending?.approvalId).toBe('apr-1');
    expect(provider.hasUnterminatedRecovery).toBe(true); // 挂起未终结

    await provider.resolveApproval('apr-1', 'allow-once');
    expect(port.hitlReplies).toHaveLength(1);
    expect(port.hitlReplies[0].taskId).toBe('task-1');
    // hitl/v1 §5.1:contextId 与任务显式相等 = 服务端签发值,非本地 sessionKey
    expect(port.hitlReplies[0].contextId).toBe('ctx-server');
    expect(port.hitlReplies[0].responses[0]).toMatchObject({
      interactionId: 'apr-1',
      kind: 'exec',
      decision: 'allow-once', // options 词面含 allow-once → 原词直用
    });
    // 两步释放完成:pending 清空,续答流由后台收账
    expect(provider.getPendingApproval()).toBeNull();
    await flushMicrotasks();
    expect(sendBan.isBanned(ENDPOINT, SESSION)).toBe(false); // COMPLETED 解禁
    expect(provider.getParseResult().content).toContain('决议后续');
  });

  it('身份错配:typed 抛错,pending 保持', async () => {
    const { provider } = await makePendingHarness();
    await expect(provider.resolveApproval('apr-other', 'deny')).rejects.toThrow(
      /mismatch/,
    );
    expect(provider.getPendingApproval()?.approvalId).toBe('apr-1');
  });
});

describe('断流恢复(任务组 4:自动轮 + GetTask 三分诊 + manualRecover)', () => {
  /** 主流断流脚本:首帧落锚 + 滚一段文本后 typed 失败(anchor 已落、run 未终结)。 */
  const brokenStream = (
    text = '断流前段',
    base: Partial<FakeStreamScript> = {},
  ): FakeStreamScript => ({
    firstTask: snapshotOf('task-1', 'WORKING'),
    events: [...evPair(text)],
    rejectWith: err('UNKNOWN_OUTCOME', 'network_broken'),
    ...base,
  });

  it('自动恢复主回路:断流 → subscribe 续流,首帧快照覆盖断流窗口 → 终局收账', async () => {
    const { provider, port, completeCount } = await makeHarness([
      brokenStream(),
      {
        // 恢复订阅:首帧快照 = 服务端累计全文(幂等收敛,不双写) + 续流段 + 终局
        firstTask: snapshotWithText('task-1', 'WORKING', '断流前段'),
        events: [...evPair('续答段'), evStatus('COMPLETED')],
        completion: snapshotWithText('task-1', 'COMPLETED', '断流前段续答段'),
      },
    ]);
    await provider.request({ query: 'q', sessionKey: SESSION });
    expect(port.subscribedTaskIds).toEqual(['task-1']);
    expect(provider.getParseResult().content).toBe('断流前段续答段');
    expect(provider.hasUnterminatedRecovery).toBe(false);
    expect(completeCount()).toBe(1);
  });

  it('拒订(-32004 终态)→ GetTask 终态:权威终稿取回 + 恢复不完整信号 + typed 拒绝', async () => {
    const { provider, port, sendBan, errors } = await makeHarness([
      brokenStream(),
      {
        // 终态任务订阅被拒:begin() 写网前拒 -32004(core/v1.md 状态表)
        firstTask: snapshotOf('task-1', 'COMPLETED'),
        rejectFirstWith: Object.assign(err('REJECTED', 'UNSUPPORTED_OPERATION'), {
          remoteCode: 'jsonrpc_-32004',
        }),
      },
      // 0.2 artifacts 累计语义:终稿快照承载已流经的全部文本(prefix 收敛)
      { firstTask: snapshotWithText('task-1', 'COMPLETED', '断流前段服务端终稿') },
    ]);
    await expect(
      provider.request({ query: 'q', sessionKey: SESSION }),
    ).rejects.toMatchObject({
      failure: { kind: 'rpc', reason: 'recovery_incomplete' },
    });
    expect(errors).toContain(RECOVERY_INCOMPLETE_MESSAGE);
    expect(provider.getParseResult().content).toBe('断流前段服务端终稿');
    expect(provider.hasUnterminatedRecovery).toBe(false);
    expect(sendBan.isBanned(ENDPOINT, SESSION)).toBe(false); // COMPLETED 解禁
    expect(port.subscribedTaskIds).toEqual(['task-1']);
  });

  it('已知限制钉板:快照与流经文本真分叉时 oracle 追加渲染(计数留痕不断流)', async () => {
    // oracle chat 帧合并是 fullText.replace(textContent) 子串 diff——分叉时新
    // 文本整段追加,无法改写已渲染段(reconcileFinalText 只走 assistant-stream
    // 分支,BCN 帧面不启用)。真 0.2 服务端 artifacts 累计语义下快照恒收敛,
    // 分叉 = 服务端替换式改写(append=false 面)或异常;语义表(任务 9.3) +
    // 联调验收(9.4 artifacts 保真)登记后端,前端先按防御面钉现状。
    const { provider } = await makeHarness([
      brokenStream('旧文本'),
      {
        firstTask: snapshotOf('task-1', 'COMPLETED'),
        rejectFirstWith: Object.assign(err('REJECTED', 'UNSUPPORTED_OPERATION'), {
          remoteCode: 'jsonrpc_-32004',
        }),
      },
      { firstTask: snapshotWithText('task-1', 'COMPLETED', '替换式新稿') },
    ]);
    await expect(
      provider.request({ query: 'q', sessionKey: SESSION }),
    ).rejects.toMatchObject({ failure: { kind: 'rpc', reason: 'recovery_incomplete' } });
    // 防御面现状:旧段保留 + 新段整追(不谎称改写成功),计数器留痕
    expect(provider.getParseResult().content).toBe('旧文本替换式新稿');
  });

  it('订阅/GetTask 双查无(-32001)→ 结果未知信号 + typed recovery_outcome_unknown', async () => {
    const { provider, errors } = await makeHarness([
      brokenStream(),
      { firstTask: snapshotOf('task-1', 'WORKING'), rejectFirstWith: notFound() },
      { firstTask: snapshotOf('task-1', 'WORKING'), rejectWith: notFound() },
    ]);
    await expect(
      provider.request({ query: 'q', sessionKey: SESSION }),
    ).rejects.toMatchObject({
      failure: { kind: 'rpc', reason: 'recovery_outcome_unknown' },
    });
    expect(errors).toContain(OUTCOME_UNKNOWN_MESSAGE);
    expect(provider.hasUnterminatedRecovery).toBe(true); // 锚在、run 未终结
  });

  it('拒订 → GetTask 活跃 → 同 attempt 转订阅竞态补看到终局', async () => {
    const { provider, port } = await makeHarness([
      brokenStream(),
      { firstTask: snapshotOf('task-1', 'WORKING'), rejectFirstWith: err('TIMEOUT', 'deadline_exceeded') },
      { firstTask: snapshotOf('task-1', 'WORKING') }, // GetTask:活跃
      {
        firstTask: snapshotWithText('task-1', 'WORKING', '断流前段'),
        events: [...evPair('竞态补看段'), evStatus('COMPLETED')],
        completion: snapshotWithText('task-1', 'COMPLETED', '断流前段竞态补看段'),
      },
    ]);
    await provider.request({ query: 'q', sessionKey: SESSION });
    expect(port.subscribedTaskIds).toEqual(['task-1', 'task-1']); // 首订拒 + 补看
    expect(provider.getParseResult().content).toBe('断流前段竞态补看段');
  });

  it('预算耗尽(maxAttempts=1)→ 恢复已停止信号 + typed recovery_stopped', async () => {
    const { provider, errors } = await makeHarness(
      [
        brokenStream(),
        { firstTask: snapshotOf('task-1', 'WORKING'), rejectFirstWith: err('TIMEOUT', 'deadline_exceeded') },
        { firstTask: snapshotOf('task-1', 'WORKING'), rejectWith: err('BUSY', 'throttled') },
      ],
      { recovery: { maxAttempts: 1, backoffCapsMs: [] } },
    );
    await expect(
      provider.request({ query: 'q', sessionKey: SESSION }),
    ).rejects.toMatchObject({
      failure: { kind: 'rpc', reason: 'recovery_stopped' },
    });
    expect(errors).toContain(RECOVERY_STOPPED_MESSAGE);
  });

  it('自动恢复中 abort:恢复轮废止 + CancelTask 控制面照播(请求槽在位语义)', async () => {
    const { provider, port, sendBan, outcomes } = await makeHarness([
      brokenStream(),
      // 恢复订阅:首帧后挂起——恢复轮在 completion 活等(活跃流豁免)
      {
        firstTask: snapshotWithText('task-1', 'WORKING', '断流前段'),
        hold: true,
      },
      // abort 的 CancelTask 控制面回包
      {
        firstTask: snapshotOf('task-1', 'CANCELED'),
        completion: snapshotOf('task-1', 'CANCELED'),
      },
    ]);
    const pending = provider.request({ query: 'q', sessionKey: SESSION });
    await flushMicrotasks();  // 断流 + 恢复轮拉起 + 恢复 handle 挂 currentHandle
    provider.abort();         // 让位恢复轮:cancel 恢复流 + CancelTask 控制面
    await flushMicrotasks();
    expect(port.subscribedTaskIds).toEqual(['task-1']);
    expect(port.cancelledTaskIds).toEqual(['task-1']);
    expect(outcomes.map((o) => o.kind)).toEqual(['cancelled-clean']);
    expect(sendBan.isBanned(ENDPOINT, SESSION)).toBe(false);
    expect(provider.hasUnterminatedRecovery).toBe(false); // abort 已钉账
    await expect(pending).resolves.toBeUndefined();
  });

  it('manualRecover:parked 任务手工续流收账;守门分支返回 null', async () => {
    const { provider } = await makeHarness([
      brokenStream('第一段'),
      // 自动轮净收尾(INPUT_REQUIRED 只释放本次流)→ resumed,run 保持可恢复
      {
        firstTask: snapshotWithText('task-1', 'WORKING', '第一段'),
        events: [evStatus('INPUT_REQUIRED')],
        completion: snapshotOf('task-1', 'INPUT_REQUIRED'),
      },
      // 手工轮:续到终局
      {
        firstTask: snapshotWithText('task-1', 'WORKING', '第一段'),
        events: [...evPair('手工续段'), evStatus('COMPLETED')],
        completion: snapshotWithText('task-1', 'COMPLETED', '第一段手工续段'),
      },
    ]);
    await provider.request({ query: 'q', sessionKey: SESSION }); // 自动轮 resumed
    expect(provider.hasUnterminatedRecovery).toBe(true);
    const outcome = await provider.manualRecover();
    expect(outcome).toMatchObject({ outcome: 'terminal' });
    expect(provider.getParseResult().content).toBe('第一段手工续段');
    expect(provider.hasUnterminatedRecovery).toBe(false);

    // 守门:无锚(run 已收账)→ null;init 期在途(run 未建、仍在让位窗口)→ null
    expect(await provider.manualRecover()).toBeNull(); // settled 后锚守门
    const inFlight = await makeHarness([
      { firstTask: snapshotOf('task-1', 'WORKING'), hold: true },
    ]);
    const held = inFlight.provider.request({ query: 'q', sessionKey: SESSION });
    expect(await inFlight.provider.manualRecover()).toBeNull();
    // disconnect 落在 ensureParser 宏任务间隙:入口栅栏快照核对后静默让位,
    // 不再出站开流、不悬挂(请求从未捕获代次车票)
    inFlight.provider.disconnect();
    await expect(held).resolves.toBeUndefined();
  });
});

describe('生成代次栅栏(任务 3.5:晚到帧不得污染新 run)', () => {
  it('abort 后旧 handle 晚到事件被栅栏拒收', async () => {
    const { provider, port } = await makeHarness([
      workingScript([], { manual: true, hold: true }),
    ]);
    const pending = provider.request({ query: 'q', sessionKey: SESSION });
    await flushMicrotasks();
    port.emitManual(evPair('第一段')[0]);
    expect(provider.getParseResult().content).toBe('第一段');
    provider.abort();
    port.emitManual(evPair('污染')[0]);
    expect(provider.getParseResult().content).toBe('第一段');
    await expect(pending).resolves.toBeUndefined();
  });

  it('新请求代次隔离:旧 handle 晚到帧不进新 run 的渲染面', async () => {
    const { provider, port, outcomes } = await makeHarness([
      // 首帧不落锚(holdFirst):abort 走出站未收首帧分支,零控制面队列消耗
      workingScript([], { manual: true, hold: true, holdFirst: true }),
      workingScript([], { manual: true, hold: true }),
    ]);
    const first = provider.request({ query: 'q1', sessionKey: SESSION });
    await flushMicrotasks();
    provider.abort();
    // 首帧前出站中止:task-outcome-unknown 播报(非 clean 谎报),锚未落位
    expect(outcomes.map((o) => o.kind)).toEqual(['task-outcome-unknown']);
    const second = provider.request({ query: 'q2', sessionKey: SESSION });
    await flushMicrotasks();
    // 定向泵:旧 handle(index 0)晚到事件被代次栅栏拒,新 handle 正常收
    port.emitManualAt(0, evPair('污染')[0]);
    expect(provider.getParseResult().content).toBe('');
    port.emitManualAt(1, evPair('新流')[0]);
    expect(provider.getParseResult().content).toBe('新流');
    // 收尾放流:在途 handle 仍挂起(hold),断流收尾令两个 request 终结
    provider.disconnect();
    await expect(first).resolves.toBeUndefined();
    await expect(second).resolves.toBeUndefined();
  });
});

describe('port 注入缝 typed 拒绝(spec D2 缝纪律)', () => {
  it('工厂缺位:连接期抛 BcnPortFactoryMissingError', async () => {
    const provider = new BcnA2AProvider({
      // @ts-expect-error -- 配置空洞的运行时防御面(js 消费面兜底)
      portFactory: undefined,
      portConfig: {
        card: { supportedInterfaces: [] },
        headersProvider: async () => ({}),
      },
      parserFactory: createTcChatParserFactory(),
      sendBanEndpoint: ENDPOINT,
    });
    await expect(provider.connect()).rejects.toThrow(BcnPortFactoryMissingError);
  });
});
