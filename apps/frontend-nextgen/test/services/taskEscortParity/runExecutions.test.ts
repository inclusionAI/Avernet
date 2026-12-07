import { latestRunNodes, summarizeWorkflowRun } from '@/domain/taskEscortParity/runProgress';
import { projectWorkflowRunCard } from '@/domain/workflowRunCard/projection';
import { mapOverviewDetailedRun } from '@/services/taskEscortParity/overviewMapper';
import { mapRunExecutions } from '@/services/taskEscortParity/runExecutions';

const run = mapOverviewDetailedRun({
  flow_id: 'r',
  workflow_id: 'w',
  status: 'running',
  node_count: 1,
  failed_count: 1,
});
const row = (id: string | number | undefined, attempt: number, status: string, node_id = 'check') => ({
  id,
  attempt,
  status,
  node_id,
  flow_id: 'r',
});

test('audited retry: the chosen attempt 1 is running, not the old failed 12; history keeps both epoch-1 attempts', () => {
  const old = row(11, 1, 'failed');
  const peak = row(22, 12, 'failed');
  const current = row('23', 1, 'running');
  const history = [old, { ...current, id: 23, progress_message: 'still checking' }, peak];
  const nodes = mapRunExecutions('r', history, [current]);
  expect(nodes.map((n) => n.id)).toEqual(['11', '23', '22']);
  const selected = latestRunNodes(nodes);
  expect(selected).toHaveLength(1);
  expect(selected[0]).toBe(nodes[1]);
  expect(selected[0]).toMatchObject({ id: '23', attempt: 1, progress: 'still checking', status: 'running' });
  expect(summarizeWorkflowRun({ run, nodes })).toMatchObject({ succeeded: 0, failed: 0, total: 1, nodes: selected });
  expect(projectWorkflowRunCard({ run, nodes }, null)).toMatchObject({
    progressPercent: 0,
    nodes: [{ status: 'running', attempt: 1 }],
  });
  // Persisted row keys survive reordering between polls; a historical selection never refers to the new attempt 1.
  const next = mapRunExecutions('r', [...history].reverse(), [current]);
  expect(next.find((n) => n.id === nodes[0].id)).toMatchObject({ attempt: 1, status: 'failed' });
  expect(latestRunNodes(next)[0].id).toBe(selected[0].id);
});

test('later full read can advance the exact chosen row, but cannot select a different row with equal or greater attempt', () => {
  const current = row('9007199254740993', 1, 'running');
  const full = [
    row('9007199254740992', 1, 'failed'),
    row(12, 12, 'failed'),
    { ...current, status: 'succeeded', output_json: 'done', duration_ms: 80 },
  ];
  const nodes = mapRunExecutions('r', full, [current]);
  expect(new Set(nodes.map((n) => n.id)).size).toBe(3);
  expect(latestRunNodes(nodes)).toMatchObject([
    { id: current.id, status: 'succeeded', output: 'done', durationMs: 80 },
  ]);
  expect(projectWorkflowRunCard({ run, nodes }, null)).toMatchObject({ progressPercent: 100, failed: 0 });
});

test('if the selected row is outside the 500-row history window, retain it even with a smaller retry number', () => {
  const full = Array.from({ length: 500 }, (_, i) => row(i + 1, 12, 'failed'));
  const nodes = mapRunExecutions('r', full, [row(501, 1, 'running')]);
  expect(nodes).toHaveLength(501);
  expect(latestRunNodes(nodes)).toMatchObject([{ id: '501', status: 'running' }]);
});

test.each([undefined, null, []])(
  'without server-latest, the legacy maximum attempt / first tie still wins',
  (latest) => {
    const nodes = mapRunExecutions(
      'r',
      [row(undefined, 1, 'running'), row(undefined, 12, 'failed'), row(undefined, 12, 'waiting')],
      latest,
    );
    expect(latestRunNodes(nodes)).toEqual([nodes[1]]);
    expect(nodes[1]).toMatchObject({ id: 'check:12', status: 'failed' });
  },
);

test('a latest row with no persisted key cannot absorb full evidence merely matching node and attempt', () => {
  const nodes = mapRunExecutions(
    'r',
    [{ ...row(1, 1, 'failed'), error_text: 'old error' }],
    [row(undefined, 1, 'running')],
  );
  expect(nodes).toHaveLength(2);
  expect(new Set(nodes.map((n) => n.id)).size).toBe(2);
  expect(latestRunNodes(nodes)).toMatchObject([{ status: 'running', error: null }]);
});

test('does not transfer fields between different nodes or runs even when their primary keys match', () => {
  const history = [row(9, 12, 'failed')];
  expect(() => mapRunExecutions('r', history, [row(9, 1, 'running', 'other')])).toThrow(/不一致/);
  expect(() => mapRunExecutions('r', history, [{ ...row(9, 1, 'running'), flow_id: 'other' }])).toThrow(/不属于/);
});
