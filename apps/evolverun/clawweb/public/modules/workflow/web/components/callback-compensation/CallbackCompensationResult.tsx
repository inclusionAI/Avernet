import { Badge } from './primitives';
import { callbackCompensationProgress } from '../../models/callbackCompensationProgress';
import type { CallbackCompensationState } from '../../hooks/callback-compensation/useCallbackCompensation';
import {
  CallbackCompensationBatch,
  CallbackCompensationExecutionSummary,
  callbackCompensationExecutionResolved,
  CallbackCompensationBatchActions,
  CallbackCompensationBatchDetails,
  CallbackCompensationBatchMessages,
  CallbackCompensationBatchSummary,
} from './CallbackCompensationBatch';

export function CallbackCompensationResult({ state }: { state: CallbackCompensationState }) {
  const { batch } = state.batch;
  const progress = callbackCompensationProgress(batch);
  // The dialog owns stage selection; fail closed if a stale/unresolved snapshot is passed directly.
  if (!batch || !callbackCompensationExecutionResolved(batch)) return <CallbackCompensationBatch state={state} />;

  const stopped = batch.status === 'stopped';
  const rangeMode = batch.execution?.mode === 'range';
  const resend = !!state.previewRange?.flowIds?.length;
  const allFailed = progress.total > 0 && progress.counts.failed === progress.total;
  const tone = progress.allReceived ? 'success' : allFailed && !stopped ? 'error' : 'warning';
  const heading = progress.allReceived
    ? rangeMode ? '范围补偿已完成，全部通知已获 HTTP 接收' : '全部通知已获 HTTP 接收'
    : stopped
      ? rangeMode ? '范围补偿已停止' : '本页补偿已停止'
      : !progress.total
        ? rangeMode ? '范围补偿已完成，未发现可补偿项' : '本页执行已结束，未返回投递项'
        : allFailed
          ? `${rangeMode ? '范围补偿已完成' : '本页执行已结束'}，本次投递失败`
          : progress.counts.unknown === progress.total
            ? `${rangeMode ? '范围补偿已完成' : '本页执行已结束'}，投递结果未知`
            : progress.counts.skipped === progress.total
              ? `${rangeMode ? '范围补偿已完成' : '本页执行已结束'}，通知已跳过`
              : `${rangeMode ? '范围补偿已完成' : '本页执行已结束'}，${progress.counts.unknown > 0 || progress.auditPending > 0 ? '部分结果需核实' : '部分通知未获 HTTP 接收'}`;

  return (
    <div className="space-y-4">
      <section aria-label="补偿最终结果" className="space-y-5 rounded-xl border border-border bg-card p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="text-[10px] tracking-widest text-muted-foreground">COMPENSATION / RESULT</p>
            <h3 className="mt-1 flex flex-wrap items-center gap-2 font-medium">
              最终结果 <Badge tone={tone}>{stopped ? '已停止' : rangeMode ? '范围已完成' : '已完成'}</Badge>
            </h3>
            <p className="mt-2 break-all font-mono text-xs text-muted-foreground">{batch.batchId}</p>
          </div>
          <CallbackCompensationBatchActions state={state} />
        </div>
        <CallbackCompensationExecutionSummary batch={batch} />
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
          {progress.auditPending > 0 && <p className="text-warning-foreground">
            存在尚未核实的审计结果，已暂停后续发送并禁止开始新的发送；请先人工核实接收方与现有日志，不会自动修复或重放。
          </p>}
          {progress.counts.unknown > 0 && <p className="text-warning-foreground">结果未知可能已经送达，已暂停后续发送；请先人工核实接收方记录，不会自动重发。</p>}
          <p>不会自动重发任何结果项，失败或跳过也不能直接重发。工作流失败或取消本身不代表发送异常，不影响符合条件的补偿。</p>
          <p>
            本次流程结束后，如需重新检查资格，可选择「同一范围重新预览」；原范围输入保留，新一轮操作须重新预览并确认。整个范围模式在一次确认后自动预览并执行后续各批，无需逐批手动操作。只清除本页内存中的进度，没有服务端批次或恢复任务；新预览仍要求运行已处于终态、配置启用且运行有效；成功、失败、取消运行的终态通知补偿均不受 notify_on 订阅限制，正常日常订阅不变。
            {resend
              ? '按运行 ID 显式重发不受已有终态回调记录限制；重新预览并确认后仍可再次发送，可能产生重复通知。每次重发结果按次追加到现有 http_callback_logs，不覆盖历史记录。'
              : '时间范围仅补偿缺少终态回调日志的运行，按 workflow_id + flow_id 匹配回调日志判断资格；任何 workflow_succeeded、workflow_failed 或 workflow_cancelled 记录均阻止时间范围补偿，与日志状态、配置 ID 或回调地址无关，开始和节点事件不影响资格。'}
          </p>
          <p>进度仅在当前页面会话内存中保留；刷新或离开页面后必须重新预览，不会后台轮询或自动重发。</p>
          {progress.auditPending > 0 && <p>审计待落库请人工核实，不会自动修复或重发。</p>}
          {rangeMode && stopped && !batch.execution?.scanComplete && <p>扫描尚未结束，不能认定整个范围已完成；未发现的记录尚未处理。</p>}
        </div>
      </section>
      <CallbackCompensationBatchMessages state={state} />
      <CallbackCompensationBatchDetails batch={batch} />
    </div>
  );
}
