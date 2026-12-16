import { useLayoutEffect, useRef, useState } from 'react'
import { TODO_BATCH_LIMIT, type TodoId, type TodoItem, type TodoMode } from '../../../../shared/approval-todo-admin.js'
import { todoAdmin, todoError } from '../../../api/approval-todo-admin'
import { action, button, field, Modal, showTime, statusNames, type SessionBatch } from './presentation'

type Props = {
  mode: TodoMode
  items: TodoItem[]
  hasNextPage: boolean
  onBusy: (busy: boolean) => void
  onResult: (batch: SessionBatch) => void
  onApplyError: (message: string) => void
}
type Review = { request: AbortController; items: TodoItem[]; requested: number }

/** One mounted queue owns one server page. Selection and approvals never span pages or searches. */
export default function TodoQueue({ mode, items, hasNextPage, onBusy, onResult, onApplyError }: Props) {
  const orphan = mode === 'orphan'
  const verb = action(mode)
  const [selection, setSelection] = useState<TodoId[]>([])
  const [detail, setDetail] = useState<TodoItem | null>(null)
  const [review, setReview] = useState<Review | null>(null)
  const [confirmation, setConfirmation] = useState('')
  const [checking, setChecking] = useState(false)
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const submittingRef = useRef(false)
  const active = useRef<AbortController | null>(null)
  useLayoutEffect(() => () => active.current?.abort(), [])

  function discardReview() {
    active.current?.abort()
    setReview(null); setConfirmation(''); setChecking(false); setError('')
  }
  function select(ids: TodoId[]) {
    if (submittingRef.current) return
    discardReview()
    setSelection(ids)
  }
  async function preview(ids: TodoId[]) {
    if (submittingRef.current || !ids.length || ids.length > TODO_BATCH_LIMIT) return
    select(ids)
    setDetail(null)
    const request = new AbortController()
    active.current = request
    setChecking(true)
    try {
      const { items: eligible } = await todoAdmin.preview(mode, ids, request.signal)
      if (request.signal.aborted) return
      const requested = new Set(ids)
      // A preview can shrink the batch, but must never extend its scope.
      setReview({ request, requested: ids.length, items: eligible.filter(row => requested.delete(row.cardId)) })
    } catch (err) {
      if (!request.signal.aborted) setError(todoError(err, '预览失败，请重新核对。'))
    } finally {
      if (!request.signal.aborted) setChecking(false)
    }
  }
  async function apply() {
    if (!review || review.request.signal.aborted || submittingRef.current || !review.items.length || (orphan && confirmation !== '删除')) return
    submittingRef.current = true
    setSubmitting(true); onBusy(true)
    try {
      const { results } = await todoAdmin.apply(mode, review.items.map(row => row.cardId), orphan ? '删除' : '补入')
      if (!review.request.signal.aborted) onResult({ mode, results })
    } catch (err) {
      if (!review.request.signal.aborted) onApplyError(todoError(err, '无法确认提交结果，请查看最新列表并重新预览，不要重复提交。'))
    } finally {
      if (!review.request.signal.aborted) onBusy(false)
      // Parent refreshes the list on either outcome; this review is single-use.
      review.request.abort()
    }
  }
  const all = items.length > 0 && selection.length === Math.min(items.length, TODO_BATCH_LIMIT)
  const previewLabel = `预览${verb}`
  return <>
    <div className="my-3 flex flex-wrap items-center justify-between gap-2"><div className="flex flex-wrap items-center gap-2">
      <h2 className="font-semibold">{orphan ? '待清理审批卡' : '待补入审批卡'}</h2>
      <span className="rounded bg-muted px-2 py-1 text-xs text-muted-foreground">本页 {items.length} 张</span>
      {selection.length > 0 && <span className="text-xs text-muted-foreground">已选 {selection.length} 张</span>}</div>
      <button type="button" className={`${button} ${orphan ? 'text-destructive' : 'text-primary'}`} disabled={!selection.length || checking || submitting} onClick={() => void preview(selection)}>{previewLabel}{selection.length > 0 && `（${selection.length}）`}</button></div>
    {checking && <p role="status" className="mb-2 text-sm text-muted-foreground">正在核对所选审批卡…</p>}
    {error && <p role="alert" className="mb-2 text-sm text-destructive">{error}</p>}
    <div className="overflow-x-auto rounded-lg border border-border"><table className="w-full text-left text-sm">
      <caption className="sr-only">{orphan ? '缺流程审批卡' : '漏记的待办'}候选列表</caption>
      <thead className="whitespace-nowrap bg-muted/60 text-xs text-muted-foreground"><tr><th className="w-10 p-3">
        <input type="checkbox" className="accent-primary" aria-label={`选择本页审批卡（最多 ${TODO_BATCH_LIMIT} 张）`} checked={all} disabled={!items.length || submitting}
          ref={el => { if (el) el.indeterminate = !all && selection.length > 0 }} onChange={() => select(all ? [] : items.slice(0, TODO_BATCH_LIMIT).map(row => row.cardId))} /></th>
        {['卡号', '工作流 / 流程号', '审批状态', '决议时间', orphan ? '核对结果' : '流程归属 Bot', '操作'].map(label => <th key={label} scope="col" className="px-3 py-3">{label}</th>)}</tr></thead>
      <tbody className="divide-y divide-border">{items.map(row => {
        const checked = selection.includes(row.cardId)
        return <tr key={row.cardId} className={checked ? 'bg-primary/5' : ''}><td className="p-3"><input type="checkbox" className="accent-primary" aria-label={`选择卡 ${row.cardId}`} checked={checked}
          disabled={submitting || (!checked && selection.length >= TODO_BATCH_LIMIT)} onChange={() => select(checked ? selection.filter(id => id !== row.cardId) : [...selection, row.cardId])} /></td>
          <td className="px-3 py-3"><button type="button" className="font-mono font-semibold text-primary hover:underline" onClick={() => { discardReview(); setDetail(row) }}>#{row.cardId}</button></td>
          <td className="min-w-36 max-w-80 break-words px-3 py-3"><b className="font-medium">{row.workflowTitle || row.workflowId || '未记录工作流'}</b><small className="block break-all font-mono text-muted-foreground">{row.flowId}</small></td>
          <td className="px-3 py-3"><span className={`whitespace-nowrap rounded px-2 py-1 text-xs ${row.status === 'approved' ? 'bg-success/10 text-success' : row.status === 'rejected' ? 'bg-destructive/10 text-destructive' : 'bg-warning/10 text-warning-foreground'}`}>{statusNames[row.status] ?? row.status}</span></td>
          <td className="whitespace-nowrap px-3 py-3 font-mono text-xs">{showTime(row.resolvedAt)}</td><td className="break-all px-3 py-3 text-xs">{orphan ? '无流程记录' : row.originBotId ?? '未记录 · NULL'}</td>
          <td className="px-3 py-3"><button type="button" className={`whitespace-nowrap text-xs hover:underline ${orphan ? 'text-destructive' : 'text-primary'}`} disabled={checking || submitting} onClick={() => void preview([row.cardId])}>{previewLabel}</button></td></tr>
      })}{!items.length && <tr><td colSpan={7} className="p-8 text-center text-muted-foreground">{hasNextPage ? '本次核对没有匹配，可继续下一页' : '本页没有符合条件的审批卡'}</td></tr>}</tbody></table></div>
    {detail && <Modal title={`审批卡 #${detail.cardId}`} onClose={() => setDetail(null)}>
      <dl className="grid grid-cols-[auto_1fr] gap-3 text-sm">{[['工作流', detail.workflowTitle || detail.workflowId], ['工作流 ID', detail.workflowId], ['流程号', detail.flowId], ['审批状态', statusNames[detail.status] ?? detail.status], ['决议时间（北京时间）', showTime(detail.resolvedAt)], ['流程归属 Bot', detail.originBotId ?? '未记录']].map(([label, value]) => <div className="contents" key={label}><dt className="text-muted-foreground">{label}</dt><dd className="break-all">{value}</dd></div>)}</dl>
      <button type="button" className={`${button} mt-4`} onClick={() => void preview([detail.cardId])}>{previewLabel}</button></Modal>}
    {review && <Modal title={orphan ? '预览删除原审批卡' : '预览补入待办清单'} busy={submitting} onClose={discardReview}>
      <p className="text-sm">已选择 {review.requested} 张，仍符合条件 {review.items.length} 张。仅提交下列审批卡。</p>
      <p className={`my-3 rounded-lg p-3 text-sm ${orphan ? 'bg-warning/10 text-warning-foreground' : 'bg-primary/5 text-primary'}`}>{orphan ? '将删除原审批卡，无法通过此操作恢复。不会删除流程。' : '仅补入缺失的待办，不修改原审批卡，也不直接推进流程。'}</p>
      {review.items.length === 0 ? <p className="text-sm text-muted-foreground">没有可提交的审批卡。</p> : <ul className="divide-y divide-border rounded-lg border border-border px-3 text-sm">{review.items.map(row => <li key={row.cardId} className="flex justify-between gap-2 py-2"><b className="font-mono">#{row.cardId}</b><span className="break-all text-right">{row.workflowTitle || row.workflowId}<small className="block font-mono text-muted-foreground">{row.flowId}</small></span></li>)}</ul>}
      {orphan && review.items.length > 0 && <label className="mt-4 block text-sm font-medium">输入「删除」确认批次范围<input autoComplete="off" className={field} value={confirmation} disabled={submitting} onChange={e => setConfirmation(e.target.value)} /></label>}
      <div className="mt-5 flex justify-end gap-2"><button type="button" className={button} disabled={submitting} onClick={discardReview}>取消</button>
        <button type="button" className={`rounded-md px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-45 ${orphan ? 'bg-destructive' : 'bg-primary'}`} disabled={submitting || !review.items.length || (orphan && confirmation !== '删除')} onClick={() => void apply()}>{submitting ? '正在提交…' : `确认${verb}`}</button></div></Modal>}
  </>
}
