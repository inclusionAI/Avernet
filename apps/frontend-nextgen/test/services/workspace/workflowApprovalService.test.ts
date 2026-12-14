import type { ApprovalWaitCard } from '@/domain/workflowWaitCards';
import { getWorkflowApproval, resolveWorkflowApproval } from '@/services/backendApi/workflowWaitCards';
import {
  parseWorkflowApproval,
  parseWorkflowApprovalResolution,
} from '@/services/backendApi/workflowWaitCards/contract';
import { readWorkflowApproval, voteWorkflowApproval } from '@/services/workspace/workflowApprovalService';
import { approvalResponse, resolutionResponse } from '../backendApi/workflowWaitCards/fixtures';

jest.mock('@/services/backendApi/workflowWaitCards', () => ({
  getWorkflowApproval: jest.fn(),
  resolveWorkflowApproval: jest.fn(),
}));

const card: ApprovalWaitCard = {
  version: 1,
  kind: 'approval',
  flowId: 'flow-1',
  nodeId: 'review',
  title: '审批',
  approvalCardId: 12,
};
const getApproval = jest.mocked(getWorkflowApproval);
const resolveApproval = jest.mocked(resolveWorkflowApproval);

beforeEach(() => jest.resetAllMocks());

it('passes the formal read through and binds it to the exact wait card', async () => {
  const detail = parseWorkflowApproval(approvalResponse(), 12);
  const signal = new AbortController().signal;
  getApproval.mockResolvedValue(detail);
  expect(await readWorkflowApproval(card, signal)).toBe(detail);
  expect(getApproval).toHaveBeenCalledWith(12, signal);
});

it.each([{ id: 99 }, { flowId: 'other-flow' }, { nodeId: 'other-node' }])(
  'rejects a mismatched formal record on both read and vote: %j',
  async (mismatch) => {
    const detail = { ...parseWorkflowApproval(approvalResponse(), 12), ...mismatch };
    getApproval.mockResolvedValue(detail);
    await expect(readWorkflowApproval(card)).rejects.toThrow('标识不匹配');
    expect(() => voteWorkflowApproval(card, detail, { action: 'approve' })).toThrow('标识不匹配');
    expect(resolveApproval).not.toHaveBeenCalled();
  },
);

it('propagates read and persistence errors instead of returning a success projection', async () => {
  const error = new Error('backend unavailable');
  getApproval.mockRejectedValue(error);
  await expect(readWorkflowApproval(card)).rejects.toBe(error);
  resolveApproval.mockRejectedValue(error);
  await expect(
    voteWorkflowApproval(card, parseWorkflowApproval(approvalResponse(), 12), { action: 'reject' }),
  ).rejects.toBe(error);
});

it('preserves authoritative pending votes and does not add a caller identity', async () => {
  const result = parseWorkflowApprovalResolution(resolutionResponse(), 'approve');
  resolveApproval.mockResolvedValue(result);
  expect(
    await voteWorkflowApproval(card, parseWorkflowApproval(approvalResponse(), 12), {
      action: 'approve',
      comment: '核对',
    }),
  ).toBe(result);
  expect(resolveApproval).toHaveBeenCalledWith(12, { action: 'approve', comment: '核对' });
  expect(result.status).toBe('pending');
});
