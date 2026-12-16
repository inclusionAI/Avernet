import React, { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { runtimeRepairApi, type RepairPlan, type RuntimeRepairTask } from '../api/runtime-repair'
import { RepairHistory } from './RepairHistory'
import { Icon, Status } from './evolve/common'
import { formatStepTime, statusView, taskStepText } from './evolve/helpers'

const button = 'rounded-md border border-input px-3 py-1.5 text-sm font-medium hover:bg-muted disabled:opacity-50'
const primary = 'rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50'
const active = (task: RuntimeRepairTask) => ['running', 'waiting_owner', 'waiting_effect'].includes(task.status)
const effects = { recovered: '已恢复', not_recovered: '未恢复', unknown: '尚未确认' }

type Controls = { busy: boolean; submit: (action: () => Promise<unknown>) => void }

function Markdown({ text }: { text: string }) {
  return <div className="min-w-0 space-y-2 [&_table]:block [&_table]:overflow-x-auto [&_td]:border [&_td]:p-2 [&_th]:border [&_th]:p-2 [&_a]:text-primary [&_a]:underline [&_li]:ml-5 [&_ol]:list-decimal [&_pre]:overflow-x-auto [&_ul]:list-disc">
    <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml disallowedElements={['img']}>{text}</ReactMarkdown>
  </div>
}

function Feedback({ label, value, change }: { label: string; value: string; change: (value: string) => void }) {
  return <label className="block">{label}
    <textarea className="mt-2 block w-full rounded-lg border border-input p-3" rows={3}
      maxLength={4000} value={value} onChange={event => change(event.target.value)} />
  </label>
}

function Permission({ taskId, request, canOperate, busy, submit }: Controls & {
  taskId: string; canOperate: boolean; request: NonNullable<RuntimeRepairTask['ownerRequest']>
}) {
  const [feedback, setFeedback] = useState('')
  return <Section title={canOperate ? '需要你处理权限' : '等待负责人处理权限'} id="permission">
    <div className="space-y-3 rounded-md bg-primary/5 p-4">
      <Markdown text={request.summary} />
      <Markdown text={request.instructions} />
      {canOperate && <>
        <Feedback label="处理说明（选填）" value={feedback} change={setFeedback} />
        <button disabled={busy} className={primary} onClick={() => submit(() =>
          runtimeRepairApi.confirmPermission(taskId, request.requestId, feedback.trim()))}>已处理，继续任务</button>
      </>}
    </div>
  </Section>
}

function Plan({ taskId, plan, canDecide, busy, submit }: Controls & {
  taskId: string; plan: RepairPlan; canDecide: boolean
}) {
  const [feedback, setFeedback] = useState('')
  const [done, setDone] = useState(false)
  const decide = (approved: boolean) => submit(() =>
    runtimeRepairApi.decide(taskId, plan.digest, approved, done, feedback.trim()))
  return <Section title={plan.approvedAt ? '环境修复方案 · 已确认' : '环境修复方案'} id="plan">
    <div className="space-y-3">
      <Markdown text={plan.summary} />
      <dl className="space-y-2">
        {Object.entries({ '方案依据': plan.basis, '影响范围': plan.scope }).map(([label, text]) =>
          <div key={label} className="grid gap-1 sm:grid-cols-[84px_minmax(0,1fr)] sm:gap-4">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="min-w-0"><Markdown text={text} /></dd>
          </div>)}
      </dl>
      {plan.owner_cooperation.map((item, i) => <div key={i} className="rounded-lg bg-warning/10 p-3 text-warning-foreground">
        <h3 className="font-semibold">{canDecide ? '需要你配合' : '需负责人配合'}</h3>
        <Markdown text={item.request} />
        <Markdown text={item.basis} />
      </div>)}
      {plan.actions.map((action, i) => <div key={action.actionId} className="space-y-2 rounded-xl bg-muted/60 p-4">
        <h3 className="font-semibold">操作 {i + 1}</h3>
        <Markdown text={action.summary} />
        <p>风险　{action.risk}</p>
        {action.rollback && <p>回退　{action.rollback}</p>}
        <p>验证　{action.verification}</p>
        {(action.operation || action.engineOperation || action.command) != null && <details>
          <summary className="cursor-pointer text-primary">操作详情</summary>
          <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify({
            operation: action.operation, engineOperation: action.engineOperation, command: action.command,
          }, null, 2)}</pre>
        </details>}
      </div>)}
      <h3 className="font-semibold">验收标准</h3>
      <Markdown text={plan.verification} />
      {canDecide && <>
        {plan.owner_cooperation.length > 0 && <label className="flex items-center gap-2">
          <input type="checkbox" checked={done} onChange={event => setDone(event.target.checked)} />我已处理方案中的配合事项
        </label>}
        <Feedback label="补充说明（如需退回修改，请填写修改意见）" value={feedback} change={setFeedback} />
        <div className="flex flex-wrap gap-2">
          <button className={primary} disabled={busy || (plan.owner_cooperation.length > 0 && !done)}
            onClick={() => decide(true)}>确认完整方案</button>
          <button className={button} disabled={busy} onClick={() => decide(false)}>
            {feedback.trim() ? '退回并修改方案' : '拒绝方案'}
          </button>
        </div>
      </>}
    </div>
  </Section>
}

