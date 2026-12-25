import { useEffect, useId, useRef, useState } from 'react'
import {
  compressionAlgorithms, createCompressionRun, readCompressionExecutor,
  type CompressionAlgorithm, type CompressionConfig, type CompressionExecutor,
} from '../../api/compression-launch'

const focus = 'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring'
const button = `inline-flex min-h-10 items-center justify-center gap-2 rounded-lg px-4 text-sm font-medium enabled:cursor-pointer disabled:cursor-not-allowed disabled:opacity-50 ${focus}`
const primary = `${button} bg-primary text-primary-foreground shadow-sm enabled:hover:bg-primary/90`
const input = 'mt-1.5 block h-10 w-full min-w-0 rounded-lg border border-input bg-background px-3 text-base font-normal tabular-nums outline-none focus:border-primary focus:ring-2 focus:ring-ring/20 aria-invalid:border-destructive sm:text-sm'
const numericFields = [
  { key: 'cases', label: '样本数', min: 4, max: 200 },
  { key: 'seed', label: '随机种子', min: 1, max: 2_147_483_647 },
  { key: 'budgetPercent', label: 'Token 预算 (%)', min: 1, max: 100 },
] as const
const defaults = { name: '压缩算法对比', cases: '20', seed: '42', budgetPercent: '50' }
const defaultAlgorithms: CompressionAlgorithm[] = ['full', 'typed-compact']
const descriptions: Record<CompressionAlgorithm, string> = {
  full: '完整上下文 · 固定基线', recency: '近期优先', priority: '优先级', summary: '摘要',
  random: '随机选取', typed: '按类型', 'typed-compact': '按类型精简',
}

function validNumber(value: number, field: typeof numericFields[number]) {
  return Number.isInteger(value) && value >= field.min && value <= field.max
}

