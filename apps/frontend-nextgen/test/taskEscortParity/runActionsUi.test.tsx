/** @jest-environment jsdom */
import { useRunActions } from '@/hooks/taskEscortParity/useRunActions';
import { RunActionsBar } from '@/pages/TaskEscort/parity/overview/RunActionsBar';
import { RunActionsDialog } from '@/pages/TaskEscort/parity/overview/RunActionsDialog';
import { runActionsService } from '@/services/taskEscortParity/runActionsService';
import { approvalWorkbenchController } from '@/services/backendApi/approval/approvalWorkbenchController';
import type { ApprovalDetail, ApprovalItem } from '@/domain/approvalWorkbench';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { actionContext as context, actionRun as run, actionScope as scope, actionCapabilities as capabilities, analysisReceipt, diagnosisReceipt, rerunReceipt, deferred } from './runActionFixtures';

// Only I/O is replaced. Dialog, action/read hooks, Radix controls and workbench detail remain real.
jest.mock('@umijs/max', () => ({ history: require('history').createMemoryHistory() }));
jest.mock('@/components/ui/notify', () => ({ notifySuccess: jest.fn() }));
jest.mock('@/services/taskEscortParity/runActionsService', () => ({ runActionsService: {
  capabilities: jest.fn(), eligibleBots: jest.fn(), approvals: jest.fn(), analyze: jest.fn(),
  analysisResult: jest.fn(), analysisProgress: jest.fn(), diagnose: jest.fn(), diagnosis: jest.fn(),
  rerun: jest.fn(), deleteRun: jest.fn(),
} }));
jest.mock('@/services/backendApi/approval/approvalWorkbenchController', () => ({ approvalWorkbenchController: {
  principal: jest.fn(), search: jest.fn(), detail: jest.fn(), resolve: jest.fn(),
} }));
const api = jest.mocked(runActionsService);
const approvals = jest.mocked(approvalWorkbenchController);
const navigate = jest.fn(), changed = jest.fn(), deleted = jest.fn();
let pageContext = { ...context, navigate };
const candidate = {
  diagnosisId: 'diagnosis', flowId: scope.runId, workflowId: scope.workflowId,
  status: 'completed',
  result: { ok: true, diagnosisId: 'diagnosis', workflowId: scope.workflowId, summary: '输入不匹配',
    errorChain: [{ nodeId: 'node', nodeTitle: '实际节点', executorType: 'shell', errorText: 'bad input', analysis: '参数错误' }],
    fixSuggestions: [{ nodeId: 'node', field: 'params', oldValue: 'old', newValue: 'new', reason: '修复参数' }],
    diff: [{ type: 'change', path: 'nodes[0].params', oldValue: 'old', newValue: 'new' }],
    fixedYaml: 'id: wf\nversion: 1\nnodes: []', fixedSpec: null,
  },
};
const card: ApprovalItem = {
  cardId: 41, flowId: run.id, nodeId: 'approval-node', workflowId: 'wf', workflowTitle: 'Workflow',
  message: '核对实际输入', status: 'pending', taskStatus: 'pending', personalStatus: 'pending', canAct: true,
  actionability: 'available', approverIds: ['alice'], approverNames: ['Alice'], notificationIds: [], notificationNames: [],
  paramsJson: '{}', inputJson: '{"input":"actual"}', inputSnapshotAt: 1, createdAt: 1, approvalUrl: '/approval/41',
};
const detail: ApprovalDetail = {
  id: 41, flowId: run.id, nodeId: card.nodeId, workflowId: 'wf', workflowTitle: 'Workflow', approvalType: 'HUMAN_CONFIRM',
  message: card.message, cardFields: [], sections: [], inputJson: card.inputJson, paramsJson: '{}', inputSnapshotAt: 1,
  createdAt: 1, resolvedAt: null, status: 'pending', taskStatus: 'pending', approvalPolicy: 'all', deliveryMode: 'inbox', runStatus: 'waiting', isApprover: true, approvedBy: [], rejectedBy: [], canAct: true,
  approverIds: ['alice'], approverNames: ['Alice'], notificationIds: [], notificationNames: [], comment: null,
};
function Workspace({ ctx = pageContext }: { ctx?: TaskEscortParityContext }) {
  const actions = useRunActions(ctx, changed, deleted);
  return <div tabIndex={-1} data-detail-focus-fallback>
    <RunActionsBar run={run} onOpen={actions.open} />
    {actions.selection && <RunActionsDialog key={JSON.stringify([ctx.scopeKey, ctx.userId, ctx.workflowId, actions.selection.run.id, actions.selection.kind])} context={ctx} actions={actions} />}
  </div>;
}
beforeEach(() => {
  jest.resetAllMocks();
  pageContext = { ...context, navigate, scopeKey: `${context.scopeKey}:${expect.getState().currentTestName}` };
  api.capabilities.mockResolvedValue(capabilities as never);
  api.eligibleBots.mockResolvedValue({ bots: [{ botId: 'bot', env: 'pre', botName: '分析 Bot' }] });
  api.approvals.mockResolvedValue({ items: [card], nextCursor: null } as never);
  api.analyze.mockResolvedValue(analysisReceipt);
  api.analysisResult.mockResolvedValue({ analysis: null });
  api.analysisProgress.mockResolvedValue({ analysisId: null, status: null, progress: null });
  api.diagnose.mockResolvedValue(diagnosisReceipt as never);
  api.diagnosis.mockResolvedValue(candidate as never);
  api.rerun.mockResolvedValue(rerunReceipt);
  api.deleteRun.mockResolvedValue({ deleted: true, details: { nodes: 1, events: 0, metrics: 0, alerts: 0 } });
  approvals.principal.mockResolvedValue({ userId: 'alice', isAdmin: false });
  approvals.detail.mockResolvedValue(detail);
  approvals.resolve.mockResolvedValue({ ok: true, action: 'approve', status: 'approved', approvedBy: ['alice'], rejectedBy: [] });
});

