import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

const dashboardMock = vi.hoisted(() => vi.fn(() => <div data-testid="workflow-compression-dashboard" />))

vi.mock('../../CompressionPanel', () => ({
  WorkflowCompressionDashboard: dashboardMock,
}))

import WorkflowCompressionView from '../WorkflowCompressionView'

describe('WorkflowCompressionView', () => {
  afterEach(() => {
    vi.useRealTimers()
    dashboardMock.mockClear()
  })

  it('keeps the selected workflow and forwards the chosen time window', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-25T12:00:00+08:00'))

    render(<WorkflowCompressionView workflowId="perception-ticket-realtime" />)

    expect(dashboardMock.mock.lastCall?.[0]).toEqual(expect.objectContaining({ workflowId: 'perception-ticket-realtime' }))
    const defaultWindow = dashboardMock.mock.lastCall?.[0] as { from: number; to: number }
    expect(defaultWindow.to - defaultWindow.from).toBe(7 * 86_400)

    fireEvent.click(screen.getByRole('button', { name: '昨天' }))
    const yesterdayWindow = dashboardMock.mock.lastCall?.[0] as { from: number; to: number }
    expect(yesterdayWindow.to - yesterdayWindow.from).toBe(86_399)

    fireEvent.click(screen.getByRole('button', { name: '近 30 天' }))
    const monthWindow = dashboardMock.mock.lastCall?.[0] as { from: number; to: number }
    expect(monthWindow.to - monthWindow.from).toBe(30 * 86_400)
  })
})
