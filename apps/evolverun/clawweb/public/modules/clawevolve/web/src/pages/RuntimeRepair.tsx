import React, { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { runtimeRepairApi, type RepairPlan, type RuntimeRepairTask } from '../api/runtime-repair'
import { PageTitle, Status } from './evolve/common'
import { formatStepTime, statusView, taskStepText } from './evolve/helpers'

const panel = 'space-y-3 rounded-2xl border border-gray-200 bg-white p-5 shadow-sm'
const button = 'rounded-lg border border-gray-200 px-4 py-2 text-sm font-medium hover:bg-gray-50 disabled:opacity-50'
const primary = 'rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50'
const active = (task: RuntimeRepairTask) => ['running', 'waiting_owner', 'waiting_effect'].includes(task.status)
const effects = { recovered: '已恢复', not_recovered: '未恢复', unknown: '尚未确认' }

type Controls = { busy: boolean; submit: (action: () => Promise<unknown>) => void }

function Markdown({ text }: { text: string }) {
  return <div className="space-y-2 break-words [&_a]:text-blue-600 [&_a]:underline [&_li]:ml-5 [&_ol]:list-decimal [&_pre]:overflow-x-auto [&_ul]:list-disc">
    <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml disallowedElements={['img']}>{text}</ReactMarkdown>
  </div>
}

function Feedback({ label, value, change }: { label: string; value: string; change: (value: string) => void }) {
  return <label className="block">{label}
    <textarea className="mt-2 block w-full rounded-lg border border-gray-300 p-3" rows={3}
      maxLength={4000} value={value} onChange={event => change(event.target.value)} />
  </label>
}

function Permission({ taskId, request, busy, submit }: Controls & {
  taskId: string; request: NonNullable<RuntimeRepairTask['ownerRequest']>
}) {
  const [feedback, setFeedback] = useState('')
  return <section className={panel}>
    <h2 className="font-semibold text-amber-800">需要你处理权限</h2>
    <Markdown text={request.summary} />
    <Markdown text={request.instructions} />
    <Feedback label="处理说明（选填）" value={feedback} change={setFeedback} />
    <button disabled={busy} className={primary} onClick={() => submit(() =>
      runtimeRepairApi.confirmPermission(taskId, request.requestId, feedback.trim()))}>已处理，继续任务</button>
  </section>
}

function Plan({ taskId, plan, canDecide, busy, submit }: Controls & {
  taskId: string; plan: RepairPlan; canDecide: boolean
}) {
  const [feedback, setFeedback] = useState('')
  const [done, setDone] = useState(false)
  const decide = (approved: boolean) => submit(() =>
    runtimeRepairApi.decide(taskId, plan.digest, approved, done, feedback.trim()))
  return <section className={panel}>
    <h2 className="text-base font-semibold">环境修复方案{plan.approvedAt ? ' · 已确认' : ''}</h2>
    <Markdown text={plan.summary} />
    <h3 className="font-semibold">依据与影响范围</h3>
    <Markdown text={plan.basis} />
    <Markdown text={plan.scope} />
    {plan.owner_cooperation.map((item, i) => <div key={i} className="rounded-lg bg-amber-50 p-3 text-amber-900">
      <h3 className="font-semibold">{canDecide ? '需要你配合' : '需负责人配合'}</h3>
      <Markdown text={item.request} />
      <Markdown text={item.basis} />
    </div>)}
    {plan.actions.map((action, i) => <div key={action.actionId} className="space-y-2 rounded-xl bg-gray-50 p-4">
      <h3 className="font-semibold">操作 {i + 1}</h3>
      <Markdown text={action.summary} />
      <p>风险　{action.risk}</p>
      {action.rollback && <p>回退　{action.rollback}</p>}
      <p>验证　{action.verification}</p>
      {(action.operation || action.engineOperation || action.command) != null && <details>
        <summary className="cursor-pointer text-blue-700">操作详情</summary>
        <pre className="mt-2 overflow-x-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify({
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
  </section>
}

function ToolRecord({ taskId, callId }: { taskId: string; callId: string }) {
  const call = useMutation({ mutationFn: () => runtimeRepairApi.toolCall(taskId, callId) })
  if (call.isSuccess) return <details open><summary className="cursor-pointer">调用记录</summary>
    <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify(call.data, null, 2)}</pre>
  </details>
  return <div>
    <button className="text-xs text-blue-700" disabled={call.isPending} onClick={() => call.mutate()}>查看调用记录</button>
    {call.error && <p role="alert">{call.error.message}</p>}
  </div>
}

function ResultFeedback({ taskId, submit, busy }: Controls & { taskId: string }) {
  const [reason, setReason] = useState('')
  const [correct, setCorrect] = useState('')
  return <section className={panel}>
    <h2 className="text-base font-semibold">修复效果反馈</h2>
    <label>结果判断
      <select className="ml-2 rounded-lg border border-gray-300 p-2" value={correct} onChange={event => setCorrect(event.target.value)}>
        <option value="">请选择</option><option value="yes">正确</option><option value="no">错误</option>
      </select>
    </label>
    <Feedback label="实际效果和判断依据" value={reason} change={setReason} />
    <button className={primary} disabled={busy || !correct || !reason.trim()} onClick={() => submit(() =>
      runtimeRepairApi.annotate(taskId, correct === 'yes', reason.trim()))}>保存反馈</button>
  </section>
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
  const back = <Link to="/evolve/tasks?category=repair" className="text-sm text-blue-700">返回任务列表</Link>
  if (!task || detail.error) return <div className="p-6">{back}
    {detail.error ? <p role="alert" className="mt-4 text-red-700">{detail.error.message}
      <button className={button} onClick={() => void detail.refetch()}>重试</button></p> : <p>正在加载修复详情…</p>}
  </div>

  const { target } = task.request
  const status = statusView(task.status)
  const permission = task.status === 'waiting_owner' && task.ownerRequest?.status === 'pending' ? task.ownerRequest : null
  const summary = task.final_summary || task.judgment?.summary
  const goals = task.judgment?.goals
  const sessionKey = goals?.runtime && !goals.session ? undefined : task.request.session_key?.trim()
  return <main className="mx-auto max-w-5xl space-y-4 break-words px-6 py-8 text-sm leading-6 text-gray-800">
    <PageTitle title="任务修复" description={task.taskId} action={back} />
    <section className={panel}>
      <div className="flex flex-wrap items-center gap-3">
        <Status type={status.type}>{status.text}</Status>
        {!task.canOperate && <span className="text-gray-500">仅查看</span>}
        {active(task) && <span>{taskStepText['runtime_repair_' + task.phase]}</span>}
        <span className="text-gray-500">{target.entity_id} / {target.bot_id} · {target.env}</span>
        {task.canOperate && active(task) && <button disabled={controls.busy} className={button + ' ml-auto'}
          onClick={() => { if (window.confirm('确认停止本次修复任务？')) controls.submit(() => runtimeRepairApi.terminate(taskId)) }}>停止任务</button>}
      </div>
      <p className="whitespace-pre-wrap">{task.request.description}</p>
      <p className="break-all text-xs text-gray-500">事件 {task.request.event_id}{sessionKey && ' · 会话 ' + sessionKey}</p>
    </section>
    {mutation.error && <p role="alert" className="text-red-700">{mutation.error.message}</p>}
    {mutation.isSuccess && <p role="status" className="text-emerald-700">操作已提交</p>}
    {permission && task.canOperate && <Permission key={permission.requestId} taskId={taskId} request={permission} {...controls} />}
    {summary && <section className={panel}>
      <h2 className="text-base font-semibold">修复结果</h2>
      <Markdown text={summary} />
      {(['session', 'runtime'] as const).map(key => {
        const goal = goals?.[key]
        return goal && <div key={key} className="flex flex-wrap items-center gap-3">
          <strong>{key === 'session' ? '对话修复' : '环境修复'}</strong>
          <span>{effects[goal.effect]}</span>
          {goal.evidence_ids.map(id => <a key={id} href={'#evidence-' + encodeURIComponent(id)} className="text-blue-700">证据 {id}</a>)}
        </div>
      })}
    </section>}
    {task.plan && <Plan key={task.plan.digest} taskId={taskId} plan={task.plan}
      canDecide={task.status === 'waiting_owner' && !permission && task.canOperate && !task.plan.approvedAt} {...controls} />}
    {task.evidence.length > 0 && <section className={panel}>
      <h2 className="text-base font-semibold">修复证据</h2>
      {task.evidence.map(item => <article className="border-t border-gray-100 pt-3" key={item.evidence_id} id={'evidence-' + item.evidence_id}>
        <h3 className="break-all font-medium">{item.source} · {item.location}</h3>
        <p className="whitespace-pre-wrap">{item.excerpt}</p>
        {item.tool_call_id && <ToolRecord taskId={taskId} callId={item.tool_call_id} />}
      </article>)}
    </section>}
    {task.timeline.length > 0 && <section className={panel}>
      <h2 className="text-base font-semibold">处理记录</h2>
      {task.timeline.map(event => <article key={event.event_id}>
        <time className="text-xs text-gray-500">{formatStepTime(event.at_ms)}</time>
        <p className="whitespace-pre-wrap">{event.summary}</p>
        {event.payload.feedback && <p>{event.payload.feedback}</p>}
        {event.payload.handoff?.instructions && <Markdown text={event.payload.handoff.instructions} />}
      </article>)}
    </section>}
    {task.canOperate && ['completed', 'failed'].includes(task.status) && <ResultFeedback taskId={taskId} {...controls} />}
  </main>
}
