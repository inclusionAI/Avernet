import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'

const mocks = vi.hoisted(() => ({
  repairCreate: vi.fn(async () => ({ taskId: 'RR-manual' })),
  repairBots: vi.fn(async () => ({ bots: [{ botId: 'bot-manual', activeEngine: 'openclaw' }] })),
  improvements: vi.fn(),
  improvement: vi.fn(),
  updateImprovement: vi.fn(),
  markHandled: vi.fn(),
  adminImprovements: vi.fn(),
  adminImprovement: vi.fn(),
  adminMarkHandled: vi.fn(),
  isAdmin: { value: false },
}))

vi.mock('@avernet/clawweb-shared/web/hooks/useClientUser', () => ({
  useClientUser: () => ({ user: { userId: '2088', isAdmin: mocks.isAdmin.value }, authState: 'ready' }),
}))

vi.mock('../../../api/insight', () => ({ insightApi: mocks }))

import ImprovementItems from '../ImprovementItems'

const base = {
  improvementId: 51, ownerUserId: '2088', botOwnerUserId: '2088', botId: 'bot-manual',
  title: '补齐 Agent 权限配置', userGuidance: null, sourceType: 'ADMIN_RULE_ASSIGN_OWNER',
  sourceRuleId: 'tool.web-search.use-asap', evidenceCount: 2, sessionCount: 1,
  dataStartTime: null, dataEndTime: null, dataAsOf: '2026-08-17T00:00:00Z', batchId: 'batch-1',
  actionType: 'ASSIGN_OWNER', assignmentReason: '需要 Owner 修改权限配置', rootCauseSummary: '缺少网络权限',
  suggestedAction: '补齐权限并重新运行', adminReviewStatus: 'APPROVED', adminReviewedBy: 'admin',
  adminReviewedAt: 1, adminReviewComment: null, rejectReasonCode: null, rejectComment: null,
  rejectedAt: null, verificationLastCheckedAt: null, verificationNewSessionCount: 0,
  verificationLastRecurrenceAt: null, resolvedSource: null, latestEvolveTaskId: null,
  latestEvolveTaskStatus: null, appliedEvolveTaskId: null, appliedBy: null, appliedAt: null,
  createdBy: 'governance-agent', gmtCreate: 1, gmtModified: 1,
}

function detail(overrides: Record<string, unknown> = {}) {
  return { ...base, status: 'ACTIVE', handledAt: null, verificationStatus: 'NOT_STARTED', version: 1, evidence: [], evolveLinks: [], ...overrides }
}

