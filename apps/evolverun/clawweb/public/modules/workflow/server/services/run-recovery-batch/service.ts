import { randomUUID } from 'node:crypto';
import type { RunRecoveryBatchRepository, RecoveryBatchRow } from '../../repositories/run-recovery-batch-repository.js';
import { RunRecoveryError, type PreparedRunRecovery, type RunRecoveryActions } from '../run-recovery-action.js';
import {
  DISPATCH_TIMEOUT_MS, MAX_RECOVERY_ITEMS, OBSERVATION_TIMEOUT_MS, PREVIEW_TTL_MS,
  parseRecoveryScope, publicBatch, publicItem,
} from './policy.js';
import type { RunRecoveryBatchSource } from './source.js';
import { RecoveryBatchError, type RecoveryBatchServiceApi, type RecoveryScope, type RecoveryStoredBatch,
  type RecoveryStoredItem, type RecoveryTarget } from './types.js';

const conflict = () => new RecoveryBatchError(409, 'RECOVERY_BATCH_CONFLICT', '已有运行中的批次，或预览已变化；请刷新后再试。');
const missing = () => new RecoveryBatchError(404, 'RECOVERY_BATCH_NOT_FOUND', '未找到批次。');
const sameTarget = (a: RecoveryTarget | null, b: RecoveryTarget) => a?.flowId === b.flowId && a.completedAt === b.completedAt && a.epoch === b.epoch;
const outstanding = (item: RecoveryStoredItem) => item.status === 'dispatching' || item.status === 'awaiting';
const interval = (batch: RecoveryStoredBatch) => batch.intervalSeconds * 1000;

type BatchStore = Pick<RunRecoveryBatchRepository, 'ensureAvailable' | 'insertPreview' | 'find' | 'latest' | 'active' | 'activate' | 'save'>;
type BatchSource = Pick<RunRecoveryBatchSource, 'candidates' | 'failed' | 'failedNodes' | 'sourceFingerprint' | 'observe'>;

type RangePolicy = { entireRange?: false; source: BatchSource }
  | { entireRange: true; source: BatchSource & Pick<RunRecoveryBatchSource, 'rangeCandidates'> };
const queueReady = (items: RecoveryStoredItem[]): RecoveryStoredItem[] => items.map(item =>
  item.status === 'ready' ? { ...item, status: 'queued', round: 1 } : item);

export class RunRecoveryBatchService implements RecoveryBatchServiceApi {
  private readonly prefix: string;
  constructor(private readonly deps: {
    environment: string;
    store: BatchStore;
    actions: RunRecoveryActions;
    enabled: boolean;
    now?: () => number;
  } & RangePolicy) { this.prefix = `${deps.environment}:`; }

  private get now(): number { return this.deps.now?.() ?? Date.now(); }
  private scope(workflowId: string): string { return `${this.prefix}${workflowId}`; }

  async capabilities() {
    const allowed = this.deps.enabled && await this.deps.store.ensureAvailable();
    const deliveryMode = this.deps.actions.deliveryMode;
    return { allowed, ...(allowed && (this.deps.entireRange || deliveryMode) && { singleRoundOnly: true as const }),
      ...(allowed && this.deps.entireRange && { entireRange: true as const }), ...(allowed && deliveryMode && { deliveryMode }) };
  }