function Section({ title, children, id }: { title: string; children: React.ReactNode; id?: string }) {
  return <section id={id} className="min-w-0 scroll-mt-6">
    <h2 className="mb-3 flex items-center gap-2 font-semibold">
      <span aria-hidden className="h-3.5 w-0.5 bg-primary" />{title}
    </h2>
    {children}
  </section>
}

function Progress({ task }: { task: RuntimeRepairTask }) {
  const permission = task.ownerRequest?.status === 'pending' && task.status === 'waiting_owner'
  const waiting = task.status === 'waiting_owner'
  const reviewing = waiting && !permission && task.plan && !task.plan.approvedAt
  const current = !active(task) ? '#result' : permission ? '#permission' : reviewing ? '#plan' : '#history'
  const nodes = [
    { name: '任务受理', link: '#request', state: '已受理' },
    ...(task.plan ? [{ name: '修复方案', link: '#plan', state: task.plan.approvedAt ? '已确认' : reviewing ? '待确认' : '已生成' }] : []),
    ...(permission ? [{ name: '权限处理', link: '#permission', state: '待处理' }] : []),
    { name: '修复过程', link: '#history', state: !active(task) ? '已结束' : waiting ? '已暂停'
      : task.status === 'waiting_effect' ? '等待验证' : taskStepText['runtime_repair_' + task.phase] },
    { name: '修复结果', link: '#result', state: active(task) ? '待核验' : statusView(task.status).text },
  ]
  const index = nodes.findIndex(node => node.link === current)
  return <Section title="执行进度">
    <ol className="flex overflow-x-auto pb-1">
      {nodes.map((node, i) => <li key={node.link} className="relative min-w-0 flex-1 text-center">
        {i > 0 && <span aria-hidden className={'absolute right-1/2 top-4 w-full border-t ' + (i <= index ? 'border-primary/50' : 'border-border')} />}
        <a className="relative flex flex-col items-center gap-1 hover:text-primary" href={node.link}
          aria-current={i === index ? 'step' : undefined}>
          <span className={'relative z-10 grid size-8 place-items-center rounded-full border bg-card text-xs ' +
            (i <= index ? 'border-primary/50 text-primary' : 'border-border text-muted-foreground')}>
            {i < index ? <Icon name="check" /> : <span className={i === index ? 'absolute inset-0 grid place-items-center rounded-full bg-primary text-primary-foreground' : ''}>{i + 1}</span>}
          </span>
          <span className="text-xs font-medium sm:text-sm">{node.name}</span>
          <span className="text-xs leading-5 text-muted-foreground">{node.state}</span>
        </a>
      </li>)}
    </ol>
  </Section>
}

function ResultFeedback({ taskId, submit, busy }: Controls & { taskId: string }) {
  const [reason, setReason] = useState('')
  const [correct, setCorrect] = useState('')
  return <Section title="修复效果反馈">
    <div className="space-y-3">
      <label className="block">结果判断
        <select className="ml-2 rounded-lg border border-input p-2" value={correct} onChange={event => setCorrect(event.target.value)}>
          <option value="">请选择</option><option value="yes">正确</option><option value="no">错误</option>
        </select>
      </label>
      <Feedback label="实际效果和判断依据" value={reason} change={setReason} />
      <button className={primary} disabled={busy || !correct || !reason.trim()} onClick={() => submit(() =>
        runtimeRepairApi.annotate(taskId, correct === 'yes', reason.trim()))}>保存反馈</button>
    </div>
  </Section>
}

