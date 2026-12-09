import type {
  RepairGenerationInput,
  RepairQuery,
  RepairVerification,
  RepairVerificationScope,
} from '@/domain/taskEscortParity/repairTypes';
import { repairController as api } from '@/services/backendApi/harnessFlow/repairController';
import { array, count, match, object, text } from './evolutionMapper';
import { evolutionRead } from './evolutionService';
import {
  candidatesView,
  repairGenerationLookup,
  repairGenerationReceipt,
  repairItemView,
  taskView,
} from './repairMapper';

type GenerationFailure = { message: string; outcome: 'rejected' | 'unknown' };

class RepairGenerationError extends Error {
  constructor(message: string, readonly outcome: GenerationFailure['outcome']) {
    super(message);
  }
}

function errorFields(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : undefined;
}

export function repairGenerationFailure(error: unknown): GenerationFailure {
  if (error instanceof RepairGenerationError) return { message: error.message, outcome: error.outcome };
  const failure = errorFields(error);
  const body = errorFields(failure?.data);
  const status = failure?.status;
  const code = body?.code;
  if (
    status === 503 &&
    code === 'CAPABILITY_UNAVAILABLE' &&
    body?.reasonCode === 'BASELINE_READ_FAILED' &&
    body.stage === 'baseline' &&
    body.outcome === 'not_created'
  ) {
    return { message: '无法读取当前生效版本的部署包，草稿未创建。', outcome: 'rejected' };
  }
  // The shared client also reports a recognized login gate without an HTTP status.
  if (status === 401 || status === 403 || (error instanceof Error && error.name === 'AceLoginRedirectError')) {
    return { message: '请求被拒绝，请核对登录状态和工作流编辑权限。', outcome: 'rejected' };
  }
  if ((status === 400 && code === 'INVALID_INPUT') || (status === 413 && code === 'PAYLOAD_TOO_LARGE')) {
    return { message: '提交内容不符合要求，请检查所选建议与修复要求。', outcome: 'rejected' };
  }
  // Not all 404/409 codes are pre-commit: the revision may already exist or its request key may be occupied.
  if (
    (status === 404 && (code === 'WORKFLOW_NOT_FOUND' || code === 'ITEM_NOT_FOUND')) ||
    (status === 409 &&
      typeof code === 'string' &&
      ['SOURCE_CHANGED', 'ITEM_BUSY', 'ACTIVE_TASK_CONFLICT', 'STATE_CONFLICT'].includes(code))
  ) {
    return { message: '工作流、建议来源或任务状态已变化，请刷新后重新核对。', outcome: 'rejected' };
  }
  return { message: '生成结果尚未确认，请先核对本次请求。', outcome: 'unknown' };
}

function requireGenerationScope(workflowId: string, requestId: string, userId: string) {
  if (!workflowId.trim() || !requestId.trim() || !userId.trim()) {
    throw new RepairGenerationError('缺少明确的工作流、请求或用户身份。', 'rejected');
  }
}

