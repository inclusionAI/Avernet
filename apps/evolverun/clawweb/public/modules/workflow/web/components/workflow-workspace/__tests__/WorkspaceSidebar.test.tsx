import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import Sidebar from '../Sidebar'

function renderSidebar(isAdmin: boolean) {
  render(
    <MemoryRouter>
      <Sidebar
        activeView="diagnosis"
        onViewChange={vi.fn()}
        isAdmin={isAdmin}
        hasWorkflow
        counts={{ diagnosis: 7, remedies: 1 }}
      />
    </MemoryRouter>,
  )
}

describe('task escort workspace sidebar', () => {
  it('offers a compact editor rail without losing accessible navigation labels', () => {
    const change = vi.fn()
    render(<Sidebar compact activeView="editor" onViewChange={change} isAdmin={false} hasWorkflow />)
    expect(screen.getByLabelText('任务护航导航')).toHaveClass('w-[68px]')
    expect(screen.getByText('TASK GUARD').parentElement).toHaveClass('sr-only')
    const overview = screen.getByRole('button', { name: '运行概览' })
    expect(overview).toHaveAttribute('title', '运行概览')
    fireEvent.click(overview)
    expect(change).toHaveBeenCalledWith('overview')
  })

  it('puts the administrator dashboard and workflow views in one navigation', () => {
    renderSidebar(true)

    expect(screen.getByText('TASK GUARD')).toBeInTheDocument()
    expect(screen.getByText('分析与改进')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /数据大盘/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Guardian RSI 全局' })).toBeInTheDocument()
    const activeItem = screen.getByRole('button', { name: /问题与优化.*7/ })
    expect(activeItem).toHaveAttribute('aria-current', 'page')
    expect(activeItem.querySelector('.bg-primary')).toBeInTheDocument()
    expect(within(activeItem).getByText('7')).toHaveClass('rounded-full')
    expect(screen.queryByRole('button', { name: /优化建议/ })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /可复用经验.*1/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /编辑器/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /管理设置/ })).toBeInTheDocument()
  })

  it('does not expose the global dashboard entry to a personal user', () => {
    renderSidebar(false)

    expect(screen.queryByRole('button', { name: /数据大盘/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /上下文压缩实验/ })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /问题与优化.*7/ })).toBeInTheDocument()
  })

  it('uses one consistent SVG icon system for workspace modules', () => {
    renderSidebar(true)

    for (const name of ['数据大盘', 'Guardian RSI 全局', '运行概览', '上下文压缩', '上下文压缩实验', '问题与优化 7', '可复用经验 1', '编辑器', '管理设置']) {
      const icon = screen.getByRole('button', { name }).querySelector('svg')
      expect(icon).toBeInTheDocument()
      expect(icon).toHaveAttribute('aria-hidden', 'true')
      expect(icon).toHaveClass('h-4', 'w-4')
    }
  })

  it('keeps workflow switching out of the navigation sidebar', () => {
    renderSidebar(true)

    expect(screen.queryByText('当前工作流')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /技术调研.*tech-research/ })).not.toBeInTheDocument()
  })
})

it('shows the workbench to a personal user even without a selected workflow', () => {
  const change = vi.fn()
  render(<Sidebar activeView="overview" onViewChange={change} isAdmin={false} hasWorkflow={false} />)
  fireEvent.click(screen.getByRole('button', { name: '工作台' }))
  expect(change).toHaveBeenCalledWith('workbench')
  expect(screen.queryByRole('button', { name: '数据大盘' })).not.toBeInTheDocument()
})

it.each([true, false])('puts the experiment in global navigation without a selected workflow (platform admin: %s)', (isAdmin) => {
  const change = vi.fn()
  render(<Sidebar activeView="overview" onViewChange={change} isAdmin={isAdmin} isBenchAdmin={!isAdmin} hasWorkflow={false} />)
  const globalGroup = within(screen.getByText('全局').parentElement!)
  fireEvent.click(globalGroup.getByRole('button', { name: '上下文压缩实验' }))
  expect(change).toHaveBeenCalledWith('compression-experiment')
  expect(screen.queryByRole('button', { name: '上下文压缩' })).not.toBeInTheDocument()
})

it('puts the workbench immediately after the dashboard for an admin', () => {
  renderSidebar(true)
  const labels = screen.getAllByRole('button').map(button => button.getAttribute('aria-label'))
  expect(labels.indexOf('工作台')).toBe(labels.indexOf('数据大盘') + 1)
})
