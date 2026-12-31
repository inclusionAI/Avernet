/** @jest-environment jsdom */
import { WorkflowRunCard } from '@/components/Workspace/WorkflowRunCard';
import { overviewService } from '@/services/taskEscortParity/overviewService';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { useLoginRedirectStore } from '@/stores/loginRedirectStore';
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';

// Exercise the real reader, controller and HTTP notification queue. Only replace the network.
const originalFetch = global.fetch;
const request = jest.fn<ReturnType<typeof fetch>, Parameters<typeof fetch>>();
const run = { flow_id: 'run', workflow_id: 'wf', status: 'succeeded', node_count: 1 };
const nodes = [{ id: 1, flow_id: 'run', node_id: 'check', node_title: '核验', status: 'succeeded' }];
function json(status: number, data: unknown): Response {
  return {
    ok: status === 200,
    status,
    headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => data,
  } as Response;
}
function showCard() {
  render(
    <WorkflowRunCard
      reference={{ workflowId: 'wf', runId: 'run' }}
      authenticatedUserId="viewer"
      conversationKey="chat"
    />,
  );
}
beforeEach(() => {
  global.fetch = request.mockReset();
});
afterEach(() => {
  global.fetch = originalFetch;
  useErrorNotifyStore.getState().reset();
  useLoginRedirectStore.getState().reset();
});

test('a missing historical run offers inline retry without enqueueing a page error or reading nodes or topology', async () => {
  request.mockResolvedValue(json(404, { error: 'Run not found', code: 'NOT_FOUND' }));
  showCard();
  const alert = await screen.findByRole('alert');
  expect(useErrorNotifyStore.getState().queue).toEqual([]);
  expect(alert).toHaveTextContent('未找到这次工作流的运行记录。');
  expect(screen.getByRole('button', { name: '重试读取' })).toBeEnabled();
  expect(request).toHaveBeenCalledTimes(1);
});

test('an unavailable historical snapshot does not replace recorded progress or trigger a page error', async () => {
  request
    .mockResolvedValueOnce(json(200, { run, nodes }))
    .mockResolvedValueOnce(json(200, nodes))
    .mockResolvedValueOnce(json(409, { error: 'Snapshot identity unavailable' }));
  showCard();
  expect(await screen.findByText('核验')).toBeVisible();
  expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '100');
  expect(request.mock.calls.map(([url]) => url)).toEqual([
    '/openapi/v1/harnessflow/api/runs/run?user_id=viewer',
    '/openapi/v1/harnessflow/api/runs/run/nodes?user_id=viewer&full=true',
    '/openapi/v1/harnessflow/api/runs/run/workflow-snapshot',
  ]);
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(useErrorNotifyStore.getState().queue).toEqual([]);
});

test('node errors stay inline while unrelated run list errors retain the normal notification policy', async () => {
  request.mockResolvedValueOnce(json(200, { run, nodes })).mockResolvedValue(json(503, { message: '服务暂不可用' }));
  showCard();
  expect(await screen.findByRole('alert')).toHaveTextContent('服务暂不可用');
  expect(useErrorNotifyStore.getState().queue).toEqual([]);
  await expect(overviewService.runs({ workflowId: 'wf', user_id: 'viewer' })).rejects.toMatchObject({ status: 503 });
  expect(useErrorNotifyStore.getState().queue).toEqual([expect.objectContaining({ message: '服务暂不可用' })]);
});

test('run requests still invoke the global login gate on 401', async () => {
  request.mockResolvedValue(json(401, { error: 'Unauthorized' }));
  showCard();
  await screen.findByRole('alert');
  expect(useLoginRedirectStore.getState().pendingLogin).toBeDefined();
  expect(useErrorNotifyStore.getState().queue).toEqual([]);
});
