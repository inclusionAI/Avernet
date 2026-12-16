// @vitest-environment jsdom
import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fetchJson, type EvolveTask } from '../api/client'
import RuntimeRepair from '../pages/RuntimeRepair'
import { TaskList } from '../pages/evolve/TaskList'
import { statusView, taskDetailPath } from '../pages/evolve/helpers'
import { taskDisplayType } from '../features/evolve/task-presentation'

const listTasks = vi.hoisted(() => vi.fn())
vi.mock('../api/client', () => ({ fetchJson: vi.fn(), api: { evolve: { listTasks } } }))
vi.mock('../features/evolve/admin-scope', () => ({ useEvolveAdminScope: () => ({ enabled: false }) }))
const taskId = 'RR-' + 'a'.repeat(48)
const path = '/api/insight/v1/repairs/' + taskId
const plan = {
  digest: 'plan-1', approvedAt: null, summary: '恢复配置', scope: '测试 Bot', basis: '查到异常', verification: '复查',
  actions: [{ actionId: '1', summary: '更新配置', risk: '短暂不可用', rollback: '还原', verification: '再次检查' }],
  owner_cooperation: [{ request: '先保存文件', basis: '避免丢失' }],
}
const task = {
  taskId, status: 'waiting_owner', phase: 'plan', canOperate: true, plan,
  request: { description: '任务没有完成', event_id: 'event', target: { entity_id: 'owner', bot_id: 'bot', env: 'pre' } },
  evidence: [{ evidence_id: 'ev', tool_call_id: 'tool', location: 'location', excerpt: '检查结果', source: '日志' }],
  timeline: [],
}
function show(data: object, result: unknown = null) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.mocked(fetchJson).mockImplementation(async (url, init) => {
    if (init?.method === 'POST') return { ok: true }
    return url === path ? data : { result }
  })
  render(<MemoryRouter><QueryClientProvider client={client}><RuntimeRepair taskId={taskId} /></QueryClientProvider></MemoryRouter>)
}

beforeEach(() => { vi.stubGlobal('React', React) })
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.resetAllMocks() })

it('opens only the dedicated repair detail with translated waiting states', () => {
  const row = { task_type: 'runtime_repair', task_id: taskId, config: {} } as EvolveTask
  expect(taskDisplayType(row).label).toEqual('任务修复')
  expect(taskDetailPath(row)).toEqual('/evolve/repair-runs/' + taskId)
  expect(statusView('waiting_owner')).toEqual({ type: 'waiting', text: '等待用户处理' })
  expect(statusView('waiting_effect')).toEqual({ type: 'waiting', text: '等待验证' })
})

it('binds cooperation and approval to the visible plan digest', async () => {
  show(task)
  const approve = await screen.findByRole('button', { name: '确认完整方案' }) as HTMLButtonElement
  expect(approve.disabled).toBe(true)
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(approve)
  await waitFor(() => expect(fetchJson).toHaveBeenCalledWith(path + '/decision', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ plan_digest: 'plan-1', approved: true, cooperation_done: true, feedback: '' }),
  })))
})

it('returns plans with feedback for revision instead of rejecting silently', async () => {
  show(task)
  await screen.findByRole('button', { name: '拒绝方案' })
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '请补充回退步骤' } })
  fireEvent.click(screen.getByRole('button', { name: '退回并修改方案' }))
  await waitFor(() => expect(fetchJson).toHaveBeenCalledWith(path + '/decision', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ plan_digest: 'plan-1', approved: false, cooperation_done: false, feedback: '请补充回退步骤' }),
  })))
})

it('resumes permission requests without approving any plan', async () => {
  show({ ...task, ownerRequest: { requestId: 'p1', status: 'pending', summary: '缺权限', instructions: '补权限' } })
  fireEvent.click(await screen.findByRole('button', { name: '已处理，继续任务' }))
  expect(screen.queryByRole('button', { name: '确认完整方案' })).toBeNull()
  await waitFor(() => expect(fetchJson).toHaveBeenCalledWith(path + '/owner-requests/p1/confirm', expect.objectContaining({ method: 'POST' })))
})

it('shows goal evidence without mutation controls for a read-only viewer', async () => {
  show({ ...task, canOperate: false, status: 'completed', judgment: {
    summary: '环境正常', goals: { runtime: { effect: 'recovered', evidence_ids: ['ev'] } },
  } })
  await screen.findByText('任务没有完成')
  expect(screen.getByText('环境修复')).toBeTruthy()
  expect(screen.queryByRole('textbox')).toBeNull()
  expect(screen.queryByText(/V2|自愈/)).toBeNull()
  expect(screen.queryByText(/查看调用记录|任务标识|任务 ID|事件 ID|^会话 /)).toBeNull()
  expect(fetchJson).toHaveBeenCalledTimes(1)
})

