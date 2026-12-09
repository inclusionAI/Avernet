import { Badge, Button } from './primitives';
import { callbackCompensationBatchResolved, callbackCompensationRunStatusLabel } from '../../models/callbackCompensation';
import { callbackCompensationReason } from '../../models/callbackCompensationErrors';
import {
  callbackCompensationItemDisplay,
  callbackCompensationProgress,
} from '../../models/callbackCompensationProgress';
import type {
  CallbackCompensationBatch as Batch,
  CallbackCompensationItemState,
} from '../../models/callbackCompensationTypes';
import type { CallbackCompensationState } from '../../hooks/callback-compensation/useCallbackCompensation';

const statuses = { queued: '等待执行', running: '执行中', stopped: '已停止', completed: '已完成' };
const phases = { sending: '正在发送', previewing: '正在扫描预览', completed: '已完成', stopped: '已停止' };

export function callbackCompensationExecutionResolved(batch: Batch | null) {
  if (!callbackCompensationBatchResolved(batch)) return false;
  const execution = batch?.execution;
  return execution?.mode !== 'range' ||
    (batch?.status === 'stopped' && execution.phase === 'stopped') ||
    (batch?.status === 'completed' && execution.phase === 'completed' && execution.scanComplete);
}

export function CallbackCompensationExecutionSummary({ batch }: { batch: Batch }) {
  const execution = batch.execution;
  if (!execution) return null;
  const progress = callbackCompensationProgress(batch);
  return (
    <section aria-label="执行范围与批次" className="space-y-3 rounded-lg border border-primary/20 bg-primary/5 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-sm font-medium">{execution.mode === 'range' ? '整个所选范围（自动分批）' : '仅当前页（手选记录）'}</h4>
        <Badge tone={execution.phase === 'stopped' ? 'neutral' : 'primary'}>{phases[execution.phase]}</Badge>
      </div>
      <p className="text-sm tabular-nums">
        {execution.batchNumber > 0 ? `当前第 ${execution.batchNumber} 批 · 当前批已处理 ${execution.batchProcessed} / ${execution.batchTotal} 项` : '正在从范围起点扫描首批'}
      </p>
      <p className="text-xs tabular-nums text-muted-foreground">
        累计处理 {progress.terminal} 项 / 已发现 {execution.discovered} 项 · 已扫描 {execution.scanned} 条记录
      </p>
      {execution.mode === 'range' && <p className="text-xs leading-6 text-muted-foreground">
        {execution.scanComplete
          ? `范围扫描已结束，共发现 ${execution.discovered} 个可补偿项；执行是否结束以发送与审计结果为准。`
          : '范围总数未知：扫描尚未结束，当前累计统计仅包含已发现项，不代表整个范围已完成。'}
      </p>}
    </section>
  );
}

export function CallbackCompensationBatchActions({ state }: { state: CallbackCompensationState }) {
  const { canStop, stop } = state.batch;
  return (
    <div className="flex flex-wrap gap-2">
      <Button size="sm" disabled={!state.canStartNew || !callbackCompensationExecutionResolved(state.batch.batch)} onClick={state.startNew}>同一范围重新预览</Button>
      <Button variant="outline" size="sm" disabled={!canStop} onClick={stop}>{state.batch.batch?.execution?.mode === 'range' ? '停止后续发送' : '停止未发送项'}</Button>
    </div>
  );
}

export function CallbackCompensationBatchMessages({ state }: { state: CallbackCompensationState }) {
  return state.batch.error ? <p role="alert" className="rounded-lg border border-destructive/20 bg-destructive/5 p-3 text-xs leading-6 text-destructive">
    {state.batch.error}
  </p> : null;
}

