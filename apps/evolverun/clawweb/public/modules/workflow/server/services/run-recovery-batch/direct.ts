import { createHmac, randomUUID, timingSafeEqual, type KeyObject } from 'node:crypto';
import { RunRecoveryError, type RunRecoveryActions } from '../run-recovery-action.js';
import { RECOVERY_SAFE_ID } from '../run-recovery-provenance.js';
import { MAX_RECOVERY_ITEMS, PREVIEW_TTL_MS, parseRecoveryScope } from './policy.js';
import type { RunRecoveryBatchSource } from './source.js';
import { RecoveryBatchError, type RecoveryItem, type RecoveryMode, type RecoveryTarget } from './types.js';

type Ticket = {
  workflowId: string; actorId: string; mode: RecoveryMode; target: RecoveryTarget;
  nodeId: string | null; fingerprint: string; expiresAt: number;
};

type Page = {
  workflowId: string; actorId: string; mode: RecoveryMode;
  from: number; to: number; beforeId?: string;
  paged: boolean;
};
// Sixteen sequential requests fit within the ten-minute ticket TTL at the browser timeout.
export const DIRECT_RECOVERY_PAGE_SIZE = 16;

const itemFor = (target: RecoveryTarget): RecoveryItem => ({ flowId: target.flowId, completedAt: target.completedAt,
  nodeId: null, status: 'ready', detail: null, round: 0, newFlowId: null });
const invalidTicket = () => new RecoveryBatchError(400, 'INVALID_RECOVERY_CONFIRMATION', '请从当前工作流重新预览后确认。');
const expiredTicket = () => new RecoveryBatchError(410, 'RECOVERY_PREVIEW_EXPIRED', '预览已过期，未发送此项。');
const changed = () => new RecoveryBatchError(409, 'RECOVERY_SOURCE_CHANGED', '运行或失败节点已变化，未发送。');

function skipReason(error: unknown): string {
  if (error instanceof RecoveryBatchError) return error.message;
  if (!(error instanceof RunRecoveryError) || error.code === 'unavailable') throw error;
  if (error.code === 'invalid_source') return '缺少可安全恢复的原始运行信息，未发送。';
  if (error.code === 'original_session_unavailable') return '无法确认原 OpenClaw 会话，未发送。';
  if (error.code === 'target_unavailable') return '原 Bot 的投递通道不可用，未发送。';
  return '运行或节点不再符合执行条件，未发送。';
}

