/**
 * bcn translate tests —— 0.2 事件 → v3 帧映射钉板(spec D4/D5;任务 2.5)。
 * ============================================================================
 * 覆盖面:累计快照滚动不双重写入、终态合成与防重、thinking/tool/hitl 映射、
 * 未知内容静默兜底(计数可断言、不断流)、快照首帧幂等对账,最后以真
 * OpenClawParser(createTcChatParserFactory 加载链)验翻译帧的可消费性——
 * translate 输出必须过 oracle 与 V3_FRAME_SHAPES 双重契约。
 */
import {
  createBcnTranslateState,
  snapshotText,
  translateSnapshot,
  translateStreamEvent,
  type BcnTranslateContext,
  type BcnTranslateState,
  type BcnV3AgentPayload,
  type BcnV3ApprovalPayload,
  type BcnV3ChatPayload,
  type BcnV3Frame,
  type StreamEvent,
  type TaskSnapshot,
} from '@/adapters/a2a/bcn';
import { createTcChatParserFactory } from '@/adapters/a2a/tcChatParser';
import {
  evData,
  evHitlAskUser,
  evHitlExec,
  evPair,
  evStatus,
  evStatusRecord,
  evThinking,
  evThinkingEnd,
  evToolResult,
  evToolStart,
  snapshotOf,
  snapshotWithText,
} from './helpers';

const CTX: BcnTranslateContext = { sessionKey: 'agent:main:main', runId: 'task-1' };

/** 按事件面收窄(union 判别收窄不进 filter 回调,显式 flatMap 提取)。 */
const chatsOf = (frames: readonly BcnV3Frame[]): BcnV3ChatPayload[] =>
  frames.flatMap((f) => (f.event === 'chat' ? [f.payload] : []));
const agentsOf = (frames: readonly BcnV3Frame[]): BcnV3AgentPayload[] =>
  frames.flatMap((f) => (f.event === 'agent' ? [f.payload] : []));
const approvalsOf = (frames: readonly BcnV3Frame[]): BcnV3ApprovalPayload[] =>
  frames.flatMap((f) => (f.event === 'exec.approval.requested' ? [f.payload] : []));

/** 按序重放事件并收集全部输出帧(每断言组独立 state,防计数串味)。 */
function runAll(events: readonly StreamEvent[], state?: BcnTranslateState) {
  const s = state ?? createBcnTranslateState();
  const frames: BcnV3Frame[] = [];
  for (const ev of events) frames.push(...translateStreamEvent(ev, s, CTX));
  return { frames, state: s };
}

describe('累计快照滚动(旧钉板 #3 语义的 BCN 同构)', () => {
  it('text delta 滚累计全文;text_record 成对不双重写入', () => {
    const { frames, state } = runAll([...evPair('你'), ...evPair('好')]);
    const chats = chatsOf(frames);
    expect(chats).toHaveLength(2);
    expect(chats[0].state).toBe('delta');
    expect(chats[0].message?.content[0].text).toBe('你');
    expect(chats[1].message?.content[0].text).toBe('你好');
    expect(state.fullText).toBe('你好');
  });

  it('v3 钉形对齐:整帧三层头 + payload 携带 sessionKey/runId(oracle 会话门)', () => {
    const { frames } = runAll(evPair('嗨'));
    const [first, chat] = [frames[0], chatsOf(frames)[0]];
    expect(first.type).toBe('event');
    expect(first.event).toBe('chat');
    expect(chat.sessionKey).toBe(CTX.sessionKey);
    expect(chat.runId).toBe(CTX.runId);
  });
});

describe('终态合成与防重(translateStatus)', () => {
  it('COMPLETED → final 帧(全文只读)+ lifecycle.end', () => {
    const { frames, state } = runAll([...evPair('你好'), evStatus('COMPLETED')]);
    const final = chatsOf(frames).find((c) => c.state === 'final');
    expect(final?.message?.content[0].text).toBe('你好');
    const end = agentsOf(frames).find((a) => a.stream === 'lifecycle');
    expect(end?.data).toEqual({ phase: 'end' });
    expect(state.terminalApplied).toBe(true);
  });

  it('终态重放幂等:迟到终态不产帧、计入 lateTerminalEvents', () => {
    const { frames, state } = runAll([
      evStatus('COMPLETED'),
      evStatus('COMPLETED'),
      evStatusRecord('COMPLETED'),
    ]);
    expect(chatsOf(frames).filter((c) => c.state === 'final')).toHaveLength(1);
    expect(state.fallback.lateTerminalEvents).toBe(1);
  });

  it('FAILED → error 帧 + errorMessage;CANCELED → aborted 帧(oracle 纯收)', () => {
    const failed = runAll([evStatus('FAILED', 'engine exploded')]);
    expect(
      chatsOf(failed.frames).find((c) => c.state === 'error')?.errorMessage,
    ).toBe('engine exploded');

    const canceled = runAll([...evPair('部分'), evStatus('CANCELED')]);
    expect(chatsOf(canceled.frames).some((c) => c.state === 'aborted')).toBe(true);
  });
});