export function CallbackCompensationBatchSummary({ batch }: { batch: Batch }) {
  const { counts, auditPending } = callbackCompensationProgress(batch);
  return (
    <div className="space-y-3">
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6" aria-label="投递状态统计">
        {(Object.keys(callbackCompensationItemDisplay) as CallbackCompensationItemState[]).map((key) => (
          <div key={key} className="flex flex-col-reverse gap-1 rounded-lg bg-muted p-3">
            <dt className="text-[11px] text-muted-foreground">{callbackCompensationItemDisplay[key].summary}</dt>
            <dd className="text-xl font-semibold tabular-nums">{counts[key]}</dd>
          </div>
        ))}
      </dl>
      <p className="text-xs text-muted-foreground">
        待补审计：<strong className={auditPending ? 'tabular-nums text-warning-foreground' : 'tabular-nums'}>{auditPending}</strong> 项
        {(auditPending > 0 || counts.unknown > 0) && <><span className="mx-2" aria-hidden>·</span>已暂停后续发送；不自动修复或重发，请人工核实现有日志。</>}
      </p>
    </div>
  );
}

function ProgressBar({ label, value, description, warning = false }: {
  label: string; value: number; description: string; warning?: boolean;
}) {
  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={value}
      aria-valuetext={description}
      className="h-2 overflow-hidden rounded-full bg-muted"
    >
      <div aria-hidden className={`h-full rounded-full ${warning ? 'bg-warning' : 'bg-primary'}`} style={{ width: `${value}%` }} />
    </div>
  );
}

