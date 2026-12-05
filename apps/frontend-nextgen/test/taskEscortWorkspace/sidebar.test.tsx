/** @jest-environment jsdom */
import type { PageId } from '@/domain/taskEscortWorkspace/types';
import { WorkspaceNavigation } from '@/pages/TaskEscort/Navigation';
import '@testing-library/jest-dom';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { readFileSync } from 'fs';
import path from 'path';
import { useState } from 'react';

const legacyWidthKey = 'task-escort.sidebar-width';
const navigate = jest.fn();
const labels = ['运行概览', '问题与优化', '可复用经验', '工作台', '编辑器', '管理设置'];
function Harness({ initialPage = 'runs' }: { initialPage?: PageId }) {
  const [page, setPage] = useState(initialPage);
  return (
    <WorkspaceNavigation
      page={page}
      navigate={(next) => {
        navigate(next);
        setPage(next);
      }}
    />
  );
}
const tab = (name: string) => within(screen.getByRole('tablist', { name: '任务护航导航' })).getByRole('tab', { name });

beforeEach(() => {
  localStorage.clear();
  navigate.mockClear();
});
afterEach(() => {
  cleanup();
  jest.restoreAllMocks();
});

it('renders the six DEMO destinations as horizontal tabs, not a branded secondary sidebar', () => {
  const { container } = render(<Harness />);
  const list = screen.getByRole('tablist', { name: '任务护航导航' });
  expect(list).toHaveAttribute('aria-orientation', 'horizontal');
  const tabs = within(list).getAllByRole('tab');
  expect(tabs).toHaveLength(6);
  labels.forEach((label, index) => expect(tabs[index]).toHaveAccessibleName(label));
  expect(tab('运行概览')).toHaveAttribute('aria-selected', 'true');
  expect(tab('运行概览')).toHaveAttribute('tabindex', '0');
  expect(tab('管理设置')).toHaveAttribute('tabindex', '-1');
  expect(within(list).queryByRole('tab', { name: '数据大盘' })).not.toBeInTheDocument();
  expect(screen.queryByRole('complementary')).not.toBeInTheDocument();
  expect(screen.queryByRole('separator')).not.toBeInTheDocument();
  expect(container.querySelector('.guard-sidebar, .guard-brand, .guard-sidebar-resize')).toBeNull();
  expect(container.querySelector('[style*="--guard-sidebar-width"]')).toBeNull();
  expect(screen.queryByText('TASK GUARD')).not.toBeInTheDocument();
});

it('keeps unconnected workbench disabled with an accessible real-read/write explanation and no sample count', async () => {
  const user = userEvent.setup();
  render(<Harness />);
  const workbench = tab('工作台');
  expect(workbench).toBeDisabled();
  expect(workbench).toHaveAttribute('aria-selected', 'false');
  expect(workbench).toHaveAttribute('tabindex', '-1');
  expect(workbench).toHaveAccessibleDescription(/未接入|尚未接入|暂未接入/);
  expect(workbench).toHaveAccessibleDescription(/读写/);
  expect(workbench.textContent?.trim()).toBe('工作台');
  await user.click(workbench);
  expect(navigate).not.toHaveBeenCalled();
  expect(tab('运行概览')).toHaveAttribute('aria-selected', 'true');
});

it.each([
  ['运行概览', 'runs'],
  ['问题与优化', 'issues'],
  ['可复用经验', 'experiences'],
  ['编辑器', 'editor'],
  ['管理设置', 'settings'],
])('clicking %s navigates to its own real destination', async (label, page) => {
  const user = userEvent.setup();
  render(<Harness initialPage="issues" />);
  await user.click(tab(label));
  expect(navigate).toHaveBeenLastCalledWith(page);
  expect(tab(label)).toHaveAttribute('aria-selected', 'true');
  expect(screen.getAllByRole('tab', { selected: true })).toHaveLength(1);
});

it('arrows wrap, Home/End select boundaries and all keyboard paths skip the disabled workbench', async () => {
  const user = userEvent.setup();
  render(<Harness />);
  await user.tab();
  expect(tab('运行概览')).toHaveFocus();
  const moves = [
    ['{ArrowLeft}', '管理设置', 'settings'],
    ['{ArrowRight}', '运行概览', 'runs'],
    ['{End}', '管理设置', 'settings'],
    ['{Home}', '运行概览', 'runs'],
    ['{ArrowRight}', '问题与优化', 'issues'],
    ['{ArrowRight}', '可复用经验', 'experiences'],
    ['{ArrowRight}', '编辑器', 'editor'],
    ['{ArrowLeft}', '可复用经验', 'experiences'],
  ];
  for (const [key, label, page] of moves) {
    await user.keyboard(key);
    expect(tab(label)).toHaveFocus();
    expect(tab(label)).toHaveAttribute('aria-selected', 'true');
    expect(tab(label)).toHaveAttribute('tabindex', '0');
    expect(navigate).toHaveBeenLastCalledWith(page);
    expect(screen.getAllByRole('tab', { selected: true })).toHaveLength(1);
    expect(tab('工作台')).toHaveAttribute('tabindex', '-1');
  }
  expect(navigate).not.toHaveBeenCalledWith('workbench');
});

it.each(['220', '264', '320', '360', '9999', 'garbage'])(
  'ignores the old persisted sidebar width %s instead of reserving or resizing a secondary column',
  (stored) => {
    localStorage.setItem(legacyWidthKey, stored);
    const read = jest.spyOn(Storage.prototype, 'getItem');
    const write = jest.spyOn(Storage.prototype, 'setItem');
    const { container, rerender } = render(<WorkspaceNavigation page="runs" navigate={navigate} />);
    expect(read).not.toHaveBeenCalledWith(legacyWidthKey);
    rerender(<WorkspaceNavigation page="editor" navigate={navigate} />);
    expect(read).not.toHaveBeenCalledWith(legacyWidthKey);
    expect(write).not.toHaveBeenCalled();
    expect(container.querySelector('aside, .guard-sidebar, .guard-brand, .guard-sidebar-resize')).toBeNull();
    expect(container.querySelector('[style*="--guard-sidebar-width"]')).toBeNull();
    expect(screen.queryByRole('separator')).not.toBeInTheDocument();
    expect(tab('编辑器')).toHaveAttribute('aria-selected', 'true');
  },
);

it('storage access failures cannot disable workspace tabs', () => {
  jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
    throw new Error('blocked');
  });
  jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
    throw new Error('quota');
  });
  render(<Harness />);
  fireEvent.click(tab('问题与优化'));
  expect(navigate).toHaveBeenCalledWith('issues');
  expect(tab('问题与优化')).toHaveAttribute('aria-selected', 'true');
});

it('keeps an independent visible focus outline for selected and unselected workspace tabs', () => {
  const styles = readFileSync(path.join(__dirname, '../../src/pages/TaskEscort/styles.css'), 'utf8');
  const focusRule = styles.match(/\.task-escort-workspace \.workspace-tab:focus-visible\s*\{([^}]+)\}/)?.[1];
  expect(focusRule).toBeDefined();
  expect(focusRule).toMatch(/outline:\s*2px solid hsl\(var\(--ring\)\)/);
  expect(focusRule).toMatch(/outline-offset:\s*-3px/);
});
