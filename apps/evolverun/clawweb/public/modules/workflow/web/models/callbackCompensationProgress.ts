import { callbackCompensationBatchResolved } from './callbackCompensation';
import type {
  CallbackCompensationBatch,
  CallbackCompensationItemState,
} from './callbackCompensationTypes';

export const callbackCompensationItemDisplay: Record<
  CallbackCompensationItemState,
  { label: string; summary: string; tone: string; explanation: string }
> = {
  queued: {
    label: '等待发送', summary: '等待发送', tone: 'neutral',
    explanation: '等待浏览器顺序执行，尚未发送；停止仅影响这类未发送项。',
  },
  sending: {
    label: '发送中', summary: '发送中', tone: 'primary',
    explanation: '正在处理投递，尚无终态结果；停止不能取消在途请求，不会自动重发。',
  },
  received: {
    label: 'HTTP 已接收', summary: 'HTTP 接收数', tone: 'success',
    explanation: '已记录 HTTP 2xx 响应；接收方业务处理结果仍需独立核实。',
  },
  failed: {
    label: '发送失败', summary: '发送失败', tone: 'error',
    explanation: '本次 HTTP 提交前发生本地失败，不证明历史通知未送达。',
  },
  unknown: {
    label: '结果未知（不可重发）', summary: '结果未知', tone: 'warning',
    explanation: '请求可能已送达，需人工核实接收方记录；不会自动重发。',
  },
  skipped: {
    label: '已跳过', summary: '已跳过', tone: 'neutral',
    explanation: '本次未发送，可能已被停止或前置条件发生变化；需核实逐项原因。',
  },
};

/** Page-local item states reflect single-attempt responses; elapsed time is not delivery evidence. */
export function callbackCompensationProgress(batch: CallbackCompensationBatch | null) {
  const counts: Record<CallbackCompensationItemState, number> = {
    queued: 0, sending: 0, received: 0, failed: 0, unknown: 0, skipped: 0,
  };
  let auditPending = 0;
  let auditSettled = 0;
  for (const item of batch?.items ?? []) {
    counts[item.state]++;
    if (item.auditPending) auditPending++;
    if (item.state !== 'queued' && item.state !== 'sending' && !item.auditPending) auditSettled++;
  }
  const total = batch?.items.length ?? 0;
  const terminal = counts.received + counts.failed + counts.unknown + counts.skipped;
  const percent = (count: number) => total ? Math.floor(count * 100 / total) : 0;
  const resolved = callbackCompensationBatchResolved(batch);
  return {
    counts,
    total,
    terminal,
    percent: percent(terminal),
    auditPending,
    auditSettled,
    auditPercent: percent(auditSettled),
    resolved,
    // A stopped, empty or merely HTTP-finished batch must never look like full success.
    allReceived:
      resolved && batch?.status === 'completed' && total > 0 && counts.received === total && auditPending === 0 &&
      (!batch.execution || batch.execution.mode === 'page' ||
        (batch.execution.scanComplete && batch.execution.phase === 'completed')),
  };
}