it('renders five real buttons, opening any panel remains read-only and deletion requires explicit confirmation', async () => {
  render(<Workspace />);
  for (const name of ['分析', '重跑', '自动修复', '审批', '删除']) expect(screen.getByRole('button', { name: `${name} ${run.id}` })).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: `删除 ${run.id}` }));
  const confirm = await screen.findByRole('button', { name: '确认删除运行' });
  await waitFor(() => expect(confirm).toBeEnabled());
  expect(api.deleteRun).not.toHaveBeenCalled();
  expect(screen.getByText(/工作流 wf · Run run:one/)).toBeInTheDocument();
  fireEvent.click(confirm);
  await waitFor(() => expect(deleted).toHaveBeenCalledWith(run.id));
  expect(api.deleteRun).toHaveBeenCalledWith(scope, undefined, expect.any(Function));
  expect(changed).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

it('permission read failure and a denied permission stay visible, fail closed and allow only read retry', async () => {
  api.capabilities.mockRejectedValueOnce(new Error('403 permission lookup denied')).mockResolvedValue({ ...capabilities, canDelete: false, reasons: { delete: '仅管理员可以删除' } } as never);
  render(<Workspace />);
  fireEvent.click(screen.getByRole('button', { name: `删除 ${run.id}` }));
  expect(await screen.findByRole('alert')).toHaveTextContent('403 permission lookup denied');
  expect(screen.getByRole('button', { name: '确认删除运行' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '重试操作权限' }));
  expect(await screen.findByText('仅管理员可以删除')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '确认删除运行' }));
  expect(api.deleteRun).not.toHaveBeenCalled();
});

it('analysis uses the explicitly selected eligible Bot/env; read errors retry without resending analysis', async () => {
  api.eligibleBots.mockRejectedValueOnce(new Error('bots read failed')).mockResolvedValue({ bots: [{ botId: 'bot', env: 'pre', botName: '分析 Bot' }] });
  render(<Workspace />);
  fireEvent.click(screen.getByRole('button', { name: `分析 ${run.id}` }));
  expect(await screen.findByText('bots read failed')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '确认发起分析' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '重试可分析 Bot' }));
  await waitFor(() => expect(screen.getByRole('button', { name: '确认发起分析' })).toBeEnabled());
  expect(api.analyze).not.toHaveBeenCalled();
  api.analysisResult.mockRejectedValueOnce(new Error('analysis status unavailable'));
  fireEvent.click(screen.getByRole('button', { name: '确认发起分析' }));
  await waitFor(() => expect(api.analyze).toHaveBeenCalledWith(scope, { botId: 'bot', botEnv: 'pre' }, undefined, expect.any(Function)));
  expect(await screen.findByText('analysis status unavailable')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '确认发起分析' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '重试分析状态' }));
  await waitFor(() => expect(screen.queryByText('analysis status unavailable')).not.toBeInTheDocument());
  expect(api.analyze).toHaveBeenCalledTimes(1);
});

