/** @jest-environment jsdom */
import { RsiCandidateCard } from '@/components/rsi/RsiReview';
import * as api from '@/services/rsi/service';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('@/services/rsi/service', () => ({
  ...jest.requireActual('@/services/rsi/service'),
  getGenomeDiff: jest.fn(), getRsiCandidateReport: jest.fn(), approveRsiCandidate: jest.fn(), rejectRsiCandidate: jest.fn(),
}));
beforeEach(() => jest.mocked(api.getGenomeDiff).mockResolvedValue({ revision: 'target', against: 'parent', changes: [], rewrite_flags: [], risk_tier: 'T0' }));
const scope = { botId: 'bot', ownerId: 'owner', actorId: 'actor' };
const report: api.RsiCandidateReport = {
  candidate_id: 'candidate', revision_id: 'target', parent_revision_id: 'parent', run_id: 'run',
  revision_seq: 2, parent_revision_seq: 1, strategy: 'skill', strategy_version: '1', patch_summary: [],
  diff_path: '', rationale: '', evidence: [], verdict: 'inconclusive', splits: [], cost: {}, flags: [],
  gate: null, review: { status: 'open', created_at: '', decided_by: null, decided_at: null, decision_reason: null, promotion_id: null },
};

test.each(['approve', 'reject'] as const)('HTTP without randomUUID supports record-only risk review: %s', async (action) => {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'crypto')!;
  const source = globalThis.crypto;
  Object.defineProperty(globalThis, 'crypto', {
    configurable: true, value: { getRandomValues: (bytes: Uint8Array) => source.getRandomValues(bytes) },
  });
  try {
    jest.mocked(api.getRsiCandidateReport).mockResolvedValue(report);
    const decide = jest.mocked(action === 'approve' ? api.approveRsiCandidate : api.rejectRsiCandidate);
    decide.mockResolvedValue({ review: { ...report.review!, status: action === 'approve' ? 'approved' : 'rejected' } });
    render(<RsiCandidateCard scope={scope} candidate={{ candidate_id: 'candidate', revision: 'target', verdict: 'inconclusive' }}
      act={async (work) => { await work(); }} busy={false} />);
    fireEvent.click(screen.getByText('候选报告'));
    await screen.findByText('批准');
    fireEvent.change(screen.getByPlaceholderText('审批理由（必填，随结论一起审计）'), { target: { value: 'checked diff' } });
    fireEvent.click(screen.getByText(action === 'approve' ? '批准' : '拒绝'));
    await waitFor(() => expect(decide).toHaveBeenCalledWith(scope, 'candidate', expect.stringMatching(/^rsi-[0-9a-f]{32}$/), 'checked diff'));
    await screen.findByText(action === 'approve' ? 'approved' : 'rejected');
  } finally {
    Object.defineProperty(globalThis, 'crypto', descriptor);
    jest.clearAllMocks();
  }
});


test('new manual authorization waits for a matching Diff, without blocking receipt reads', async () => {
  let finish!: (value: api.GenomeDiff) => void;
  jest.mocked(api.getGenomeDiff).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  jest.mocked(api.getRsiCandidateReport).mockResolvedValue({ ...report, manual_promotion: { authorization: null, promotion: null } });
  render(<RsiCandidateCard scope={scope} candidate={{ candidate_id: 'candidate', revision: 'target', verdict: 'inconclusive' }}
    act={async (work) => { await work(); }} busy={false} />);
  fireEvent.click(screen.getByText('候选报告'));
  const authorize = await screen.findByRole('button', { name: '人工授权晋升（不 Apply）' }) as HTMLButtonElement;
  const confirm = screen.getByLabelText(/我已检查上方实际 Diff/) as HTMLInputElement;
  fireEvent.change(screen.getByLabelText('人工晋升理由（必填）'), { target: { value: 'reviewed' } });
  expect(confirm.disabled).toBe(true);
  expect(authorize.disabled).toBe(true);
  expect((screen.getByText('刷新授权与交付状态') as HTMLButtonElement).disabled).toBe(false);
  await act(async () => finish({ revision: 'wrong', against: 'parent', changes: [], rewrite_flags: [], risk_tier: 'T0' }));
  await screen.findByRole('alert');
  expect(confirm.disabled).toBe(true);
  fireEvent.click(screen.getByText('重试读取 Diff'));
  await screen.findByText('这两个版本没有基因差异。');
  expect(authorize.disabled).toBe(true);
  fireEvent.click(confirm);
  expect(authorize.disabled).toBe(false);
});
