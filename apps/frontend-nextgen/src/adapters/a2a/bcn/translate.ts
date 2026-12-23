/**
 * bcn/translate.ts —— 0.2 类型化流事件 → v3 帧(单次翻译、单向消费)。
 * ============================================================================
 * 输入 = model.ts StreamEvent 九类联合(SDK 投影面);输出 = OpenClawParser
 * 可消费的 v3 **整帧**(V3_FRAME_SHAPES 钉形:含 type/event/payload 三层
 * 帧头,payload 携带与宿主 setSessionKey 同键的 sessionKey)。
 *
 * 累计快照滚动(对齐旧 translate.ts 钉板 #3 语义,BCN 面的咬合依据):
 *   · SDK 投影里 append 型 text part 总是成对发 {kind:'text', delta} +
 *     {kind:'text_record'}(projector.fold:277-283),替换式全量替换
 *     (append=false + lastChunk)在类型化事件面上**隐形**——只进 SDK 内部
 *     state,经 completion()/TaskSnapshot 兑现(与旧钉板"artifactUpdate 独占
 *     改写、final 只读"承诺同构);
 *   · 因此流中滚动只认 text.delta(增量);权威终稿在 translateSnapshot
 *     (快照面)做幂等对账,幂收敛而非重放。
 *
 * 兜底边界(spec D4:B3"前端设计兜底,静默处理"):兜底作用于"通过 SDK
 * 校验的标准事件内容里 v3 面不认识的部分"——未知 data/file part、
 * ask_user/mode_switch 类 HITL、无 hitl 的 INPUT_REQUIRED 等:不断流、
 * 不抛错、不产帧,只记日志 + 计数(对 UI 静默,对可观测面不静默;计数
 * 导出供测试断言)。schema 信封级违规由 SDK 层处理,不归本层。
 */
import type {
  HitlInteraction,
  StreamEvent,
  TaskState,
  TaskSnapshot,
} from './model';
import { isTerminalState } from './model';

// ─── v3 帧面(V3_FRAME_SHAPES 钉形的最小类型化;payload 字段名与
// packages/a2a-chat-client/src/v3FrameShapes.ts 各钉条逐一有据)─────────────

export interface BcnV3ChatPayload {
  readonly sessionKey: string;
  readonly runId?: string;
  readonly state: 'delta' | 'final' | 'error' | 'aborted';
  readonly message?: { role: 'assistant'; content: { type: 'text'; text: string }[] };
  readonly errorMessage?: string;
}
export interface BcnV3AgentPayload {
  readonly sessionKey: string;
  readonly runId?: string;
  readonly stream: 'tool' | 'thinking' | 'lifecycle';
  readonly data: Readonly<Record<string, unknown>>;
}
export interface BcnV3ApprovalPayload {
  readonly id: string;
  readonly request: Readonly<Record<string, unknown>>;
  readonly createdAtMs?: number;
  readonly expiresAtMs?: number;
}
export type BcnV3Frame =
  | { type: 'event'; event: 'chat'; payload: BcnV3ChatPayload }
  | { type: 'event'; event: 'agent'; payload: BcnV3AgentPayload }
  | { type: 'event'; event: 'exec.approval.requested'; payload: BcnV3ApprovalPayload };

// ─── 状态与缺口观测(spec D4:兜底计数导出可断言)─────────────────────────

export interface BcnFallbackCounters {
  /** 未知 data part(0.2 合法但 v3 无渲染通道)。 */
  unknownDataParts: number;
  /** 未知 file part(BCN 路径有意不做 bytes/url 渲染,先兜底)。 */
  unknownFileParts: number;
  /** ask_user / mode_switch 类 hitl 或多请求批(v3 审批面仅 exec 一张脸)。 */
  unrecognizedHitlRequests: number;
  /** 无 hitl 事件伴随的 INPUT_REQUIRED(PLAIN_TEXT_INPUT_REQUIRED 挂起)。 */
  inputRequiredWithoutHitl: number;
  /** AUTH_REQUIRED(授权续交流程 slot,任务组 9 语义表后补)。 */
  authRequired: number;
  /** 迟到的终态事件(已被应用的终态再次到达,幂等去重计数)。 */
  lateTerminalEvents: number;
  /** 快照对账发现分叉(服务端权威覆写,观测留痕)。 */
  snapshotDivergence: number;
}