it('posts repair feedback against the displayed result', async () => {
  show({ ...task, status: 'failed', final_summary: '等待配合' })
  fireEvent.change(await screen.findByRole('textbox'), { target: { value: '仍然异常' } })
  expect((screen.getByRole('button', { name: '保存反馈' }) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.change(screen.getByRole('combobox'), { target: { value: 'no' } })
  fireEvent.click(screen.getByRole('button', { name: '保存反馈' }))
  await waitFor(() => expect(fetchJson).toHaveBeenCalledWith(path + '/annotations', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ layer: 'effect', correct: false, reason: '仍然异常', evidence_ids: [] }),
  })))
})

it('drops approval confirmation when a newer plan replaces the one being reviewed', async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.mocked(fetchJson).mockResolvedValueOnce(task)
  render(<MemoryRouter><QueryClientProvider client={client}><RuntimeRepair taskId={taskId} /></QueryClientProvider></MemoryRouter>)
  fireEvent.click(await screen.findByRole('checkbox'))
  vi.mocked(fetchJson).mockResolvedValueOnce({ ...task, plan: { ...plan, digest: 'p2', summary: '更新后的方案' } })
  await client.invalidateQueries({ queryKey: ['runtime-repair', taskId] })
  await screen.findByText('更新后的方案')
  expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(false)
  expect((screen.getByRole('button', { name: '确认完整方案' }) as HTMLButtonElement).disabled).toBe(true)
})

it('keeps older list responses out of the repair tab and labels completed handoffs accurately', async () => {
  let resolveFirst!: (data: unknown) => void
  listTasks.mockImplementationOnce(() => new Promise(resolve => { resolveFirst = resolve }))
    .mockResolvedValueOnce({ tasks: [{ task_id: taskId, task_name: '转交任务', task_type: 'runtime_repair', status: 'completed', config: {} }], total: 1, totalPages: 1 })
  render(<MemoryRouter><TaskList /></MemoryRouter>)
  await waitFor(() => expect(listTasks).toHaveBeenCalledTimes(1))
  fireEvent.click(screen.getByRole('button', { name: '修复' }))
  await screen.findByText('转交任务')
  await act(async () => resolveFirst({ tasks: [], total: 0, totalPages: 1 }))
  expect(screen.getByText('转交任务')).toBeTruthy()
  expect(screen.getByRole('button', { name: '已完成' })).toBeTruthy()
  expect(screen.getByText(/共 1 条/)).toBeTruthy()
})

it('shows material instructions on a finished handoff without a permission resume button', async () => {
  show({ ...task, status: 'completed', plan: null, final_summary: '缺少材料',
    timeline: [{ event_id: 'end', at_ms: Date.now(), kind: 'termination', summary: '任务结束',
      payload: { handoff: { reason: 'owner_material_needed', instructions: '请回原会话补充文档' } } }] })
  await screen.findByText('请回原会话补充文档')
  expect(screen.queryByRole('button', { name: '已处理，继续任务' })).toBeNull()
})

it.each([
  { status: 'running' },
  { status: 'waiting_owner' },
  { status: 'waiting_owner', ownerRequest: { requestId: 'p1', status: 'pending', summary: '缺权限', instructions: '补权限' } },
  { status: 'waiting_effect' },
  { status: 'failed' },
  { status: 'completed' },
])('keeps a non-owner administrator read-only for %o', async data => {
  show({ ...task, ...data, canOperate: false })
  await screen.findByText('任务没有完成')
  expect(screen.getByText('仅查看')).toBeTruthy()
  expect(screen.queryByRole('button', { name: /停止任务|确认完整方案|拒绝方案|退回并修改方案|已处理，继续任务|保存反馈/ })).toBeNull()
  for (const role of ['checkbox', 'textbox', 'combobox']) expect(screen.queryByRole(role)).toBeNull()
})

it('shows the supplied session key without claiming a session repair', async () => {
  show({ ...task, status: 'completed', request: { ...task.request, session_key: 'context-only' },
    judgment: { summary: '环境恢复', goals: { runtime: { effect: 'recovered', evidence_ids: ['ev'] } } } })
  await screen.findByText('环境修复')
  expect(screen.getByText('已恢复')).toBeTruthy()
  expect(screen.getByText('会话 context-only')).toBeTruthy()
  expect(screen.queryByText(/对话修复|交付|回复/)).toBeNull()
})

