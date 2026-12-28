import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

// Negative counterexample pair for the auto-fired lessons query: a user
// viewing a shared-Bot run of a restricted workflow has run scope but no
// owner-level workflow view grant. The lessons GET must stay disabled (no
// guaranteed-403 request) and the panel must degrade with a note; an
// authorized user keeps the normal lessons view, and a pending access probe
// keeps the query off as well (fail-closed).

const lessonsSpy = vi.fn(() => ({ data: undefined, isLoading: false }))
let workflowAccess: { canView: boolean; isFetched: boolean } = { canView: false, isFetched: true }

vi.mock('../../../api/hooks', () => ({
  useEvolveLessons: (params: { workflowId?: string; limit?: number; enabled?: boolean }) => lessonsSpy(params),
  useWorkflowAccess: (workflowId: string | null) => ({
    data: workflowId && workflowAccess.isFetched
      ? { workflowId, canView: workflowAccess.canView, canEdit: workflowAccess.canView, canExecute: workflowAccess.canView, canDeploy: false }
      : undefined,
    isFetched: workflowAccess.isFetched,
  }),
}))

import RemediesPanel from '../RemediesPanel'

function renderPanel() {
  render(<RemediesPanel workflowId="wf-shared-restricted" />)
}

describe('remedies panel lessons access gating', () => {
  it('keeps the lessons query disabled and degrades the panel when the user lacks workflow view access', () => {
    workflowAccess = { canView: false, isFetched: true }
    renderPanel()

    expect(lessonsSpy).toHaveBeenCalled()
    const lessonsArgs = lessonsSpy.mock.calls.at(-1)![0] as { workflowId?: string; limit?: number; enabled?: boolean }
    expect(lessonsArgs.workflowId).toBe('wf-shared-restricted')
    expect(lessonsArgs.limit).toBe(100)
    expect(lessonsArgs.enabled).toBe(false)
    expect(screen.getByText('当前账号对该工作流的经验数据无查看权限')).toBeInTheDocument()
  })

  it('fires the lessons query when workflow view access is granted', () => {
    lessonsSpy.mockClear()
    workflowAccess = { canView: true, isFetched: true }
    renderPanel()

    const lessonsArgs = lessonsSpy.mock.calls.at(-1)![0] as { workflowId?: string; enabled?: boolean }
    expect(lessonsArgs.workflowId).toBe('wf-shared-restricted')
    expect(lessonsArgs.enabled).toBe(true)
    expect(screen.queryByText('当前账号对该工作流的经验数据无查看权限')).not.toBeInTheDocument()
    // Default knowledge empty state stays visible for authorized users.
    expect(screen.getByText('还没有可复用经验')).toBeInTheDocument()
  })

  it('keeps the lessons query off while the access probe is pending (fail-closed)', () => {
    lessonsSpy.mockClear()
    workflowAccess = { canView: true, isFetched: false }
    renderPanel()

    const lessonsArgs = lessonsSpy.mock.calls.at(-1)![0] as { workflowId?: string; enabled?: boolean }
    expect(lessonsArgs.enabled).toBe(false)
    expect(screen.queryByText('当前账号对该工作流的经验数据无查看权限')).not.toBeInTheDocument()
  })
})
