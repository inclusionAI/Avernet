import { summarizeWorkflowRun } from '@/domain/taskEscortParity/runProgress';
import { projectWorkflowRunCard } from '@/domain/workflowRunCard/projection';
import { backendRequest } from '@/services/backendApi/httpClient';
import { overviewService } from '@/services/taskEscortParity/overviewService';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
const request = jest.mocked(backendRequest);
const node = { id: 'start', title: 'Start', executor: { type: 'bot', extra: 'not public' }, dependsOn: [] };
const signal = new AbortController().signal;
beforeEach(() => request.mockReset());

test('uses the session-authorized run-bound immutable topology route with no query/global identity; projects only topology', async () => {
  request.mockResolvedValue({ data: { nodes: [{ ...node, prompt: 'not public' }] } });
  await expect(overviewService.runSnapshot('r?#', 'viewer', signal)).resolves.toEqual([
    { id: 'start', title: 'Start', dependsOn: [] },
  ]);
  expect(request).toHaveBeenCalledWith('/openapi/v1/harnessflow/api/runs/r%3F%23/workflow-snapshot', {
    method: 'GET',
    signal,
    injectUserId: false,
    retryOnTransient: false,
    suppressErrorNotification: true,
  });
});

test.each([
  null,
  { nodes: null },
  { nodes: [node, node] },
  { nodes: [{ ...node, id: ' ' }] },
  { nodes: [{ ...node, dependsOn: [14] }] },
  { nodes: [{ ...node, executor: null }] },
  { success: false, message: 'denied', data: { nodes: [node] } },
])('rejects invalid topology without a draft fallback', async (response) => {
  request.mockResolvedValue(response);
  await expect(overviewService.runSnapshot('r', 'viewer', signal)).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(1);
});

test.each(['', 'me', 'bot:viewer'])('does not read on missing or non-human caller %s', async (caller) => {
  await expect(overviewService.runSnapshot('r', caller, signal)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
});

const run = { flow_id: 'r', workflow_id: 'w', status: 'running', node_count: 3 };
const row = (id: number, node_id: string, attempt: number, status: string) => ({
  id,
  flow_id: 'r',
  node_id,
  attempt,
  status,
});

test('includes older executed nodes missing from the 500-attempt page in both the formal and card projections', async () => {
  const many = Array.from({ length: 500 }, (_, i) => row(i + 5, 'retry', i + 1, 'running'));
  const finished = row(1, 'start', 1, 'succeeded');
  request
    .mockResolvedValueOnce({ run, nodes: [finished, { ...many[499], status: 'failed' }] })
    .mockResolvedValueOnce(many);
  const detail = await overviewService.runDetail('w', 'r', { user_id: 'viewer' }, signal);
  const formal = summarizeWorkflowRun(detail);
  expect(formal).toMatchObject({ total: 3, succeeded: 1, failed: 0 });
  expect(projectWorkflowRunCard(detail, [{ id: 'start', title: 'start', dependsOn: [] }])).toMatchObject({
    progressPercent: 33,
    nodes: [
      { nodeId: 'start', status: 'succeeded' },
      { nodeId: 'retry', attempt: 500, status: 'running' },
    ],
  });
});

test('rejects cross-run evidence even in the supplemental latest-node response', async () => {
  request
    .mockResolvedValueOnce({
      run,
      nodes: [{ ...row(1, 'x', 1, 'running'), flow_id: 'other' }],
    })
    .mockResolvedValueOnce(Array.from({ length: 500 }, (_, i) => row(i, 'x', i + 1, 'running')));
  await expect(overviewService.runDetail('w', 'r', { user_id: 'viewer' }, signal)).rejects.toThrow(/不属于/);
});
