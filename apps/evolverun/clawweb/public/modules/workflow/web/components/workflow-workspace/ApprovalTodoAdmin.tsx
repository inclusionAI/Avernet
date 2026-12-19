import { useEffect, useState } from 'react'
import { TODO_BATCH_LIMIT, type TodoId, type TodoMode, type TodoPage, type TodoSearch } from '../../../shared/approval-todo-admin.js'
import { todoAdmin, todoError } from '../../api/approval-todo-admin'
import PollPolicyPanel from './todo-admin/PollPolicyPanel'
import TodoQueue from './todo-admin/TodoQueue'
import { BatchResult, button, field, Icon, Metric, Modal, type SessionBatch } from './todo-admin/presentation'

type Filters = { q: string; status: TodoSearch['status'] | ''; date: string }
const emptyFilters: Filters = { q: '', status: '', date: '' }
type Tab = TodoMode | 'poll-policy'
type Browse = Filters & { mode: Tab; cursors: TodoId[] }
const modes = { orphan: '缺流程清理', compensate: '待办补偿', 'poll-policy': '审批结果查询方式' } as const

function toSearch(mode: TodoMode, { q, status, date, cursors }: Browse): TodoSearch {
  const query: TodoSearch = { mode }
  if (q.trim()) query.q = q.trim().replace(/^#(\d+)$/, '$1')
  if (status) query.status = status
  if (cursors.length) query.beforeId = cursors.at(-1)
  if (mode === 'compensate' && date) {
    // Match the table's Beijing time, not the operator's browser timezone.
    query.from = Date.parse(`${date}T00:00:00+08:00`) / 1000
    query.to = query.from + 86_400
  }
  return query
}

function useCandidates(browse: Browse) {
  const [read, setRead] = useState<{ browse: Browse; page?: TodoPage; error?: string } | null>(null)
  useEffect(() => {
    const mode = browse.mode
    if (mode === 'poll-policy') return
    const request = new AbortController()
    const load = async () => {
      try {
        const page = await todoAdmin.search(toSearch(mode, browse), request.signal)
        if (!request.signal.aborted) setRead({ browse, page })
      } catch (err) {
        if (!request.signal.aborted) setRead({ browse, error: todoError(err, '审批卡查询失败，请重试。') })
      }
    }
    const timer = window.setTimeout(load, browse.q ? 200 : 0)
    return () => { window.clearTimeout(timer); request.abort() }
  }, [browse])
  // Hide old rows (and unmount their review) on the render that changes scope,
  // rather than waiting for the next search to finish or its effect to start.
  return read?.browse === browse ? read : null
}

export default function ApprovalTodoAdmin() {
  const [browse, setBrowse] = useState<Browse>({ ...emptyFilters, mode: 'orphan', cursors: [] })
  const [batchBusy, setBatchBusy] = useState(false)
  const [history, setHistory] = useState<SessionBatch[]>([])
  const [panel, setPanel] = useState<'rules' | 'history' | 'result' | null>(null)
  const [applyError, setApplyError] = useState('')
  const read = useCandidates(browse)
  const page = read?.page
  const orphan = browse.mode === 'orphan'
  const applied = history.reduce((total, batch) => total + batch.results.filter(row => row.outcome === 'applied').length, 0)
  const filter = (patch: Partial<Filters>) => { setApplyError(''); setBrowse({ ...browse, ...patch, cursors: [] }) }
  const refresh = () => setBrowse(current => ({ ...current }))
  const paginate = (cursors: TodoId[]) => { setApplyError(''); setBrowse({ ...browse, cursors }) }
  const metric = (mode: TodoMode) => ({
    value: mode === browse.mode && page ? page.items.length : '—',
    note: mode !== browse.mode ? '切换查看' : '当前筛选 · 本页',
  })

  return <section aria-labelledby="todo-admin-title" className="min-h-full space-y-5 bg-muted/50 p-4 text-foreground md:p-7">
    <nav aria-label="当前位置" className="text-xs text-muted-foreground">任务护航　/　工作台　/　<b>待办管理</b></nav>
    <header className="flex flex-wrap items-center justify-between gap-3"><div><h1 id="todo-admin-title" className="text-2xl font-bold tracking-tight">待办管理</h1>
      <p className="mt-1 text-sm text-muted-foreground">清理找不到流程的审批卡，补回漏记的待办，查看审批结果查询方式。</p></div>
      <button type="button" className={button} disabled={batchBusy} onClick={() => setPanel('history')}><Icon name="history" />本次会话操作记录 <span className="rounded bg-muted px-1.5">{history.length}</span></button></header>
    <dl className="grid gap-3 md:grid-cols-3"><Metric name="orphan" label="缺流程审批卡" {...metric('orphan')} /><Metric name="compensate" label="漏记的待办" {...metric('compensate')} />
      <Metric name="done" label="本次已处理" value={applied} note="删除 + 补入" /></dl>
    <section aria-label="审批卡核对与处理" className="rounded-xl border border-border bg-card text-card-foreground">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4"><div className="flex flex-wrap gap-x-5">
        {(['orphan', 'compensate', 'poll-policy'] as const).map(mode => <button type="button" key={mode} disabled={batchBusy} aria-pressed={browse.mode === mode}
          onClick={() => { if (mode !== browse.mode) { setApplyError(''); setBrowse({ ...emptyFilters, mode, cursors: [] }) } }}
          className={`flex items-center gap-2 border-b-2 py-4 text-sm font-semibold ${mode === browse.mode ? 'border-primary text-primary' : 'border-transparent text-muted-foreground hover:text-foreground'}`}><Icon name={mode === 'poll-policy' ? 'info' : mode} />{modes[mode]}</button>)}
      </div>{browse.mode !== 'poll-policy' && <button type="button" className="flex items-center gap-2 py-2 text-xs text-muted-foreground hover:text-primary" disabled={batchBusy} onClick={() => setPanel('rules')}><Icon name="rules" />核对规则</button>}</div>
      {browse.mode === 'poll-policy' ? <PollPolicyPanel /> : <div className="p-4"><div className={`flex gap-3 rounded-lg border p-3 text-sm ${orphan ? 'border-warning/30 bg-warning/5 text-warning-foreground' : 'border-primary/20 bg-primary/5 text-primary'}`}>
        <Icon name="info" /><div><strong>{orphan ? '只清理确认找不到流程的审批卡' : '只补待办，不重跑工作流'}</strong><p className="mt-1 text-xs">{orphan ? '按流程号核对，确认没有流程记录才列出。删除的是原审批卡；查询失败不算缺流程。' : '仅补入索引；是否推进取决于消费端，不会在这里重跑。'}</p></div></div>
        <fieldset disabled={batchBusy} className="flex flex-wrap items-end gap-3 border-b border-border py-4 text-xs font-medium text-muted-foreground"><legend className="sr-only">筛选审批卡</legend>
          <label className="w-full max-w-sm">搜索审批卡<input type="search" className={field} value={browse.q} maxLength={256} placeholder="卡号（数字精确匹配）、流程号或工作流名称" onChange={e => filter({ q: e.target.value })} /></label>
          <label>审批状态<select className={field} value={browse.status} onChange={e => filter({ status: e.target.value as Filters['status'] })}><option value="">全部状态</option><option value="approved">已通过</option><option value="rejected">已驳回</option><option value="pending">待审批</option></select></label>
          {!orphan && <label>决议日期（北京时间）<input className={field} type="date" value={browse.date} onChange={e => filter({ date: e.target.value })} /></label>}
          <button type="button" className={button} onClick={() => filter(emptyFilters)}>清空条件</button></fieldset>
        {applyError && <p role="alert" className="mt-3 text-sm text-destructive">{applyError}</p>}
        {!read ? <p role="status" className="py-8 text-center text-sm text-muted-foreground">正在查询审批卡…</p> : !page ? <div className="space-y-3 py-6 text-center"><p role="alert" className="text-sm text-destructive">{read.error}</p><button type="button" className={button} onClick={refresh}>重新查询</button></div> : <>
          <TodoQueue mode={browse.mode} items={page.items} hasNextPage={page.nextBeforeId != null} onBusy={setBatchBusy}
            onResult={batch => { setHistory(previous => [batch, ...previous]); setApplyError(''); setPanel('result'); refresh() }}
            onApplyError={message => { setApplyError(message); refresh() }} />
          <footer className="mt-3 flex flex-wrap items-center justify-between gap-3 text-xs text-muted-foreground"><span>第 {browse.cursors.length + 1} 页 · 北京时间 · 每次最多 {TODO_BATCH_LIMIT} 张</span>
            <div className="flex gap-2"><button type="button" className={button} disabled={batchBusy || !browse.cursors.length} onClick={() => paginate(browse.cursors.slice(0, -1))}>上一页</button>
              <button type="button" className={button} disabled={batchBusy || page.nextBeforeId == null} onClick={() => paginate([...browse.cursors, page.nextBeforeId!])}>下一页</button></div></footer></>}
      </div>}</section>
    {panel && <Modal title={panel === 'rules' ? '核对规则' : panel === 'history' ? '本次会话操作记录' : '操作结果'} onClose={() => setPanel(null)}>
      {panel === 'rules' ? <div className="space-y-3 text-sm"><h3 className="font-semibold">缺流程清理</h3><p>只有成功查询共享流程且找不到对应流程号时，才允许删除原审批卡。流程存在但归属为空不算缺流程。</p>
        <h3 className="font-semibold">待办补偿</h3><p>只补入流程未结束、已通过或已驳回、尚未消费且待办索引中缺失的网页审批卡。决议日期仅用于筛选，不按发布时间截断。</p>
        <p className="rounded-lg bg-muted p-3">提交时会再次核对。已不符合条件的卡将跳过，不会直接触发工作流。</p></div>
        : panel === 'result' ? <BatchResult batch={history[0]} /> : <div className="space-y-4"><p className="text-sm text-muted-foreground">仅显示本次打开待办管理后收到的操作结果，离开或刷新页面即清空。</p>
          {history.length ? history.map((batch, i) => <BatchResult key={history.length - i} batch={batch} />) : <p className="py-4 text-center text-sm">还没有操作记录</p>}</div>}
      <div className="mt-5 text-right"><button type="button" className={button} onClick={() => setPanel(null)}>返回列表</button></div></Modal>}
  </section>
}