export function CallbackCompensationBatchDetails({ batch }: { batch: Batch }) {
  const items = batch.items.slice(-100);
  return (
    <div
      role="region"
      aria-label="补偿逐项明细"
      tabIndex={0}
      className="overflow-x-auto rounded-xl border border-border bg-card focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring"
    >
      {batch.items.length > items.length && <p className="border-b border-border p-3 text-xs text-muted-foreground">
        仅展示最近 {items.length} 项明细；累计统计仍包含全部 {batch.items.length} 项。
      </p>}
      <table className="w-full min-w-[650px] text-left text-xs">
        <caption className="sr-only">补偿逐项明细：运行、工作流状态、目标事件、投递结果、HTTP 响应与审计状态</caption>
        <thead className="bg-muted text-muted-foreground">
          <tr>
            <th scope="col" className="p-3 font-medium">运行 ID</th>
            <th scope="col" className="p-3 font-medium">工作流状态</th>
            <th scope="col" className="p-3 font-medium">目标事件</th>
            <th scope="col" className="p-3 font-medium">投递结果</th>
            <th scope="col" className="p-3 font-medium">HTTP</th>
            <th scope="col" className="p-3 font-medium">说明 / 审计</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => {
            const display = callbackCompensationItemDisplay[item.state];
            return (
              <tr key={item.itemId} className="border-t border-border">
                <th scope="row" className="max-w-64 break-all p-3 align-top font-mono font-normal">{item.flowId}</th>
                <td className="p-3 align-top">{callbackCompensationRunStatusLabel(item.runStatus)}</td>
                <td className="p-3 align-top font-mono">{item.notifyEvent ?? '服务端未提供'}</td>
                <td className="p-3 align-top"><Badge tone={display.tone}>{display.label}</Badge></td>
                <td className="p-3 align-top font-mono">{item.httpStatus ?? '—'}</td>
                <td className="max-w-lg space-y-1 p-3 align-top leading-5 text-muted-foreground">
                  <p>{display.explanation}</p>
                  {item.reason && <p>{callbackCompensationReason(item.reason)}</p>}
                  {item.auditPending && <p className="text-warning-foreground">审计待落库</p>}
                </td>
              </tr>
            );
          })}
          {!batch.items.length && (
            <tr><td colSpan={6} className="p-5 text-center text-muted-foreground">尚无投递项，不能据此确认补偿成功。</td></tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

export function CallbackCompensationBatch({ state }: { state: CallbackCompensationState }) {
  const { batch } = state.batch;
  const progress = callbackCompensationProgress(batch);
  const rangeMode = batch?.execution?.mode === 'range';
  return (
    <div className="space-y-4">
      <section aria-label="补偿执行进度" className="space-y-5 rounded-xl border border-border bg-card p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="text-[10px] tracking-widest text-muted-foreground">COMPENSATION / PROGRESS</p>
            <h3 className="mt-1 flex flex-wrap items-center gap-2 font-medium">
              补偿执行进度 {batch && <Badge tone="primary">{batch.execution ? phases[batch.execution.phase] : statuses[batch.status]}</Badge>}
            </h3>
            <p className="mt-2 break-all font-mono text-xs text-muted-foreground">{batch?.batchId}</p>
          </div>
          <CallbackCompensationBatchActions state={state} />
        </div>
        {batch && (
          <>
            <CallbackCompensationExecutionSummary batch={batch} />
            <div className="grid gap-4 md:grid-cols-2">
              <div className="space-y-3 rounded-lg border border-border p-4">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <h4 className="text-sm font-medium">{rangeMode ? '已发现项处理进度' : '补偿处理进度'}</h4>
                  <p className="text-sm tabular-nums"><strong>{progress.terminal} / {progress.total}</strong> 项 · {progress.percent}%</p>
                </div>
                <ProgressBar label="补偿处理进度" value={progress.percent}
                  description={`${rangeMode ? '累计已发现项：' : ''}已终结 ${progress.terminal} / ${progress.total} 项（${progress.percent}%）；发送中不计入终态`} />
                <p className="text-xs leading-5 text-muted-foreground">
                  {rangeMode && '此百分比仅针对累计已发现项，不是整个范围进度。'}仅统计通知的 HTTP 接收、失败、未知与跳过，独立于工作流成功、失败或取消。等待发送、发送中不计入完成数；100% 不等于全部送达。
                </p>
              </div>
              <div className="space-y-3 rounded-lg border border-border p-4">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <h4 className="text-sm font-medium">{rangeMode ? '已发现项审计进度' : '结果审计进度'}</h4>
                  <p className="text-sm tabular-nums"><strong>{progress.auditSettled} / {progress.total}</strong> 项 · {progress.auditPercent}%</p>
                </div>
                <ProgressBar label="结果审计进度" value={progress.auditPercent} warning={progress.auditPending > 0}
                  description={`已终结且无待补审计 ${progress.auditSettled} / ${progress.total} 项（${progress.auditPercent}%）；待补审计 ${progress.auditPending} 项`} />
                <p className="text-xs leading-5 text-muted-foreground">仅统计已终结且没有待补审计的项目，不进行后台轮询。{progress.auditPending > 0 && '存在待补审计，请人工核实；不能判定全部成功。'}</p>
              </div>
            </div>
            <p role="status" aria-live="polite" aria-atomic="true" className="text-xs leading-6 text-muted-foreground">
              {progress.auditPending > 0
                ? `仍有 ${progress.auditPending} 项审计待处理，请人工核实，不会重发通知。`
                : rangeMode && batch.execution?.phase === 'previewing'
                  ? '正在真实预览下一批；扫描期间仍可停止后续发送，无需再次确认。'
                : !progress.total
                  ? rangeMode ? '当前尚未发现投递项；请等待范围扫描结果。' : '本页尚无投递项，无法确认进度。'
                : batch.status === 'stopped'
                  ? '已停止后续发送；当前在途请求仍需等待本次响应。'
                  : progress.terminal === progress.total
                    ? rangeMode ? (batch.execution?.scanComplete ? '范围扫描已结束，正在汇总逐项结果。' : '已发现项结果已返回，仍需继续扫描所选范围。') : '逐项结果已返回，本页执行即将结束。'
                    : `已终结 ${progress.terminal} / ${progress.total} 项；浏览器正逐项顺序执行。`}
            </p>
            <CallbackCompensationBatchSummary batch={batch} />
          </>
        )}
        <p className="text-xs leading-6 text-muted-foreground">
          进度仅属于当前页面会话，不是服务端任务。关闭弹窗可在本页继续；刷新或离开页面将停止后续发送，须重新预览。停止不能撤回在途请求；未知结果不会重发，HTTP 已接收不代表业务成功。
        </p>
      </section>
      <CallbackCompensationBatchMessages state={state} />
      {batch && <CallbackCompensationBatchDetails batch={batch} />}
    </div>
  );
}
