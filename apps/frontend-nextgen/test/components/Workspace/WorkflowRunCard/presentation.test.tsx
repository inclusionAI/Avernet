/** @jest-environment jsdom */
import { WorkflowRunCard } from '@/components/Workspace/WorkflowRunCard';
import type { WorkflowRunReference } from '@/domain/workflowRunCard';
import { mapOverviewDetailedRun, mapOverviewNode } from '@/services/taskEscortParity/overviewMapper';
import { overviewService } from '@/services/taskEscortParity/overviewService';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, within } from '@testing-library/react';

// Exercise the real card, reader, and projection; only the two server reads are replaced.
jest.mock('@/services/taskEscortParity/overviewService', () => ({
  overviewService: { runDetail: jest.fn(), runSnapshot: jest.fn() },
}));
const read = jest.mocked(overviewService.runDetail);
const snapshot = jest.mocked(overviewService.runSnapshot);
const reference: WorkflowRunReference = { workflowId: 'wf', runId: 'one' };
const run = (status: string, fields = {}) =>
  mapOverviewDetailedRun({
    flow_id: reference.runId,
    workflow_id: reference.workflowId,
    workflow_title: '风险处置',
    status,
    ...fields,
  });
const node = (id: string, status: string, fields = {}) =>
  mapOverviewNode({
    flow_id: reference.runId,
    node_id: id,
    status,
    ...fields,
  });
function show(authenticatedUserId: string | null = 'viewer') {
  const open = jest.fn();
  render(
    <WorkflowRunCard
      reference={reference}
      authenticatedUserId={authenticatedUserId}
      conversationKey="s1"
      onOpenWorkflowRun={open}
    />,
  );
  return open;
}
const tick = (ms: number) =>
  act(async () => {
    await jest.advanceTimersByTimeAsync(ms);
  });
const timeline = () => within(screen.getByRole('list', { name: '节点最新尝试状态' }));
const progress = () => screen.getByRole('progressbar', { name: '节点进度' });

beforeEach(() => {
  read.mockReset();
  snapshot.mockReset().mockRejectedValue(new Error('运行快照不可用'));
});
afterEach(() => jest.useRealTimers());

test('renders a live run in definition order and updates the same card and detail action at completion', async () => {
  jest.useFakeTimers();
  snapshot.mockResolvedValue([
    { id: 'start', title: '开始', dependsOn: [] },
    { id: 'judge', title: '阈值判断', dependsOn: ['start'] },
    { id: 'finish', title: '归档', dependsOn: ['judge'] },
  ]);
  const fields = { origin_bot_id: 'risk-bot', workflow_version: 3, node_count: 3 };
  const start = node('start', 'succeeded', { duration_ms: 1250 });
  read
    .mockResolvedValueOnce({
      run: run('running', fields),
      nodes: [
        node('judge', 'failed', { attempt: 1, duration_ms: 220 }),
        start,
        node('judge', 'running', { attempt: 2, duration_ms: 300 }),
      ],
    })
    .mockResolvedValueOnce({
      run: run('succeeded', { ...fields, total_duration_ms: 4300, total_token_usage: 1267 }),
      nodes: [start, node('judge', 'succeeded', { attempt: 2, duration_ms: 900 }), node('finish', 'succeeded')],
    });
  const open = show();
  await tick(0);
  expect(screen.getByRole('heading', { name: '工作流 · 风险处置' })).toBeVisible();
  expect(screen.getByText('WORKFLOW RUN')).toBeVisible();
  expect(screen.getByText(/触发 Bot：risk-bot/)).toBeVisible();
  expect(screen.getByText('V3')).toBeVisible();
  expect(screen.getByText(/正在执行：阈值判断/)).toBeVisible();
  expect(screen.getByText('33%')).toBeVisible();
  expect(progress()).toHaveAttribute('aria-valuenow', '33');
  const [first, current, upcoming] = timeline().getAllByRole('listitem');
  expect(first).toHaveTextContent('开始');
  expect(first).toHaveTextContent('1.3s');
  expect(current).toHaveTextContent('阈值判断');
  expect(within(current).getByRole('img', { name: '阈值判断：运行中' })).toBeVisible();
  expect(within(current).getByText('300ms')).toHaveClass('whitespace-nowrap');
  expect(within(current).queryByText(/运行中/)).not.toBeInTheDocument();
  expect(current).toHaveTextContent('尝试 2');
  expect(current).not.toHaveTextContent(/失败|220ms/);
  expect(upcoming).toHaveTextContent('归档');
  expect(within(upcoming).getByRole('img', { name: '归档：暂无执行记录' })).toBeVisible();
  expect(within(upcoming).getByText('—')).toBeVisible();
  expect(upcoming).toHaveTextContent('耗时未上报');
  expect(screen.queryByText(/token/i)).not.toBeInTheDocument();
  const details = screen.getByRole('button', { name: '查看详情' });
  expect(details).toHaveAttribute('aria-haspopup', 'dialog');
  await tick(5000);
  expect(screen.getByText('100%')).toBeVisible();
  expect(progress()).toHaveAttribute('aria-valuenow', '100');
  expect(screen.queryByText(/正在执行/)).not.toBeInTheDocument();
  expect(timeline().getByText('900ms')).toBeVisible();
  expect(screen.getByText('4.3s')).toBeVisible();
  expect(screen.getByText('1,267')).toBeVisible();
  expect(screen.getByRole('button', { name: '查看详情' })).toBe(details);
  fireEvent.click(details);
  expect(open).toHaveBeenCalledWith(reference);
  await tick(15000);
  expect(read).toHaveBeenCalledTimes(2);
});