export interface BcnTranslateState {
  /** 累计快照全文(translate 独占改写;final/error/aborted 只读)。 */
  fullText: string;
  /** 终态已合成(防重:迟到终态幂等去重)。 */
  terminalApplied: boolean;
  /** 本批 hitl 是否已产 exec 审批帧(决定随批 INPUT_REQUIRED 是否算兜底)。 */
  hitlFrameEmitted: boolean;
  readonly fallback: BcnFallbackCounters;
}

export function createBcnTranslateState(): BcnTranslateState {
  return {
    fullText: '',
    terminalApplied: false,
    hitlFrameEmitted: false,
    fallback: {
      unknownDataParts: 0,
      unknownFileParts: 0,
      unrecognizedHitlRequests: 0,
      inputRequiredWithoutHitl: 0,
      authRequired: 0,
      lateTerminalEvents: 0,
      snapshotDivergence: 0,
    },
  };
}

/** 翻译上下文:sessionKey 由宿主落键(v3 帧 payload 必带,过 oracle 会话门)。 */
export interface BcnTranslateContext {
  sessionKey: string;
  /** 任务 id:首帧 Task 快照兑现后由 provider 回填;此前帧面可缺省。 */
  runId?: string;
}

// ─── 兜底日志(B3:对 UI 静默 ≠ 对日志静默)─────────────────────────────

function bump(state: BcnTranslateState, key: keyof BcnFallbackCounters): void {
  state.fallback[key] += 1;
  // eslint-disable-next-line no-console -- 兜底观测面:静默的是 UI,不是日志
  console.warn('[bcn-translate] fallback:', key);
}

// ─── 帧构造件(V3_FRAME_SHAPES 钉形)────────────────────────────────────

/** 累计全文的 assistant message(显式返回类型钉 role/content 字面量面)。 */
function assistantMessage(
  text: string,
): NonNullable<BcnV3ChatPayload['message']> {
  return { role: 'assistant', content: [{ type: 'text', text }] };
}

function chatFrame(
  ctx: BcnTranslateContext,
  chat: Omit<BcnV3ChatPayload, 'sessionKey' | 'runId'>,
): BcnV3Frame {
  return {
    type: 'event',
    event: 'chat',
    payload: { ...chat, sessionKey: ctx.sessionKey, runId: ctx.runId },
  };
}

function agentFrame(
  ctx: BcnTranslateContext,
  stream: BcnV3AgentPayload['stream'],
  data: Readonly<Record<string, unknown>>,
): BcnV3Frame {
  return {
    type: 'event',
    event: 'agent',
    payload: { sessionKey: ctx.sessionKey, runId: ctx.runId, stream, data },
  };
}

/** 终态合成:chat 终帧 + lifecycle.end(关 thinking loading;oracle 纯收帧)。 */
function terminalFrames(
  ctx: BcnTranslateContext,
  state: BcnTranslateState,
  stateName: 'final' | 'error' | 'aborted',
  errorMessage?: string,
): readonly BcnV3Frame[] {
  const payload: Omit<BcnV3ChatPayload, 'sessionKey' | 'runId'> =
    stateName === 'aborted'
      ? { state: stateName }
      : { state: stateName, message: assistantMessage(state.fullText) };
  const withError =
    errorMessage !== undefined ? { ...payload, errorMessage } : payload;
  return [
    chatFrame(ctx, withError),
    agentFrame(ctx, 'lifecycle', { phase: 'end' }),
  ];
}