it('rerun acceptance is never shown as a new Run; unknown receipts cannot be resent after reopening', async () => {
  api.rerun.mockRejectedValueOnce(new Error('invalid receipt'));
  render(<Workspace />);
  fireEvent.click(screen.getByRole('button', { name: `重跑 ${run.id}` }));
  await waitFor(() => expect(screen.getByRole('button', { name: '确认重跑整个工作流' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: '确认重跑整个工作流' }));
  expect(await screen.findByText(/请求结果未确认/)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '确认重跑整个工作流' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  fireEvent.click(screen.getByRole('button', { name: `重跑 ${run.id}` }));
  expect(screen.getByRole('button', { name: '确认重跑整个工作流' })).toBeDisabled();
  expect(api.rerun).toHaveBeenCalledTimes(1);
  expect(navigate).not.toHaveBeenCalled();
});

it('approval read failures retry only the exact Run list; the selected card reuses the real workbench resolve flow', async () => {
  api.approvals.mockRejectedValueOnce(new Error('approval search failed')).mockResolvedValue({ items: [card], nextCursor: null } as never);
  render(<Workspace />);
  fireEvent.click(screen.getByRole('button', { name: `审批 ${run.id}` }));
  expect(await screen.findByText('approval search failed')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '重试运行审批' }));
  fireEvent.click(await screen.findByRole('button', { name: '查看审批 #41' }));
  expect(await screen.findByRole('button', { name: '确认执行' })).toBeEnabled();
  expect(approvals.resolve).not.toHaveBeenCalled();
  expect(approvals.detail).toHaveBeenCalledWith(41, expect.any(AbortSignal));
  fireEvent.click(screen.getByRole('button', { name: '确认执行' }));
  await waitFor(() => expect(approvals.resolve).toHaveBeenCalledWith(41, expect.objectContaining({ action: 'approve' }), expect.any(AbortSignal)));
  await waitFor(() => expect(changed).toHaveBeenCalled());
  expect(api.approvals).toHaveBeenCalledWith(scope, expect.any(AbortSignal), undefined);
});

it('true auto-heal uses diagnose, reviews actual candidate diff, and hands exact IDs to the controlled editor only after human confirmation', async () => {
  render(<Workspace />);
  fireEvent.click(screen.getByRole('button', { name: `自动修复 ${run.id}` }));
  await waitFor(() => expect(screen.getByRole('button', { name: '确认发起修复诊断' })).toBeEnabled());
  expect(api.diagnose).not.toHaveBeenCalled();
  expect(api.diagnosis).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole('textbox', { name: '补充诊断要求' }), { target: { value: ' 检查真实输入 ' } });
  fireEvent.click(screen.getByRole('button', { name: '确认发起修复诊断' }));
  await waitFor(() => expect(api.diagnose).toHaveBeenCalledWith(scope, { customPrompt: '检查真实输入' }, undefined, expect.any(Function)));
  expect(await screen.findByRole('region', { name: '修复诊断审阅' })).toHaveTextContent('输入不匹配');
  expect(screen.getByText('change · nodes[0].params')).toBeInTheDocument();
  expect(api.diagnosis).toHaveBeenCalledWith(scope, 'diagnosis', expect.any(AbortSignal));
  const handoff = screen.getByRole('button', { name: '在编辑器中审阅修复候选' });
  expect(handoff).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox', { name: '我已审阅诊断及候选差异，继续到受控编辑器' }));
  expect(handoff).toBeEnabled();
  fireEvent.click(handoff);
  expect(navigate).toHaveBeenCalledWith('editor', { workflowId: 'wf', repairRunId: run.id, repairDiagnosisId: 'diagnosis' });
  expect(api.analyze).not.toHaveBeenCalled();
});

it('read refresh failures discard review consent and permit only diagnosis reads, not redispatch', async () => {
  render(<Workspace />);
  fireEvent.click(screen.getByRole('button', { name: `自动修复 ${run.id}` }));
  await waitFor(() => expect(screen.getByRole('button', { name: '确认发起修复诊断' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: '确认发起修复诊断' }));
  fireEvent.click(await screen.findByRole('checkbox', { name: /我已审阅诊断/ }));
  api.diagnosis.mockRejectedValueOnce(new Error('diagnosis read failed')).mockResolvedValue({ ...candidate, result: { ...candidate.result, fixedYaml: 'id: wf\nversion: 1\ntitle: revised\nnodes: []' } } as never);
  fireEvent.click(screen.getByRole('button', { name: '刷新诊断状态' }));
  expect(await screen.findByText('diagnosis read failed')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '确认发起修复诊断' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '重试修复诊断' }));
  await waitFor(() => expect(screen.getByRole('checkbox', { name: /我已审阅诊断/ })).not.toBeChecked());
  expect(screen.getByRole('button', { name: '在编辑器中审阅修复候选' })).toBeDisabled();
  expect(api.diagnose).toHaveBeenCalledTimes(1);
});