describe('agent 流与审批事件映射(任务 2.2)', () => {
  it('thinking → agent thinking 帧(text/delta 双带);end 相位不产帧', () => {
    const { frames } = runAll([evThinking('推理中'), evThinkingEnd()]);
    const think = agentsOf(frames).filter((a) => a.stream === 'thinking');
    expect(think).toHaveLength(1);
    expect(think[0].data).toEqual({ text: '推理中', delta: '推理中' });
  });

  it('tool 两相 → start/result 帧形(data.phase 为准)', () => {
    const { frames } = runAll([
      evToolStart('call-1', 'Bash', { command: 'ls' }),
      evToolResult('call-1', 'Bash', 'file-a'),
    ]);
    const tools = agentsOf(frames)
      .filter((a) => a.stream === 'tool')
      .map((a) => a.data);
    expect(tools[0]).toMatchObject({ phase: 'start', toolCallId: 'call-1', name: 'Bash' });
    expect(tools[1]).toMatchObject({
      phase: 'result',
      toolCallId: 'call-1',
      isError: false,
    });
  });

  it('exec hitl → exec.approval.requested 帧(interactionId/command/request 对象)', () => {
    const { frames } = runAll([evHitlExec('itr-9')]);
    const approval = approvalsOf(frames)[0];
    expect(approval.id).toBe('itr-9');
    expect(approval.request).toMatchObject({
      command: 'npm install',
      cwd: '/workspace',
      sessionKey: CTX.sessionKey,
    });
  });
});

describe('未知标准内容静默兜底(任务 2.3:v3 面不认识 ≠ 流坏)', () => {
  it('data part → 兜底计数,不断流,后续 text 正常滚动', () => {
    const { frames, state } = runAll([evData({ widget: 'chart' }), ...evPair('后续')]);
    expect(state.fallback.unknownDataParts).toBe(1);
    expect(chatsOf(frames)).toHaveLength(1);
    expect(state.fullText).toBe('后续');
  });

  it('ask_user hitl(未消费 kind)+ 无帧 INPUT_REQUIRED 双兜底计数', () => {
    const state = createBcnTranslateState();
    const frames = [
      ...translateStreamEvent(evHitlAskUser(), state, CTX),
      ...translateStreamEvent(evStatus('INPUT_REQUIRED'), state, CTX),
      ...translateStreamEvent(evStatusRecord('INPUT_REQUIRED'), state, CTX),
    ];
    expect(frames).toHaveLength(0);
    expect(state.fallback.unrecognizedHitlRequests).toBe(1);
    expect(state.fallback.inputRequiredWithoutHitl).toBe(1);
  });

  it('exec hitl 伴随的 INPUT_REQUIRED 不计兜底(hitlFrameEmitted 消费)', () => {
    const state = createBcnTranslateState();
    translateStreamEvent(evHitlExec(), state, CTX);
    const out = translateStreamEvent(evStatus('INPUT_REQUIRED'), state, CTX);
    expect(out).toHaveLength(0);
    expect(state.fallback.inputRequiredWithoutHitl).toBe(0);
  });
});

