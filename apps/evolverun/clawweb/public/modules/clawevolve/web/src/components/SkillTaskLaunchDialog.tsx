import { useEffect, useId, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type EvolveSkillAsset, type EvolveSkillTaskDefaults } from '../api/client'
import { TaskReferenceMaterialsField } from './TaskReferenceMaterials'
import { useTaskReferenceMaterials } from '../hooks/useTaskReferenceMaterials'
import { createRequestId } from '../utils/request-id'
import { useEvolveModelConfig } from '../hooks/useEvolveModelConfig'
import { hardeningSteps } from './hardening-steps'

function HardeningGuide() {
  return <section className="mt-4 rounded-xl border border-[#d9ebe5] bg-[#f7fbf9] p-[18px] text-[#26354d]">
    <div className="flex flex-wrap items-center justify-between gap-1">
      <h3 className="text-[13px] font-semibold">执行说明</h3>
      <span className="flex items-center gap-1.5 text-[11px] text-[#5a796e]">
        <svg aria-hidden width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeLinecap="round">
          <circle cx="8" cy="8" r="6.5" /><path d="M8 4v4l3 2" />
        </svg>
        整体预估耗时 <strong className="text-xs text-[#00856d]">1 小时</strong>
      </span>
    </div>
    <p className="text-[11px] leading-[18px] text-[#637b72]">预估仅供安排时间，实际耗时受技能复杂度、执行情况及人工确认影响。</p>
    <ol aria-label="加固操作指引">
      {hardeningSteps.map(({ title, hint }, i) => <li key={title} className="relative flex gap-3 pb-4 last:pb-0">
        {i < hardeningSteps.length - 1 && <span aria-hidden className="absolute bottom-0.5 left-3 top-[27px] border-l border-[#d6e8e1]" />}
        <span aria-hidden className="flex h-[25px] w-[25px] shrink-0 items-center justify-center rounded-full border border-[#cde9df] bg-[#eaf5f0] text-xs font-medium text-[#00856d]">{i + 1}</span>
        <div><p className="text-xs font-semibold leading-[25px]">{title}</p>
          <p className="text-[11px] leading-[19px] text-[#637b72]">{hint}</p></div>
      </li>)}
    </ol>
    <p className="border-t border-[#e2eee9] pt-2.5 text-[11px] leading-[17px] text-[#637b72]">以上为加固操作指引。快捷提交仅运行加固阶段，诊断与异常交互按实际需要进行。</p>
    <p className="border-t border-[#e2eee9] pt-2.5 text-[11px] leading-[17px] text-[#637b72]">本次不会清理历史会话或重启 Gateway。</p>
  </section>
}

function HardeningModel({ value, onChange, busy }: { value: string; onChange: (value: string) => void; busy: boolean }) {
  const { models } = useEvolveModelConfig()
  return <div className="mt-4">
    <label className="block text-xs font-semibold leading-5">执行模型
      <select aria-label="执行模型" className="mt-1.5 block h-[41px] w-full rounded-lg border border-[#dbe3ef] bg-white px-3 text-sm font-normal"
        value={value} disabled={busy} onChange={event => onChange(event.target.value)}>
        {[...new Set([defaultModel, ...models])].map(model => <option key={model} value={model}>{model === defaultModel ? model + ' · 平台默认' : model}</option>)}
      </select>
    </label>
    <p className="mt-1.5 text-[11px] leading-[18px] text-slate-500">可在此选择执行模型，也可在高级表单修改。自定义模型需已由平台配置支持。</p>
  </div>
}

export type SkillTaskAction = 'diagnose' | 'hardening' | 'optimize'
const actionName = { diagnose: '诊断', hardening: '加固', optimize: '优化' } as const
const defaultModel = 'GLM-5.2'

function dateValue(offsetDays = 0): string {
  const date = new Date()
  date.setDate(date.getDate() + offsetDays)
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}