// ─── hitl:exec → v3 审批帧;非 exec/多请求 → 兜底(任务 2.3)──────────────

function isExecRequest(it: HitlInteraction): it is Extract<HitlInteraction, { kind: 'exec' }> {
  return it.kind === 'exec';
}

function translateHitl(
  ctx: BcnTranslateContext,
  state: BcnTranslateState,
  requests: readonly HitlInteraction[],
): readonly BcnV3Frame[] {
  state.hitlFrameEmitted = false;
  // v3 审批面单请求 exec 一张脸(hitl/v1 §4.4:command/toolName≥1 非空)。
  if (requests.length === 1 && isExecRequest(requests[0])) {
    const it = requests[0];
    state.hitlFrameEmitted = true;
    return [
      {
        type: 'event',
        event: 'exec.approval.requested',
        payload: {
          id: it.interactionId,
          // v3 钉形:request 为对象(缺失 oracle 即 throw);command/cwd 对齐
          // exec 交互面,resolvedPath 由引擎私面时代桥接,BCN 面无此字段。
          request: {
            command: it.command ?? it.toolName ?? '',
            cwd: it.cwd ?? '',
            sessionKey: ctx.sessionKey,
            options: it.options,
          },
          expiresAtMs: it.expiresAtMs,
        },
      },
    ];
  }
  for (let i = 0; i < requests.length; i += 1) bump(state, 'unrecognizedHitlRequests');
  return [];
}

// ─── 终态语义映射(状态表 core/v1.md;任务 9.3 语义表 slot 见 错误码)─────

function translateStatus(
  ctx: BcnTranslateContext,
  state: BcnTranslateState,
  taskState: TaskState,
  text?: string,
): readonly BcnV3Frame[] {
  switch (taskState) {
    case 'COMPLETED':
      if (state.terminalApplied) {
        bump(state, 'lateTerminalEvents');
        return [];
      }
      state.terminalApplied = true;
      // 终稿权威:终态快照随批抵达时由 translateSnapshot 对账;此处若 delta
      // 通道已滚出全文则 final 只读;两路都空且本帧带 statusText(引擎把
      // Say 全文放 status.message 的退化形态)兜住显示。
      if (state.fullText === '' && text !== undefined && text !== '') state.fullText = text;
      return terminalFrames(ctx, state, 'final');
    case 'FAILED':
      if (state.terminalApplied) {
        bump(state, 'lateTerminalEvents');
        return [];
      }
      state.terminalApplied = true;
      return terminalFrames(ctx, state, 'error', text ?? 'BCN task failed');
    case 'CANCELED':
    case 'REJECTED':
      if (state.terminalApplied) {
        bump(state, 'lateTerminalEvents');
        return [];
      }
      state.terminalApplied = true;
      return terminalFrames(ctx, state, 'aborted');
    case 'INPUT_REQUIRED':
      // 结构化 HITL 由 hitl 事件承载(先于本状态到达——投影序 projector
      // :159-175);无帧伴随 = PLAIN_TEXT_INPUT_REQUIRED 挂起,v3 无渲染面。
      if (!state.hitlFrameEmitted) bump(state, 'inputRequiredWithoutHitl');
      state.hitlFrameEmitted = false;
      return [];
    case 'AUTH_REQUIRED':
      // 授权挂起:任务组 9 语义表后补;先幂等计数不产帧不断流(B3 兜底)。
      bump(state, 'authRequired');
      return [];
    default:
      // SUBMITTED / WORKING / UNSPECIFIED:流转中间态,无帧。
      return [];
  }
}

// ─── 单事件主入口(纯翻译:只读 ctx、只写 state;帧序即返回序)───────────

