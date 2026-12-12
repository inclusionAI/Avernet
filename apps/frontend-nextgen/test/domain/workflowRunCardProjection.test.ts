import { latestRunNodes, summarizeWorkflowRun } from '@/domain/taskEscortParity/runProgress';
import { projectWorkflowRunCard } from '@/domain/workflowRunCard/projection';
import { mapOverviewDetailedRun, mapOverviewNode } from '@/services/taskEscortParity/overviewMapper';

const run = (fields = {}) => mapOverviewDetailedRun({ workflow_id: 'wf', flow_id: 'r', status: 'running', ...fields });
const node = (node_id: string, status: string, attempt = 1, fields = {}) =>
  mapOverviewNode({ flow_id: 'r', node_id, status, attempt, ...fields });
const spec = (id: string, ...dependsOn: string[]) => ({ id, title: `Spec ${id}`, dependsOn });

test('matches formal detail counts and latest attempts; joins historical DAG without manufacturing execution', () => {
  const detail = {
    run: run({ node_count: 6, succeeded_count: 5 }),
    nodes: [
      node('left', 'running', 2, { node_title: 'Actual left', progress_message: '检查中', duration_ms: 0 }),
      node('right', 'running'),
      node('failed', 'failed', 1, { error_text: 'Timeout' }),
      node('left', 'failed', 1, { error_text: 'old error' }),
      node('left', 'succeeded', 2),
      node('injected', 'waiting', 1, { progress_message: '等待人工审核' }),
      node('start', 'succeeded'),
    ],
  };
  const dag = [
    spec('start'),
    spec('left', 'start'),
    spec('right', 'start'),
    spec('failed'),
    spec('join', 'left', 'right'),
  ];
  const projection = projectWorkflowRunCard(detail, dag);
  const formal = summarizeWorkflowRun(detail);
  expect(projection).toMatchObject({
    succeeded: formal.succeeded,
    failed: formal.failed,
    total: formal.total,
    progressPercent: 33,
    hasSnapshot: true,
  });
  expect(projection.nodes.map((n) => n.nodeId)).toEqual(['start', 'left', 'right', 'failed', 'join', 'injected']);
  expect(projection.nodes.filter((n) => n.status === 'running').map((n) => n.nodeId)).toEqual(['left', 'right']);
  expect(projection.nodes[1]).toMatchObject({
    title: 'Actual left',
    attempt: 2,
    durationMs: 0,
    progress: '检查中',
    error: null,
  });
  expect(projection.nodes[3]).toMatchObject({ title: 'Spec failed', status: 'failed', error: 'Timeout' });
  expect(projection.nodes[4]).toEqual({
    nodeId: 'join',
    title: 'Spec join',
    status: null,
    attempt: null,
    durationMs: null,
    progress: null,
    error: null,
    dependsOn: ['left', 'right'],
  });
  expect(projection.nodes[5]).toMatchObject({ status: 'waiting', progress: '等待人工审核', dependsOn: null });
});

test('keeps execution-only rows without guessing dependencies, counts, or completion from a terminal run', () => {
  const detail = { run: run({ status: 'succeeded' }), nodes: [node('x', 'blocked'), node('y', 'new-status')] };
  expect(projectWorkflowRunCard(detail, null)).toMatchObject({
    hasSnapshot: false,
    progressPercent: null,
    total: null,
    nodes: [
      { nodeId: 'x', status: 'blocked', dependsOn: null },
      { nodeId: 'y', status: 'new-status', dependsOn: null },
    ],
  });
  expect(projectWorkflowRunCard(detail, [spec('z')])).toMatchObject({ total: 3, progressPercent: 0 });
});

test.each([
  [{}, null],
  [{ node_count: 0, failed_count: 0, succeeded_count: 0 }, null],
  [{ node_count: 4, failed_count: 1 }, null],
  [{ node_count: 4, failed_count: 0, succeeded_count: 0 }, 0],
  [{ node_count: 4, succeeded_count: 3, failed_count: 1 }, 100],
  [{ node_count: 2, succeeded_count: 3, failed_count: 0 }, null],
  [{ node_count: 200, succeeded_count: 199, failed_count: 0 }, 99],
])('uses only coherent reported counts when no attempts are available: %j', (fields, expected) => {
  expect(projectWorkflowRunCard({ run: run(fields), nodes: [] }, null).progressPercent).toBe(expected);
});

test('the summary and card share per-node selection; legacy parallel nodes keep their latest attempts', () => {
  const recovered = { ...node('a', 'running', 1), id: '123', serverLatest: true as const };
  const waiting = node('b', 'waiting', 5);
  const older = node('a', 'failed', 12);
  const nodes = [older, waiting, recovered, node('b', 'failed', 4)];
  const detail = { run: run({ node_count: 2 }), nodes };
  expect(latestRunNodes(nodes)).toEqual([recovered, waiting]);
  expect(latestRunNodes([recovered, older])).toEqual([recovered]);
  expect(latestRunNodes(nodes.filter(({ nodeId }) => nodeId === 'a'))[0]).toBe(recovered);
  expect(summarizeWorkflowRun(detail)).toMatchObject({ failed: 0, succeeded: 0, nodes: [recovered, waiting] });
  expect(projectWorkflowRunCard(detail, null)).toMatchObject({
    progressPercent: 0,
    nodes: [{ status: 'running' }, { status: 'waiting' }],
  });
});