export default function RuntimeRepair({ taskId }: { taskId: string }) {
  const detail = useQuery({
    queryKey: ['runtime-repair', taskId],
    queryFn: ({ signal }) => runtimeRepairApi.detail(taskId, signal),
    retry: false, gcTime: 0,
    refetchInterval: query => query.state.data && active(query.state.data) ? 5000 : false,
  })
  const mutation = useMutation({
    mutationFn: (action: () => Promise<unknown>) => action(),
    onSuccess: async () => { await detail.refetch() },
  })
  const task = detail.data
  const controls = { busy: mutation.isPending, submit: mutation.mutate }
  const back = <Link to="/evolve/tasks?category=repair" className="inline-flex items-center gap-1 text-muted-foreground hover:text-primary"><Icon name="arrow" className="size-4 rotate-180" />返回任务列表</Link>
  if (!task || detail.error) return <div className="p-6">{back}
    {detail.error ? <p role="alert" className="mt-4 text-destructive">{detail.error.message}
      <button className={button} onClick={() => void detail.refetch()}>重试</button></p> : <p>正在加载修复详情…</p>}
  </div>

  const { target } = task.request
  const status = statusView(task.status)
  const permission = task.status === 'waiting_owner' && task.ownerRequest?.status === 'pending' ? task.ownerRequest : null
  const summary = task.final_summary || task.judgment?.summary
  const goals = task.judgment?.goals
  const sessionKey = task.request.session_key?.trim()
  const sessionUrl = sessionKey && task.sessionUrl && /^https?:\/\//i.test(task.sessionUrl) ? task.sessionUrl : undefined
  const handoff = task.timeline.slice().reverse().find(event => event.payload.handoff)?.payload.handoff
  const fields = [
    ['Bot ID', target.bot_id], ['Owner ID', target.entity_id],
    ['创建时间', formatStepTime(task.timeline[0]?.at_ms)], ['最近更新', formatStepTime(task.timeline[task.timeline.length - 1]?.at_ms)],
  ]
  const evidenceNumbers = new Map(task.evidence.map((item, index) => [item.evidence_id, index + 1]))
  return <main className="mx-auto max-w-5xl space-y-5 px-3 py-5 text-sm leading-6 text-foreground [overflow-wrap:anywhere] sm:px-6">
    {back}
    <header className="flex flex-wrap items-center justify-between gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-xl font-semibold">任务修复详情</h1>
        <Status type={status.type}>{status.text}</Status>
        {!task.canOperate && <span className="text-muted-foreground">仅查看</span>}
      </div>
      <div className="flex gap-2">
        {task.canOperate && active(task) && <button disabled={controls.busy} className={button + ' text-destructive'}
          onClick={() => { if (window.confirm('确认停止本次修复任务？')) controls.submit(() => runtimeRepairApi.terminate(taskId)) }}>停止任务</button>}
        <button className={button} disabled={detail.isFetching || controls.busy} onClick={() => void detail.refetch()}>刷新</button>
      </div>
    </header>
    <div className="space-y-7 rounded-xl border border-border bg-card p-4 sm:p-6">
      <Section title="任务信息" id="request">
        <dl className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          {fields.map(([label, value]) => <div key={label} className="min-w-0">
            <dt className="text-xs text-muted-foreground">{label}</dt>
            <dd className="mt-1">{value}</dd>
          </div>)}
        </dl>
        <div className="mt-3 border-t border-border pt-3">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="text-muted-foreground">问题描述</span>
            {sessionUrl && <a href={sessionUrl} target="_blank" rel="noopener noreferrer"
              className="inline-flex items-center gap-1 whitespace-nowrap text-primary hover:underline">
              查看原会话 <span aria-hidden="true">↗</span>
            </a>}
          </div>
          <p className="mt-1 whitespace-pre-wrap">{task.request.description}</p>
          <details className="mt-2 text-xs leading-6 text-muted-foreground">
            <summary className="cursor-pointer">任务标识 · {target.env === 'pre' ? '预发' : target.env === 'prod' ? '生产' : target.env}</summary>
            <p>任务 ID {task.taskId}</p><p>事件 ID {task.request.event_id}</p>
            {sessionKey && (sessionUrl || !goals?.runtime || goals.session) && <p>会话 {sessionKey}</p>}
          </details>
        </div>
      </Section>
      <Progress task={task} />
      {mutation.error && <p role="alert" className="text-destructive">{mutation.error.message}</p>}
      {mutation.isSuccess && <p role="status" className="text-success">操作已提交</p>}
      {permission && <Permission key={permission.requestId} taskId={taskId} request={permission} canOperate={task.canOperate} {...controls} />}
      {task.plan && <Plan key={task.plan.digest} taskId={taskId} plan={task.plan}
        canDecide={task.status === 'waiting_owner' && !permission && task.canOperate && !task.plan.approvedAt} {...controls} />}
      <Section title="修复结果" id="result">
        <div className="space-y-3">
          {summary ? <Markdown text={summary} /> : <p className="text-muted-foreground">
            {task.status === 'waiting_owner' ? '等待负责人处理后继续修复。' : active(task) ? '任务进行中，暂无核验结果。' : '暂无核验结果。'}
          </p>}
          {handoff?.instructions && <div className="rounded-md bg-muted p-3">
            <strong>{handoff.reason === 'owner_material_needed' ? '需要补充材料' : '后续处理'}</strong>
            <Markdown text={handoff.instructions} />
          </div>}
          {(['session', 'runtime'] as const).map(key => {
            const goal = goals?.[key]
            return goal && <div key={key} className="flex flex-wrap items-center gap-3">
              <strong>{key === 'session' ? '对话修复' : '环境修复'}</strong>
              <span className={goal.effect === 'recovered' ? 'text-success' : 'text-warning-foreground'}>{effects[goal.effect]}</span>
              {goal.evidence_ids.map(id => evidenceNumbers.has(id) && <a key={id} href={'#evidence-' + encodeURIComponent(id)}
                className="text-xs text-primary hover:underline">证据 {evidenceNumbers.get(id)}</a>)}
            </div>
          })}
        </div>
      </Section>
      <Section title="处理经过与证据" id="history">
        {task.timeline.length || task.evidence.length ? <RepairHistory task={task} /> : <p className="text-muted-foreground">暂无处理记录</p>}
      </Section>
      {task.canOperate && ['completed', 'failed'].includes(task.status) && <ResultFeedback taskId={taskId} {...controls} />}
    </div>
  </main>
}