export const repairService = {
  async create(
    input: RepairGenerationInput,
    userId: string,
    signal: AbortSignal,
  ): Promise<{ taskId: string; revision: number }> {
    const { workflowId, requestId } = input;
    requireGenerationScope(workflowId, requestId, userId);
    try {
      const revision = await api.create(input, userId, signal);
      signal.throwIfAborted();
      return repairGenerationReceipt(revision, workflowId, requestId);
    } catch (error) {
      const { message, outcome } = repairGenerationFailure(error);
      throw new RepairGenerationError(message, outcome);
    }
  },
  async lookup(
    workflowId: string,
    requestId: string,
    userId: string,
    signal: AbortSignal,
  ): Promise<{ taskId: string; revision: number } | null> {
    requireGenerationScope(workflowId, requestId, userId);
    try {
      const envelope = await api.lookup(workflowId, requestId, userId, signal);
      signal.throwIfAborted();
      return repairGenerationLookup(envelope, workflowId, requestId);
    } catch {
      throw new RepairGenerationError('无法核对本次生成请求，请稍后再次核对。', 'unknown');
    }
  },
  candidates: (wf: string, user: string, query: RepairQuery, signal: AbortSignal) =>
    evolutionRead(async () => {
      const first = await api.candidates(wf, user, { ...query, metadataPage: 1 }, signal);
      const result = candidatesView(first, wf);
      const pages = first.metadata?.totalPages ?? 1;
      for (let page = 2; page <= pages; page++) {
        signal.throwIfAborted();
        const next = await api.candidates(wf, user, { ...query, metadataPage: page }, signal);
        if (
          next.inputDigest !== first.inputDigest ||
          next.metadata?.digest !== first.metadata?.digest ||
          next.metadata?.totalPages !== pages
        )
          throw new Error('409：建议来源已变化，请刷新');
        const mapped = candidatesView(next, wf);
        result.tasks.push(...mapped.tasks);
        result.facets.nodes.push(...mapped.facets.nodes);
        result.facets.failureModes.push(...mapped.facets.failureModes);
      }
      return result;
    }),
  item: (wf: string, id: string, user: string, signal: AbortSignal) =>
    evolutionRead(async () => {
      const d = repairItemView(await api.item(wf, id, user, signal), wf);
      match(d.itemId, id);
      return d;
    }),
  task: (wf: string, id: string, user: string, page: number, signal: AbortSignal) =>
    evolutionRead(async () => taskView(await api.task(id, user, page, signal), wf, id)),
  async retryDispatch(taskId: string, expectedRevision: number, userId: string, signal: AbortSignal): Promise<void> {
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(taskId)) throw new Error('修复任务 ID 无效');
    if (!Number.isSafeInteger(expectedRevision) || expectedRevision < 1) throw new Error('修复版本无效');
    const raw = await api.retryDispatch(taskId, expectedRevision, userId, signal);
    signal.throwIfAborted();
    const receipt = object(raw);
    if (receipt.ok !== true || Object.keys(receipt).length !== 1) throw new Error('重试派发回执无效');
  },
  material: (taskId: string, revision: number, itemId: string, user: string, signal: AbortSignal) =>
    evolutionRead(async () => {
      const d = repairItemView(await api.material(taskId, revision, itemId, user, signal));
      match(d.itemId, itemId);
      return d;
    }),
  diff: (taskId: string, revision: number, base: 'baseline' | 'parent', user: string, signal: AbortSignal) =>
    evolutionRead(async () => {
      const d = await api.diff(taskId, revision, base, user, signal);
      object(d);
      if (typeof d.truncated !== 'boolean') throw new Error('差异协议不完整');
      return {
        baseCommit: text(d.baseCommit),
        candidateCommit: text(d.candidateCommit),
        truncated: d.truncated,
        files: array(d.files).map((f) => {
          object(f);
          if (typeof f.binary !== 'boolean' || typeof f.truncated !== 'boolean') throw new Error('文件差异协议不完整');
          return { ...f, path: text(f.path), status: text(f.status) };
        }),
      };
    }),
  trials: (taskId: string, offset: number, user: string, signal: AbortSignal) =>
    evolutionRead(async () => {
      const d = await api.trials(taskId, offset, user, signal);
      if (typeof d.configured !== 'boolean') throw new Error('试运行协议不完整');
      return {
        configured: d.configured,
        trials: array(d.trials).map(object),
        nextOffset: d.nextOffset === null || d.nextOffset === undefined ? null : count(d.nextOffset),
      };
    }),
  verification: (
    taskId: string,
    deploymentId: string,
    user: string,
    signal: AbortSignal,
    expected: RepairVerificationScope,
  ) =>
    evolutionRead(async (): Promise<RepairVerification> => {
      const d = await api.verification(taskId, deploymentId, user, signal);
      const e = object(d.evidence);
      match(e.deploymentId, deploymentId);
      match(e.deployNumber, expected.deployNumber);
      match(e.candidateCommit, expected.candidateCommit);
      const samples = array(e.samples as Record<string, unknown>[]).map((v) => {
        const sample = object(v);
        match(sample.deployNumber, expected.deployNumber);
        return sample;
      });
      // Upstream intentionally returns task-wide conclusions, not only this deployment.
      const conclusions = array(d.conclusions)
        .map(object)
        .filter((c) => c.deploymentId === deploymentId)
        .map((c) => {
          match(c.workflowId, expected.workflowId);
          match(c.taskId, taskId);
          match(c.revision, expected.revision);
          match(c.deployNumber, expected.deployNumber);
          if (!expected.itemIds.includes(text(c.itemId))) throw new Error('验证结论目标不属于所选冻结版本');
          return c;
        });
      return {
        evidence: {
          ...e,
          deploymentId,
          deployNumber: count(e.deployNumber),
          candidateCommit: text(e.candidateCommit),
          samples,
          total: count(e.total),
          status: text(e.status),
          note: text(e.note),
          metrics: object(e.metrics),
          recurrence: array(e.recurrence as Record<string, unknown>[]).map(object),
        },
        conclusions,
      };
    }),
};