  async preview(workflowId: string, actorId: string, input: unknown) {
    if (!(await this.capabilities()).allowed) throw new RecoveryBatchError(503, 'RECOVERY_UNAVAILABLE', '批量处理暂不可用。');
    const { executionScope, ...options } = parseRecoveryScope(input);
    if (this.deps.actions.deliveryMode === 'openclaw-message' && options.maxRounds !== 1) {
      throw new RecoveryBatchError(400, 'RECOVERY_MANUAL_ONLY', '每次确认仅发送一轮。');
    }
    const from = Math.ceil(Date.parse(options.from) / 1000);
    const to = Math.floor(Date.parse(options.to) / 1000);
    let range: RecoveryStoredBatch['range'];
    let targets: RecoveryTarget[];
    if (executionScope === 'range') {
      if (!this.deps.entireRange) {
        throw new RecoveryBatchError(400, 'INVALID_RECOVERY_SCOPE', '当前站点不支持整个时间范围执行。');
      }
      if (options.maxRounds !== 1) {
        throw new RecoveryBatchError(400, 'RECOVERY_MANUAL_ONLY', '整个所选范围内，每条运行最多发送一次。');
      }
      // The DB stores completion times in seconds; exclude the current, not-yet-closed second.
      const cutoff = Math.min(to, Math.floor(this.now / 1000) - 1);
      const page = await this.rangePage(workflowId, from, cutoff);
      targets = page.targets;
      range = { page: 1, to: cutoff, beforeId: page.beforeId,
        previous: { scanned: 0, succeeded: 0, failed: 0, skipped: 0, unknown: 0 } };
    } else {
      targets = await this.deps.source.candidates(workflowId, from, to, MAX_RECOVERY_ITEMS + 1);
      if (targets.length > MAX_RECOVERY_ITEMS) {
        throw new RecoveryBatchError(413, 'RECOVERY_SCOPE_TOO_LARGE', `匹配超过 ${MAX_RECOVERY_ITEMS} 条运行，请缩短时间范围。`);
      }
    }
    const items = await this.prepareItems(workflowId, options, targets);
    const now = this.now;
    const batch: RecoveryStoredBatch = { ...options, workflowId, batchId: randomUUID(), items,
      currentRound: 0, stopRequested: false, nextRoundAt: null, status: 'completed', ...(range && { range }) };
    const expiresAt = now + PREVIEW_TTL_MS;
    await this.deps.store.insertPreview({ scope: this.scope(workflowId), ownerId: actorId, expiresAt, batch }, now);
    return { previewId: batch.batchId, expiresAt, items: items.map(publicItem),
      ...(range && { range: { hasMore: range.beforeId !== null } }) };
  }

  private async rangePage(workflowId: string, from: number, to: number, beforeId?: string) {
    if (!this.deps.entireRange) throw new Error('Range recovery requires a range source');
    const rows = await this.deps.source.rangeCandidates(workflowId, from, to, MAX_RECOVERY_ITEMS + 1, beforeId);
    const page = rows.slice(0, MAX_RECOVERY_ITEMS);
    return { targets: page.map(row => row.target), beforeId: rows.length > page.length ? page[page.length - 1].id : null };
  }

  private async prepareItems(workflowId: string, options: Pick<RecoveryScope, 'mode'>, targets: RecoveryTarget[]) {
    const items: RecoveryStoredItem[] = [];
    // Bound DB fan-out while keeping preview responsive for larger windows.
    for (let i = 0; i < targets.length; i += 8) {
      items.push(...await Promise.all(targets.slice(i, i + 8).map(async (target): Promise<RecoveryStoredItem> => {
        const item: RecoveryStoredItem = { flowId: target.flowId, completedAt: target.completedAt, target,
          nodeId: null, status: 'ready', detail: null, round: 0, newFlowId: null, attempt: null, fingerprint: null };
        try {
          const { prepared, fingerprint } = await this.prepare(workflowId, options, item, false);
          return { ...item, nodeId: prepared.nodeId, fingerprint };
        } catch (error) {
          return { ...item, status: 'skipped', detail: this.skipReason(error, options.mode) };
        }
      })));
    }
    return items;
  }

  async activate(workflowId: string, actorId: string, previewId: string) {
    if (!(await this.capabilities()).allowed) throw new RecoveryBatchError(503, 'RECOVERY_UNAVAILABLE', '批量处理暂不可用。');
    const row = await this.deps.store.find(this.scope(workflowId), previewId);
    if (!row || row.ownerId !== actorId) throw missing();
    if (row.kind === 'batch') return publicBatch(row.batch);
    if (this.deps.actions.deliveryMode === 'openclaw-message' && row.batch.maxRounds !== 1) throw conflict();
    if (row.expiresAt <= this.now) throw new RecoveryBatchError(410, 'RECOVERY_PREVIEW_EXPIRED', '预览已过期，请重新预览。');
    const hasMore = row.batch.range?.beforeId != null;
    if (!hasMore && !row.batch.items.some(item => item.status === 'ready')) {
      throw new RecoveryBatchError(422, 'RECOVERY_NO_ELIGIBLE_ITEMS', '没有可发送的失败运行。');
    }
    const batch: RecoveryStoredBatch = { ...row.batch, currentRound: 1, status: 'running',
      items: queueReady(row.batch.items) };
    if (!await this.deps.store.activate(row, batch, this.now)) {
      const confirmed = await this.deps.store.find(row.scope, row.id);
      if (confirmed?.kind === 'batch' && confirmed.ownerId === actorId) return publicBatch(confirmed.batch);
      throw conflict();
    }
    return publicBatch(batch);
  }

