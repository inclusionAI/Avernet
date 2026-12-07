/** @jest-environment jsdom */
import { RsiRunDetails } from '@/components/rsi/RsiRunDetails';
import * as api from '@/services/rsi/service';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('@/services/rsi/service', () => ({
  ...jest.requireActual('@/services/rsi/service'),
  getGenomeDiff: jest.fn(), cancelRsiRun: jest.fn(), reviewRsiCandidate: jest.fn(),
  getGenomeRefs: jest.fn(), getGenomePromotion: jest.fn(), getGenomeDrift: jest.fn(),
}));
const scope = { botId: 'bot-a', ownerId: 'owner', actorId: 'actor' };
const run: api.RsiRun = {
  id: 'run-a', binding_id: 'binding', strategy: 'behavior@1', status: 'completed', attempt: 1,
  parent_revision: 'sha256:parent', candidate_count: 1, created_at: '', end_reason: 'done',
  summary: { proposed: 1 }, budget_used: {},
};
const evidence: api.RsiEvidence = {
  jobs: [{ job_id: 'job-a', attempt: 1, worker_id: 'worker-a', lease_expires_at: null, open: 0 }],
  events: [{ id: 1, at: '', kind: 'candidate.persisted', authority: 'registry', sandbox_id: null, details: {} }],
  next_cursor: 1,
};
const act = async (action: () => Promise<void>) => action();
test('unread candidates are not empty, and a running Run can still be cancelled', async () => {
  const view = render(<RsiRunDetails scope={scope} selected={{ ...run, status: 'running' }} evidence={null}
    candidates={null} act={act} busy={false} />);
  expect(screen.getByText('候选尚未读取成功。')).toBeTruthy();
  expect(screen.queryByText('该运行暂无候选。')).toBeNull();
  fireEvent.click(screen.getByText('取消运行'));
  await waitFor(() => expect(api.cancelRsiRun).toHaveBeenCalledWith(scope, run.id));
  view.rerender(<RsiRunDetails scope={scope} selected={run} evidence={evidence} candidates={[]} act={act} busy={false} />);
  expect(screen.getByText('该运行暂无候选。')).toBeTruthy();
});

test('offline result compares the frozen revisions without legacy review or model-output calls', async () => {
  jest.mocked(api.getGenomeDiff).mockResolvedValue({
    revision: 'sha256:candidate', against: run.parent_revision, risk_tier: 'T1', rewrite_flags: [],
    changes: [{ gene: 'persona/SOUL.md', kind: 'modified', diff: '+# Persona' }],
  });
  render(<RsiRunDetails scope={scope} selected={{ ...run, evaluator: 'examples/persona-heading@1.0.0',
    scores: { parent: 0, candidate: 1 }, summary: 'improved' }} evidence={evidence}
    candidates={[{ candidate_id: 'candidate-a', revision: 'sha256:candidate', verdict: 'improved' }]}
    act={act} busy={false} />);
  await screen.findByText('+# Persona');
  expect(screen.getByText(/父版本评分：0；候选评分：1/)).toBeTruthy();
  expect(api.getGenomeDiff).toHaveBeenCalledWith(scope, 'sha256:candidate', run.parent_revision);
  expect(screen.queryByText(/授权晋升|候选报告/)).toBeNull();
});


test('explicit review binds the parent and candidate; approval is not delivery confirmation', async () => {
  const revision = 'sha256:candidate';
  jest.mocked(api.getGenomeDiff).mockResolvedValue({ revision, against: run.parent_revision, changes: [], risk_tier: 'T1', rewrite_flags: [] });
  const intent = { decision: 'approve' as const, reason: 'checked', revision, expected_parent: run.parent_revision };
  jest.mocked(api.reviewRsiCandidate).mockResolvedValue({ review: { ...intent, user_id: 'owner', at: '', authorization_id: 'id' },
    promotion: { id: 'id', status: 'applying', apply_id: 'apply' } });
  jest.mocked(api.getGenomePromotion).mockResolvedValue({ id: 'id', status: 'applied_partial', apply_id: 'apply' } as api.GenomePromotion);
  jest.mocked(api.getGenomeRefs).mockResolvedValue({ refs: [{ name: 'active', revision, labels: ['partial'] }] });
  jest.mocked(api.getGenomeDrift).mockResolvedValue({ drift: { active: revision, observed: 'other' } });
  render(<RsiRunDetails scope={scope} selected={run} evidence={evidence} candidates={[{ candidate_id: 'c', revision, verdict: 'improved' }]} act={act} busy={false} />);
  await waitFor(() => expect(screen.getByText('批准并启动 Apply')).toBeTruthy());
  const btn = screen.getByText('批准并启动 Apply') as HTMLButtonElement;
  expect(btn.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText('Owner 审批理由（必填）'), { target: { value: ' checked ' } });
  fireEvent.click(btn);
  await screen.findByText(/晋升状态：applying/);
  expect(api.reviewRsiCandidate).toHaveBeenCalledWith(scope, run.id, intent);
  fireEvent.click(screen.getByText('核对晋升、active 和现场漂移'));
  await screen.findByText(/applied_partial.*现场漂移：有/);
  expect(api.getGenomePromotion).toHaveBeenCalledWith(scope, 'id');
  expect(api.reviewRsiCandidate).toHaveBeenCalledTimes(1);
});
