// @vitest-environment jsdom
import React from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import type { EvolveTask } from '../../api/client'
import HardeningTimeline, { hardeningView } from '../HardeningTimeline'

vi.mock('../TaskReferenceMaterials', () => ({ TaskReferenceMaterialsDetail: ({ taskId }: { taskId: string }) =>
  <div>材料 {taskId}</div> }))
vi.mock('../../api/client', () => ({ api: { evolve: { getTaskSkillDiff: vi.fn(async () => ({ files: [] })) } } }))
beforeEach(() => { vi.stubGlobal('React', React) })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

const core = { stepId: 'core', stepType: 'hardening', status: 'running' }
const form = { interactionId: 'form', stepId: 'core', status: 'waiting', attempt: 1,
  question: { format: 'form', title: '确认规则', description: '缺少输入约束', questions: [
    { id: 'a', type: 'short_text', title: '输入', required: true },
    { id: 'b', type: 'short_text', title: '输出', required: true },
  ] } }
function task(value: Record<string, unknown> = {}) {
  return { task_id: 'task', task_type: 'hardening', status: 'running', bot_id: 'bot', user_id: 'owner',
    config: { targetSkill: { name: 'Test', baseline: { versionNo: 3 } }, model: 'model' },
    steps: [core], ...value } as unknown as EvolveTask
}
function timeline(value: EvolveTask) {
  return <HardeningTimeline task={value} canOperate onUpdated={async () => {}} renderResult={() => null} controls={null} versionStatus={<span>稳定版本</span>} />
}

it('keeps answers across polls, separates confirmation from feedback and shows the frozen target', () => {
  const waiting = task({ interactions: [form], steps: [{ ...core, status: 'waiting_context' }] })
  const page = render(timeline(waiting))
  expect(screen.getByText('v3')).toBeTruthy()
  expect(screen.getAllByText('待你确认').at(-1)).toBeTruthy()
  fireEvent.change(screen.getAllByRole('textbox')[0], { target: { value: 'json' } })
  page.rerender(timeline(JSON.parse(JSON.stringify(waiting))))
  expect(screen.getByText('已填写 1/2')).toBeTruthy()
  expect(hardeningView(waiting, false).states[2]).toBe('待确认')
  const resumed = { ...form, status: 'answered' }
  expect(hardeningView(task({ interactions: [resumed] }), true).index).toBe(3)
  const running = task({ interactions: [resumed], steps: [{ ...core, hardeningProgress: { attempt: 1, diagnosis: 'checked' } }] })
  expect(hardeningView(running, true).states).toEqual(['已完成', '已完成', '已完成', '执行中', '未开始'])
  expect(hardeningView(task({ interactions: [{ ...form, question: { kind: 'loop_feedback' } }] }), true).states[3]).toBe('待你确认')
})

it('collapses completed steps, retains manual expansion during polling and opens the active step', () => {
  const waiting = task({ interactions: [form], steps: [{ ...core, status: 'waiting_context' }] })
  const page = render(timeline(waiting))
  const section = (title: string) => screen.getByText(title).closest('section')!
  const visible = (title: string) => !section(title).querySelector<HTMLDivElement>(':scope > div')!.hidden
  expect(screen.getByText('查看任务版本状态').closest('[hidden]')).toBeNull()
  expect(visible('Skill 信息确认')).toBe(false)
  expect(visible('异常问题交互')).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: /Skill 信息确认/ }))
  page.rerender(timeline(JSON.parse(JSON.stringify(waiting))))
  expect(visible('Skill 信息确认')).toBe(true)
  const answered = { ...form, status: 'answered', answer: { answers: { a: { value: 'json' } } } }
  const running = task({ interactions: [answered] })
  page.rerender(timeline(running))
  expect(visible('异常问题交互')).toBe(false)
  expect(visible('Skill 加固执行')).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: /异常问题交互/ }))
  page.rerender(timeline(JSON.parse(JSON.stringify(running))))
  expect(visible('异常问题交互')).toBe(true)
  const next = { ...form, interactionId: 'next', attempt: 2 }
  page.rerender(timeline(task({ interactions: [answered, next], steps: waiting.steps })))
  expect(visible('异常问题交互')).toBe(true)
  page.rerender(timeline(task({ status: 'waiting_acceptance', steps: [{ ...core, status: 'succeeded' }] })))
  expect(visible('Skill 加固执行')).toBe(false)
  expect(visible('新版 Skill 验收')).toBe(true)
})