  async latest(workflowId: string) {
    const row = await this.deps.store.latest(this.scope(workflowId));
    return row ? publicBatch(row.batch) : null;
  }

  async get(workflowId: string, batchId: string) { return publicBatch((await this.findBatch(workflowId, batchId)).batch); }

  async stop(workflowId: string, batchId: string) {
    // A worker may be committing an in-flight send/observation at the same time. Never clear its receipt.
    for (let i = 0; i < 6; i++) {
      const row = await this.findBatch(workflowId, batchId);
      if (row.batch.status !== 'running' || row.batch.stopRequested) return publicBatch(row.batch);
      const batch: RecoveryStoredBatch = { ...row.batch, stopRequested: true, nextRoundAt: null,
        items: row.batch.items.map(item => item.status === 'queued'
          ? { ...item, status: 'stopped', detail: '已取消后续发送。' } : item) };
      if (!batch.items.some(outstanding)) batch.status = 'stopped';
      if (await this.deps.store.save(row, batch, this.now)) return publicBatch(batch);
    }
    throw conflict();
  }

  /** One mutation per batch per tick; durable CAS is the dispatch claim across workers. */
  async tick() {
    if (!this.deps.enabled) return;
    const rows = await this.deps.store.active(this.prefix, 24);
    for (const row of rows) {
      try { await this.advance(row); }
      catch { console.warn('[workflow-recovery] batch advance failed; will reconcile persisted state'); }
    }
  }

  private async findBatch(workflowId: string, batchId: string) {
    const row = await this.deps.store.find(this.scope(workflowId), batchId);
    if (!row || row.kind !== 'batch') throw missing();
    return row;
  }

  private async prepare(workflowId: string, options: Pick<RecoveryScope, 'mode'>, item: RecoveryStoredItem, recheck: boolean) {
    const { flowId } = item.target;
    const fingerprint = await this.deps.source.sourceFingerprint(workflowId, flowId);
    if (!fingerprint && !recheck && this.deps.actions.deliveryMode === 'openclaw-message') {
      throw new RecoveryBatchError(422, 'RECOVERY_SOURCE_UNVERIFIED', '缺少可信的原始启动记录，或此运行不支持重跑 / 重试。');
    }
    if (!fingerprint || (recheck && item.fingerprint && fingerprint !== item.fingerprint)
      || !sameTarget(await this.deps.source.failed(workflowId, flowId), item.target)) {
      throw new RecoveryBatchError(409, 'RECOVERY_SOURCE_CHANGED', '运行或启动信息已变化，或不支持恢复子运行 / 试运行。');
    }
    const source = await this.deps.actions.getSource(flowId);
    if (source.workflowId !== workflowId) throw missing();
    const requestId = randomUUID();
    if (options.mode === 'rerun') return { fingerprint, prepared: await this.deps.actions.prepare({ flowId, requestId, mode: 'rerun' }, source) };
    const nodes = await this.deps.source.failedNodes(workflowId, flowId);
    if (nodes.length !== 1) throw new RecoveryBatchError(422, 'RECOVERY_NODE_AMBIGUOUS',
      nodes.length > 1 ? '有多个失败节点，请在运行详情手动选择。' : '未找到可确认的失败节点。');
    if (recheck && item.nodeId !== null && nodes[0] !== item.nodeId) {
      throw new RecoveryBatchError(409, 'RECOVERY_SOURCE_CHANGED', '目标失败节点已变化，请重新确认。');
    }
    return { fingerprint, prepared: await this.deps.actions.prepare({ flowId, requestId, mode: 'retry', nodeId: nodes[0], expectedEpoch: item.target.epoch }, source) };
  }

  private skipReason(error: unknown, mode: RecoveryScope['mode']): string {
    if (error instanceof RecoveryBatchError) return error.message;
    if (error instanceof RunRecoveryError) {
      if (error.code === 'unavailable') throw error;
      if (error.code === 'target_unavailable') return '原 Bot 的投递通道不可用，未发送。';
      if (error.code === 'original_session_unavailable') return '无法确认原 OpenClaw 会话，未发送。';
      if (error.code === 'retry_protocol_unavailable') return '原 Bot 尚未启用代次保护的重试协议。';
      return error.code === 'invalid_source'
        ? (mode === 'rerun' ? '缺少可重放的启动信息或原 Bot。' : '缺少原 Bot 会话，或该运行不支持续跑。')
        : '运行或节点不再符合执行条件。';
    }
    throw error;
  }

