import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import ApprovalWorkbench from '../ApprovalWorkbench'
import type { ApprovalItem } from '../ApprovalWorkbenchFields'

const item: ApprovalItem = {
  cardId: 1, flowId: 'flow-1', nodeId: 'review', workflowId: 'expense', workflowTitle: '费用审批',
  message: '请确认', approverIds: ['00123', '456'], approverNames: ['张三'],
  notificationIds: ['789', '012'], notificationNames: ['李四', ''],
  status: 'pending', personalStatus: 'pending', taskStatus: 'pending', canAct: false, actionability: 'available',
  paramsJson: '{"department":"研发","amount":120}', inputJson: '{"reason":"差旅"}', inputSnapshotAt: 100,
  createdAt: '1970-01-01T00:01:40.000Z', approvalUrl: '/approval/1',
}
function response(body: unknown) { return {ok: true, json: async () => body} }
function detail(canAct = false) {
  return {id: 1, flowId: 'flow-1', nodeId: 'review', workflowId: 'expense', workflowTitle: '费用审批',
    approvalType: null, message: '审批详情内容', cardFields: [], approverIds: ['00123'], approverNames: ['张三'],
    notificationIds: item.notificationIds, notificationNames: item.notificationNames,
    approvalPolicy: 'any', approvedBy: [], rejectedBy: [], status: 'pending', deliveryMode: 'card-web',
    createdAt: 100, resolvedAt: null, canAct}
}
function mockServer(rows: ApprovalItem[] = [item], nextCursor: string | null = null, canAct = false) {
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    if (url.includes('/resolve/session')) return response({ok: true, status: 'approved'})
    if (url.includes('/workbench/')) return response(detail(canAct))
    const params = new URL(url, window.location.origin).searchParams
    return response({items: rows, nextCursor, role: params.get('role'), scope: 'all'})
  })
  vi.stubGlobal('fetch', fetcher)
  return fetcher
}
function queries(fetcher: ReturnType<typeof mockServer>) {
  return fetcher.mock.calls.filter(([url]) => url.includes('/search?')).map(([url]) => new URL(url, window.location.origin).searchParams)
}
async function selectTab(tab: 'pending' | 'handled') {
  if (tab === 'handled') {
    fireEvent.click(screen.getByRole('button', {name: '已办'}))
    await screen.findByText('费用审批')
  }
}
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

it.each(['pending', 'handled'] as const)('submits one trimmed input keyword and role on the %s tab', async tab => {
  const fetcher = mockServer()
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  expect(screen.getByRole('button', {name: '审批人是我'})).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('button', {name: '通知人是我'})).toHaveAttribute('aria-pressed', 'false')
  expect(queries(fetcher)[0].get('role')).toBe('approver')
  await selectTab(tab)
  const beforeDraft = queries(fetcher).length
  expect(screen.getAllByLabelText('工作流输入')).toHaveLength(1)
  expect(screen.getByLabelText('工作流输入')).toHaveAttribute('placeholder', '模糊查询 params_json / input_json')
  expect(screen.getByLabelText('工作流输入')).toHaveAttribute('maxlength', '256')
  fireEvent.change(screen.getByLabelText('工作流输入'), {target: {value: '  研发 & 差旅  '}})
  expect(queries(fetcher)).toHaveLength(beforeDraft)
  fireEvent.click(screen.getByRole('button', {name: '查询'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.get('inputKeyword')).toBe('研发 & 差旅'))
  expect(queries(fetcher).at(-1)?.get('personalStatus')).toBe(tab === 'pending' ? 'pending' : 'handled')
  expect(queries(fetcher).at(-1)?.get('role')).toBe('approver')
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.get('role')).toBe('notifier'))
  expect(queries(fetcher).at(-1)?.get('inputKeyword')).toBe('研发 & 差旅')
})