it('ignores stale execution progress after answering until the new attempt reports', () => {
  const answered = { ...form, status: 'answered', attempt: 1 }
  const attemptView = (attempt: number) => timeline(task({
    interactions: [answered],
    steps: [{ ...core, hardeningProgress: { attempt, phase: 'executing' } }],
  }))
  const page = render(attemptView(0))
  expect(screen.getByText('正在处理已提交的回答。').closest('[hidden]')).toBeNull()
  expect(screen.queryByText('正在加固 Skill。')).toBeNull()
  page.rerender(attemptView(1))
  expect(screen.getByText('正在加固 Skill。').closest('[hidden]')).toBeNull()
})

it('stays in execution when feedback starts a new round without a fresh progress signal', () => {
  const next = { ...core, stepId: 'next', stageLoop: { round: 2, rootStepId: 'core', previousStepId: 'core' } }
  render(timeline(task({ steps: [{ ...core, status: 'succeeded' }, next] })))
  expect(screen.getByText('正在根据反馈继续加固。')).toBeTruthy()
  expect(screen.queryByText(/等待加固运行时/)).toBeNull()
  expect(screen.getByText('正在根据反馈继续加固。').closest('[hidden]')).toBeNull()
})

it('shows reference materials and execution progress without requiring the private summary', () => {
  const value = task({ config: { targetSkill: {}, reference_materials: { files: [] } },
    steps: [{ ...core, hardeningProgress: { attempt: 0, phase: 'executing' } }] })
  render(timeline(value))
  expect(screen.getByText('材料 task').closest('section')?.textContent).toContain('Skill 信息确认')
  expect(hardeningView(value, false).index).toBe(3)
  expect(screen.queryByText('正在处理已提交的回答。')).toBeNull()
})

it('handles preparation, older runners, skipped questions, retry and terminal failures', () => {
  expect(hardeningView(task({ steps: [] }), true).index).toBe(0)
  const page = render(timeline(task()))
  expect(screen.getByText(/等待加固运行时/)).toBeTruthy()
  const active = { ...core, hardeningProgress: { attempt: 0, diagnosis: 'checked' } }
  page.rerender(timeline(task({ steps: [active] })))
  expect(screen.getByText('checked')).toBeTruthy()
  expect(screen.getByText('无需交互')).toBeTruthy()
  for (const status of ['failed', 'canceled']) {
    page.rerender(timeline(task({ status, steps: [active] })))
    expect(screen.queryByText('执行中', { selector: 'h2 span' })).toBeNull()
    expect(screen.getByText(status === 'failed' ? '失败' : '已停止')).toBeTruthy()
  }
  expect(hardeningView(task({ steps: [{ ...active, status: 'failed' }, { ...core, stepId: 'retry' }] }), true).index).toBe(1)
})

it.each(['failed', 'canceled'])('keeps the candidate diff readable without actions when %s', async status => {
  const config = { targetSkill: { name: 'Test', candidate: { artifact: { ref: 'test' } } } }
  render(timeline(task({ status, config, canApplySkill: true, steps: [core, { stepType: 'skill_finalize', status }] })))
  const summary = screen.getByText('查看候选版本差异')
  expect(summary.closest('[hidden]')).toBeNull()
  fireEvent.click(summary)
  expect(await screen.findByText('候选内容与任务开始时一致。')).toBeTruthy()
  expect(screen.queryByText('接受并应用')).toBeNull()
  expect(screen.queryByText('拒绝')).toBeNull()
  expect(screen.queryByText(/待生成候选版本/)).toBeNull()
})

it('keeps acceptance distinct from generation and explains draft replacement', async () => {
  const config = { lifecycleStage: 'draft', targetSkill: { name: 'Test', candidate: { artifact: { ref: 'test' } } } }
  const page = render(timeline(task({ status: 'waiting_acceptance', config, canApplySkill: true })))
  expect(await screen.findByText(/替换源 Bot 当前的草稿态/)).toBeTruthy()
  expect(screen.getByText('接受并应用').closest('[hidden]')).toBeNull()
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  fireEvent.click(screen.getByText('接受并应用'))
  expect(confirm).toHaveBeenCalledWith('确认用新版 Skill 替换源 Bot 当前的草稿态 Skill 版本？')
  confirm.mockRestore()
  fireEvent.click(screen.getByText('查看任务版本状态'))
  expect(screen.getByText('稳定版本').closest('details')?.open).toBe(true)
  page.rerender(timeline(task({ status: 'completed', config: { ...config, skillDecision: { decision: 'reject' } } })))
  expect(screen.getByText(/已拒绝/).closest('[hidden]')).toBeNull()
  expect(screen.queryByText('接受并应用')).toBeNull()
})
