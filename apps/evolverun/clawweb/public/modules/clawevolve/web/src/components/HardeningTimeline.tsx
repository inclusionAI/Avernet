import type { ReactNode } from 'react'
import type { EvolveStep, EvolveTask } from '../api/client'
import { TaskReferenceMaterialsDetail } from './TaskReferenceMaterials'
import { CandidateDecision, StepInteractions } from './SkillTaskRuntimePanel'

const titles = ['Skill 信息确认', 'Skill 诊断', '异常问题交互', 'Skill 加固执行', '新版 Skill 验收']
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
  const states = titles.map((_, i): State => i === index ? active : i > index ? '未开始'
    : i === 2 && !questions.length ? '无需交互' : '已完成')
  return { states, index, diagnosis, current, core, questions }
}

export default function HardeningTimeline({ task, canOperate, onUpdated, renderResult, controls, versionStatus }: {
  task: EvolveTask
  canOperate: boolean
  onUpdated: () => Promise<void>
  renderResult: (step: EvolveStep) => ReactNode
  controls: ReactNode
  versionStatus?: ReactNode
}) {
  const { states, index, diagnosis, current, core, questions } = hardeningView(task, canOperate)
  const target = task.config.targetSkill as {
    name?: string; ownerUserId?: string; baseline?: { versionNo?: number; sha256?: string }
    candidate?: { artifact?: unknown }
  }
  const decision = task.config.skillDecision as { decision?: string; version?: string } | undefined
  const baseline = target.baseline
  const fields = [
    ['Skill', target.name], ['基线版本', baseline?.versionNo != null ? 'v' + baseline.versionNo : baseline?.sha256],
    ['所属 Bot', task.bot_id], ['Owner ID', target.ownerUserId || task.user_id], ['执行模型', task.config.model],
  ]
  const steps = task.steps ?? []
  const form = questions.filter(item => item.stepId === core?.stepId).at(-1)?.question
  const summary = diagnosis || (form && 'description' in form && form.description)
  const bodies = [
    <><dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">{fields.map(([label, value]) =>
      <div key={String(label)}><dt className="text-xs text-gray-500">{String(label)}</dt>
        <dd className="mt-1 break-all">{String(value || '—')}</dd></div>)}</dl>
      {Boolean(task.config.reference_materials) && <TaskReferenceMaterialsDetail key={task.task_id} taskId={task.task_id} />}
    </>,
    summary ? <p className="whitespace-pre-wrap break-words">{summary}</p>
      : index === 1 && states[1] === '执行中' ? (core?.hardeningProgress ? '正在检查 Skill 内容与执行边界。' : '等待加固运行时上报诊断进度。')
      : index > 1 ? (questions.length ? '诊断依据见下方交互记录。' : '暂无可展示的诊断摘要。') : null,
    steps.map(step => <StepInteractions key={step.stepId} task={task} stepId={step.stepId}
      section="questions" canOperate={canOperate} onUpdated={onUpdated} />),
    <>
      {index === 3 && states[3] === '执行中' && current?.stepType === 'hardening' && !diagnosis && core?.hardeningProgress?.phase !== 'executing' &&
        <p>{(core?.stageLoop?.round ?? 1) > 1 ? '正在根据反馈继续加固。' : '正在处理已提交的回答。'}</p>}
      {current?.stepType === 'skill_finalize' && states[3] === '执行中' && <p>正在生成候选版本。</p>}
      {steps.filter(step => ['hardening', 'stage_extension'].includes(step.stepType)).map(step =>
        <StepInteractions key={step.stepId} task={task} stepId={step.stepId} section="feedback"
          result={renderResult(step)} canOperate={canOperate} onUpdated={onUpdated} />)}
    </>,
    <>
      {decision?.decision === 'accept' && <p>已应用新版 Skill{decision.version ? ' ' + decision.version : ''}。</p>}
      {decision?.decision === 'reject' && <p>已拒绝，原 Skill 保持不变。</p>}
      {Boolean(target.candidate?.artifact) && <CandidateDecision task={task} canOperate={canOperate} onUpdated={onUpdated} />}
      {versionStatus && <details>
        <summary className="cursor-pointer text-sm font-medium text-blue-700">查看任务版本状态</summary>
        {versionStatus}
      </details>}
    </>,
  ]
  return <ol aria-label="Skill 加固流程" className="mx-auto mt-6 max-w-5xl">
    {titles.map((title, i) => {
      const state = states[i]
      return <li key={title} className="relative flex gap-3 pb-5 last:pb-0">
        {i < 4 && <span aria-hidden className="absolute bottom-0 left-4 top-8 border-l border-gray-200" />}
        <span aria-hidden className={'z-10 flex h-8 w-8 shrink-0 items-center justify-center rounded-full border text-sm ' + styles[state]}>
          {state === '执行中' ? <span className="h-4 w-4 animate-spin rounded-full border-2 border-current border-t-transparent motion-reduce:animate-none" /> : state === '已完成' ? '✓' : i + 1}
        </span>
        <section className={'min-w-0 flex-1 rounded-2xl border p-5 ' + (state === '未开始' ? styles[state] : 'border-gray-200 bg-white shadow-sm')}>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="text-base font-semibold">{title}</h2>
            <span className={'rounded-full border px-3 py-1 text-xs ' + styles[state]}>{state}</span>
          </div>
          <div className="mt-3 space-y-3 text-sm leading-6 text-gray-700 empty:hidden">
            {bodies[i]}
            {index === i && <>
              {(current?.error?.message || task.error_message) && <p role="alert" className="break-words text-red-700">{current?.error?.message || task.error_message}</p>}
              {controls}
            </>}
          </div>
        </section>
      </li>
    })}
  </ol>
}