it.each(['pending', 'handled'] as const)('switches roles immediately, resets cursor and selected detail, and preserves %s filters', async tab => {
  const fetcher = mockServer([item], 'next-page')
  render(<ApprovalWorkbench isAdmin userId="100"/>)
  await screen.findByText('费用审批')
  await selectTab(tab)
  fireEvent.click(screen.getByRole('button', {name: '启用管理员'}))
  await screen.findByText('费用审批')
  fireEvent.change(screen.getByLabelText('审批人工号'), {target: {value: '789'}})
  fireEvent.change(screen.getByLabelText('工作流 ID'), {target: {value: 'expense'}})
  fireEvent.change(screen.getByLabelText('工作流输入'), {target: {value: '  差旅  '}})
  fireEvent.change(screen.getByLabelText('创建日期从'), {target: {value: '2026-11-01'}})
  fireEvent.change(screen.getByLabelText('创建日期至'), {target: {value: '2026-11-30'}})
  if (tab === 'handled') fireEvent.change(screen.getByLabelText('处理结果'), {target: {value: 'rejected'}})
  fireEvent.change(screen.getByLabelText('每页条数'), {target: {value: '50'}})
  fireEvent.click(screen.getByRole('button', {name: '查询'}))
  await screen.findByText('费用审批')
  fireEvent.click(screen.getByRole('button', {name: '下一页'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.get('cursor')).toBe('next-page'))
  await screen.findByText('费用审批')
  fireEvent.click(screen.getByRole('button', {name: '查看详情'}))
  await screen.findByText('审批详情内容', {selector: 'h3'})
  const previous = queries(fetcher).at(-1)!
  // A role switch must use the submitted keyword, not a new unsubmitted draft.
  fireEvent.change(screen.getByLabelText('工作流输入'), {target: {value: '未提交'}})
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.get('role')).toBe('notifier'))
  const current = queries(fetcher).at(-1)!
  expect(current.has('cursor')).toBe(false)
  for (const field of ['empId', 'workflowId', 'inputKeyword', 'createdFrom', 'createdTo', 'limit', 'personalStatus']) {
    expect(current.get(field)).toBe(previous.get(field))
  }
  expect(current.get('personalStatus')).toBe(tab === 'pending' ? 'pending' : 'rejected')
  expect(current.get('empId')).toBe('789')
  expect(current.has('scope')).toBe(false)
  expect(screen.getByLabelText('通知人工号')).toHaveValue('789')
  expect(screen.getByLabelText('工作流输入')).toHaveValue('未提交')
  expect(screen.queryByText('审批详情内容')).not.toBeInTheDocument()
  expect(screen.getByText('第 1 页')).toBeInTheDocument()
  expect(screen.getByRole('button', {name: '上一页'})).toBeDisabled()
  await screen.findByText('费用审批')
  fireEvent.click(screen.getByRole('button', {name: '审批人是我'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.get('role')).toBe('approver'))
  expect(queries(fetcher).at(-1)?.get('inputKeyword')).toBe('差旅')
  expect(queries(fetcher).at(-1)?.has('cursor')).toBe(false)
})