export default function SkillTaskLaunchDialog({ asset, action, returnTo, onClose }: {
  asset: EvolveSkillAsset
  action: SkillTaskAction
  returnTo?: string
  onClose: () => void
}) {
  const navigate = useNavigate()
  const titleId = useId()
  const panel = useRef<HTMLDivElement>(null)
  const submitting = useRef(false)
  const [requestId] = useState(() => createRequestId('skill-task'))
  const [dates] = useState(() => ({ startDate: dateValue(-3), endDate: dateValue() }))
  const [defaults, setDefaults] = useState<EvolveSkillTaskDefaults | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [busy, setBusy] = useState(false)
  const [model, setModel] = useState(defaultModel)
  const materialsEnabled = action === 'optimize'
  const referenceMaterials = useTaskReferenceMaterials(materialsEnabled)

  useEffect(() => {
    let active = true
    setLoading(true)
    setDefaults(null)
    setError('')
    void api.evolve.getSkillTaskDefaults(asset.assetId).then((result) => {
      if (!active) return
      if (result.assetId !== asset.assetId || !result.botId || !result.userId) {
        throw new Error('任务默认配置与当前 Skill 不匹配，请刷新重试')
      }
      setDefaults(result)
    }).catch((reason) => {
      if (active) setError(reason instanceof Error ? reason.message : '任务默认配置加载失败')
    }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [asset.assetId, attempt])

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    panel.current?.focus()
    return () => { previous?.focus() }
  }, [])

  const preset = defaults?.[action]
  const unavailableReason = preset?.unavailableReason ?? ''
  const canLaunch = Boolean(defaults && preset?.goal.trim() && !unavailableReason && !loading && !busy && !referenceMaterials.blocked)

  const confirm = async () => {
    if (!canLaunch || !defaults || !preset || submitting.current) return
    submitting.current = true
    setBusy(true)
    setError('')
    try {
      const common = {
        taskName: `${actionName[action]} · ${asset.name}`.slice(0, 128),
        userId: defaults.userId,
        botId: defaults.botId,
        ...(defaults.botEnv ? { botEnv: defaults.botEnv } : {}),
        targetSkillAssetId: asset.assetId,
        goal: preset.goal,
        diagnoseIntent: preset.goal,
        judgeBackend: 'subagent' as const,
        model: defaultModel,
        maxSessions: 10,
        sessionSource: 'local' as const,
        ...dates,
        runtimeMaintenance: false,
        ...(referenceMaterials.uploadId ? { referenceMaterialsUploadId: referenceMaterials.uploadId } : {}),
      }
      const result = await api.evolve.createTask(action === 'diagnose'
        ? { ...common, taskType: 'diagnose', stageSelection: { diagnose: true, hardening: false, plan: true, optimize: false },
            ...(preset.stageExtensions ? { stageExtensions: preset.stageExtensions } : {}) }
        : action === 'hardening'
          ? { taskName: common.taskName, userId: defaults.userId, botId: defaults.botId,
              ...(defaults.botEnv ? { botEnv: defaults.botEnv } : {}),
              targetSkillAssetId: asset.assetId, goal: preset.goal, model, runtimeMaintenance: false,
              stageSelection: { diagnose: false, hardening: true, plan: false, optimize: false },
              ...(preset.stageExtensions ? { stageExtensions: preset.stageExtensions } : {}),
              taskType: 'hardening' }
        : { ...common, taskType: 'full', inputMode: 'diagnose_goal', maxRounds: 3,
            stageSelection: { diagnose: true, hardening: false, plan: true, optimize: true },
            ...(preset.stageExtensions ? { stageExtensions: preset.stageExtensions } : {}) }, requestId)
      onClose()
      const query = returnTo ? `?${new URLSearchParams({ returnTo })}` : ''
      navigate(`/evolve/runs/${encodeURIComponent(result.task_id)}${query}`)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '任务启动失败')
    } finally {
      submitting.current = false
      setBusy(false)
    }
  }

  const advanced = () => {
    if (!defaults || busy) return
    const query = new URLSearchParams({ target: 'skill',
      type: action === 'diagnose' ? 'diagnose' : action === 'hardening' ? 'hardening' : 'full', assetId: asset.assetId,
      skillAction: action })
    if (action === 'hardening' && model !== defaultModel) query.set('hardeningModel', model)
    if (returnTo) query.set('returnTo', returnTo)
    onClose()
    navigate(`/evolve/new?${query}`)
  }

  const hardening = action === 'hardening'
  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-gray-950/30 p-4" onClick={() => { if (!busy) onClose() }}>
    <div ref={panel} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}
      className={hardening
        ? 'max-h-[calc(100dvh-2rem)] w-full max-w-[660px] overflow-auto rounded-xl bg-white px-4 py-5 text-[#24324a] shadow-xl outline-none sm:p-7'
        : 'max-h-[90vh] w-full max-w-xl overflow-auto rounded-2xl bg-white p-6 shadow-xl outline-none'}
      onClick={(event) => event.stopPropagation()} onKeyDown={(event) => {
        if (event.key === 'Escape' && !busy) { event.stopPropagation(); onClose() }
        if (event.key !== 'Tab') return
        const buttons = panel.current?.querySelectorAll<HTMLElement>('button:not(:disabled),select:not(:disabled)')
        const first = buttons?.[0]
        const last = buttons?.[buttons.length - 1]
        if (!first || !last) { event.preventDefault(); return }
        if (event.shiftKey && (document.activeElement === first || document.activeElement === panel.current)) { event.preventDefault(); last.focus() }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
      }}>
      {hardening ? <>
        <div className="flex items-center gap-3 border-b border-slate-100 pb-[18px]">
          <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border border-[#d1ece5] bg-[#e9f5f1] text-[#00856d]">
            <svg aria-hidden width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
              <path d="M12 2 3 6v5c0 5 4 9 9 11 5-2 9-6 9-11V6z" /><path d="m8 12 3 3 5-6" />
            </svg>
          </span>
          <div><h2 id={titleId} className="text-xl font-semibold">确认加固 Skill</h2>
            <p className="text-xs leading-5 text-slate-500">确认执行配置，生成可审阅的技能新版本</p></div>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-[15px] font-semibold leading-6">
          <span className="break-all">{asset.name}</span>
          {asset.currentVersion && <span className="rounded bg-slate-100 px-2 text-[10px] font-normal leading-5 text-slate-500">目录快照 {asset.currentVersion}</span>}
        </div>
      </> : <>
        <h2 id={titleId} className="text-xl font-semibold text-gray-950">确认{actionName[action]} Skill</h2>
        <p className="mt-3 text-sm font-medium text-gray-800">{asset.name}</p>
      </>}
      {loading && <p role="status" className="mt-4 text-sm text-gray-500">正在加载任务默认配置…</p>}
      {defaults && <>
        {hardening ? <>
          <dl className="grid grid-cols-2 gap-3 rounded-[10px] border border-slate-100 bg-[#f7f9fb] p-4 text-[11px] text-slate-500">
            <div><dt>所属 Bot：</dt><dd className="mt-1.5 break-all font-mono text-xs text-slate-800">{defaults.botId}</dd></div>
            <div><dt>Owner ID：</dt><dd className="mt-1.5 break-all font-mono text-xs text-slate-800">{defaults.userId}</dd></div>
          </dl>
          <HardeningModel value={model} onChange={setModel} busy={busy} />
          <HardeningGuide />
        </> : <>
          <dl className="mt-4 space-y-2 text-sm text-gray-600">
            <div><dt className="inline">所属 Bot：</dt><dd className="inline font-mono">{defaults.botId}</dd></div>
            <div><dt className="inline">Owner ID：</dt><dd className="inline font-mono">{defaults.userId}</dd></div>
            <div><dt className="inline">执行模型：</dt><dd className="inline">{defaultModel}（平台默认，可在高级表单修改）</dd></div>
          </dl>
          <div className="mt-4 rounded-xl border border-gray-200 bg-gray-50/70 p-4">
            <p className="text-xs font-semibold text-gray-600">{actionName[action]}目标</p>
            <p className="mt-1 whitespace-pre-wrap text-sm leading-6 text-gray-800">{preset?.goal}</p>
          </div>
          <div className="mt-3 rounded-xl border border-blue-100 bg-blue-50/60 p-4">
            <p className="text-xs font-semibold text-blue-800">执行说明</p>
            <p className="mt-1 text-xs leading-5 text-blue-700">{preset?.launchDescription || (action === 'optimize'
              ? '运行完整诊断、规划和优化流程，最多优化 3 轮。'
                : '诊断当前登记的 Skill，并生成后续规划，不启动优化轮次。')}</p>
            <p className="mt-2 border-t border-blue-100 pt-2 text-xs leading-5 text-blue-600">本次不会清理历史会话或重启 Gateway。</p>
          </div>
        </>}
        {unavailableReason && <p role="alert" className="mt-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-800">不可启动{actionName[action]}：{unavailableReason}</p>}
        {materialsEnabled && <div className="mt-3"><TaskReferenceMaterialsField state={referenceMaterials} disabled={busy} /></div>}
        {!preset?.goal.trim() && <p role="alert" className="mt-3 text-sm text-red-700">任务默认目标为空，暂不可启动。</p>}
      </>}
      {error && <div role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}
        {!defaults && <button type="button" className="ml-2 underline" onClick={() => setAttempt((value) => value + 1)}>重试</button>}
      </div>}
      <div className="mt-6 flex flex-wrap justify-end gap-2">
        <button type="button" disabled={!defaults || busy || referenceMaterials.files.length > 0} title={referenceMaterials.files.length ? '请先移除材料再切换到高级表单，或在当前窗口完成任务创建' : undefined} onClick={advanced} className={'mr-auto text-sm disabled:opacity-40 ' + (hardening ? 'text-indigo-500' : 'text-blue-600')}>自定义 / 高级</button>
        <button type="button" disabled={busy} onClick={onClose} className="rounded-lg border border-gray-200 px-4 py-2 text-sm disabled:opacity-40">取消</button>
        <button type="button" disabled={!canLaunch} title={unavailableReason || undefined} onClick={() => void confirm()} className={'rounded-lg px-4 py-2 text-sm font-medium text-white disabled:opacity-40 ' + (hardening ? 'bg-[#6366df] hover:bg-indigo-600' : 'bg-blue-600')}>{busy ? '正在启动…' : `确认${actionName[action]}`}</button>
      </div>
    </div>
  </div>
}