it('shows a direct original conversation link even when only the environment was repaired', async () => {
  const sessionUrl = 'https://chat.example.invalid/workspace/chat?section=managed&session=original'
  show({ ...task, canOperate: false, status: 'completed', sessionUrl, request: { ...task.request, session_key: 'original' },
    judgment: { summary: '环境恢复', goals: { runtime: { effect: 'recovered', evidence_ids: ['ev'] } } } })
  const link = await screen.findByRole('link', { name: '查看原会话' })
  expect(link.getAttribute('href')).toBe(sessionUrl)
  expect(link.getAttribute('target')).toBe('_blank')
  expect(link.getAttribute('rel')).toBe('noopener noreferrer')
  expect(link.closest('details')).toBeNull()
  expect(screen.queryByText('对话修复')).toBeNull()
})

it.each([['', 'https://chat.example.invalid/'], ['original', 'javascript:alert(1)']])(
  'does not expose an unusable session link for %s', async (session_key, sessionUrl) => {
    show({ ...task, sessionUrl, request: { ...task.request, session_key } })
    await screen.findByText('任务没有完成')
    expect(screen.queryByRole('link', { name: '查看原会话' })).toBeNull()
  })

it('retains session context and both goals when session repair was requested', async () => {
  const goal = { effect: 'recovered', evidence_ids: ['ev'] }
  show({ ...task, status: 'completed', request: { ...task.request, session_key: 'original' },
    judgment: { summary: '已恢复', goals: { runtime: goal, session: goal } } })
  await screen.findByText('环境修复')
  expect(screen.getByText('对话修复')).toBeTruthy()
  expect(screen.getByText(/会话 original/)).toBeTruthy()
})