  private async advance(row: RecoveryBatchRow): Promise<void> {
    const batch = row.batch;
    if (batch.range && !this.deps.entireRange) throw new Error('Cannot advance a range queue with a fixed-list worker');
    const now = this.now;
    const dispatching = batch.items.findIndex(item => item.status === 'dispatching');
    if (dispatching !== -1) {
      const attempt = batch.items[dispatching].attempt;
      if (!attempt || now - attempt.startedAt >= DISPATCH_TIMEOUT_MS) {
        await this.saveItem(row, dispatching, { status: 'unknown', detail: '发送结果未确认，不自动重发。' });
      }
      return;
    }
    const awaiting = batch.items.flatMap((item, index) => item.status === 'awaiting' ? [{ item, index }] : [])
      .sort((a, b) => (a.item.attempt?.checkedAt ?? 0) - (b.item.attempt?.checkedAt ?? 0));
    const queued = batch.items.findIndex(item => item.status === 'queued');
    // Send at most one command per batch per tick, and let reads catch up before the next round.
    if (!batch.stopRequested && queued !== -1) return this.send(row, queued);
    if (awaiting.length) {
      const changed = [...batch.items];
      // One write for a bounded group of observations. Keep terminal transitions atomic with stop.
      for (const { item, index } of awaiting.slice(0, 12)) changed[index] = await this.check(row, item, now);
      await this.deps.store.save(row, { ...batch, items: changed }, this.now);
      return;
    }
    if (batch.range) {
      if (batch.stopRequested || batch.range.beforeId === null) {
        await this.deps.store.save(row, { ...batch, status: batch.stopRequested ? 'stopped' : 'completed' }, now);
      } else {
        await this.advanceRange(row, batch.range, batch.range.beforeId);
      }
      return;
    }
    const retryable = (item: RecoveryStoredItem) => item.status === 'failed' && item.round === batch.currentRound
      && item.attempt !== null && (item.target.flowId !== item.attempt.target.flowId || item.target.epoch > item.attempt.target.epoch);
    if (batch.stopRequested || batch.currentRound >= batch.maxRounds || !batch.items.some(retryable)) {
      await this.deps.store.save(row, { ...batch, status: batch.stopRequested ? 'stopped' : 'completed', nextRoundAt: null }, now);
    } else if (batch.nextRoundAt === null) {
      await this.deps.store.save(row, { ...batch, nextRoundAt: now + interval(batch) }, now);
    } else if (now >= batch.nextRoundAt) {
      const round = batch.currentRound + 1;
      await this.deps.store.save(row, { ...batch, currentRound: round, nextRoundAt: null,
        items: batch.items.map(item => retryable(item) ? { ...item, status: 'queued', round, attempt: null,
          nodeId: null, detail: null, fingerprint: null, newFlowId: null, history: [...(item.history ?? []),
            { round: item.round, status: item.status, detail: item.detail, newFlowId: item.newFlowId, attempt: item.attempt }] } : item) }, now);
    }
  }

  private async advanceRange(row: RecoveryBatchRow, range: NonNullable<RecoveryStoredBatch['range']>, cursor: string) {
    const batch = row.batch;
    const { targets, beforeId } = await this.rangePage(batch.workflowId,
      Math.ceil(Date.parse(batch.from) / 1000), range.to, cursor);
    if (!targets.length) {
      await this.deps.store.save(row, { ...batch, status: 'completed', range: { ...range, beforeId: null } }, this.now);
      return;
    }
    const items = await this.prepareItems(batch.workflowId, batch, targets);
    const previous = { ...range.previous, scanned: range.previous.scanned + batch.items.length };
    for (const { status } of batch.items) {
      if (status === 'sent') previous.sent = (previous.sent ?? 0) + 1;
      if (status === 'succeeded' || status === 'failed' || status === 'skipped' || status === 'unknown') previous[status]++;
    }
    // No sends during the scan. Stop and other workers can win the same revision;
    // the cursor advances only along with its next page of queued candidates.
    await this.deps.store.save(row, { ...batch, items: queueReady(items),
      range: { ...range, page: range.page + 1, previous, beforeId } }, this.now);
  }