it.each(['running', 'failed', 'completed'])('does not offer an editor handoff without a completed nonempty candidate (%s)', async (status) => {
  api.diagnosis.mockResolvedValue({ diagnosisId: 'diagnosis', flowId: scope.runId, workflowId: scope.workflowId, status, ...(status === 'completed' ? { result: { ...candidate.result, fixedYaml: '' } } : {}) } as never);
  render(<Workspace />);
  fireEvent.click(screen.getByRole('button', { name: `自动修复 ${run.id}` }));
  await waitFor(() => expect(screen.getByRole('button', { name: '确认发起修复诊断' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: '确认发起修复诊断' }));
  await waitFor(() => expect(api.diagnosis).toHaveBeenCalled());
  expect(screen.queryByRole('checkbox', { name: /我已审阅诊断/ })).not.toBeInTheDocument();
  expect(navigate).not.toHaveBeenCalled();
});

it('closes on identity changes and a late modal permission failure cannot restore the old dialog', async () => {
  const pending = deferred<typeof capabilities>();
  api.capabilities.mockReturnValue(pending.promise as never);
  const { rerender } = render(<Workspace />);
  fireEvent.click(screen.getByRole('button', { name: `删除 ${run.id}` }));
  const signal = api.capabilities.mock.calls[0][1];
  rerender(<Workspace ctx={{ ...pageContext, userId: 'bob' }} />);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(signal?.aborted).toBe(true);
  await act(async () => pending.reject(new Error('stale permission failure')));
  expect(screen.queryByText('stale permission failure')).not.toBeInTheDocument();
  expect(api.deleteRun).not.toHaveBeenCalled();
});

it('workbench detail read failures and its real canAct denial remain non-actionable', async () => {
  approvals.detail.mockRejectedValueOnce(new Error('detail permission denied')).mockResolvedValue({ ...detail, canAct: false, isApprover: false });
  render(<Workspace />);
  fireEvent.click(screen.getByRole('button', { name: `审批 ${run.id}` }));
  fireEvent.click(await screen.findByRole('button', { name: '查看审批 #41' }));
  expect(await screen.findByText('detail permission denied')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '确认执行' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '重新读取状态' }));
  await waitFor(() => expect(approvals.detail).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.queryByText('detail permission denied')).not.toBeInTheDocument());
  expect(screen.queryByRole('button', { name: '确认执行' })).not.toBeInTheDocument();
  expect(approvals.resolve).not.toHaveBeenCalled();
});


it('refuses an exact-Run list card whose workbench detail belongs to another Run in the same workflow', async () => {
  approvals.detail.mockResolvedValue({ ...detail, flowId: 'foreign-run', message: 'Foreign Run approval', canAct: true });
  render(<Workspace />);
  fireEvent.click(screen.getByRole('button', { name: `审批 ${run.id}` }));
  fireEvent.click(await screen.findByRole('button', { name: '查看审批 #41' }));
  expect(await screen.findByText('该审批不属于当前运行。')).toBeInTheDocument();
  expect(screen.queryByText('Foreign Run approval')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '确认执行' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '驳回' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '重新读取状态' }));
  await waitFor(() => expect(approvals.detail).toHaveBeenCalledTimes(2));
  expect(await screen.findByText('该审批不属于当前运行。')).toBeInTheDocument();
  expect(approvals.resolve).not.toHaveBeenCalled();
});


it('keeps auto-heal fail-closed when canView is denied even if the diagnosis capability alone is true', async () => {
  api.capabilities.mockResolvedValue({ ...capabilities, canView: false, canDiagnose: true });
  render(<Workspace />);
  fireEvent.click(screen.getByRole('button', { name: `自动修复 ${run.id}` }));
  expect(await screen.findByText('当前宿主或会话不支持自动修复诊断。')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '确认发起修复诊断' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '确认发起修复诊断' }));
  expect(api.diagnose).not.toHaveBeenCalled();
  expect(api.diagnosis).not.toHaveBeenCalled();
});