it('keeps the keyword across tab changes and clears whitespace-only or reset filters', async () => {
  const fetcher = mockServer()
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  fireEvent.change(screen.getByLabelText('工作流输入'), {target: {value: '差旅'}})
  fireEvent.click(screen.getByRole('button', {name: '查询'}))
  await screen.findByText('费用审批')
  fireEvent.click(screen.getByRole('button', {name: '已办'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.get('personalStatus')).toBe('handled'))
  expect(queries(fetcher).at(-1)?.get('inputKeyword')).toBe('差旅')
  fireEvent.change(screen.getByLabelText('工作流输入'), {target: {value: '   '}})
  fireEvent.click(screen.getByRole('button', {name: '查询'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.has('inputKeyword')).toBe(false))
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  await screen.findByText('费用审批')
  fireEvent.change(screen.getByLabelText('工作流输入'), {target: {value: '差旅'}})
  fireEvent.click(screen.getByRole('button', {name: '查询'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.get('inputKeyword')).toBe('差旅'))
  fireEvent.click(screen.getByRole('button', {name: '重置'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.has('inputKeyword')).toBe(false))
  expect(queries(fetcher).at(-1)?.get('role')).toBe('notifier')
  expect(queries(fetcher).at(-1)?.get('personalStatus')).toBe('handled')
  expect(screen.getByLabelText('工作流输入')).toHaveValue('')
})

it.each([['pending', 'approver'], ['pending', 'notifier'], ['handled', 'approver'], ['handled', 'notifier']] as const)('renders workflow identity and personnel names with IDs on %s / %s', async (tab, role) => {
  mockServer()
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  await selectTab(tab)
  if (role === 'notifier') fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  const row = (await screen.findByText('费用审批')).closest('tr')!
  expect(within(row).getByText('工作流 ID：expense')).toBeInTheDocument()
  expect(within(row).getByText('张三 (00123)')).toBeInTheDocument()
  expect(within(row).getByText('456')).toBeInTheDocument()
  expect(within(row).getByText('李四 (789)')).toBeInTheDocument()
  expect(within(row).getByText('012')).toBeInTheDocument()
})

it.each([null, undefined])('shows %s legacy notification recipients as empty, without substituting approvers', async notificationIds => {
  mockServer([{...item, notificationIds, notificationNames: null}])
  render(<ApprovalWorkbench isAdmin={false}/>)
  const row = (await screen.findByText('费用审批')).closest('tr')!
  const cells = within(row).getAllByRole('cell')
  expect(cells[3]).toHaveTextContent('张三 (00123)')
  expect(cells[4]).toHaveTextContent('—')
  expect(cells[4]).not.toHaveTextContent('00123')
})

it('distinguishes a recorded empty notification list from unknown names with known IDs', async () => {
  mockServer([{...item, notificationIds: [], notificationNames: null}, {...item, cardId: 2, notificationNames: null}])
  render(<ApprovalWorkbench isAdmin={false}/>)
  const rows = await screen.findAllByText('费用审批')
  expect(within(rows[0].closest('tr')!).getAllByRole('cell')[4]).toHaveTextContent('—')
  const recipients = within(rows[1].closest('tr')!).getAllByRole('cell')[4]
  expect(recipients).toHaveTextContent('789')
  expect(recipients).toHaveTextContent('012')
  expect(recipients).not.toHaveTextContent('—')
})

it.each(['pending', 'handled'] as const)('shows the saved notification recipients in the read-only %s detail drawer', async tab => {
  const fetcher = mockServer()
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  await selectTab(tab)
  await userEvent.click(screen.getByRole('button', {name: '查看详情'}))

  expect(await screen.findByText('通知人', {selector: 'div'})).toBeVisible()
  const recipients = within(screen.getByRole('list'))
  expect(recipients.getByText('李四 (789)')).toBeVisible()
  expect(recipients.getByText('012')).toBeVisible()
  expect(recipients.queryByText('张三')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', {name: '通过'})).not.toBeInTheDocument()
  expect(fetcher).toHaveBeenCalledWith('/api/approval/workbench/1')
})

it('expands and collapses readable params_json and input_json as React-escaped text', async () => {
  const user = userEvent.setup()
  const payload = '<img src=x onerror="alert(1)"><script>alert(1)</script>'
  mockServer([{...item, paramsJson: JSON.stringify({html: payload, nested: {count: 2}}), inputJson: '{"reason":"差旅"}'}])
  const {container} = render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  const summary = screen.getByText('审批卡创建时采集的输入快照')
  const disclosure = summary.closest('details')!
  expect(disclosure).not.toHaveAttribute('open')
  expect(screen.getByText('params_json')).not.toBeVisible()
  await user.click(summary)
  expect(disclosure).toHaveAttribute('open')
  expect(screen.getByText('params_json')).toBeVisible()
  expect(screen.getByText('input_json')).toBeVisible()
  const json = container.querySelectorAll('pre')
  expect(json[0].textContent).toBe(JSON.stringify({html: payload, nested: {count: 2}}, null, 2))
  expect(json[1].textContent).toBe('{\n  "reason": "差旅"\n}')
  expect(container.querySelector('img, script')).toBeNull()
  expect(container.textContent).not.toContain('param_json')
  await user.click(summary)
  expect(disclosure).not.toHaveAttribute('open')
  expect(screen.getByText('input_json')).not.toBeVisible()
})

it('renders legacy non-JSON snapshot text safely and marks an unavailable field rather than manufacturing JSON', async () => {
  mockServer([{...item, paramsJson: '<b>旧格式输入</b>', inputJson: null}])
  const {container} = render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  fireEvent.click(screen.getByText('审批卡创建时采集的输入快照'))
  expect(container.querySelector('pre')?.textContent).toBe('<b>旧格式输入</b>')
  expect(container.querySelector('pre b')).toBeNull()
  expect(screen.getByText('不可用或无查看权限')).toBeVisible()
  expect(container.querySelectorAll('pre')).toHaveLength(1)
})

it.each([['pending', null], ['pending', undefined], ['handled', null], ['handled', undefined]] as const)('labels %s inputs returned as %s unavailable, not empty', async (tab, value) => {
  mockServer([{...item, paramsJson: value, inputJson: value}])
  const {container} = render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  await selectTab(tab)
  fireEvent.click(screen.getByText('审批卡创建时采集的输入快照'))
  expect(screen.getAllByText('不可用或无查看权限')).toHaveLength(2)
  expect(container.querySelector('pre')).toBeNull()
})

it.each(['pending', 'handled'] as const)('shows actual empty objects as available snapshots on %s', async tab => {
  mockServer([{...item, paramsJson: '{}', inputJson: '{}'}])
  const {container} = render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  await selectTab(tab)
  fireEvent.click(screen.getByText('审批卡创建时采集的输入快照'))
  expect(Array.from(container.querySelectorAll('pre'), pre => pre.textContent)).toEqual(['{}', '{}'])
  expect(screen.queryByText('不可用或无查看权限')).not.toBeInTheDocument()
})

it('keeps the stored snapshot when the card is queried again instead of loading the run input', async () => {
  const fetcher = mockServer()
  const {container} = render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  expect(container.querySelector('pre')?.textContent).toContain('120')
  fireEvent.click(screen.getByRole('button', {name: '查询'}))
  await screen.findByText('费用审批')
  expect(container.querySelector('pre')?.textContent).toContain('120')
  expect(fetcher.mock.calls.every(([url]) => url.startsWith('/api/approval/search?'))).toBe(true)
})

it.each([100, 0])('formats snapshot collection metadata %s as Unix seconds', async inputSnapshotAt => {
  mockServer([{...item, inputSnapshotAt}])
  const {container} = render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  fireEvent.click(screen.getByText('审批卡创建时采集的输入快照'))
  const date = new Date(inputSnapshotAt * 1000)
  expect(container.querySelector('time')).toHaveAttribute('datetime', date.toISOString())
  expect(container.querySelector('time')).toHaveTextContent(date.toLocaleString())
  expect(screen.getByText('创建审批卡时采集并脱敏保存，不代表原始启动时刻或关联运行的当前输入。')).toBeVisible()
})

it.each([null, undefined, Number.NaN, Number.POSITIVE_INFINITY])('omits collection time when metadata is %s without inventing missing history', async inputSnapshotAt => {
  mockServer([{...item, inputSnapshotAt}])
  const {container} = render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  fireEvent.click(screen.getByText('审批卡创建时采集的输入快照'))
  expect(container.querySelector('time')).toBeNull()
  expect(screen.queryByText(/采集时间/)).not.toBeInTheDocument()
  expect(container.querySelector('pre')?.textContent).toContain('120')
})

it.each([
  ['pending', '任务待审批'], ['approved', '任务已通过'], ['rejected', '任务已驳回'],
] as const)('uses %s card state rather than the notifier personal decision', async (taskStatus, label) => {
  const fetcher = mockServer([{...item, taskStatus, personalStatus: 'approved', matchedApprovers: [{empId: '789', personalStatus: 'approved'}]}])
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  if (taskStatus !== 'pending') await selectTab('handled')
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  await screen.findByText(label)
  expect(screen.getByRole('columnheader', {name: '任务状态'})).toBeInTheDocument()
  if (taskStatus !== 'pending') {
    expect(screen.getByLabelText('任务结果')).toBeInTheDocument()
    expect(screen.getByRole('option', {name: '已通过'})).toBeInTheDocument()
    expect(screen.queryByRole('option', {name: '已同意'})).not.toBeInTheDocument()
  }
  expect(screen.queryByRole('columnheader', {name: '个人状态'})).not.toBeInTheDocument()
  expect(screen.queryByText('789：已同意')).not.toBeInTheDocument()
  expect(screen.queryByText('已同意', {selector: 'td'})).not.toBeInTheDocument()
  expect(queries(fetcher).at(-1)?.get('personalStatus')).toBe(taskStatus === 'pending' ? 'pending' : 'handled')
})

it.each(['pending', 'handled'] as const)('allows a notifier-only viewer to open read-only detail without approval on %s', async tab => {
  const fetcher = mockServer([{...item, paramsJson: null, inputJson: null, inputSnapshotAt: null}])
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  await selectTab(tab)
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  await screen.findByText('费用审批')
  expect(screen.getByText(/仅被通知不会自动获得审批或查看完整输入的权限/)).toBeInTheDocument()
  fireEvent.click(screen.getByText('审批卡创建时采集的输入快照'))
  expect(screen.getAllByText('不可用或无查看权限')).toHaveLength(2)
  expect(screen.getByText('李四 (789)')).toBeInTheDocument()
  fireEvent.click(await screen.findByRole('button', {name: '查看详情'}))
  await screen.findByText('审批详情内容', {selector: 'h3'})
  expect(fetcher.mock.calls.some(([url]) => url === '/api/approval/workbench/1')).toBe(true)
  expect(screen.queryByRole('button', {name: '进行审批'})).not.toBeInTheDocument()
  expect(screen.queryByRole('button', {name: '通过'})).not.toBeInTheDocument()
  expect(screen.queryByRole('button', {name: '拒绝'})).not.toBeInTheDocument()
  expect(fetcher.mock.calls.some(([, options]) => options?.method === 'POST')).toBe(false)
})

it.each([false, true])('allows a real dual-role approver in notifier mode using server canAct (admin=%s)', async isAdmin => {
  const fetcher = mockServer([{...item, canAct: true, personalStatus: null, actionability: 'none'}], null, true)
  render(<ApprovalWorkbench isAdmin={isAdmin}/>)
  await screen.findByText('费用审批')
  if (isAdmin) {
    fireEvent.click(screen.getByRole('button', {name: '启用管理员'}))
    await screen.findByText('费用审批')
  }
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  fireEvent.click(await screen.findByRole('button', {name: '进行审批'}))
  fireEvent.click(await screen.findByRole('button', {name: '通过'}))
  await waitFor(() => expect(fetcher.mock.calls.some(([url, options]) => url === '/api/approval/1/resolve/session' && options?.method === 'POST')).toBe(true))
})

it('treats explicit server canAct=false as authoritative over legacy actionability', async () => {
  mockServer([{...item, canAct: false, actionability: 'available', personalStatus: 'pending'}])
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  expect(screen.getByRole('button', {name: '查看详情'})).toBeInTheDocument()
  expect(screen.queryByRole('button', {name: '进行审批'})).not.toBeInTheDocument()
})

it('does not infer notifier approval permission from old approver-only fields', async () => {
  mockServer([{...item, canAct: undefined, taskStatus: undefined, actionability: 'available'}])
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  expect(screen.queryByRole('button', {name: '进行审批'})).not.toBeInTheDocument()
  expect(screen.getByRole('button', {name: '查看详情'})).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  await screen.findByText('任务待审批')
  expect(screen.queryByRole('button', {name: '进行审批'})).not.toBeInTheDocument()
  expect(screen.getByRole('button', {name: '查看详情'})).toBeInTheDocument()
})

it.each(['审批人是我', '通知人是我'])('keeps legacy rows read-only in administrator mode for %s when canAct is absent', async roleLabel => {
  mockServer([{...item, canAct: undefined, personalStatus: 'pending', actionability: 'available'}])
  render(<ApprovalWorkbench isAdmin userId="100"/>)
  await screen.findByText('费用审批')
  fireEvent.click(screen.getByRole('button', {name: '启用管理员'}))
  await screen.findByText('费用审批')
  if (roleLabel === '通知人是我') {
    fireEvent.click(screen.getByRole('button', {name: roleLabel}))
    await screen.findByText('任务待审批')
  }
  expect(screen.getByRole('button', {name: '查看详情'})).toBeInTheDocument()
  expect(screen.queryByRole('button', {name: '进行审批'})).not.toBeInTheDocument()
})

it('keeps role-specific admin target controls explicit instead of silently forcing self', async () => {
  const fetcher = mockServer()
  render(<ApprovalWorkbench isAdmin userId="100"/>)
  await screen.findByText('费用审批')
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  await screen.findByText('费用审批')
  expect(screen.getByLabelText('通知人工号')).toBeDisabled()
  expect(screen.getByLabelText('通知人工号')).toHaveValue('100')
  expect(queries(fetcher).at(-1)?.has('empId')).toBe(false)
  fireEvent.click(screen.getByRole('button', {name: '启用管理员'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.get('scope')).toBe('all'))
  expect(screen.getByLabelText('通知人工号')).toHaveValue('')
  expect(screen.getByText('管理员模式按所选角色查询指定工号或全部人员，不限本人')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('通知人工号'), {target: {value: '789'}})
  fireEvent.click(screen.getByRole('button', {name: '查询'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.get('empId')).toBe('789'))
  fireEvent.click(screen.getByRole('button', {name: '关闭管理员'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.has('empId')).toBe(false))
  expect(screen.getByLabelText('通知人工号')).toBeDisabled()
  expect(screen.getByLabelText('通知人工号')).toHaveValue('100')
})

it.each([undefined, 'approver'])('rejects a notifier response with role echo %s instead of mislabelling approver results', async role => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response({items: [item], nextCursor: 'wrong-cursor', role})))
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  expect(await screen.findByRole('alert')).toHaveTextContent('尚不支持通知人查询')
  expect(screen.queryByText('费用审批')).not.toBeInTheDocument()
  expect(screen.queryByText('当前没有符合条件的审批')).not.toBeInTheDocument()
  expect(screen.getByRole('button', {name: '下一页'})).toBeDisabled()
})

it.each(['pending', 'handled'] as const)('distinguishes notifier error and empty results on the %s tab', async tab => {
  const fetcher = mockServer([])
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('当前没有符合条件的审批')
  if (tab === 'handled') fireEvent.click(screen.getByRole('button', {name: '已办'}))
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  await screen.findByText('当前没有符合条件的审批')
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  fetcher.mockResolvedValueOnce({ok: false, json: async () => ({message: '通知查询失败'})})
  fireEvent.click(screen.getByRole('button', {name: '查询'}))
  expect(await screen.findByRole('alert')).toHaveTextContent('通知查询失败')
  expect(screen.queryByText('当前没有符合条件的审批')).not.toBeInTheDocument()
})

it('ignores an aborted approver page and cursor after switching role', async () => {
  let resolveOld!: (value: ReturnType<typeof response>) => void
  const oldPage = new Promise<ReturnType<typeof response>>(resolve => { resolveOld = resolve })
  const fetcher = mockServer([item], 'first-cursor')
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  fetcher.mockReturnValueOnce(oldPage)
  fireEvent.click(screen.getByRole('button', {name: '下一页'}))
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  await screen.findByText('任务待审批')
  await act(async () => {
    resolveOld(response({items: [{...item, workflowTitle: '过期审批查询'}], nextCursor: 'stale-cursor', role: 'approver'}))
    await oldPage
  })
  expect(screen.queryByText('过期审批查询')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', {name: '下一页'}))
  await waitFor(() => expect(queries(fetcher).at(-1)?.get('cursor')).toBe('first-cursor'))
  expect(queries(fetcher).at(-1)?.get('role')).toBe('notifier')
})

it.each([['pending', 'approver'], ['pending', 'notifier'], ['handled', 'approver'], ['handled', 'notifier']] as const)('rechecks server permissions in the drawer on %s / %s', async (tab, role) => {
  const fetcher = mockServer([{...item, canAct: true}], null, false)
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  await selectTab(tab)
  if (role === 'notifier') fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  fireEvent.click(await screen.findByRole('button', {name: '进行审批'}))
  await screen.findByText('审批详情内容', {selector: 'h3'})
  expect(screen.queryByRole('button', {name: '通过'})).not.toBeInTheDocument()
  expect(screen.queryByRole('button', {name: '拒绝'})).not.toBeInTheDocument()
  expect(fetcher.mock.calls.some(([, options]) => options?.method === 'POST')).toBe(false)
})

it.each(['pending', 'handled'] as const)('keeps missing list and drawer canAct read-only on %s for an approver', async tab => {
  const fetcher = mockServer([{...item, canAct: undefined}])
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  await selectTab(tab)
  expect(screen.queryByRole('button', {name: '进行审批'})).not.toBeInTheDocument()
  fetcher.mockResolvedValueOnce(response({...detail(), canAct: undefined, isApprover: true}))
  fireEvent.click(screen.getByRole('button', {name: '查看详情'}))
  await screen.findByText('审批详情内容', {selector: 'h3'})
  expect(screen.queryByRole('button', {name: '通过'})).not.toBeInTheDocument()
  expect(screen.queryByRole('button', {name: '拒绝'})).not.toBeInTheDocument()
})

it.each(['pending', 'handled'] as const)('keeps notifier keyword search explicit without exposing hidden input on %s', async tab => {
  const fetcher = mockServer([{...item, paramsJson: null, inputJson: null, inputSnapshotAt: null, personalStatus: null}])
  render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  await selectTab(tab)
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  await screen.findByText('费用审批')
  expect(screen.getByLabelText('工作流 ID')).toBeInTheDocument()
  expect(screen.getByLabelText('工作流输入')).toBeEnabled()
  fetcher.mockResolvedValueOnce(response({items: [], nextCursor: null, role: 'notifier'}))
  fireEvent.change(screen.getByLabelText('工作流输入'), {target: {value: '隐藏输入'}})
  fireEvent.click(screen.getByRole('button', {name: '查询'}))
  await screen.findByText('当前没有符合条件的审批')
  expect(queries(fetcher).at(-1)?.get('inputKeyword')).toBe('隐藏输入')
  expect(queries(fetcher).at(-1)?.get('role')).toBe('notifier')
  expect(queries(fetcher).at(-1)?.get('personalStatus')).toBe(tab === 'pending' ? 'pending' : 'handled')
  expect(screen.queryByText('费用审批')).not.toBeInTheDocument()
  expect(screen.getByRole('button', {name: '下一页'})).toBeDisabled()
})

it.each(['null', '[]', '0', '"已脱敏"'])('distinguishes valid JSON snapshot %s from an unavailable SQL NULL field', async value => {
  mockServer([{...item, paramsJson: value, inputJson: null}])
  const {container} = render(<ApprovalWorkbench isAdmin={false}/>)
  await screen.findByText('费用审批')
  fireEvent.click(screen.getByText('审批卡创建时采集的输入快照'))
  expect(container.querySelector('pre')?.textContent).toBe(value)
  expect(screen.getAllByText('不可用或无查看权限')).toHaveLength(1)
})

it.each([['pending', false], ['handled', false], ['pending', true], ['handled', true]] as const)('does not hide server-authorized snapshots just because approval is read-only on %s (admin=%s)', async (tab, isAdmin) => {
  mockServer([{...item, canAct: false}])
  const {container} = render(<ApprovalWorkbench isAdmin={isAdmin}/>)
  await screen.findByText('费用审批')
  await selectTab(tab)
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  await screen.findByText('费用审批')
  fireEvent.click(screen.getByText('审批卡创建时采集的输入快照'))
  expect(container.querySelector('pre')?.textContent).toContain('120')
  expect(screen.queryByText('不可用或无查看权限')).not.toBeInTheDocument()
  expect(screen.getByRole('button', {name: '查看详情'})).toBeInTheDocument()
  expect(screen.queryByRole('button', {name: '进行审批'})).not.toBeInTheDocument()
})