/** Each send request performs one synchronous delivery. No queue, claims, writes or background processing. */
export function createDirectRunRecoveryService({ source, actions, signingKey, now = Date.now }: {
  source: Pick<RunRecoveryBatchSource, 'candidates' | 'rangeCandidates' | 'failed' | 'failedNodes' | 'sourceFingerprint'>;
  actions: RunRecoveryActions;
  signingKey: KeyObject;
  now?: () => number;
}) {
  if (actions.deliveryMode !== 'openclaw-message') throw new Error('Direct recovery requires OpenClaw message delivery');

  function mac(purpose: 'preview' | 'cursor', payload: string) {
    // Separate delivery and pagination tokens from each other and from run-registration evidence.
    return createHmac('sha256', signingKey).update(`clawweb:direct-recovery-${purpose}:v1\0`).update(payload).digest();
  }

  function seal(purpose: 'preview' | 'cursor', value: Ticket | (Page & { expiresAt: number })) {
    const payload = Buffer.from(JSON.stringify(value)).toString('base64url');
    return `${payload}.${mac(purpose, payload).toString('base64url')}`;
  }

  function open(purpose: 'preview' | 'cursor', token: string): unknown {
    if (token.length > 4096) throw invalidTicket();
    const match = /^([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]{43})$/.exec(token);
    if (!match) throw invalidTicket();
    const [, payload, signature] = match;
    const supplied = Buffer.from(signature, 'base64url');
    if (!timingSafeEqual(mac(purpose, payload), supplied) || supplied.toString('base64url') !== signature) throw invalidTicket();
    // Only parse data that was issued by seal() for this version and host key.
    return JSON.parse(Buffer.from(payload, 'base64url').toString('utf8'));
  }

  function pageFor(workflowId: string, actorId: string, input: unknown): Page {
    if (input && typeof input === 'object' && Object.hasOwn(input, 'continuation')) {
      const { continuation } = input as { continuation: unknown };
      if (Object.keys(input).length !== 1 || typeof continuation !== 'string') throw invalidTicket();
      const page = open('cursor', continuation) as Page & { expiresAt: number };
      if (page.workflowId !== workflowId || page.actorId !== actorId) throw invalidTicket();
      if (now() >= page.expiresAt) throw expiredTicket();
      return page;
    }
    // Old assets omit paging and still receive the original fixed-preview protocol.
    let scopeInput = input;
    let paged = false;
    if (input && typeof input === 'object' && !Array.isArray(input) && Object.hasOwn(input, 'paging')) {
      const { paging, ...scope } = input as Record<string, unknown>;
      if (paging !== true) throw invalidTicket();
      paged = true;
      scopeInput = scope;
    }
    const scope = parseRecoveryScope(scopeInput);
    if (scope.maxRounds !== 1 || scope.executionScope) throw new RecoveryBatchError(400, 'RECOVERY_MANUAL_ONLY', '每项仅发送一次，不安排自动重试。');
    return { workflowId, actorId, paged, mode: scope.mode, from: Math.ceil(Date.parse(scope.from) / 1000),
      to: Math.min(Math.floor(Date.parse(scope.to) / 1000), Math.floor(now() / 1000) - 1) };
  }

  async function assertCurrent(workflowId: string, target: RecoveryTarget) {
    const latest = await source.failed(workflowId, target.flowId);
    if (latest?.flowId !== target.flowId || latest.completedAt !== target.completedAt || latest.epoch !== target.epoch) throw changed();
  }

  async function retryNode(workflowId: string, flowId: string) {
    const nodes = await source.failedNodes(workflowId, flowId);
    if (nodes.length !== 1) throw new RecoveryBatchError(422, 'RECOVERY_NODE_AMBIGUOUS',
      nodes.length > 1 ? '有多个失败节点，请在运行详情手动选择。' : '未找到可确认的失败节点。');
    return nodes[0];
  }

  async function prepare(workflowId: string, { target, mode, nodeId }: Pick<Ticket, 'target' | 'mode' | 'nodeId'>) {
    const { flowId, epoch } = target;
    const origin = await actions.getSource(flowId);
    if (origin.workflowId !== workflowId) throw changed();
    // Treat each explicit POST as a new request, like single-run recovery. A
    // reused BaaS message ID can return an old session without a fresh send.
    const requestId = randomUUID();
    return actions.prepare(mode === 'rerun' ? { flowId, requestId, mode }
      : { flowId, requestId, mode, nodeId: nodeId ?? '', expectedEpoch: epoch }, origin);
  }

  return {
    async preview(workflowId: string, actorId: string, input: unknown) {
      const page = pageFor(workflowId, actorId, input);
      const { from, to, mode, beforeId, paged } = page;
      const rows = paged && from <= to ? await source.rangeCandidates(workflowId, from, to, DIRECT_RECOVERY_PAGE_SIZE + 1, beforeId) : [];
      const selected = rows.slice(0, DIRECT_RECOVERY_PAGE_SIZE);
      const targets = paged ? selected.map(row => row.target) : from <= to ? await source.candidates(workflowId, from, to, MAX_RECOVERY_ITEMS + 1) : [];
      if (!paged && targets.length > MAX_RECOVERY_ITEMS) {
        return { items: targets.slice(0, MAX_RECOVERY_ITEMS).map(target => ({ ...itemFor(target), status: 'skipped' as const,
          detail: '超出单次发送上限，缩小范围后重新预览。' })), snapshot: null, hasMore: true, expiresAt: now() + PREVIEW_TTL_MS };
      }
      const items: RecoveryItem[] = [];
      const ready: Omit<Ticket, 'expiresAt'>[] = [];
      for (let i = 0; i < targets.length; i += 8) {
        items.push(...await Promise.all(targets.slice(i, i + 8).map(async (target): Promise<RecoveryItem> => {
          const item = itemFor(target);
          try {
            if (!RECOVERY_SAFE_ID.test(target.flowId)) throw new RunRecoveryError('invalid_source');
            await assertCurrent(workflowId, target);
            const fingerprint = await source.sourceFingerprint(workflowId, target.flowId);
            if (!fingerprint) throw new RunRecoveryError('invalid_source');
            const nodeId = mode === 'retry' ? await retryNode(workflowId, target.flowId) : null;
            const ticket = { workflowId, actorId, target, nodeId, mode, fingerprint };
            await prepare(workflowId, ticket);
            ready.push(ticket);
            return { ...item, nodeId };
          } catch (error) {
            return { ...item, status: 'skipped', detail: skipReason(error) };
          }
        })));
      }
      const expiresAt = now() + PREVIEW_TTL_MS;
      const tail = selected.at(-1);
      const continuation = tail && rows.length > selected.length
        ? seal('cursor', { ...page, beforeId: tail.id, expiresAt }) : null;
      const snapshot = Object.fromEntries(ready.map(ticket => [ticket.target.flowId, seal('preview', { ...ticket, expiresAt })]));
      return { items, snapshot, hasMore: continuation !== null, ...(paged && { continuation }), expiresAt };
    },

    async send(workflowId: string, actorId: string, flowId: string, snapshot: string): Promise<RecoveryItem> {
      const ticket = open('preview', snapshot) as Ticket;
      if (ticket.workflowId !== workflowId || ticket.actorId !== actorId || ticket.target.flowId !== flowId) throw invalidTicket();
      if (now() >= ticket.expiresAt) throw expiredTicket();
      const { target, nodeId, fingerprint, mode } = ticket;
      const item = { ...itemFor(target), nodeId, round: 1 };
      async function verify() {
        if (now() >= ticket.expiresAt) throw expiredTicket();
        await assertCurrent(workflowId, target);
        if (await source.sourceFingerprint(workflowId, flowId) !== fingerprint
          || (mode === 'retry' && await retryNode(workflowId, flowId) !== nodeId)) throw changed();
        if (now() >= ticket.expiresAt) throw expiredTicket();
      }
      let prepared;
      try {
        await verify();
        prepared = await prepare(workflowId, ticket);
      } catch (error) {
        return { ...item, status: 'skipped', detail: skipReason(error) };
      }
      let blocked: string | undefined;
      const receipt = await actions.dispatch(prepared, async () => {
        try { await verify(); return true; }
        catch (error) {
          blocked = error instanceof RecoveryBatchError ? error.message : '无法重新核对运行，未发送。';
          return false;
        }
      });
      if (blocked) return { ...item, status: 'skipped', detail: blocked };
      if (receipt.outcome === 'sent') return { ...item, status: 'sent', detail: '已发送' };
      if (receipt.outcome === 'failed') return { ...item, status: 'failed', detail: '投递通道明确拒绝，未发送。' };
      return { ...item, status: 'unknown', detail: '未确认是否送达，不会自动重发。' };
    },
  };
}

export type DirectRunRecoveryService = ReturnType<typeof createDirectRunRecoveryService>;