describe('manual improvement flow', () => {
  function LocationProbe() {
    const location = useLocation()
    return <output data-testid="location">{location.pathname}{location.search}</output>
  }

  function renderItems() {
    return render(
      <MemoryRouter>
        <Routes>
          <Route path="*" element={<><ImprovementItems
            selectedImprovementId={51}
            botOptions={[{ botId: 'bot-manual', botName: '手动修复 Bot' }]}
            onBotChange={() => {}}
            onSelectImprovement={() => {}}
            onGoFailures={() => {}}
          /><LocationProbe /></>} />
        </Routes>
      </MemoryRouter>,
    )
  }

  /** Admin view: readOnly + isAdmin + an explicit owner scope (management perspective). */
  function renderAdminItems() {
    return render(
      <MemoryRouter>
        <Routes>
          <Route path="*" element={<ImprovementItems
            selectedImprovementId={51}
            ownerUserId="2088"
            readOnly
            botOptions={[{ botId: 'bot-manual', botName: '手动修复 Bot' }]}
            onBotChange={() => {}}
            onSelectImprovement={() => {}}
            onGoFailures={() => {}}
          />} />
        </Routes>
      </MemoryRouter>,
    )
  }

  it('lets an admin advance an ACTIVE manual improvement to Agent verification', async () => {
    mocks.isAdmin.value = true
    const active = detail()
    const verifying = detail({ status: 'IN_PROGRESS', handledAt: '2026-08-19T09:00:00Z', verificationStatus: 'PENDING', version: 2 })
    mocks.adminImprovements.mockResolvedValue({ items: [active], nextCursor: null, statusCounts: { active: 1, inProgress: 0, resolved: 0, archived: 0 } })
    mocks.adminImprovement.mockResolvedValue(active)
    mocks.adminMarkHandled.mockResolvedValue(verifying)

    try {
      const user = userEvent.setup()
      renderAdminItems()

      // The admin path is the 管理员状态机 control, not the Owner-side button.
      expect(screen.queryByRole('button', { name: '我已自行修复，开始验收' })).toBeNull()
      await user.selectOptions(await screen.findByLabelText('管理员推进目标状态'), 'IN_PROGRESS')
      await user.click(screen.getByRole('button', { name: '立即推进' }))
      expect(mocks.adminMarkHandled).toHaveBeenCalledWith(51, 1)
    } finally {
      mocks.isAdmin.value = false
    }
  })

  it('offers only the transitions the server accepts for the current status', async () => {
    mocks.isAdmin.value = true
    const active = detail()
    mocks.adminImprovements.mockResolvedValue({ items: [active], nextCursor: null, statusCounts: { active: 1, inProgress: 0, resolved: 0, archived: 0 } })
    mocks.adminImprovement.mockResolvedValue(active)

    try {
      renderAdminItems()
      const select = await screen.findByLabelText('管理员推进目标状态') as HTMLSelectElement
      // 待修复 is only valid from ARCHIVED, so an ACTIVE item must not offer it.
      expect([...select.options].map((option) => option.text)).toEqual(['选择目标状态', '系统验收'])
    } finally {
      mocks.isAdmin.value = false
    }
  })

  it('hides the admin state machine when the status has no allowed transition', async () => {
    mocks.isAdmin.value = true
    const verifying = detail({ status: 'IN_PROGRESS', handledAt: '2026-08-19T09:00:00Z', verificationStatus: 'PENDING', version: 2 })
    mocks.adminImprovements.mockResolvedValue({ items: [verifying], nextCursor: null, statusCounts: { active: 0, inProgress: 1, resolved: 0, archived: 0 } })
    mocks.adminImprovement.mockResolvedValue(verifying)

    try {
      renderAdminItems()
      await screen.findByRole('button', { name: '驳回' })
      expect(screen.queryByLabelText('管理员推进目标状态')).toBeNull()
    } finally {
      mocks.isAdmin.value = false
    }
  })

  it('opens Bot Repair from a manual improvement instead of the legacy governance task', async () => {
    const active = detail()
    mocks.improvements.mockResolvedValue({ items: [active], nextCursor: null, statusCounts: { active: 1, inProgress: 0, resolved: 0, archived: 0 } })
    mocks.improvement.mockResolvedValue(active)

    const user = userEvent.setup()
    renderItems()

    await user.click(await screen.findByRole('button', { name: '进入 Bot 修复' }))
    expect(await screen.findByRole('dialog', { name: '任务修复' })).toBeVisible()
    expect(screen.queryByRole('radio', { name: /持续授权/ })).toBeNull()
    expect(screen.getByRole('button', { name: '发起修复' })).toBeDisabled()
    await user.type(screen.getByLabelText('修复方向'), '补充权限')
    await user.click(screen.getByRole('button', { name: '发起修复' }))
    expect(mocks.repairCreate).toHaveBeenCalledWith(51, expect.objectContaining({
      botId: 'bot-manual', repairDirection: '补充权限', persistAutoRepairGrant: false,
    }), expect.any(String))
    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('/evolve/repair-runs/RR-manual'))
    expect(mocks.updateImprovement).not.toHaveBeenCalled()
  })

  it('only links to the current repair while a manually assigned item is waiting for verification', async () => {
    const running = detail({
      status: 'IN_PROGRESS', latestEvolveTaskId: 'RR-current', latestEvolveTaskType: 'runtime_repair',
      latestEvolveTaskStatus: 'waiting_effect', latestRepairResult: { version: 2, outcome: 'unknown', summary: '等待验证' },
    })
    mocks.improvements.mockResolvedValue({ items: [running], nextCursor: null, statusCounts: { active: 0, inProgress: 1, resolved: 0, archived: 0 } })
    mocks.improvement.mockResolvedValue(running)
    const user = userEvent.setup()
    renderItems()

    await user.click(await screen.findByRole('button', { name: '查看修复进度' }))
    expect(screen.queryByRole('button', { name: /交给 Bot 修复|重新发起修复|我已自行修复/ })).not.toBeInTheDocument()
    expect(screen.queryByText(/上次修复未解决/)).not.toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent('/evolve/repair-runs/RR-current')
  })

  it('allows a new direction for a manual repair after an unresolved result', async () => {
    const active = detail({
      latestEvolveTaskId: 'RR-previous', latestEvolveTaskType: 'runtime_repair', latestEvolveTaskStatus: 'completed',
      latestRepairResult: { version: 2, outcome: 'need_more_info', summary: null },
    })
    mocks.improvements.mockResolvedValue({ items: [active], nextCursor: null, statusCounts: { active: 1, inProgress: 0, resolved: 0, archived: 0 } })
    mocks.improvement.mockResolvedValue(active)
    const user = userEvent.setup()
    renderItems()
    expect(await screen.findByText(/上次修复未解决.*缺少必要信息/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '重新发起修复' }))
    expect(await screen.findByLabelText('修复方向')).toBeVisible()
  })

  it.each(['STILL_PRESENT', 'PENDING', 'INSUFFICIENT_DATA'])('prioritizes a new repair over the previous %s verification', async verificationStatus => {
    const current = detail({
      status: 'IN_PROGRESS', verificationStatus, handledAt: 1,
      latestEvolveTaskId: 'RR-new', latestEvolveTaskType: 'runtime_repair',
      latestEvolveTaskStatus: 'running', latestRepairResult: null, appliedEvolveTaskId: 'RR-old',
    })
    mocks.improvements.mockResolvedValue({ items: [current], nextCursor: null, statusCounts: { active: 0, inProgress: 1, resolved: 0, archived: 0 } })
    mocks.improvement.mockResolvedValue(current)
    const user = userEvent.setup()
    renderItems()
    await user.click(await screen.findByRole('button', { name: '查看修复进度' }))
    expect(screen.queryByRole('button', { name: /重新发起修复|交给 Bot 修复|我已自行修复/ })).toBeNull()
    expect(screen.queryByText(/自动验收中|验收未通过|等待运行数据|验收后发现问题仍然出现/)).toBeNull()
    expect(screen.getByTestId('location')).toHaveTextContent('/evolve/repair-runs/RR-new')
  })

  it('submits manual verification after an unresolved result without applying the repair task', async () => {
    const active = detail({
      version: 5, latestEvolveTaskId: 'RR-previous', latestEvolveTaskType: 'runtime_repair', latestEvolveTaskStatus: 'completed',
      latestRepairResult: { version: 2, outcome: 'unresolved', summary: '需手动修改配置' },
    })
    mocks.improvements.mockResolvedValue({ items: [active], nextCursor: null, statusCounts: { active: 1, inProgress: 0, resolved: 0, archived: 0 } })
    mocks.improvement.mockResolvedValue(active)
    mocks.markHandled.mockClear().mockResolvedValue({ ...active, status: 'IN_PROGRESS', handledAt: 2, verificationStatus: 'PENDING', version: 6 })
    const user = userEvent.setup()
    renderItems()
    await user.click(await screen.findByRole('button', { name: '我已自行修复，开始验收' }))
    expect(mocks.markHandled).toHaveBeenCalledWith(51, 5)
    expect(await screen.findByText('自动验收中')).toBeVisible()
    expect(screen.queryByRole('button', { name: /重新发起修复|查看修复进度|我已自行修复/ })).toBeNull()
  })

  it('keeps verification for the resolved repair that was applied to the current item', async () => {
    const applied = detail({
      status: 'IN_PROGRESS', verificationStatus: 'PENDING', handledAt: 2,
      latestEvolveTaskId: 'RR-current', latestEvolveTaskType: 'runtime_repair', latestEvolveTaskStatus: 'completed',
      appliedEvolveTaskId: 'RR-current', latestRepairResult: { version: 4, outcome: 'resolved', summary: '配置已更新' },
    })
    mocks.improvements.mockResolvedValue({ items: [applied], nextCursor: null, statusCounts: { active: 0, inProgress: 1, resolved: 0, archived: 0 } })
    mocks.improvement.mockResolvedValue(applied)
    renderItems()
    await screen.findByRole('heading', { name: base.title })
    expect(screen.getAllByText('自动验收中').length).toBeGreaterThan(0)
    expect(screen.queryByRole('button', { name: /查看修复进度|我已自行修复|交给 Bot 修复/ })).toBeNull()
  })

  it('does not let an administrator advance an active repair before its result has been consumed', async () => {
    const pending = detail({
      latestEvolveTaskId: 'RR-current', latestEvolveTaskType: 'runtime_repair',
      latestEvolveTaskStatus: 'completed', latestRepairResult: null,
    })
    mocks.isAdmin.value = true
    mocks.adminImprovements.mockResolvedValue({ items: [pending], nextCursor: null, statusCounts: { active: 1, inProgress: 0, resolved: 0, archived: 0 } })
    mocks.adminImprovement.mockResolvedValue(pending)
    try {
      renderAdminItems()
      expect(await screen.findByRole('button', { name: '查看修复进度' })).toBeVisible()
      expect(screen.queryByLabelText('管理员推进目标状态')).toBeNull()
      expect(screen.queryByRole('button', { name: /推进到系统验收|发起修复/ })).toBeNull()
    } finally {
      mocks.isAdmin.value = false
    }
  })

  it('lets the Owner mark a manual improvement handled without starting a Bot repair', async () => {
    const active = detail()
    const verifying = detail({ status: 'IN_PROGRESS', handledAt: '2026-08-19T09:00:00Z', verificationStatus: 'PENDING', version: 2 })
    mocks.improvements.mockResolvedValue({ items: [active], nextCursor: null, statusCounts: { active: 1, inProgress: 0, resolved: 0, archived: 0 } })
    mocks.improvement.mockResolvedValue(active)
    mocks.markHandled.mockResolvedValue(verifying)

    const user = userEvent.setup()
    renderItems()

    await user.click(await screen.findByRole('button', { name: '我已自行修复，开始验收' }))
    expect(mocks.markHandled).toHaveBeenCalledWith(51, 1)
    expect(await screen.findByText(/已进入 Agent 自动验收/)).toBeInTheDocument()
    expect(screen.getByTestId('location')).not.toHaveTextContent('/evolve/new')
  })

  it('exposes manual repair controls after automatic verification fails', async () => {
    const failed = detail({
      status: 'ACTIVE',
      sourceType: 'ADMIN_RULE_ASSIGN_OWNER',
      actionType: 'ASSIGN_OWNER',
      handledAt: '2026-08-19T08:00:00Z',
      verificationStatus: 'STILL_PRESENT',
      version: 4,
    })
    const verifying = detail({
      status: 'IN_PROGRESS',
      sourceType: 'ADMIN_RULE_ASSIGN_OWNER',
      actionType: 'ASSIGN_OWNER',
      handledAt: '2026-08-19T09:00:00Z',
      verificationStatus: 'PENDING',
      version: 5,
    })
    mocks.improvements.mockResolvedValue({ items: [failed], nextCursor: null, statusCounts: { active: 1, inProgress: 0, resolved: 0, archived: 0 } })
    mocks.improvement.mockResolvedValue(failed)
    mocks.markHandled.mockResolvedValue(verifying)

    const user = userEvent.setup()
    renderItems()

    expect((await screen.findAllByText('自动修复未生效')).length).toBeGreaterThan(0)
    expect(screen.getByText(/自动修复未生效，请手动修复/)).toBeInTheDocument()
    const startButton = screen.getByRole('button', { name: '进入 Bot 修复' })
    expect(startButton).toBeInTheDocument()
    await user.click(startButton)
    expect(await screen.findByRole('dialog', { name: '任务修复' })).toBeVisible()
    expect(screen.queryByRole('radio', { name: /持续授权/ })).toBeNull()
  })

})
