import { freshRetryDescription, rerunDescription } from './recovery-copy'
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

export function recoveryScope(form: RecoveryForm, singleRoundOnly = false): RecoveryScope | null {
  const from = Date.parse(`${form.from}+08:00`), to = Date.parse(`${form.to}+08:00`)
  return Number.isFinite(from) && Number.isFinite(to) && from < to && to - from <= 31 * 24 * 3_600_000
    ? { ...form, ...(singleRoundOnly ? { maxRounds: 1, intervalSeconds: 60 } : {}),
      from: new Date(from).toISOString(), to: new Date(to).toISOString() } : null
}

export function RecoveryScopeForm({ form, onChange, onPreview, preview, pending, previewOnly = false, singleRoundOnly = false, entireRange = false, messageDelivery = false, retryInNewSession = false, directRange = false }: {
  form: RecoveryForm; onChange: (form: RecoveryForm) => void; onPreview: () => void
  preview: Pick<RecoveryPreview, 'items' | 'range'> | undefined
  pending: boolean; previewOnly?: boolean; singleRoundOnly?: boolean; entireRange?: boolean; messageDelivery?: boolean; retryInNewSession?: boolean; directRange?: boolean
}) {
  const showRoundSettings = !previewOnly && !singleRoundOnly
  const fieldClass = 'min-w-0 space-y-1 text-xs font-medium'
  const selectClass = 'h-9 w-full rounded-lg border border-input bg-background px-2 text-sm text-foreground'
  const ready = preview?.items.filter(item => item.status === 'ready').length ?? 0
  const sample = entireRange && (!directRange || preview?.range?.hasMore === true)
  const prefix = sample ? '首批' : ''
  return <div className="space-y-3">
    <fieldset disabled={pending} className="grid gap-2 sm:grid-cols-2">
      <legend className="mb-1 text-sm font-semibold">{previewOnly ? '预览方式' : '执行方式'}</legend>
      {(['retry', 'rerun'] as const).map(mode => <label key={mode}
        className="flex items-center gap-2 rounded-lg border border-input bg-card p-2 text-xs has-[:checked]:border-primary/40 has-[:checked]:bg-primary/5">
        <input type="radio" className="accent-primary" name="recovery-mode" checked={form.mode === mode} onChange={() => onChange({ ...form, mode })} />
        <span><b className="block">{recoveryModeName[mode]}</b><span className="text-muted-foreground">
          {previewOnly ? (mode === 'retry' ? '查看失败运行和记录的失败节点' : '查看失败运行及诊断说明')
            : mode === 'rerun' ? `${rerunDescription} 可能重复业务操作。`
            : retryInNewSession ? freshRetryDescription
            : messageDelivery ? '向原会话发送失败节点重试命令'
            : '在原 Run 继续，不重复执行已成功的上游节点'}
        </span></span>
      </label>)}
    </fieldset>
    <fieldset disabled={pending} className={`grid grid-cols-2 gap-2 ${showRoundSettings ? 'sm:grid-cols-[1fr_1fr_auto_auto]' : ''}`}>
      <legend className="mb-1 text-sm font-semibold">失败完成时间 <span className="ml-1 text-xs font-normal text-muted-foreground">{recoveryTimeZone}</span></legend>
      <label className={fieldClass}>开始时间<Input className="h-9 min-w-0" type="datetime-local" value={form.from} required onChange={e => onChange({ ...form, from: e.target.value })} /></label>
      <label className={fieldClass}>结束时间<Input className="h-9 min-w-0" type="datetime-local" value={form.to} required onChange={e => onChange({ ...form, to: e.target.value })} /></label>
      {showRoundSettings && <>
        <label className={fieldClass}>最多轮次<select className={selectClass} value={form.maxRounds} onChange={e => onChange({ ...form, maxRounds: Number(e.target.value) })}>
          {[1, 2, 3].map(n => <option key={n}>{n}</option>)}
        </select></label>
        <label className={fieldClass}>轮次间隔<select className={selectClass} value={form.intervalSeconds} onChange={e => onChange({ ...form, intervalSeconds: Number(e.target.value) })}>
          {[1, 5, 10].map(n => <option key={n} value={n * 60}>{n} 分钟</option>)}
        </select></label>
      </>}
    </fieldset>
    {!previewOnly && <p className="text-xs text-muted-foreground">{entireRange
      ? directRange ? '先选择时间范围并预览，手工确认一次后，浏览器会在此窗口自动扫描整个所选范围，仅逐条发送符合条件的运行，无需逐批确认。'
        : '先选择时间范围并预览，手工确认一次后，服务端会自动分批处理整个所选范围，无需逐批确认。'
      : singleRoundOnly
      ? '先预览，再手工确认发送。仅对预览中的可发送项各发起一次，不安排后续轮次。'
      : '只有上一轮确认失败的运行才进入下一轮；运行中、发送结果不明或无法关联新 Run 的不会重复发送。'}</p>}
    <div className="flex items-center justify-between gap-2">
      <h3 className="text-sm font-semibold">{sample ? '首批预览样本' : previewOnly ? '失败运行预览' : '待处理运行预览'}</h3>
      <Button size="sm" variant="outline" loading={pending} onClick={onPreview}>预览失败运行</Button>
    </div>
    {preview ? <>
      {sample && <p className="text-xs text-muted-foreground">
        这里只展示首批样本，不代表整个范围。{previewOnly ? '当前无法提供范围总数。' : '范围总数须在扫描结束后才能确定。'}
        {preview.range?.hasMore === true && (previewOnly ? '所选范围还有后续记录，本窗口仅展示首批。'
          : '所选范围还有后续记录，即使首批没有可发送项，确认后也会继续扫描。')}
      </p>}
      <RecoveryCounts counts={previewOnly ? [[`${prefix}匹配失败运行`, preview.items.length]] : [
        [`${prefix}匹配失败运行`, preview.items.length], [`${prefix}可发送`, ready, 'success'],
        [`${prefix}跳过`, preview.items.filter(item => item.status === 'skipped').length, 'warning'],
      ]} />
      {preview.items.length ? <RecoveryItems items={preview.items} mode={form.mode} preview={previewOnly ? 'read-only' : 'executable'} /> :
        <p role="status" className="rounded-lg border border-dashed border-border p-4 text-center text-xs text-muted-foreground">
          {sample ? '首批样本没有失败运行。' : '这个时间范围没有失败运行。'}
        </p>}
    </> : <p className="rounded-lg border border-dashed border-border p-4 text-center text-xs text-muted-foreground">
      {pending ? '正在读取失败运行…' : '根据失败完成时间生成预览；预览不会向 Bot 发送请求。'}
    </p>}
  </div>
}