export default function CompressionLaunch({ onCreated }: { onCreated: (runId: string) => void }) {
  const id = useId()
  const trigger = useRef<HTMLButtonElement>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const nameInput = useRef<HTMLInputElement>(null)
  const [open, setOpen] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [worker, setWorker] = useState<(CompressionExecutor & { error?: string }) | null>(null)
  const [fields, setFields] = useState(defaults)
  const [selected, setSelected] = useState(defaultAlgorithms)
  const [failure, setFailure] = useState('')
  const [busy, setBusy] = useState(false)
  const sending = useRef(false)
  const pendingIds = useRef(new Map<string, string>())

  useEffect(() => {
    const modal = dialog.current
    if (!open || !modal) return
    if (modal.showModal) modal.showModal()
    else modal.open = true
    nameInput.current?.focus()
    nameInput.current?.select()
    return () => {
      modal.close?.()
      trigger.current?.focus({ preventScroll: true })
    }
  }, [open])

  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    readCompressionExecutor(controller.signal).then(
      result => { if (!controller.signal.aborted) setWorker(result) },
      error => {
        if (!controller.signal.aborted) setWorker({ available: false, executor: null, error: error.message })
      },
    )
    return () => controller.abort()
  }, [open, refresh])

  function dismiss() {
    setOpen(false)
    setWorker(null)
  }

  const config: CompressionConfig = {
    name: fields.name.trim(), cases: Number(fields.cases), seed: Number(fields.seed), budgetPercent: Number(fields.budgetPercent),
    algorithms: compressionAlgorithms.filter(algorithm => selected.includes(algorithm)),
  }
  const nameError = !config.name || config.name.length > 80 ? '请输入 1–80 个字符的实验名称。'
    : config.name.startsWith('--') || /\p{Cc}/u.test(fields.name) ? '名称不能以 -- 开头或包含控制字符。' : ''
  const valid = !nameError && numericFields.every(field => validNumber(config[field.key], field)) && config.algorithms.length >= 2
  const canSubmit = worker?.available && valid && !busy
  const estimate = validNumber(config.cases, numericFields[0]) ? config.cases * config.algorithms.length : null

  async function submit() {
    if (!canSubmit || sending.current) return
    sending.current = true
    setBusy(true)
    setFailure('')
    // Normalized values and stable algorithm order identify a retry, even after reopening the dialog.
    const key = JSON.stringify(config)
    let runId: string
    try {
      const requestId = pendingIds.current.get(key) ?? crypto.randomUUID()
      pendingIds.current.set(key, requestId)
      const receipt = await createCompressionRun({ requestId, ...config })
      runId = receipt.runId
      pendingIds.current.delete(key)
    } catch (error) {
      setFailure(error instanceof Error ? error.message : '未能确认提交结果。')
      return
    } finally {
      sending.current = false
      setBusy(false)
    }
    dismiss()
    setFields(defaults)
    setSelected(defaultAlgorithms)
    if (trigger.current) onCreated(runId)
  }

  return <>
    <button ref={trigger} type="button" aria-haspopup="dialog" className={`${primary} w-full`} onClick={() => setOpen(true)}>
      <svg aria-hidden="true" viewBox="0 0 16 16" className="size-4 shrink-0" fill="none" stroke="currentColor" strokeLinecap="round" strokeWidth="1.75"><path d="M8 2v12M2 8h12" /></svg>
      发起实验
    </button>
    {!open && busy && <p role="status" className="mt-2 text-xs text-muted-foreground">正在提交实验…</p>}
    {!open && failure && <p role="alert" className="mt-2 text-xs text-destructive">实验提交未获确认，请打开发起实验查看详情。</p>}
    {open && <dialog ref={dialog} aria-labelledby={`${id}-title`} aria-describedby={`${id}-scope`}
      className="m-auto max-h-[94dvh] w-[min(36rem,calc(100%_-_1.5rem))] overflow-auto overscroll-contain rounded-2xl border border-border bg-card p-0 text-left text-sm text-foreground shadow-2xl backdrop:bg-foreground/35"
      onCancel={event => { event.preventDefault(); dismiss() }}
      onClick={event => event.stopPropagation()}>
      <form noValidate onSubmit={event => { event.preventDefault(); void submit() }} onChange={() => setFailure('')}>
        <header className="flex items-center justify-between border-b border-border px-4 py-3 sm:px-6">
          <h2 id={`${id}-title`} className="text-lg font-semibold">发起实验</h2>
          <button type="button" aria-label="关闭实验配置" className={`-mr-2 size-9 cursor-pointer rounded-lg text-xl text-muted-foreground hover:bg-muted ${focus}`} onClick={dismiss}>×</button>
        </header>
        <div className="space-y-5 p-4 sm:px-6 sm:py-5">
          <section className="rounded-xl bg-muted/60 p-3 text-xs leading-5 text-muted-foreground [overflow-wrap:anywhere]">
            <div className="mb-1 flex flex-wrap items-center justify-between gap-x-3">
              <p role="status">运行位置：<strong className="text-sm font-semibold text-foreground">{worker ? worker.executor ?? '暂不可用' : '查询中…'}</strong></p>
              <button type="button" className={`min-h-8 rounded font-medium text-primary enabled:cursor-pointer enabled:hover:underline disabled:opacity-50 ${focus}`}
                disabled={!worker || busy} onClick={() => { setWorker(null); setRefresh(value => value + 1) }}>刷新状态</button>
            </div>
            {worker && !worker.available && <p role="alert" className="mb-1 font-medium text-destructive">
              {worker.error ? `查询执行能力失败：${worker.error}` : '当前环境没有可用的 TraceComp Worker。请联系管理员检查评测环境和权限后刷新状态。'} 仅可查看配置，暂不能提交。
            </p>}
            <div id={`${id}-scope`}>
              <p>独立 TraceComp Worker 在该环境执行，ClawWeb 只提交实验并展示结果。</p>
              <p>使用 Workflow-DAG-FaultBench 合成样本（dev），不调用模型，不运行真实工作流。</p>
            </div>
          </section>
          <fieldset disabled={busy} className="min-w-0 space-y-4">
            <label className="block font-medium">
              <span className="flex justify-between gap-2">实验名称<span aria-hidden="true" className="text-xs font-normal tabular-nums text-muted-foreground">{config.name.length}/80</span></span>
              <input ref={nameInput} name="name" required className={input} value={fields.name} aria-invalid={!!nameError}
                aria-describedby={nameError ? `${id}-name-error` : undefined} onChange={event => setFields({ ...fields, name: event.target.value })} />
            </label>
            {nameError && <p id={`${id}-name-error`} role="alert" className="text-xs text-destructive">{nameError}</p>}
            <div className="grid gap-3 sm:grid-cols-3">
              {numericFields.map(field => {
                const invalid = !validNumber(config[field.key], field)
                return <div key={field.key} className="min-w-0">
                  <label className="block font-medium">{field.label}
                    <input type="number" inputMode="numeric" name={field.key} required min={field.min} max={field.max} step={1}
                      className={input} value={fields[field.key]} aria-invalid={invalid} aria-describedby={`${id}-${field.key}`}
                      onChange={event => setFields({ ...fields, [field.key]: event.target.value })} />
                  </label>
                  <p id={`${id}-${field.key}`} className={`mt-1 text-xs ${invalid ? 'text-destructive' : 'text-muted-foreground'}`}>
                    {invalid && '请输入 '}{field.min}–{field.max} 的整数
                  </p>
                </div>
              })}
            </div>
            <fieldset className="min-w-0">
              <legend className="mb-2 font-medium">对比算法 <span className="text-xs font-normal text-muted-foreground">固定 full，至少再选 1 种</span></legend>
              <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,9rem),1fr))] gap-2">
                {compressionAlgorithms.map(algorithm => {
                  const baseline = algorithm === 'full'
                  const checked = selected.includes(algorithm)
                  return <label key={algorithm} className={`flex items-center gap-2 rounded-lg border px-3 py-2 ${baseline ? 'col-span-full bg-muted/50 border-border' : checked ? 'cursor-pointer border-primary bg-primary/5' : 'cursor-pointer border-input hover:bg-muted/50'}`}>
                    <input type="checkbox" disabled={baseline} checked={checked} value={algorithm} className={`size-4 shrink-0 accent-primary ${focus}`}
                      onChange={event => setSelected(event.target.checked ? [...selected, algorithm] : selected.filter(item => item !== algorithm))} />
                    <span className="flex flex-wrap items-baseline gap-x-2 text-sm font-medium">{algorithm}{' '}
                      <span className={`text-xs font-normal text-muted-foreground ${baseline ? '' : 'w-full'}`}>{descriptions[algorithm]}</span>
                    </span>
                  </label>
                })}
              </div>
              {config.algorithms.length < 2 && <p role="alert" className="mt-1 text-xs text-destructive">请至少选择一种与 full 对比的算法。</p>}
            </fieldset>
          </fieldset>
        </div>
        <footer className="sticky bottom-0 space-y-2 border-t border-border bg-card px-4 py-3 sm:px-6">
          {failure && <p role="alert" className="text-xs leading-5 text-destructive [overflow-wrap:anywhere]">提交失败：{failure} 使用相同参数重试不会重复创建实验。</p>}
          {busy && <p role="status" className="text-xs text-muted-foreground">正在提交，关闭窗口不会撤回请求。</p>}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div aria-live="polite" className="text-xs text-muted-foreground">
              预计执行 <strong className="text-base tabular-nums text-primary">{estimate ?? '—'}</strong> 条
              {estimate !== null && <span>（{config.cases} 个样本 × {config.algorithms.length} 种算法）</span>}
            </div>
            <div className="ml-auto flex gap-2">
              <button type="button" className={`${button} border border-input hover:bg-muted`} onClick={dismiss}>{busy ? '关闭' : '取消'}</button>
              <button type="submit" className={primary} disabled={!canSubmit} aria-busy={busy}>{busy ? '提交中…' : failure ? '重试提交' : '提交实验'}</button>
            </div>
          </div>
        </footer>
      </form>
    </dialog>}
  </>
}
