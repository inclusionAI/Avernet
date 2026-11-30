import { Badge } from './primitives';
import { callbackCompensationProgress } from '../../models/callbackCompensationProgress';
import type { CallbackCompensationState } from '../../hooks/callback-compensation/useCallbackCompensation';
import {
  CallbackCompensationBatch,
  CallbackCompensationBatchActions,
  CallbackCompensationBatchDetails,
  CallbackCompensationBatchMessages,
  CallbackCompensationBatchSummary,
} from './CallbackCompensationBatch';

export function CallbackCompensationResult({ state }: { state: CallbackCompensationState }) {
  const { batch, batchId } = state.batch;
  const progress = callbackCompensationProgress(batch);
  // The dialog owns stage selection; fail closed if a stale/unresolved snapshot is passed directly.
  if (!batch || !progress.resolved) return <CallbackCompensationBatch state={state} />;

  const stopped = batch.status === 'stopped';
  const allFailed = progress.total > 0 && progress.counts.failed === progress.total;
  const tone = progress.allReceived ? 'success' : allFailed && !stopped ? 'error' : 'warning';
  const heading = progress.allReceived
    ? '全部通知已获 HTTP 接收'
    : stopped
      ? '补偿批次已停止'
      : !progress.total
        ? '批次已结束，未返回投递项'
        : allFailed
          ? '批次已结束，本次投递失败'
          : progress.counts.unknown === progress.total
            ? '批次已结束，投递结果未知'
            : progress.counts.skipped === progress.total
              ? '批次已结束，通知已跳过'
              : '批次已结束，部分结果需核实';

  return (
    <div className="space-y-4">
      <section aria-label="补偿最终结果" className="space-y-5 rounded-xl border border-border bg-card p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="text-[10px] tracking-widest text-muted-foreground">COMPENSATION / RESULT</p>
            <h3 className="mt-1 flex flex-wrap items-center gap-2 font-medium">
              最终结果 <Badge tone={tone}>{stopped ? '已停止' : '已完成'}</Badge>
            </h3>
            <p className="mt-2 break-all font-mono text-xs text-muted-foreground">{batchId}</p>
          </div>
          <CallbackCompensationBatchActions state={state} />
        </div>
        <div role="status" aria-live="polite" aria-atomic="true"
          className={`rounded-lg border p-4 sm:p-5 ${progress.allReceived ? 'border-success/20 bg-success/10' : tone === 'error' ? 'border-destructive/20 bg-destructive/5' : 'border-warning/20 bg-warning/10'}`}>
          <div className="flex items-start gap-3">
            <svg aria-hidden className={`mt-0.5 size-6 shrink-0 ${progress.allReceived ? 'text-success' : tone === 'error' ? 'text-destructive' : 'text-warning-foreground'}`}
              viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
              <circle cx="12" cy="12" r="9" />
              {progress.allReceived ? <path d="m7.5 12 3 3 6-6" /> : <path d="M12 7v6m0 3v1" />}
            </svg>
            <div className="min-w-0 space-y-2">
              <h4 className="text-base font-semibold">{heading}</h4>
              <p className="text-xs leading-6 text-muted-foreground">
                {progress.allReceived
                  ? `${progress.total} / ${progress.total} 项均已记录 HTTP 2xx，且没有待补审计。`
                  : `HTTP 接收 ${progress.counts.received} / ${progress.total} 项；失败 ${progress.counts.failed} 项、未知 ${progress.counts.unknown} 项、跳过 ${progress.counts.skipped} 项。`}
                HTTP 已接收不代表业务成功，也不改变工作流自身的成功、失败或取消状态。
              </p>
            </div>
          </div>
        </div>
        <CallbackCompensationBatchSummary batch={batch} />
        <div className="space-y-2 text-xs leading-6 text-muted-foreground">
          <p>不会自动重发任何结果项。结果未知可能已经送达；请先人工核实接收方记录，失败或跳过也不能直接重发。</p>
          <p>
            如需处理新的范围，请显式选择「新建补偿」并重新预览和确认。仅清除本页当前批次指针，服务端批次记录保留；新预览仍要求运行已处于终态且配置订阅实际目标事件，并按 workflow_id + flow_id 匹配回调日志判断资格；任何 workflow_succeeded、workflow_failed 或 workflow_cancelled 记录均阻止补偿，与日志状态、配置 ID 或回调地址无关，开始和节点事件不影响资格。
          </p>
          <p>关闭窗口不会删除批次或触发新的补偿。</p>
        </div>
      </section>
      <CallbackCompensationBatchMessages state={state} />
      <CallbackCompensationBatchDetails batch={batch} />
    </div>
  );
}
