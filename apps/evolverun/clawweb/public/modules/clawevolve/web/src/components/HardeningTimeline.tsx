import { useEffect, useId, useState, type ReactNode } from 'react'
import type { EvolveStep, EvolveTask } from '../api/client'
import { TaskReferenceMaterialsDetail } from './TaskReferenceMaterials'
import { CandidateDecision, StepInteractions } from './SkillTaskRuntimePanel'
import { hardeningSteps } from './hardening-steps'

const legend = [
  ['执行中', 'bg-blue-500'], ['待你确认', 'bg-amber-500'], ['已完成', 'bg-emerald-600'], ['未开始', 'bg-slate-300'],
]
const styles = {
  未开始: 'border-gray-200 bg-gray-50 text-gray-500',
  执行中: 'border-blue-200 bg-blue-50 text-blue-700',
  已完成: 'border-emerald-200 bg-emerald-50 text-emerald-700',
  无需交互: 'border-gray-200 bg-gray-50 text-gray-500',
  待你确认: 'border-amber-200 bg-amber-50 text-amber-800',
  待确认: 'border-amber-200 bg-amber-50 text-amber-800',
  已停止: 'border-gray-200 bg-gray-50 text-gray-600',
  失败: 'border-red-200 bg-red-50 text-red-700',
}
type State = keyof typeof styles

export function hardeningView(task: EvolveTask, canOperate: boolean) {
  const steps = task.steps ?? []
  const current = steps.at(-1)
  const core = steps.filter(step => step.stepType === 'hardening').at(-1)
  const interactions = task.interactions ?? []
  const questions = interactions.filter(item => !('kind' in item.question))
  const waiting = interactions.find(item => item.stepId === current?.stepId && item.status === 'waiting')
  const answered = questions.filter(item => item.stepId === core?.stepId && item.status === 'answered').at(-1)
  const progress = core?.hardeningProgress?.attempt === (answered?.attempt ?? 0) ? core.hardeningProgress : undefined
  const diagnosis = progress?.diagnosis
  const awaiting = task.status === 'waiting_acceptance'
  const complete = task.status === 'completed'
  const failed = task.status === 'failed' || current?.status === 'failed'
  const stopped = task.status === 'canceled' || current?.status === 'canceled'
  const feedback = waiting && 'kind' in waiting.question
  // A resumed form reuses a step. Feedback creates a new step in the same loop.
  const continuing = Boolean(answered) || (core?.stageLoop?.round ?? 1) > 1
  const executing = continuing || progress?.phase === 'executing' || diagnosis || feedback || core?.status === 'succeeded' || current?.stepType === 'skill_finalize'
  const index = awaiting || complete ? 4
    : waiting && !feedback ? 2
    : executing ? 3
    : core || current?.stepType === 'stage_extension' ? 1 : 0
  const active: State = failed ? '失败' : stopped ? '已停止' : complete ? '已完成'
    : awaiting || waiting ? (canOperate ? '待你确认' : '待确认') : '执行中'
  const states = hardeningSteps.map((_, i): State => i === index ? active : i > index ? '未开始'
    : i === 2 && !questions.length ? '无需交互' : '已完成')
  return { states, index, progress, diagnosis, current, core, questions }
}

