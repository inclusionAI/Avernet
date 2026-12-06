/** @jest-environment jsdom */
import { WorkflowRunCard } from '@/components/Workspace/WorkflowRunCard';
import { mapOverviewDetailedRun, mapOverviewNode } from '@/services/taskEscortParity/overviewMapper';
import { overviewService } from '@/services/taskEscortParity/overviewService';
import '@testing-library/jest-dom';
import { render, screen, within } from '@testing-library/react';

jest.mock('@/services/taskEscortParity/overviewService', () => ({ overviewService: { runDetail: jest.fn() } }));

test('renders the initiating bot, per-node elapsed time and the accessible details trigger', async () => {
  (overviewService.runDetail as jest.Mock).mockResolvedValue({
    run: mapOverviewDetailedRun({
      flow_id: 'one',
      workflow_id: 'wf',
      workflow_title: '风险处置',
      status: 'succeeded',
      origin_bot_id: 'risk-bot',
      node_count: 1,
    }),
    nodes: [
      mapOverviewNode({
        flow_id: 'one',
        node_id: 'check',
        node_title: '输入校验',
        status: 'succeeded',
        duration_ms: 1250,
      }),
    ],
  });
  render(
    <WorkflowRunCard
      reference={{ workflowId: 'wf', runId: 'one' }}
      authenticatedUserId="viewer"
      conversationKey="s1"
      onOpenWorkflowRun={() => undefined}
    />,
  );
  expect(await screen.findByRole('heading', { name: '工作流 · 风险处置' })).toBeVisible();
  expect(screen.getByText(/触发 Bot：risk-bot/)).toBeVisible();
  const nodes = screen.getByRole('list', { name: '节点最新尝试状态' });
  expect(within(nodes).getByText('输入校验')).toBeVisible();
  expect(within(nodes).getByText('成功 · 1.3s')).toBeVisible();
  expect(screen.getByRole('button', { name: '查看详情' })).toHaveAttribute('aria-haspopup', 'dialog');
});