export function translateStreamEvent(
  event: StreamEvent,
  state: BcnTranslateState,
  ctx: BcnTranslateContext,
): readonly BcnV3Frame[] {
  switch (event.kind) {
    case 'text': {
      state.fullText += event.delta;
      if (state.fullText === '') return [];
      return [
        chatFrame(ctx, {
          state: 'delta',
          message: assistantMessage(state.fullText),
        }),
      ];
    }
    case 'text_record':
      // 与 text.delta 成对发射(projector.fold:277-283);滚动已由 delta
      // 独占,record 只作存在性消费不产帧(防双重写入)。
      return [];
    case 'thinking': {
      const r = event.record;
      if (r.phase === 'end') return []; // 闭合段由 lifecycle.end 收口
      // v3 thinking 帧:首帧 oracle 读 data.text 建块,后续 delta 优先
      // (V3_FRAME_SHAPES agentThinking 钉条)。
      return [agentFrame(ctx, 'thinking', { text: r.text ?? '', delta: r.text ?? '' })];
    }
    case 'tool': {
      const r = event.record;
      const data: Record<string, unknown> =
        r.phase === 'start'
          ? { phase: 'start', toolCallId: r.toolCallId, name: r.name, args: r.args }
          : {
              phase: 'result',
              toolCallId: r.toolCallId,
              name: r.name,
              result: r.result,
              isError: r.isError === true,
            };
      return [agentFrame(ctx, 'tool', data)];
    }
    case 'hitl':
      return translateHitl(ctx, state, event.requests);
    case 'data':
      bump(state, 'unknownDataParts');
      return [];
    case 'file':
      bump(state, 'unknownFileParts');
      return [];
    case 'status':
      return translateStatus(ctx, state, event.state, event.text);
    case 'status_record':
      // 与 status 成对发射的记录面(projector:160-175),status 已消费。
      return [];
    default: {
      // 结构完备性钉板:StreamEvent 九类全列后不该到这里;
      // 万一未来扩展(0.3)出现未知 kind,静默兜底不硬崩(B3)。
      const exhaustive: never = event;
      console.warn('[bcn-translate] unknown stream event kind:', exhaustive);
      return [];
    }
  }
}

// ─── 快照面:首帧 Task / completion 兑现与对账(D5 恢复 + 终稿权威)──────

/** 快照可显示全文:artifacts 文本优先,status.message 文本兜底。 */
export function snapshotText(snapshot: TaskSnapshot): string {
  const artifactText = (snapshot.artifacts ?? [])
    .flatMap((a) => a.parts)
    .filter((p) => p.kind === 'text')
    .map((p) => (p.kind === 'text' ? p.text : ''))
    .join('');
  if (artifactText !== '') return artifactText;
  const messageText = (snapshot.statusMessage?.parts ?? [])
    .filter((p) => p.kind === 'text')
    .map((p) => (p.kind === 'text' ? p.text : ''))
    .join('');
  return messageText;
}

/**
 * 快照落地(幂等对账,不重放):快照全文是服务端权威累计;
 * 与已滚 fullText 前缀一致则只补差额,分叉则覆写并留痕(snapshotDivergence);
 * 终态快照附加终帧合成(与 translateStatus 的 terminalApplied 去重共位)。
 */
export function translateSnapshot(
  snapshot: TaskSnapshot,
  state: BcnTranslateState,
  ctx: BcnTranslateContext,
): readonly BcnV3Frame[] {
  const frames: BcnV3Frame[] = [];
  const text = snapshotText(snapshot);
  if (text !== state.fullText) {
    const converges = text.startsWith(state.fullText);
    if (!converges) bump(state, 'snapshotDivergence');
    state.fullText = text;
    if (text !== '') {
      frames.push(
        chatFrame(ctx, {
          state: 'delta',
          message: assistantMessage(text),
        }),
      );
    }
  }
  if (isTerminalState(snapshot.state)) {
    const out = translateStatus(ctx, state, snapshot.state, undefined);
    for (const f of out) frames.push(f);
  }
  return frames;
}