describe('快照面:首帧 Task 落地与幂等对账(D5 恢复数据源)', () => {
  const snap = (text: string, taskState: TaskSnapshot['state'] = 'WORKING') =>
    snapshotWithText('task-1', taskState, text);

  it('前缀收敛:断流窗口缺额只补一次,无分叉留痕', () => {
    const state = createBcnTranslateState();
    state.fullText = '你';
    const out = translateSnapshot(snap('你好!'), state, CTX);
    expect(chatsOf(out)).toHaveLength(1);
    expect(chatsOf(out)[0].message?.content[0].text).toBe('你好!');
    expect(state.fullText).toBe('你好!');
    expect(state.fallback.snapshotDivergence).toBe(0);
    // 幂等:完全一致的快照零帧
    expect(translateSnapshot(snap('你好!'), state, CTX)).toHaveLength(0);
  });

  it('分叉覆写:服务端权威,覆写并留痕', () => {
    const state = createBcnTranslateState();
    state.fullText = '本地说了算';
    const out = translateSnapshot(snap('服务端说了算'), state, CTX);
    expect(state.fullText).toBe('服务端说了算');
    expect(state.fallback.snapshotDivergence).toBe(1);
    expect(chatsOf(out)[0].message?.content[0].text).toBe('服务端说了算');
  });

  it('终态快照附加终帧合成(与 lateTerminal 防重共位)', () => {
    const state = createBcnTranslateState();
    state.fullText = '完成正文';
    const out = translateSnapshot(snap('完成正文', 'COMPLETED'), state, CTX);
    expect(chatsOf(out).some((c) => c.state === 'final')).toBe(true);
    expect(state.terminalApplied).toBe(true);
  });

  it('snapshotText:artifacts 文本优先,statusMessage 兜底', () => {
    expect(snapshotText(snapshotWithText('t1', 'COMPLETED', '来自 artifact'))).toBe(
      '来自 artifact',
    );
    const statusOnly = snapshotOf('task-1', 'WORKING', {
      statusMessage: {
        messageId: 'm1',
        role: 'AGENT',
        parts: [
          {
            kind: 'text',
            text: '来自 status',
            effectiveMediaType: 'text/plain',
            metadata: {},
          },
        ],
        metadata: {},
      },
    });
    expect(snapshotText(statusOnly)).toBe('来自 status');
  });
});

// ─── 契约可消费性:真 OpenClawParser 吃翻译帧(oracle = 唯一权威)───────

describe('翻译帧可消费性(真 OpenClawParser 契约验)', () => {
  const SESSION = 'agent:main:main';

  async function makeParser() {
    const parser = await createTcChatParserFactory()({
      enableThinking: true,
      generateId: () => 'test-msg-id',
    });
    parser.setSessionKey(SESSION);
    return parser;
  }

  it('文本全链:delta 累积、final 触发 onComplete、内容恰等于终稿', async () => {
    const parser = await makeParser();
    // oracle 语义:getResult() 每次新建对象且 done 恒 false;done=true 只落
    // 在 onComplete 回调收到的那份 result 上——断言以捕获件为准。
    let completed: { done?: boolean; content?: string } | null = null;
    parser.onComplete = (result) => {
      completed = result;
    };
    const state = createBcnTranslateState();
    const ctx: BcnTranslateContext = { sessionKey: SESSION, runId: 'task-1' };
    for (const ev of [...evPair('你好'), evStatus('COMPLETED')]) {
      for (const frame of translateStreamEvent(ev, state, ctx)) {
        // oracle 消费整帧;返回 true = 过帧头 + 会话门 + 帧形三道闸
        expect(parser.handleMessage(frame as never)).toBe(true);
      }
    }
    expect(completed).not.toBeNull();
    expect(completed!.done).toBe(true);
    expect(completed!.content).toBe('你好');
    expect(parser.getResult().content).toBe('你好');
  });

  it('审批链:hitl 建挂起、挂起期后置 chat 帧被阻塞、两步释放后恢复', async () => {
    const parser = await makeParser();
    const state = createBcnTranslateState();
    const ctx: BcnTranslateContext = { sessionKey: SESSION, runId: 'task-2' };
    // hitl 先于 INPUT_REQUIRED 状态(投影序),建立 pending
    for (const ev of [evHitlExec('apr-1'), evStatus('INPUT_REQUIRED')]) {
      for (const frame of translateStreamEvent(ev, state, ctx)) {
        parser.handleMessage(frame as never);
      }
    }
    expect(parser.getPendingApproval()?.approvalId).toBe('apr-1');
    // 挂起期后置事件(镜像审批后引擎续交):被 shouldBlock 拦截,不落渲染
    const post = translateStreamEvent(evPair('决议后正文')[0], state, ctx);
    expect(parser.handleMessage(post[0] as never)).toBe(false);
    // 决议两步释放(绝不靠喂帧):updateApprovalStatus + clearPendingApproval
    expect(parser.updateApprovalStatus('apr-1', 'approved')).toBe(true);
    expect(parser.clearPendingApproval().length).toBeGreaterThan(0);
    expect(parser.getPendingApproval()).toBeNull();
  });
});
