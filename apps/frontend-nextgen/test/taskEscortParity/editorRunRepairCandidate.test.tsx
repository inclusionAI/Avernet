/** @jest-environment jsdom */
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { EditorRunRepairCandidate } from '@/pages/TaskEscort/parity/editor/EditorRunRepairCandidate';
import { runActionsService } from '@/services/taskEscortParity/runActionsService';
import { workflowAuthoringService } from '@/services/taskEscortParity/workflowAuthoringService';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('@/services/taskEscortParity/runActionsService', () => ({ runActionsService: { diagnosis: jest.fn() } }));
jest.mock('@/services/taskEscortParity/workflowAuthoringService', () => ({ workflowAuthoringService: { validateYaml: jest.fn() } }));
jest.mock('@/pages/TaskEscort/parity/editor/EditorPrimitives', () => ({
  EditorCode: ({ label, text }: { label: string; text: string }) => <pre aria-label={label}>{text}</pre>,
  StateView: ({ loading, error }: { loading: boolean; error: string | null }) => error ? <p role="alert">{error}</p> : loading ? <p role="status">读取中</p> : null,
}));
const api = jest.mocked(runActionsService);
const authoringApi = jest.mocked(workflowAuthoringService);
const spec = { id: 'wf', title: 'Workflow', version: 4, nodes: [{ id: 'a', executor: { type: 'approval' } }] };
const context: TaskEscortParityContext = { scopeKey: 'alice:space', userId: 'alice', workflowId: 'wf', ready: true, workflow: null,
  query: { repairRunId: 'source-run', repairDiagnosisId: 'diagnosis-one' }, navigate: jest.fn(), refreshWorkflows: jest.fn() };
