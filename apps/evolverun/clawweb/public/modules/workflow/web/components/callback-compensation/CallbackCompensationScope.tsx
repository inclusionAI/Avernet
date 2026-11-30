import { Badge } from './primitives';
import { Button } from './primitives';
import { Input } from './primitives';
import { Textarea } from './primitives';
import type { CallbackCompensationCapabilities } from '../../models/callbackCompensationTypes';
import type { CallbackCompensationState } from '../../hooks/callback-compensation/useCallbackCompensation';
import { BellRing, ShieldCheck } from './primitives';

export function CallbackCompensationTime({ from, to }: { from: string; to: string }) {
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const format = (value: string) => {
    const date = new Date(value);
    return Number.isFinite(date.getTime())
      ? `${date.toLocaleString(undefined, { timeZoneName: 'shortOffset', hour12: false })} (${date.toISOString()})`
      : '未选择有效时间';
  };
  return (
    <div className="space-y-1 break-words rounded-lg bg-muted p-3 text-xs text-muted-foreground">
      <p>时区：{timezone}（输入为本地时间，提交为 ISO 绝对时间）</p>
      <p>
        绝对范围：{format(from)} → {format(to)}
      </p>
    </div>
  );
}
export function CallbackCompensationScope({
  state,
  capabilities,
}: {
  state: CallbackCompensationState;
  capabilities: CallbackCompensationCapabilities;
}) {
  const receiver = capabilities.configs.find((config) => config.configId === state.configId);
  return (
    <div className="grid gap-4 md:grid-cols-[1.15fr_1fr]">
      <section aria-busy={state.busy === 'preview'} className="space-y-4 rounded-xl border border-border bg-card p-5">
        <div>
          <p className="text-[10px] tracking-widest text-muted-foreground">COMPENSATION SCOPE</p>
          <h3 className="mt-1 font-medium">选择补偿范围</h3>
        </div>
        <p className="text-xs leading-6 text-muted-foreground">
          默认近 24 小时。这里只补发终态回调通知，不重跑工作流、不修改运行结果。
        </p>
        <label className="block space-y-2 text-xs">
          接收配置
          <select
            aria-label="接收配置"
            className="h-9 w-full rounded-lg border border-input bg-background px-3 text-foreground disabled:opacity-50"
            value={state.configId}
            disabled={!!state.busy}
            onChange={(event) => state.updateRange({ configId: event.target.value })}
          >
            {!capabilities.configs.length && <option value="">没有可用的接收配置</option>}
            {capabilities.configs.map((config) => (
              <option key={config.configId} value={config.configId}>
                {config.name}
              </option>
            ))}
          </select>
        </label>
        <div className="flex gap-1 rounded-lg border border-border bg-muted p-1" aria-label="补偿范围方式">
          <Button
            size="sm"
            variant={state.mode === 'time' ? 'default' : 'ghost'}
            aria-pressed={state.mode === 'time'}
            disabled={!!state.busy}
            onClick={() => state.updateRange({ mode: 'time' })}
          >
            按结束时间
          </Button>
          <Button
            size="sm"
            variant={state.mode === 'ids' ? 'default' : 'ghost'}
            aria-pressed={state.mode === 'ids'}
            disabled={!!state.busy}
            onClick={() => state.updateRange({ mode: 'ids' })}
          >
            按运行 ID
          </Button>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="space-y-2 text-xs">
            开始时间
            <Input
              type="datetime-local"
              aria-label="开始时间"
              value={state.range.from}
              disabled={!!state.busy || state.mode === 'ids'}
              onChange={(event) => state.updateRange({ from: event.target.value })}
            />
          </label>
          <label className="space-y-2 text-xs">
            结束时间
            <Input
              type="datetime-local"
              aria-label="结束时间"
              value={state.range.to}
              disabled={!!state.busy || state.mode === 'ids'}
              onChange={(event) => state.updateRange({ to: event.target.value })}
            />
          </label>
        </div>
        {state.mode === 'time' ? (
          <CallbackCompensationTime {...state.range} />
        ) : (
          <p className="rounded-lg bg-muted p-3 text-xs text-muted-foreground">
            按运行 ID 显式重发终态回调，不受已有终态回调记录限制；适用于 HTTP 已接收但下游未落库的情况，可能产生重复通知。不发送时间范围；服务端逐项核对工作流归属与资格。
          </p>
        )}
        <label className="block space-y-2 text-xs">
          运行 IDs（可选）
          <Textarea
            aria-label="运行 IDs（可选）"
            value={state.runIds}
            disabled={!!state.busy || state.mode === 'time'}
            placeholder="逗号、空格或换行分隔，最多 100 个；仅按运行 ID 时必填"
            onChange={(event) => state.updateRange({ runIds: event.target.value })}
          />
        </label>
        {state.busy === 'preview' && <div role="status" className="rounded-lg border border-primary/20 bg-primary/5 p-3 text-xs leading-6 text-primary">
          正在生成所选范围的数据预览…请稍候，窗口不会关闭，也不会发送 HTTP 回调。
        </div>}
        <Button loading={state.busy === 'preview'} disabled={!capabilities.canPreview || !!state.busy || !receiver} onClick={state.generatePreview}>
          生成预览
        </Button>
      </section>
      <section className="space-y-5 rounded-xl border border-border bg-card p-5">
        <div>
          <p className="text-[10px] tracking-widest text-muted-foreground">CALLBACK CONFIGURATION</p>
          <h3 className="mt-1 font-medium">服务端脱敏配置</h3>
        </div>
        {receiver ? (
          <>
            <div className="flex items-start gap-3 rounded-lg border border-primary/20 bg-primary/5 p-4">
              <BellRing aria-hidden className="mt-1 size-5 shrink-0 text-primary" />
              <div className="min-w-0 space-y-2">
                <p className="text-sm font-medium">{receiver.name}</p>
                <Badge tone="primary">{capabilities.environment}</Badge>
                <p className="break-all font-mono text-xs text-muted-foreground">{receiver.targetOrigin}</p>
              </div>
            </div>
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-3 text-xs">
              <dt className="text-muted-foreground">配置 ID</dt>
              <dd className="break-all font-mono">{receiver.configId}</dd>
              <dt className="text-muted-foreground">逻辑接收者</dt>
              <dd className="break-all font-mono">{receiver.receiverId ?? '服务端未提供'}</dd>
              <dt className="text-muted-foreground">凭据与完整地址</dt>
              <dd>不读取、不展示、不允许自定义</dd>
            </dl>
          </>
        ) : (
          <p className="text-xs text-muted-foreground">服务端未提供可预览的接收配置。</p>
        )}
        <div className="flex gap-2 rounded-lg bg-muted p-3 text-xs leading-6 text-muted-foreground">
          <ShieldCheck aria-hidden className="mt-1 size-4 shrink-0" />
          <div className="space-y-2">
            <p>服务端仅允许 flow_runs 已处于终态（succeeded、failed、cancelled、canceled、aborted 或历史 completed）的运行补偿；试运行不允许补偿，配置启用、有效性与安全地址校验仍保留。手动补偿不受 notify_on 订阅限制，不改变正常日常订阅。</p>
            <p>成功或历史 completed 对应 workflow_succeeded；失败对应 workflow_failed；取消或中止对应 workflow_cancelled。</p>
            <p>按结束时间仅补偿缺少终态回调日志的运行：按 workflow_id + flow_id 匹配 http_callback_logs 时，任何 workflow_succeeded、workflow_failed 或 workflow_cancelled 记录均阻止时间范围补偿，与 status、config_id 或回调地址无关；开始和节点事件不影响资格。按运行 ID 则允许已有终态回调记录的运行显式重发。</p>
            <p>每次发送结果按次追加到现有 http_callback_logs，不覆盖历史记录；日志落库失败即停止后续发送，不会自动重试。</p>
          </div>
        </div>
      </section>
    </div>
  );
}