function StepSection({ position, state, outcome, hasCandidate, children }: {
  position: number
  state: State
  outcome?: string
  hasCandidate: boolean
  children: ReactNode
}) {
  const { title, description } = hardeningSteps[position]
  const id = useId()
  const [expanded, setExpanded] = useState(false)
  const done = state === '已完成'
  useEffect(() => {
    if (!done) setExpanded(false)
  }, [done])
  const pending = state === '未开始'
  const skipped = state === '无需交互'
  const active = !done && !pending && !skipped
  const heading = <>
    <span className="text-[15px] font-semibold">{title}</span>
    <span className="ml-auto flex shrink-0 items-center gap-2">
      <span className={'rounded px-2 py-1 text-[11px] font-medium ' + styles[state]}>{state}</span>
      {done && <svg aria-hidden className={'h-4 w-4 text-slate-500 ' + (expanded ? 'rotate-180' : '')} viewBox="0 0 16 16" fill="none">
        <path d="m3 6 5 5 5-5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>}
    </span>
  </>
  return <li className="relative flex gap-2 pb-[22px] last:pb-0 sm:gap-[18px]">
    {position < hardeningSteps.length - 1 && <span aria-hidden className="absolute bottom-0 left-[18px] top-11 border-l border-[#dce4ef]" />}
    <span aria-hidden className={'z-10 mt-2 flex h-[37px] w-[37px] shrink-0 items-center justify-center rounded-full border text-xs font-medium ' + styles[state]}>
      {state === '执行中' ? <span className="h-5 w-5 animate-spin rounded-full border-2 border-blue-200 border-t-blue-500 motion-reduce:animate-none" />
        : done ? '✓' : String(position + 1).padStart(2, '0')}
    </span>
    <section className={'min-w-0 flex-1 rounded-xl border px-3 py-[18px] sm:px-5 ' + (pending || skipped
      ? 'border-slate-200 bg-slate-50 text-slate-500'
      : 'bg-white text-slate-700 ' + (state === '执行中' ? 'border-blue-300' : state.startsWith('待') ? 'border-amber-300' : 'border-slate-200'))}>
      <h2>{done
        ? <button type="button" aria-expanded={expanded} aria-controls={id} onClick={() => setExpanded(value => !value)}
            className="flex w-full items-center gap-2 text-left hover:text-emerald-700">{heading}</button>
        : <span className="flex items-center gap-2">{heading}</span>}</h2>
      <p className="mt-1 text-xs leading-5 text-slate-500">{outcome || description}</p>
      {pending && !hasCandidate && <p className="mt-4 rounded-lg bg-slate-100/70 px-3 py-2.5 text-xs text-slate-500">
        {position === 4 ? '未开始 · 待生成候选版本后查看差异并验收。' : '未开始 · 等待前序步骤和任务调度。'}
      </p>}
      <div id={id} hidden={!active && !expanded && !(pending && hasCandidate)} className="mt-4 space-y-3 text-sm leading-6 text-slate-700 empty:hidden">
        {children}
      </div>
    </section>
  </li>
}

export default function HardeningTimeline({ task, canOperate, onUpdated, renderResult, controls, versionStatus }: {
  task: EvolveTask
  canOperate: boolean
  onUpdated: () => Promise<void>
  renderResult: (step: EvolveStep) => ReactNode
  controls: ReactNode
  versionStatus?: ReactNode
}) {
  const { states, index, progress, diagnosis, current, core, questions } = hardeningView(task, canOperate)
  const target = task.config.targetSkill as {
    name?: string; ownerUserId?: string; baseline?: { versionNo?: number; sha256?: string }
    candidate?: { artifact?: unknown }
  }
  const decision = task.config.skillDecision as { decision?: string; version?: string } | undefined
  const outcome = decision?.decision === 'accept' ? '已应用新版 Skill' + (decision.version ? ' ' + decision.version : '') + '。'
    : decision?.decision === 'reject' ? '已拒绝，原 Skill 保持不变。' : undefined
  const baseline = target.baseline
  const fields = [
    ['目标 Skill', target.name], ['基线版本', baseline?.versionNo != null ? 'v' + baseline.versionNo : baseline?.sha256],
    ['所属 Bot', task.bot_id], ['Owner ID', target.ownerUserId || task.user_id], ['执行模型', task.config.model],
  ]
  const steps = task.steps ?? []
  const form = questions.filter(item => item.stepId === core?.stepId).at(-1)?.question
  const summary = diagnosis || (form && 'description' in form && form.description)
  const bodies = [
    <><dl className="grid gap-3 rounded-lg bg-[#f7f9fb] p-3.5 text-xs sm:grid-cols-2">{fields.map(([label, value]) =>
      <div key={String(label)}><dt className="text-[11px] text-slate-500">{String(label)}</dt>
        <dd className="mt-1 break-all">{String(value || '—')}</dd></div>)}</dl>
      {Boolean(task.config.reference_materials) && <TaskReferenceMaterialsDetail key={task.task_id} taskId={task.task_id} />}
    </>,
    summary ? <p className="whitespace-pre-wrap break-words">{summary}</p>
      : index === 1 && states[1] === '执行中' ? (progress ? '正在检查 Skill 内容与执行边界。' : '等待加固运行时上报诊断进度。')
      : index > 1 ? (questions.length ? '诊断依据见下方交互记录。' : '暂无可展示的诊断摘要。') : null,
    steps.map(step => <StepInteractions key={step.stepId} task={task} stepId={step.stepId}
      section="questions" canOperate={canOperate} onUpdated={onUpdated} />),
    <>
      {index === 3 && states[3] === '执行中' && current?.stepType === 'hardening' &&
        <p>{diagnosis || progress?.phase === 'executing' ? '正在加固 Skill。'
          : (current.stageLoop?.round ?? 1) > 1 ? '正在根据反馈继续加固。' : '正在处理已提交的回答。'}</p>}
      {current?.stepType === 'skill_finalize' && states[3] === '执行中' && <p>正在生成候选版本。</p>}
      {steps.filter(step => ['hardening', 'stage_extension'].includes(step.stepType)).map(step =>
        <StepInteractions key={step.stepId} task={task} stepId={step.stepId} section="feedback"
          result={renderResult(step)} canOperate={canOperate} onUpdated={onUpdated} />)}
    </>,
    <>
      {Boolean(target.candidate?.artifact) && <CandidateDecision task={task} canOperate={canOperate} onUpdated={onUpdated} />}
    </>,
  ]
  const completed = states.filter(state => state === '已完成' || state === '无需交互').length
  return <div className="mt-7 text-slate-700">
    <div className="flex items-center justify-between gap-3">
      <div>
        <p className="text-[10px] tracking-[0.18em] text-slate-500">HARDENING PROCESS</p>
        <h2 className="mt-0.5 text-xl font-semibold text-slate-800">技能加固流程</h2>
        <p className="mt-0.5 text-xs text-slate-500">从信息确认到新版验收，逐步查看进展与处理结果。</p>
      </div>
      <p className="shrink-0 text-[11px] text-slate-500"><strong className="mr-1 text-[28px] font-semibold text-[#168b78]">{completed}</strong> / {states.length} 步完成</p>
    </div>
    <div aria-hidden className="mt-5 flex flex-wrap gap-4 text-[11px] text-slate-500">
      {legend.map(([label, color]) => <span key={label} className="flex items-center gap-1.5">
        <span className={'h-1.5 w-1.5 rounded-full ' + color} />{label}</span>)}
    </div>
    <p className="mb-1 mt-1 text-[11px] text-slate-500">状态以实际执行记录为准。无需交互的步骤计入完成进度，已完成的步骤可展开查看。</p>
    <ol aria-label="Skill 加固流程">
      {hardeningSteps.map(({ title }, i) => <StepSection
        key={task.task_id + title} hasCandidate={i === 4 && Boolean(target.candidate?.artifact)}
        outcome={i === 4 ? outcome : undefined} position={i} state={states[i]}>
        {bodies[i]}
        {index === i && <>
          {(current?.error?.message || task.error_message) && <p role="alert" className="break-words text-red-700">{current?.error?.message || task.error_message}</p>}
          {controls}
        </>}
      </StepSection>)}
    </ol>
    {versionStatus && <details className="mt-4 sm:ml-[55px]">
      <summary className="cursor-pointer text-sm font-medium text-blue-700">查看任务版本状态</summary>
      {versionStatus}
    </details>}
  </div>
}