const yaml = 'id: wf\nversion: 4\ntitle: Workflow\nnodes: []';
const result = { diagnosisId: 'diagnosis-one', flowId: 'source-run', workflowId: 'wf', status: 'completed', result: { ok: true, diagnosisId: 'diagnosis-one', fixedSpec: spec, workflowId: 'wf', summary: 'Fix suggestion', fixedYaml: yaml, errorChain: [], fixSuggestions: [], diff: [] } } satisfies Awaited<ReturnType<typeof runActionsService.diagnosis>>;
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done; }); return { resolve, promise }; }
function props() { return { context, original: spec, authoring: { yaml: 'original draft', replaceDraft: jest.fn() }, canEdit: true, blocked: false }; }
beforeEach(() => {
  jest.clearAllMocks();
  api.diagnosis.mockResolvedValue(result);
  authoringApi.validateYaml.mockResolvedValue({ valid: true, errors: [], warnings: [], issues: [], spec, normalizedSpec: spec });
});
test('receipt-only handoff re-reads the exact source run and applies only after validation and review', async () => {
  const input = props();
  render(<EditorRunRepairCandidate {...input} />);
  await screen.findByText('Fix suggestion');
  expect(api.diagnosis).toHaveBeenCalledWith({ userId: 'alice', workflowId: 'wf', runId: 'source-run' }, 'diagnosis-one', expect.any(AbortSignal));
  expect(authoringApi.validateYaml).not.toHaveBeenCalled();
  expect(input.authoring.replaceDraft).not.toHaveBeenCalled();
  const apply = screen.getByRole('button', { name: '应用修复候选到当前草稿' });
  expect(apply).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '校验修复候选' }));
  const review = await screen.findByRole('checkbox');
  expect(authoringApi.validateYaml).toHaveBeenCalledWith(yaml, { user_id: 'alice' }, expect.any(AbortSignal));
  expect(apply).toBeDisabled();
  fireEvent.click(review);
  fireEvent.click(apply);
  expect(input.authoring.replaceDraft).toHaveBeenCalledTimes(1);
  expect(input.authoring.replaceDraft).toHaveBeenCalledWith(spec);
  expect(screen.getByText(/修复候选已应用到画布和 YAML；尚未保存或发布/)).toBeInTheDocument();
});
test('does not read candidates without edit permission or a complete receipt link', () => {
  const input = props();
  const view = render(<EditorRunRepairCandidate {...input} canEdit={false} />);
  expect(api.diagnosis).not.toHaveBeenCalled();
  expect(screen.getByText(/没有工作流编辑权限/)).toBeInTheDocument();
  view.rerender(<EditorRunRepairCandidate {...input} context={{ ...context, query: { repairRunId: 'source-run' } }} />);
  expect(screen.queryByRole('region', { name: '运行修复候选' })).not.toBeInTheDocument();
  expect(api.diagnosis).not.toHaveBeenCalled();
});
test.each([{ ...spec, id: 'other' }, { ...spec, version: 5 }])('rejects a candidate for a different workflow or version', async (invalid) => {
  authoringApi.validateYaml.mockResolvedValue({ valid: true, errors: [], warnings: [], issues: [], spec: invalid, normalizedSpec: invalid });
  const input = props(); render(<EditorRunRepairCandidate {...input} />);
  fireEvent.click(await screen.findByRole('button', { name: '校验修复候选' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('草稿不得修改当前工作流标识或版本');
  expect(input.authoring.replaceDraft).not.toHaveBeenCalled();
});
test('editing the current draft invalidates an already-reviewed repair candidate', async () => {
  const input = props(); const view = render(<EditorRunRepairCandidate {...input} />);
  fireEvent.click(await screen.findByRole('button', { name: '校验修复候选' }));
  fireEvent.click(await screen.findByRole('checkbox'));
  expect(screen.getByRole('button', { name: '应用修复候选到当前草稿' })).toBeEnabled();
  view.rerender(<EditorRunRepairCandidate {...input} authoring={{ ...input.authoring, yaml: 'newer draft' }} />);
  expect(screen.getByRole('button', { name: '应用修复候选到当前草稿' })).toBeDisabled();
  expect(screen.getByText(/当前草稿已更改/)).toBeInTheDocument();
});
test('late validation cannot apply after the draft changes or the identity changes', async () => {
  const pending = deferred<Awaited<ReturnType<typeof workflowAuthoringService.validateYaml>>>();
  authoringApi.validateYaml.mockReturnValue(pending.promise);
  const input = props(); const view = render(<EditorRunRepairCandidate {...input} />);
  fireEvent.click(await screen.findByRole('button', { name: '校验修复候选' }));
  view.rerender(<EditorRunRepairCandidate {...input} authoring={{ ...input.authoring, yaml: 'newer draft' }} />);
  await act(async () => pending.resolve({ valid: true, errors: [], warnings: [], issues: [], spec, normalizedSpec: spec }));
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  expect(input.authoring.replaceDraft).not.toHaveBeenCalled();
  view.rerender(<EditorRunRepairCandidate {...input} context={{ ...context, userId: 'bob' }} />);
  await waitFor(() => expect(api.diagnosis).toHaveBeenLastCalledWith(expect.objectContaining({ userId: 'bob' }), 'diagnosis-one', expect.any(AbortSignal)));
  expect(input.authoring.replaceDraft).not.toHaveBeenCalled();
});
test('read failure offers no apply action and never submits another diagnosis', async () => {
  api.diagnosis.mockRejectedValue(new Error('Receipt expired'));
  const input = props(); render(<EditorRunRepairCandidate {...input} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('Receipt expired');
  expect(screen.queryByRole('button', { name: '校验修复候选' })).not.toBeInTheDocument();
  expect(authoringApi.validateYaml).not.toHaveBeenCalled();
  expect(input.authoring.replaceDraft).not.toHaveBeenCalled();
});
test('revoking edit permission clears validation and review before later permission restoration', async () => {
  const input = props(); const view = render(<EditorRunRepairCandidate {...input} />);
  fireEvent.click(await screen.findByRole('button', { name: '校验修复候选' }));
  fireEvent.click(await screen.findByRole('checkbox'));
  expect(screen.getByRole('button', { name: '应用修复候选到当前草稿' })).toBeEnabled();
  view.rerender(<EditorRunRepairCandidate {...input} canEdit={false} />);
  view.rerender(<EditorRunRepairCandidate {...input} canEdit />);
  await screen.findByText('Fix suggestion');
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '应用修复候选到当前草稿' })).toBeDisabled();
  expect(input.authoring.replaceDraft).not.toHaveBeenCalled();
});