it('shows one linked history entry per check and keeps truncated output off the page until expanded', async () => {
  const excerpt = '{"stdout":"' + 'workspace/'.repeat(200)
  show({ ...task, status: 'completed', plan: null,
    judgment: { summary: '已检查', goals: { runtime: { effect: 'not_recovered', evidence_ids: ['ev'] } } },
    evidence: [{ ...task.evidence[0], source: 'runtime_inspect', location: 'tool-call:tc-demo', excerpt }],
    timeline: [{ kind: 'operation', event_id: 'op', at_ms: Date.now(), summary: '检查工作区目录',
      payload: { evidence_id: 'ev', tool_name: 'runtime_inspect', status: 'failed' } }],
  })
  await screen.findByText('检查工作区目录')
  expect(screen.getByText('调用失败')).toBeTruthy()
  expect(screen.getByRole('link', { name: '证据 1' }).getAttribute('href')).toBe('#evidence-ev')
  expect(document.getElementById('evidence-ev')).toBeTruthy()
  expect(screen.queryByText(/tool-call:|workspace\//)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '查看证据 1' }))
  await screen.findByText('证据摘要不完整，暂时无法读取详细内容。')
  expect(screen.queryByText(/tool-call:|workspace\//)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '收起证据 1' }))
  expect(screen.queryByText(excerpt)).toBeNull()
  expect(fetchJson).toHaveBeenCalledTimes(2)
})

it.each([['unknown', '调用结果未知'], ['canceled', '调用已取消']])('shows the recorded %s tool status', async (status, label) => {
  show({ ...task, evidence: [{ ...task.evidence[0], excerpt: '{"status":"success"}' }],
    timeline: [{ kind: 'operation', event_id: 'call', at_ms: Date.now(), summary: '检查配置',
      payload: { status, evidence_id: 'ev', tool_name: 'runtime_inspect' } }] })
  await screen.findByText(label)
  expect(screen.queryByText('调用成功')).toBeNull()
})

it('keeps orphan evidence accessible and selects the pending permission instead of the plan', async () => {
  show({ ...task, canOperate: false, ownerRequest: { requestId: 'p1', status: 'pending', summary: '需要授权', instructions: '启用服务' },
    evidence: [{ ...task.evidence[0], source: 'runtime_inspect',
      excerpt: JSON.stringify({ operation: 'fs_stat', status: 'success', durationMs: 17, stdout: 'private output' }) }] })
  await screen.findByText('启用服务')
  expect(screen.getByRole('link', { current: 'step' }).getAttribute('href')).toBe('#permission')
  expect(screen.getByText('检查文件或目录')).toBeTruthy()
  expect(screen.queryByText('17 ms')).toBeNull()
  expect(screen.queryByText(/private output/)).toBeNull()
  expect(screen.queryByRole('textbox')).toBeNull()
})

it('reads a clipped configuration on demand and shows services without credentials or protocol fields', async () => {
  const endpoint = new URL('https://example.invalid/')
  endpoint.searchParams.set('token', 'private-value')
  const stdout = JSON.stringify({ mcpServers: { chart: { description: '图表查询', headers: { Authorization: 'private-value' },
    url: endpoint.href, env: { KEY: 'private-value' } } } })
  show({ ...task, evidence: [{ ...task.evidence[0], source: 'runtime_inspect', excerpt: '{"stdout":"{' }] },
    { operation: 'fs_read', evidenceLocators: ['/config/mcporter.json'], stdout, readCoverage: { completeFile: false } })
  fireEvent.click(await screen.findByRole('button', { name: '查看证据 1' }))
  await screen.findByText('图表查询')
  expect(screen.getByText('/config/mcporter.json')).toBeTruthy()
  expect(screen.getByText('仅展示部分内容')).toBeTruthy()
  fireEvent.click(screen.getByText('查看脱敏配置'))
  expect(screen.getByText(/"mcpServers"/)).toBeTruthy()
  expect(document.body.textContent).not.toMatch(/private-value|stdout|evidenceLocators|readCoverage/)
  expect(fetchJson).toHaveBeenCalledWith(path + '/tool-calls/tool')
})

it('renders conversation roles, timestamps and text directly from complete evidence', async () => {
  const messages = [{ record: { timestamp: 1797410000000, message: { role: 'user', content: [{ text: '查询图表' }] } } }]
  show({ ...task, evidence: [{ ...task.evidence[0], source: 'session_read', excerpt: JSON.stringify({ messages }) }] })
  fireEvent.click(await screen.findByRole('button', { name: '查看证据 1' }))
  expect(screen.getByText('用户')).toBeTruthy()
  expect(screen.getByText('查询图表')).toBeTruthy()
  expect(document.querySelector('time')).toBeTruthy()
  expect(fetchJson).toHaveBeenCalledTimes(1)
})

it('distinguishes a trajectory fragment from complete session history', async () => {
  const content = JSON.stringify([{ role: 'assistant', content: '已检查配置' }])
  show({ ...task, evidence: [{ ...task.evidence[0], source: 'trajectory_read', excerpt: JSON.stringify({ content, content_offset: 42 }) }] })
  fireEvent.click(await screen.findByRole('button', { name: '查看证据 1' }))
  expect(screen.getByText('助手')).toBeTruthy()
  expect(screen.getByText('已检查配置')).toBeTruthy()
  expect(screen.getByText('仅展示部分内容')).toBeTruthy()
})

it.each([['applied', '原写入已应用'], ['not_applied', '原写入未应用']])('distinguishes %s from tool success', async (outcome, label) => {
  show({ ...task, evidence: [...task.evidence,
    { evidence_id: 'read', tool_call_id: 'check', source: 'runtime_inspect', excerpt: '读取现场' },
    { evidence_id: 'verified', source: 'reconcile_write', excerpt: JSON.stringify({
      outcome, summary: '已检查现场', sourceToolCallId: 'tool', evidenceToolCallIds: ['check'],
    }) }] })
  fireEvent.click(await screen.findByRole('button', { name: '查看证据 3' }))
  expect(screen.getByText(label)).toBeTruthy()
  expect(screen.getByText('原操作 1').getAttribute('href')).toBe('#evidence-ev')
  expect(screen.getByText('支持证据 2').getAttribute('href')).toBe('#evidence-read')
})

it('warns about missing sources even on zero log matches', async () => {
  const excerpt = JSON.stringify({ entries: [], sourceCoverage: { unavailableSources: [{ name: '后端', reason: 'READ 权限不足' }] } })
  show({ ...task, evidence: [{ ...task.evidence[0], source: 'logs_search', excerpt }] })
  fireEvent.click(await screen.findByRole('button', { name: '查看证据 1' }))
  expect(screen.getByText(/后端.*权限不足/)).toBeTruthy()
  expect(screen.getByText('仅展示部分内容')).toBeTruthy()
})

it('marks file search results limited by maxMatches', async () => {
  const excerpt = JSON.stringify({ operation: 'fs_search', stdout: '匹配行', searchCoverage: { complete: false, limitReached: true } })
  show({ ...task, evidence: [{ ...task.evidence[0], source: 'runtime_inspect', excerpt }] })
  fireEvent.click(await screen.findByRole('button', { name: '查看证据 1' }))
  expect(screen.getByText('已达到文件搜索匹配上限')).toBeTruthy()
  expect(screen.getByText('匹配行')).toBeTruthy()
})

it('keeps plain log excerpts on a failed follow-up read', async () => {
  const excerpt = '[INFO] 保留已有日志' + 'x'.repeat(2000)
  show({ ...task, evidence: [{ ...task.evidence[0], source: 'logs_search', excerpt }] })
  fireEvent.click(await screen.findByRole('button', { name: '查看证据 1' }))
  await screen.findByText('证据摘要不完整，暂时无法读取详细内容。')
  expect(screen.getByText(excerpt)).toBeTruthy()
})

it('retains log lines that begin with a brace and are not JSON', async () => {
  const excerpt = JSON.stringify({ entries: [{ message: '{worker} 连接超时' }] })
  show({ ...task, evidence: [{ ...task.evidence[0], source: 'logs_search', excerpt }] })
  fireEvent.click(await screen.findByRole('button', { name: '查看证据 1' }))
  expect(screen.getByText('{worker} 连接超时')).toBeTruthy()
})

it('keeps the MCP service list when redaction replaced config members with bare markers', async () => {
  const stdout = `{
    "mcpServers": {
      "charts": {
        "description": "查询图表",
        "headers": {
          [REDACTED_SECRET_TEXT] leftover {broken}",
          [REDACTED_SECRET_TEXT],
          "other": "not-for-display"
        }
      },
      "docs": { "description": "搜索文档 https://example.invalid/docs?private=discard-this" }
    }
  }`
  show({ ...task, evidence: [{ ...task.evidence[0], source: 'runtime_inspect', excerpt: '{"stdout":"{' }] },
    { operation: 'fs_read', stdout })
  fireEvent.click(await screen.findByRole('button', { name: '查看证据 1' }))
  await screen.findByText('MCP 服务（2）')
  expect(screen.getByText('查询图表')).toBeTruthy()
  expect(screen.getByText('搜索文档 https://example.invalid/docs')).toBeTruthy()
  expect(screen.getByText(/仅展示可识别的服务/)).toBeTruthy()
  expect(document.body.textContent).not.toMatch(/查看脱敏配置|REDACTED|leftover|broken|not-for-display|discard-this/)
})

it('does not expose malformed configuration if discarded redactions still leave incomplete JSON', async () => {
  const stdout = '{"mcpServers": {\n[REDACTED_SECRET_TEXT],\n"partial": {"headers": "hidden"'
  show({ ...task, evidence: [{ ...task.evidence[0], excerpt: JSON.stringify({ operation: 'fs_read', stdout }) }] })
  fireEvent.click(await screen.findByRole('button', { name: '查看证据 1' }))
  expect(screen.getByText('内容不完整，无法安全展示。')).toBeTruthy()
  expect(document.body.textContent).not.toMatch(/partial|hidden|REDACTED|查看脱敏配置/)
})

it('shows ordered conversation previews for a trajectory list without exposing trace metadata', async () => {
  const traces = [{ startTimeMs: 1797410000000, inputPreview: '查找示例', outputPreview: '服务未配置', traceId: 'internal-id' },
    { inputPreview: '重新核实' }]
  show({ ...task, evidence: [{ ...task.evidence[0], source: 'trajectory_read', excerpt: JSON.stringify({ traces }) }] })
  fireEvent.click(await screen.findByRole('button', { name: '查看证据 1' }))
  expect(document.body.textContent).toMatch(/查找示例.*服务未配置.*重新核实/)
  expect(screen.getByText('仅展示部分内容')).toBeTruthy()
  expect(document.body.textContent).not.toMatch(/internal-id|没有返回可展示|没有可展示的文本/)
})

it('extracts nested preview text and hides incomplete trace payloads', async () => {
  const traces = [{ inputPreview: JSON.stringify([{ role: 'user', parts: [{ type: 'text', content: '图表样例' }] }]),
    outputPreview: '[{"role":"assistant","parts":[{"text":"incomplete' }]
  show({ ...task, evidence: [{ ...task.evidence[0], source: 'trajectory_read', excerpt: JSON.stringify({ traces }) }] })
  fireEvent.click(await screen.findByRole('button', { name: '查看证据 1' }))
  expect(screen.getByText('图表样例')).toBeTruthy()
  expect(screen.getByText('预览内容不完整，请查看原会话。')).toBeTruthy()
  expect(document.body.textContent).not.toMatch(/parts|incomplete/)
})
