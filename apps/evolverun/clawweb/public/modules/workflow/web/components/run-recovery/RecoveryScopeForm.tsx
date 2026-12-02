import { Button, Input } from '../callback-compensation/primitives'
import type { RecoveryPreview, RecoveryScope } from '../../types/run-recovery'
import { RecoveryCounts, RecoveryItems, recoveryModeName, recoveryTimeZone } from './RecoveryBatchView'

// In the form, from/to hold Beijing wall-clock strings, not ISO instants.
type RecoveryForm = RecoveryScope

function beijingInput(ms: number) {
  return new Date(ms + 8 * 3_600_000).toISOString().slice(0, 16)
}

export function defaultRecoveryForm(): RecoveryForm {
  const now = Date.now()
  return { mode: 'retry', from: beijingInput(now - 2 * 3_600_000), to: beijingInput(now), maxRounds: 3, intervalSeconds: 300 }
}

export function recoveryScope(form: RecoveryForm): RecoveryScope | null {
  const from = Date.parse(`${form.from}+08:00`), to = Date.parse(`${form.to}+08:00`)
  return Number.isFinite(from) && Number.isFinite(to) && from < to && to - from <= 31 * 24 * 3_600_000
    ? { ...form, from: new Date(from).toISOString(), to: new Date(to).toISOString() } : null
}

export function RecoveryScopeForm({ form, onChange, onPreview, preview, pending }: {
  form: RecoveryForm; onChange: (form: RecoveryForm) => void; onPreview: () => void
  preview: RecoveryPreview | undefined; pending: boolean
}) {
  const fieldClass = 'min-w-0 space-y-1 text-xs font-medium'
  const selectClass = 'h-9 w-full rounded-lg border border-input bg-background px-2 text-sm text-foreground'
  const ready = preview?.items.filter(item => item.status === 'ready').length ?? 0
  return <div className="space-y-3">
    <fieldset disabled={pending} className="grid gap-2 sm:grid-cols-2">
      <legend className="mb-1 text-sm font-semibold">执行方式</legend>
      {(['retry', 'rerun'] as const).map(mode => <label key={mode}
        className="flex items-center gap-2 rounded-lg border border-input bg-card p-2 text-xs has-[:checked]:border-primary/40 has-[:checked]:bg-primary/5">
        <input type="radio" className="accent-primary" name="recovery-mode" checked={form.mode === mode} onChange={() => onChange({ ...form, mode })} />
        <span><b className="block">{recoveryModeName[mode]}</b><span className="text-muted-foreground">
          {mode === 'retry' ? '在原 Run 继续，不重复执行已成功的上游节点' : '用原启动参数重新触发，可能重复业务操作'}
        </span></span>
      </label>)}
    </fieldset>
    <fieldset disabled={pending} className="grid grid-cols-2 gap-2 sm:grid-cols-[1fr_1fr_auto_auto]">
      <legend className="mb-1 text-sm font-semibold">失败完成时间 <span className="ml-1 text-xs font-normal text-muted-foreground">{recoveryTimeZone}</span></legend>
      <label className={fieldClass}>开始时间<Input className="h-9 min-w-0" type="datetime-local" value={form.from} required onChange={e => onChange({ ...form, from: e.target.value })} /></label>
      <label className={fieldClass}>结束时间<Input className="h-9 min-w-0" type="datetime-local" value={form.to} required onChange={e => onChange({ ...form, to: e.target.value })} /></label>
      <label className={fieldClass}>最多轮次<select className={selectClass} value={form.maxRounds} onChange={e => onChange({ ...form, maxRounds: Number(e.target.value) })}>
        {[1, 2, 3].map(n => <option key={n}>{n}</option>)}
      </select></label>
      <label className={fieldClass}>轮次间隔<select className={selectClass} value={form.intervalSeconds} onChange={e => onChange({ ...form, intervalSeconds: Number(e.target.value) })}>
        {[1, 5, 10].map(n => <option key={n} value={n * 60}>{n} 分钟</option>)}
      </select></label>
    </fieldset>
    <p className="text-xs text-muted-foreground">只有上一轮确认失败的运行才进入下一轮；运行中、发送结果不明或无法关联新 Run 的不会重复发送。</p>
    <div className="flex items-center justify-between gap-2">
      <h3 className="text-sm font-semibold">待处理运行预览</h3>
      <Button size="sm" variant="outline" loading={pending} onClick={onPreview}>预览失败运行</Button>
    </div>
    {preview ? <>
      <RecoveryCounts counts={[
        ['匹配失败运行', preview.items.length], ['可发送', ready, 'success'],
        ['跳过', preview.items.filter(item => item.status === 'skipped').length, 'warning'],
      ]} />
      {preview.items.length ? <RecoveryItems items={preview.items} mode={form.mode} preview /> :
        <p role="status" className="rounded-lg border border-dashed border-border p-4 text-center text-xs text-muted-foreground">这个时间范围没有失败运行。</p>}
    </> : <p className="rounded-lg border border-dashed border-border p-4 text-center text-xs text-muted-foreground">
      {pending ? '正在读取失败运行…' : '根据失败完成时间生成预览；预览不会向 Bot 发送请求。'}
    </p>}
  </div>
}
