import { useEffect, useId, useRef, type ReactNode } from 'react'
import type { TodoChange, TodoMode } from '../../../../shared/approval-todo-admin.js'

export const button = 'inline-flex items-center justify-center gap-2 rounded-md border border-input bg-card px-3 py-2 text-xs font-medium hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-45'
export const field = 'mt-1 block h-9 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground focus-visible:ring-2 focus-visible:ring-ring'
export const action = (mode: TodoMode) => mode === 'orphan' ? '删除' : '补入'
export const statusNames: Record<string, string> = { approved: '已通过', rejected: '已驳回', pending: '待审批' }
const time = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
export const showTime = (seconds: number | null) => seconds === null ? '—' : time.format(seconds * 1000)

const icons = {
  orphan: <><path d="M5 3h10l4 4v14H5z M14 3v5h5 M8 14h8" /></>,
  compensate: <path d="M4 5h15 M4 11h9 M4 17h6 M17 13v8 M13 17h8" />,
  done: <path d="M8 4h12v16H4V8 M4 4l2 2 4-4 M8 12l2 2 5-5" />,
  history: <path d="M3 11a9 9 0 1 1 2.7 7 M3 5v6h6 M12 7v5l3 2" />,
  rules: <path d="M12 5C9 3 5 3 2 4v14c3-1 7-1 10 1 3-2 7-2 10-1V4c-3-1-7-1-10 1z M12 5v14" />,
  info: <><circle cx="12" cy="12" r="9" /><path d="M12 11v6 M12 7v.3" /></>,
}
export function Icon({ name }: { name: keyof typeof icons }) {
  return <svg aria-hidden="true" className="h-4 w-4 shrink-0" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" viewBox="0 0 24 24">{icons[name]}</svg>
}

export function Metric({ name, label, value, note }: { name: TodoMode | 'done'; label: string; value: string | number; note: string }) {
  const tone = { orphan: 'bg-warning/10 text-warning-foreground', compensate: 'bg-primary/10 text-primary', done: 'bg-success/10 text-success' }[name]
  return <div className="flex items-center gap-3 rounded-xl border border-border bg-card p-4">
    <span className={`rounded-lg p-3 ${tone}`}><Icon name={name} /></span><div><dt className="text-xs font-medium text-muted-foreground">{label}</dt>
      <dd className="mt-1 text-2xl font-bold tabular-nums">{value}</dd></div><span className="ml-auto self-end text-xs text-muted-foreground">{note}</span>
  </div>
}

export function Modal({ title, children, onClose, busy = false }: { title: string; children: ReactNode; onClose: () => void; busy?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  useEffect(() => {
    const dialog = ref.current!
    const previous = document.activeElement as HTMLElement | null
    if (dialog.showModal) dialog.showModal()
    else dialog.setAttribute('open', '')
    return () => { dialog.close?.(); if (previous?.isConnected) previous.focus() }
  }, [])
  return <dialog ref={ref} aria-labelledby={id} onCancel={e => { e.preventDefault(); if (!busy) onClose() }}
    className="fixed inset-0 m-auto max-h-[85vh] w-[min(36rem,94vw)] overflow-y-auto rounded-xl border border-border bg-card p-5 text-card-foreground shadow-xl backdrop:bg-foreground/30">
    <div className="mb-4 flex items-start justify-between gap-4"><div><p className="mb-1 text-xs text-muted-foreground">任务护航 / 待办管理</p><h2 id={id} className="text-lg font-semibold">{title}</h2></div>
      <button type="button" className={button} disabled={busy} onClick={onClose} aria-label="关闭弹窗">×</button></div>{children}
  </dialog>
}

export type SessionBatch = { mode: TodoMode; results: TodoChange[] }
const changeReasons: Record<string, string> = { orphan_deleted: '已删除原审批卡', index_inserted: '已补入待办索引', not_eligible: '已不符合处理条件' }
export function BatchResult({ batch }: { batch: SessionBatch }) {
  const applied = batch.results.filter(row => row.outcome === 'applied').length
  return <section><h3 className="font-semibold">{action(batch.mode)} {applied} 张，跳过 {batch.results.length - applied} 张</h3>
    <ul className="mt-2 divide-y divide-border rounded-lg border border-border px-3 text-sm">{batch.results.map(row => <li key={row.cardId} className="flex flex-wrap justify-between gap-2 py-2">
      <b className="font-mono">#{row.cardId}</b><span>{row.outcome === 'applied' ? '完成' : '跳过'} · {changeReasons[row.reason] ?? '服务端未提供已知原因'}</span></li>)}</ul></section>
}