  private async check(row: RecoveryBatchRow, item: RecoveryStoredItem, now: number): Promise<RecoveryStoredItem> {
    const attempt = item.attempt;
    if (!attempt) return { ...item, status: 'unknown', detail: '缺少发送凭证，请人工确认。' };
    const observed = await this.deps.source.observe(row.batch.mode, row.batch.workflowId, attempt, item.nodeId);
    const base = { ...item, newFlowId: observed.newFlowId ?? item.newFlowId, attempt: { ...attempt, checkedAt: now } };
    if (observed.state === 'succeeded') return { ...base, status: 'succeeded', detail: '运行已成功。' };
    if (observed.state === 'failed' && observed.target) {
      return { ...base, status: 'failed', detail: '运行已确认再次失败。', target: observed.target };
    }
    if (observed.state === 'unknown' || now - attempt.startedAt >= OBSERVATION_TIMEOUT_MS) {
      return { ...base, status: 'unknown', detail: '无法确认本轮的运行结果，不自动重发。' };
    }
    return { ...base, detail: base.newFlowId ? '已关联新 Run，等待执行结果。' : 'Bot 已受理，等待运行结果。' };
  }

  private async saveItem(row: RecoveryBatchRow, index: number, patch: Partial<RecoveryStoredItem>) {
    const items = [...row.batch.items];
    items[index] = { ...items[index], ...patch };
    return this.deps.store.save(row, { ...row.batch, items }, this.now);
  }

  private async send(row: RecoveryBatchRow, index: number) {
    const item = row.batch.items[index];
    let prepared: PreparedRunRecovery;
    let fingerprint: string;
    try { ({ prepared, fingerprint } = await this.prepare(row.batch.workflowId, row.batch, item, true)); }
    catch (error) {
      await this.saveItem(row, index, { status: item.round > 1 ? 'failed' : 'skipped', detail: this.skipReason(error, row.batch.mode) });
      return;
    }
    const attempt = { requestId: prepared.requestId, botId: prepared.botId, startedAt: this.now, checkedAt: 0,
      sessionId: null, messageId: null, target: item.target };
    if (!await this.saveItem(row, index, { status: 'dispatching', nodeId: prepared.nodeId, detail: '正在向 Bot 发送。', attempt, fingerprint })) return;
    const workflowId = row.batch.workflowId;
    const latestNodes = prepared.mode === 'retry' ? await this.deps.source.failedNodes(workflowId, item.target.flowId) : [];
    if (!sameTarget(await this.deps.source.failed(workflowId, item.target.flowId), item.target)
      || await this.deps.source.sourceFingerprint(workflowId, item.target.flowId) !== fingerprint
      || (prepared.mode === 'retry' && (latestNodes.length !== 1 || latestNodes[0] !== prepared.nodeId))) {
      const latest = await this.deps.store.find(row.scope, row.id);
      const active = latest?.batch.items[index];
      if (latest && active?.status === 'dispatching' && active.attempt?.requestId === attempt.requestId) {
        await this.saveItem(latest, index, { status: item.round > 1 ? 'failed' : 'skipped', detail: '运行已变化，未发送。' });
      }
      return;
    }
    const authorizeSend = async () => {
      const latest = await this.deps.store.find(row.scope, row.id);
      const claimed = latest?.batch.items[index];
      if (!latest || claimed?.status !== 'dispatching' || claimed.attempt?.requestId !== attempt.requestId) return false;
      if (latest.batch.stopRequested) {
        await this.saveItem(latest, index, { status: 'stopped', detail: '已取消后续发送。' });
        return false;
      }
      return this.now - attempt.startedAt < DISPATCH_TIMEOUT_MS;
    };
    if (!await authorizeSend()) return;
    const receipt = await this.deps.actions.dispatch(prepared, authorizeSend);
    for (let i = 0; i < 6; i++) {
      const latest = await this.deps.store.find(row.scope, row.id);
      const active = latest?.batch.items[index];
      if (!latest || active?.status !== 'dispatching' || active.attempt?.requestId !== attempt.requestId) return;
      let patch: Partial<RecoveryStoredItem>;
      if (receipt.outcome === 'accepted' || receipt.outcome === 'sent') {
        patch = {
          status: receipt.outcome === 'sent' ? 'sent' : 'awaiting',
          detail: receipt.outcome === 'sent' ? '已发送' : 'Bot 已受理，等待运行结果。',
          attempt: { ...attempt, sessionId: receipt.sessionId, messageId: receipt.messageId },
        };
      } else {
        patch = receipt.outcome === 'failed' ? { status: 'failed', detail: this.deps.actions.deliveryMode === 'openclaw-message'
          ? '发送失败，不自动重发。' : 'Bot 拒绝请求，不自动重发。' }
          : { status: 'unknown', detail: '发送结果未确认，不自动重发。' };
      }
      if (await this.saveItem(latest, index, patch)) return;
    }
  }
}
