import { Badge, Button } from './primitives';
import { callbackCompensationRunStatusLabel } from '../../models/callbackCompensation';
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

export function CallbackCompensationBatchActions({ state }: { state: CallbackCompensationState }) {
  const { batch, busy, canStop, stop, refresh } = state.batch;
  const stopEnabled =
    canStop && batch && ['queued', 'running'].includes(batch.status) &&
    batch.items.some((item) => item.state === 'queued');
  return (
    <div className="flex flex-wrap gap-2">
      <Button size="sm" disabled={!state.canStartNew} onClick={state.startNew}>
        新建补偿
      </Button>
      <Button variant="outline" size="sm" loading={busy === 'read'} disabled={!!busy} onClick={refresh}>
        刷新批次
      </Button>
      <Button
        variant="outline"
        size="sm"
        loading={busy === 'stop'}
        disabled={!stopEnabled || busy === 'stop'}
        onClick={stop}
      >
        停止未发送项
      </Button>
    </div>
  );
}

export function CallbackCompensationBatchMessages({ state }: { state: CallbackCompensationState }) {
  const { error, storageWarning } = state.batch;
  return (
    <>
      {error && (
        <p role="alert" className="rounded-lg border border-destructive/20 bg-destructive/5 p-3 text-xs leading-6 text-destructive">
          {error}
        </p>
      )}
      {storageWarning && (
        <p role="status" className="text-xs leading-6 text-warning-foreground">
          {storageWarning}
        </p>
      )}
    </>
  );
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
        <span className="mx-2" aria-hidden>·</span>审计修复独立于投递结果，不会再次发送通知。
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
  return (
    <div
      role="region"
      aria-label="补偿逐项明细"
      tabIndex={0}
      className="overflow-x-auto rounded-xl border border-border bg-card focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring"
    >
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
          {batch.items.map((item) => {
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
            <tr><td colSpan={6} className="p-5 text-center text-muted-foreground">服务端未返回投递项，不能据此确认补偿成功。</td></tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

export function CallbackCompensationBatch({ state }: { state: CallbackCompensationState }) {
  const { batch, batchId, error } = state.batch;
  const progress = callbackCompensationProgress(batch);
  return (
    <div className="space-y-4">
      <section aria-label="补偿执行进度" className="space-y-5 rounded-xl border border-border bg-card p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="text-[10px] tracking-widest text-muted-foreground">COMPENSATION / PROGRESS</p>
            <h3 className="mt-1 flex flex-wrap items-center gap-2 font-medium">
              补偿执行进度 {batch && <Badge tone="primary">{statuses[batch.status]}</Badge>}
            </h3>
            <p className="mt-2 break-all font-mono text-xs text-muted-foreground">{batchId}</p>
          </div>
          <CallbackCompensationBatchActions state={state} />
        </div>
        {!batch && !error && <p role="status" className="text-xs text-muted-foreground">正在验证并恢复同一批次…</p>}
        {batch && (
          <>
            <div className="grid gap-4 md:grid-cols-2">
              <div className="space-y-3 rounded-lg border border-border p-4">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <h4 className="text-sm font-medium">补偿处理进度</h4>
                  <p className="text-sm tabular-nums"><strong>{progress.terminal} / {progress.total}</strong> 项 · {progress.percent}%</p>
                </div>
                <ProgressBar label="补偿处理进度" value={progress.percent}
                  description={`已终结 ${progress.terminal} / ${progress.total} 项（${progress.percent}%）；发送中不计入终态`} />
                <p className="text-xs leading-5 text-muted-foreground">
                  仅统计通知的 HTTP 接收、失败、未知与跳过，独立于工作流成功、失败或取消。等待发送、发送中不计入完成数；100% 不等于全部送达。
                </p>
              </div>
              <div className="space-y-3 rounded-lg border border-border p-4">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <h4 className="text-sm font-medium">结果审计进度</h4>
                  <p className="text-sm tabular-nums"><strong>{progress.auditSettled} / {progress.total}</strong> 项 · {progress.auditPercent}%</p>
                </div>
                <ProgressBar label="结果审计进度" value={progress.auditPercent} warning={progress.auditPending > 0}
                  description={`已终结且无待补审计 ${progress.auditSettled} / ${progress.total} 项（${progress.auditPercent}%）；待补审计 ${progress.auditPending} 项`} />
                <p className="text-xs leading-5 text-muted-foreground">仅统计已终结且没有 auditPending 的项目。审计待补期间仍保留进度页，不判定全部成功。</p>
              </div>
            </div>
            <p role="status" aria-live="polite" aria-atomic="true" className="text-xs leading-6 text-muted-foreground">
              {progress.auditPending > 0
                ? `仍有 ${progress.auditPending} 项审计待处理，仅修复审计，不会重发通知。`
                : !progress.total
                  ? '服务端尚未返回投递项，无法确认进度。'
                : batch.status === 'stopped'
                  ? '已停止排队投递；仍在途的请求需等待服务端确认结果。'
                  : progress.terminal === progress.total
                    ? '逐项结果已返回，等待服务端确认批次结束。'
                    : `已终结 ${progress.terminal} / ${progress.total} 项；其余项目等待服务端更新。`}
            </p>
            <CallbackCompensationBatchSummary batch={batch} />
          </>
        )}
        <p className="text-xs leading-6 text-muted-foreground">
          关闭窗口不取消批次。停止只影响尚未发送的 queued 项；发送中与结果未知项不会重发。HTTP 已接收不代表业务成功。
        </p>
      </section>
      <CallbackCompensationBatchMessages state={state} />
      {batch && <CallbackCompensationBatchDetails batch={batch} />}
    </div>
  );
}
