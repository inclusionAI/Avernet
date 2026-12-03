import { Button } from './primitives';
import { Textarea } from './primitives';
import { CallbackCompensationTime } from './CallbackCompensationScope';
import type { CallbackCompensationState } from '../../hooks/callback-compensation/useCallbackCompensation';

export function CallbackCompensationConfirm({ state }: { state: CallbackCompensationState }) {
  const preview = state.preview!;
  const rangeMode = state.executionMode === 'range';
  const resend = !!state.previewRange?.flowIds?.length;
  return (
    <div className="mx-auto max-w-2xl space-y-5 rounded-xl border border-border bg-card p-5">
      <div>
        <p className="text-[10px] tracking-widest text-muted-foreground">FINAL CONFIRMATION</p>
        <h3 className="mt-1 font-medium">确认补发终态通知</h3>
      </div>
      <section aria-label="二次确认摘要" className="rounded-lg border border-primary/20 bg-primary/5 p-4">
        <dl className="grid grid-cols-[auto_1fr] gap-x-5 gap-y-3 text-xs">
          <dt className="text-muted-foreground">环境</dt>
          <dd>{preview.environment}</dd>
          <dt className="text-muted-foreground">工作流</dt>
          <dd className="break-all font-mono">{preview.workflowId}</dd>
          <dt className="text-muted-foreground">接收者</dt>
          <dd>{preview.receiver.name}</dd>
          <dt className="text-muted-foreground">接收 Origin</dt>
          <dd className="break-all font-mono">{preview.receiver.targetOrigin}</dd>
          <dt className="text-muted-foreground">逻辑接收者</dt>
          <dd className="break-all font-mono">{preview.receiver.receiverId ?? '服务端未提供'}</dd>
          <dt className="text-muted-foreground">执行范围</dt>
          <dd className="font-medium text-primary">{rangeMode ? '整个所选范围（自动分批）' : '仅当前页（手选记录）'}</dd>
          <dt className="text-muted-foreground">{rangeMode ? '当前页可补偿' : '补偿项数'}</dt>
          <dd>{rangeMode ? `${preview.items.filter((item) => item.status === 'eligible').length} 项；范围总数扫描结束后确定` : state.selected.length}</dd>
        </dl>
      </section>
      {state.previewRange?.from && state.previewRange.to && (
        <CallbackCompensationTime from={state.previewRange.from} to={state.previewRange.to} />
      )}
      {state.previewRange?.flowIds && <p className="break-all text-xs leading-6 text-muted-foreground">
        所选运行 ID：{state.previewRange.flowIds.join('、')}
      </p>}
      <p className="rounded-lg border border-primary/20 bg-primary/5 p-3 text-xs leading-6">
        {rangeMode
          ? '本次确认授权整个所选范围：从范围起点重新真实预览（不会从当前页游标继续），自动选择并执行每批全部可补偿项，忽略手选记录。后续各批无需再次手动确认，可随时停止后续发送。当前页为零项时仍可继续扫描后续页。'
          : '本次确认仅授权当前页手选记录，不会自动补偿其他页。'}
      </p>
      <p className="text-xs leading-6 text-muted-foreground">
        {resend
          ? '按运行 ID 显式重发授权范围内的终态回调，不受已有终态回调记录限制；适用于 HTTP 已接收但下游未落库，可能产生重复通知。'
          : '仅补偿已处于终态且没有同一工作流 / 运行的任何终态回调记录的授权范围内的项；按结束时间仍只补偿缺日志的运行。已有终态记录均阻止时间范围补偿，与日志状态、配置 ID 或回调地址无关。'}
        以服务端实时资格校验为准。成功、失败、取消运行的终态通知补偿均不受 notify_on 订阅限制；正常日常订阅不变，试运行排除、配置启用、运行有效性等其他校验仍保留。每次发送结果按次追加到现有 http_callback_logs，不覆盖历史记录；日志落库失败即停止后续发送，不会自动重试。
      </p>
      <label className="block space-y-2 text-xs">
        补偿原因（可选）
        <Textarea
          aria-label="补偿原因"
          value={state.reason}
          disabled={!!state.busy}
          placeholder="选填，最多 500 字"
          onChange={(event) => state.setReason(event.target.value)}
        />
        <span className="text-muted-foreground">{state.reason.trim().length} / 500 字</span>
      </label>
      <label className="flex items-start gap-2 text-xs leading-6 text-muted-foreground">
        <input
          type="checkbox"
          className="mt-1.5 accent-primary"
          checked={state.acknowledged}
          disabled={!!state.busy}
          onChange={(event) => state.setAcknowledged(event.target.checked)}
        />
        <span>我确认只补发通知，不重新执行工作流，也不修改原运行结果。</span>
      </label>
      <label className="flex items-start gap-2 text-xs leading-6 text-muted-foreground">
        <input
          type="checkbox"
          className="mt-1.5 accent-primary"
          checked={state.receiptAcknowledged}
          disabled={!!state.busy}
          onChange={(event) => state.setReceiptAcknowledged(event.target.checked)}
        />
        <span>我理解结果未知项不可自动重发；HTTP 已接收不代表接收方业务处理成功。</span>
      </label>
      {state.expired && (
        <p role="alert" className="text-xs text-destructive">
          预览已过期，不可执行补偿。
        </p>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        <Button variant="outline" disabled={!!state.busy} onClick={state.back}>
          返回预览
        </Button>
        <Button disabled={!state.canExecute} onClick={state.execute}>
          确认执行补偿
        </Button>
      </div>
    </div>
  );
}