test('snapshot failure still shows recorded executions without inventing a total or percentage', async () => {
  read.mockResolvedValue({
    run: run('failed', { workflow_version: -1, total_token_usage: 0, total_duration_ms: 0 }),
    nodes: [node('validate', 'failed')],
  });
  show();
  expect(await screen.findByText('未绑定发布版本')).toBeVisible();
  expect(timeline().getAllByRole('listitem')).toHaveLength(1);
  expect(timeline().getByText('validate')).toBeVisible();
  expect(screen.getByText('进度未知')).toBeVisible();
  expect(progress()).not.toHaveAttribute('aria-valuenow');
  expect(screen.getByText('0ms')).toBeVisible();
  expect(screen.getByText('0')).toBeVisible();
});

test('missing identity never reads data or enables details', () => {
  show(null);
  expect(screen.getByRole('alert')).toHaveTextContent('缺少已认证用户身份');
  expect(screen.getByRole('button', { name: '查看详情' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: '重试读取' })).not.toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
  expect(snapshot).not.toHaveBeenCalled();
});

test('a failed poll marks retained evidence stale and exposes a working retry, not a completed run', async () => {
  jest.useFakeTimers();
  read
    .mockResolvedValueOnce({ run: run('running', { node_count: 2 }), nodes: [node('verify', 'running')] })
    .mockRejectedValueOnce(new Error('连接已中断'))
    .mockResolvedValueOnce({ run: run('failed', { node_count: 2 }), nodes: [node('verify', 'failed')] });
  show();
  await tick(0);
  await tick(5000);
  expect(screen.getByRole('alert')).toHaveTextContent('进度可能已过期');
  expect(timeline().getByRole('img', { name: 'verify：运行中' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
  await tick(0);
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(timeline().getByRole('img', { name: 'verify：失败' })).toBeVisible();
  expect(progress()).toHaveAttribute('aria-valuenow', '50');
});

test('parallel siblings and execution-only nodes are not linked as a sequential chain', async () => {
  snapshot.mockResolvedValue([
    { id: 'begin', title: '接收', dependsOn: [] },
    { id: 'left', title: '初审', dependsOn: ['begin'] },
    { id: 'right', title: '核验', dependsOn: ['begin'] },
    { id: 'join', title: '汇总', dependsOn: ['left', 'right'] },
  ]);
  read.mockResolvedValue({ run: run('running'), nodes: [node('dynamic', 'running')] });
  show();
  await screen.findByText('汇总');
  const connectors = timeline()
    .getAllByRole('listitem')
    .map((item) => !!item.querySelector('[data-timeline-connector]'));
  expect(connectors).toEqual([true, false, true, false, false]);
});

test('a status marker exposes its full tooltip on focus; missing, unknown and pending executions stay distinct', async () => {
  snapshot.mockResolvedValue(['planned', 'reported', 'next'].map((id) => ({ id, title: id, dependsOn: [] })));
  read.mockResolvedValue({ run: run('waiting'), nodes: [node('reported', 'unrecognized'), node('next', 'pending')] });
  show();
  const noRecord = await screen.findByRole('img', { name: 'planned：暂无执行记录' });
  const unknown = timeline().getByRole('img', { name: 'reported：未知状态：unrecognized' });
  expect(timeline().getByRole('img', { name: 'next：待执行' })).toBeVisible();
  expect(noRecord).not.toBe(unknown);
  expect(timeline().getAllByText('—')).toHaveLength(3);
  act(() => unknown.focus());
  expect(await screen.findByRole('tooltip')).toHaveTextContent('reported：未知状态：unrecognized');
});
