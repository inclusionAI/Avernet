/** @jest-environment jsdom */
import { TaskEscortNavigationProvider } from '@/contexts/TaskEscortNavigationContext';
import { editorYaml } from '@/domain/taskEscortParity/editor';
import type { EditorSpec } from '@/domain/taskEscortParity/editorTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { WorkflowEditorPage } from '@/pages/TaskEscort/parity/editor/WorkflowEditorPage';
import { backendRequest, type BackendRequestOptions } from '@/services/backendApi/httpClient';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryHistory } from 'history';
import { TextDecoder, TextEncoder } from 'node:util';
import { installReactFlowGeometry } from '../mocks/reactFlowGeometry';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
jest.mock('@umijs/max', () => ({ history: jest.requireActual('history').createMemoryHistory() }));
let restoreGeometry: () => void;
beforeAll(() => {
  restoreGeometry = installReactFlowGeometry();
  Object.assign(globalThis, { TextDecoder, TextEncoder });
});
afterAll(() => restoreGeometry());
const request = backendRequest as jest.Mock;
const spec = {
  id: 'wf',
  title: '真实护航',
  version: 6,
  input: { schema: { real: 'string' } },
  extension: { keep: true },
  nodes: [
    {
      id: 'a',
      title: '准备数据',
      executor: { type: 'cli-script', command: 'scripts/a.sh', timeoutMs: 2500 },
      retry: { maxAttempts: 2 },
      vendorExtension: { keep: false },
    },
    { id: 'b', title: '结果审核', dependsOn: ['a'], executor: { type: 'approval' } },
  ],
};
const releases = [7, 6].map((deployNumber) => ({
  deployNumber,
  version: 3,
  action: 'deploy',
  isActive: deployNumber === 6,
  gmtCreate: 1794902400,
  note: `发布-${deployNumber}`,
}));
const context: TaskEscortParityContext = {
  scopeKey: 's1',
  ready: true,
  userId: 'alice',
  workflowId: 'wf',
  workflow: { id: 'wf', title: '真实护航', runCount: null, lastStatus: null, ownerId: null },
  query: {},
  navigate: jest.fn(),
  refreshWorkflows: jest.fn(),
};

const workflows = [
  {
    id: 'wf',
    title: '真实护航',
    runCount: null,
    lastStatus: null,
    ownerId: null,
  },
];
const draftToken = '1'.repeat(64);
const draftHead = 'a'.repeat(40);
function draftRow(value: EditorSpec, token = draftToken) {
  return { workflowId: value.id, packId: 'pack', specJson: JSON.stringify(value), draftToken: token };
}
function packSnapshot(value: EditorSpec, head = draftHead) {
  return {
    workflowId: value.id,
    packId: 'pack',
    baseRef: `origin/wf/${value.id}`,
    baseCommit: head,
    draftHead: head,
    versionFiles: [['workflow.pack.yaml', `id: pack\nworkflows: [${value.id}]\n`], [`workflows/${value.id}.yaml`, editorYaml(value)]]
      .map(([path, text]) => ({ path, mode: '100644', contentBase64: Buffer.from(text).toString('base64') })),
  };
}
function respond(url: string, options: { params: Record<string, unknown> }) {
  if (url.endsWith('/access')) return Promise.resolve({ workflowId: 'wf', canView: true, canEdit: true });
  if (url.endsWith('/editor-draft')) return Promise.resolve(draftRow(spec));
  if (url.endsWith('/pack-version?version=draft')) return Promise.resolve(packSnapshot(spec));
  if (url.endsWith('/history')) return Promise.resolve({ workflowId: 'wf', history: releases, active: releases[1] });
  if (url.includes('/history/by-deploy/'))
    return Promise.resolve({
      workflowId: 'wf',
      ...releases[0],
      deployNumber: Number(url.split('/').pop()),
      specJson: JSON.stringify(spec),
    });
  if (url.endsWith('/history/diff'))
    return Promise.resolve({
      workflowId: 'wf',
      from: { ...releases[0], deployNumber: options.params.fromDeploy, specJson: '{"title":"旧标题"}' },
      to: { ...releases[0], deployNumber: options.params.toDeploy, specJson: '{"title":"新标题"}' },
    });
  if (url.endsWith('/pack-scripts'))
    return Promise.resolve({
      workflowId: 'wf',
      packId: 'real-pack',
      baseRef: 'origin/wf/wf',
      baseCommit: 'a'.repeat(40),
      files: [
        { path: 'scripts/a.sh', content: 'echo actual-content', mode: '100755' },
        { path: 'scripts/b.py', content: 'print("real-python")', mode: '100644' },
      ],
    });
  return Promise.resolve(spec);
}
beforeEach(() => {
  request.mockReset().mockImplementation(respond);
  jest.mocked(context.navigate).mockClear();
});

it('keeps workflow identity, version and live dirty state together beside separate authoring controls', async () => {
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  await screen.findByRole('button', { name: /准备数据.*cli-script/ });
  const toolbar = screen.getByLabelText('编辑器工具栏');
  const title = within(toolbar).getByRole('heading', { level: 2, name: spec.title });
  const metadata = within(toolbar).getByLabelText('工作流标识与版本');
  expect(metadata).toHaveTextContent('wf');
  expect(metadata).toHaveTextContent('v6');
  expect(title.compareDocumentPosition(metadata) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  const status = within(toolbar).getByRole('status', { name: '草稿状态' });
  expect(status).toHaveTextContent('已读取保存态');
  for (const name of ['流程设置', '刷新规格', 'AI 生成', 'AI 修改', '发布历史', '导出工作流 YAML 备份', '保存工作流', '发布工作流'])
    expect(within(toolbar).getByRole('button', { name })).toBeVisible();
  expect(screen.getByRole('button', { name: '总览' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '添加AI 处理' }));
  expect(status).toHaveTextContent('未保存');
  fireEvent.click(screen.getByRole('button', { name: '撤销' }));
  expect(status).toHaveTextContent('已读取保存态');
  fireEvent.click(screen.getByRole('button', { name: '重做' }));
  expect(status).toHaveTextContent('未保存');
  expect(request.mock.calls.every(([, options]) => options.method === 'GET')).toBe(true);
});

it('opens a new workflow from its raw draft and saves YAML without copying read-API metadata', async () => {
  const initial: EditorSpec = {
    id: 'wf', title: '空白工作流', version: '1.0.0', nodes: [{ id: 'wf_start', title: '开始', executor: { type: 'done' } }],
  };
  const edited = { ...initial, title: '修改后的工作流', extension: { keep: true }, content: '保留自定义内容' };
  let stored = initial;
  let token = draftToken;
  let head = draftHead;
  request.mockImplementation(async (url: string, options: BackendRequestOptions) => {
    if (url.endsWith('/access')) return { workflowId: 'wf', canView: true, canEdit: true };
    if (url.endsWith('/workflows/wf')) return { ...initial, updatedAt: 1798510962000 };
    if (url.endsWith('/editor-draft')) return draftRow(stored, token);
    if (url.endsWith('/pack-version?version=draft')) return packSnapshot(stored, head);
    const input = options.data as { spec?: EditorSpec; specJson?: string; requestId?: string };
    if (url.endsWith('/workflows/validate')) return { valid: true, issues: [], normalizedSpec: input.spec };
    if (url.endsWith('/unified-save') && options.method === 'GET') return { protocol: 'workflow-unified-save-v1' };
    if (url.endsWith('/unified-save') && options.method === 'POST') {
      stored = JSON.parse(input.specJson!);
      token = '2'.repeat(64);
      head = 'b'.repeat(40);
      return {
        requestId: input.requestId,
        outcome: 'confirmed',
        reconciliationRequired: false,
        evidence: { db: 'confirmed', git: 'confirmed', inputHash: '3'.repeat(64), commit: head, draftToken: token },
      };
    }
    throw new Error(`Unexpected request ${url}`);
  });
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  await screen.findByRole('button', { name: /开始.*done/ });
  const save = screen.getByRole('button', { name: '保存工作流' });
  await waitFor(() => expect(save).toBeEnabled());
  expect(screen.queryByText(/保存基线已变化/)).not.toBeInTheDocument();
  expect(request.mock.calls.some(([url]) => url.endsWith('/workflows/wf'))).toBe(false);
  expect(request.mock.calls.every(([, options]) => options.method === 'GET')).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: 'YAML' }));
  const yaml = screen.getByRole('textbox', { name: '工作流 YAML' });
  expect(yaml).toHaveValue(editorYaml(initial));
  fireEvent.change(yaml, { target: { value: editorYaml(edited) } });
  fireEvent.click(screen.getByRole('button', { name: '校验 YAML' }));
  const apply = screen.getByRole('button', { name: '应用 YAML 到画布' });
  await waitFor(() => expect(apply).toBeEnabled());
  fireEvent.click(apply);
  expect(request.mock.calls.some(([url]) => url.endsWith('/unified-save'))).toBe(false);
  fireEvent.click(save);
  expect(await screen.findByText('工作流已保存，尚未发布。')).toBeInTheDocument();
  expect(stored).toEqual(edited);
  expect(request.mock.calls.filter(([url, options]) => url.endsWith('/unified-save') && options.method === 'POST'))
    .toEqual([[expect.any(String), expect.objectContaining({ data: expect.objectContaining({
      expectedDraftToken: draftToken, expectedSavedHead: draftHead, specJson: JSON.stringify(edited),
    }) })]]);
  expect(request.mock.calls.some(([url]) => url.includes('/editor-deploy/'))).toBe(false);
});

const driftedGitSpec = { ...spec, title: 'Git 中的旧工作流' };
const recoveryButtonName = '查看差异并恢复';
const recoveryDialogName = '核对并恢复保存基线';
const confirmRecoveryName = '确认以数据库草稿恢复';
const editedYaml = editorYaml({ ...spec, title: '尚未保存的本地编辑' });
const recoveryWrites = () => request.mock.calls.filter(([url, options]) =>
  url.endsWith('/unified-save') && options.method === 'POST',
);

function expectSaveAndPublishDisabled() {
  expect(screen.getByRole('button', { name: '保存工作流', hidden: true })).toBeDisabled();
  expect(screen.getByRole('button', { name: '发布工作流', hidden: true })).toBeDisabled();
}

async function editLocalYaml() {
  fireEvent.click(await screen.findByRole('button', { name: 'YAML' }));
  fireEvent.change(screen.getByRole('textbox', { name: '工作流 YAML' }), { target: { value: editedYaml } });
}

async function openRecovery() {
  fireEvent.click(await screen.findByRole('button', { name: recoveryButtonName }));
  return screen.getByRole('dialog', { name: recoveryDialogName });
}

function confirmRecovery(dialog: HTMLElement) {
  const confirm = within(dialog).getByRole('button', { name: confirmRecoveryName });
  fireEvent.click(confirm);
  return confirm;
}

it('only recovers the reviewed DB draft after confirmation, retains dirty YAML, and unlocks authoring after verification', async () => {
  let completeVerification!: () => void;
  const verification = new Promise<void>((resolve) => { completeVerification = resolve; });
  const newHead = 'b'.repeat(40);
  let wrote = false;
  request.mockImplementation(async (url: string, options: BackendRequestOptions) => {
    const input = options.data as { requestId: string; spec: EditorSpec };
    if (url.endsWith('/editor-draft')) return draftRow(spec);
    if (url.endsWith('/pack-version?version=draft')) {
      if (!wrote) return packSnapshot(driftedGitSpec);
      await verification;
      return packSnapshot(spec, newHead);
    }
    if (url.endsWith('/workflows/validate')) return { valid: true, issues: [], normalizedSpec: input.spec };
    if (url.endsWith('/unified-save') && options.method === 'GET') return { protocol: 'workflow-unified-save-v1' };
    if (url.endsWith('/unified-save') && options.method === 'POST') {
      wrote = true;
      return {
        requestId: input.requestId, outcome: 'confirmed', reconciliationRequired: false,
        evidence: { db: 'confirmed', git: 'confirmed', inputHash: '3'.repeat(64), commit: newHead, draftToken },
      };
    }
    return respond(url, options as { params: Record<string, unknown> });
  });
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  expect(await screen.findByRole('button', { name: recoveryButtonName })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '对照' }));
  expect(screen.getByLabelText('工作流画布')).toBeVisible();
  expect(screen.getByRole('textbox', { name: '工作流 YAML' })).toBeVisible();
  expect(screen.queryByRole('dialog', { name: recoveryDialogName })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '发布历史' }));
  const history = screen.getByRole('dialog', { name: '发布历史' });
  expect(await within(history).findByText('生效发布 #6')).toBeVisible();
  fireEvent.click(within(history).getByRole('button', { name: '关闭弹窗' }));

  await editLocalYaml();
  expectSaveAndPublishDisabled();
  let dialog = await openRecovery();
  expect(within(dialog).getByLabelText('数据库草稿（JSON）')).toHaveTextContent(JSON.stringify(spec));
  expect(within(dialog).getByLabelText('Git Pack 工作流 YAML')).toHaveTextContent(driftedGitSpec.title);
  expect(dialog).not.toHaveTextContent('尚未保存的本地编辑');
  expect(request.mock.calls.every(([, options]) => options.method === 'GET')).toBe(true);
  fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
  expect(screen.queryByRole('dialog', { name: recoveryDialogName })).not.toBeInTheDocument();
  expect(request.mock.calls.every(([, options]) => options.method === 'GET')).toBe(true);
  expect(screen.getByRole('textbox', { name: '工作流 YAML' })).toHaveValue(editedYaml);

  dialog = await openRecovery();
  const confirm = confirmRecovery(dialog);
  fireEvent.click(confirm);
  expect(confirm).toBeDisabled();
  expect(within(dialog).getByRole('button', { name: '取消' })).toBeDisabled();
  expect(within(dialog).getByRole('status')).toHaveTextContent('正在恢复并验证保存基线');
  await waitFor(() => expect(recoveryWrites()).toHaveLength(1));
  expectSaveAndPublishDisabled();
  expect(recoveryWrites()[0][1]).toMatchObject({
    headers: { 'X-User-Id': context.userId },
    data: { expectedSavedHead: draftHead, expectedDraftToken: draftToken, specJson: JSON.stringify(spec), changes: [], preserveDraft: true },
  });
  completeVerification();
  expect(await screen.findByText(/保存基线已恢复并验证/)).toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: '工作流 YAML' })).toHaveValue(editedYaml);
  expect(screen.getByRole('status', { name: '草稿状态' })).toHaveTextContent('未保存');
  expect(screen.getByRole('button', { name: '保存工作流' })).toBeEnabled();
  expect(screen.getByRole('button', { name: '发布工作流' })).toBeEnabled();
  expect(request.mock.calls.some(([url]) => url.includes('/editor-deploy/'))).toBe(false);
});

it('reports a rejected recovery inline and only offers a read before another review', async () => {
  request.mockImplementation((url: string, options: BackendRequestOptions) => {
    if (url.endsWith('/pack-version?version=draft')) return Promise.resolve(packSnapshot(driftedGitSpec));
    if (url.endsWith('/workflows/validate')) {
      const { spec: normalizedSpec } = options.data as { spec: EditorSpec };
      return Promise.resolve({ valid: true, issues: [], normalizedSpec });
    }
    if (url.endsWith('/unified-save')) return Promise.resolve({ protocol: 'unavailable' });
    return respond(url, options as { params: Record<string, unknown> });
  });
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  await editLocalYaml();
  confirmRecovery(await openRecovery());
  expect(await screen.findByRole('alert')).toHaveTextContent(/未能恢复保存基线.*统一保存协议不可用.*联系工作流负责人手动核对/);
  expect(screen.queryByRole('button', { name: recoveryButtonName })).not.toBeInTheDocument();
  expectSaveAndPublishDisabled();
  expect(screen.getByRole('textbox', { name: '工作流 YAML' })).toHaveValue(editedYaml);
  const calls = request.mock.calls.length;
  fireEvent.click(screen.getByRole('button', { name: '重试保存基线' }));
  await openRecovery();
  expect(request.mock.calls.slice(calls).every(([, options]) => options.method === 'GET')).toBe(true);
  expect(recoveryWrites()).toHaveLength(0);
});

it('keeps save and publish blocked with no recovery retry after an unknown write result', async () => {
  request.mockImplementation((url: string, options: BackendRequestOptions) => {
    if (url.endsWith('/pack-version?version=draft')) return Promise.resolve(packSnapshot(driftedGitSpec));
    if (url.endsWith('/workflows/validate')) {
      const { spec: normalizedSpec } = options.data as { spec: EditorSpec };
      return Promise.resolve({ valid: true, issues: [], normalizedSpec });
    }
    if (url.endsWith('/unified-save') && options.method === 'GET') return Promise.resolve({ protocol: 'workflow-unified-save-v1' });
    if (url.endsWith('/unified-save') && options.method === 'POST') return Promise.reject(new Error('Connection lost'));
    return respond(url, options as { params: Record<string, unknown> });
  });
  render(<WorkflowEditorPage context={{ ...context, userId: 'unknown-recovery-user' }} workflows={workflows} />);
  await editLocalYaml();
  confirmRecovery(await openRecovery());
  expect(await screen.findByRole('alert')).toHaveTextContent(/无法确认.*请勿重试.*手动核对/);
  expect(screen.queryByRole('button', { name: recoveryButtonName })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '重试保存基线' })).not.toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: '工作流 YAML' })).toHaveValue(editedYaml);
  expectSaveAndPublishDisabled();
  expect(recoveryWrites()).toHaveLength(1);
});

it('releases a timed-out verification dialog so the user can export without replaying the write', async () => {
  let wrote = false;
  request.mockImplementation((url: string, options: BackendRequestOptions) => {
    if (url.endsWith('/pack-version?version=draft')) {
      return wrote ? new Promise<never>(() => { /* Simulate a read that never settles. */ }) : Promise.resolve(packSnapshot(driftedGitSpec));
    }
    if (url.endsWith('/workflows/validate')) {
      return Promise.resolve({ valid: true, issues: [], normalizedSpec: (options.data as { spec: EditorSpec }).spec });
    }
    if (url.endsWith('/unified-save') && options.method === 'GET') return Promise.resolve({ protocol: 'workflow-unified-save-v1' });
    if (url.endsWith('/unified-save') && options.method === 'POST') {
      wrote = true;
      return Promise.resolve({ requestId: (options.data as { requestId: string }).requestId, outcome: 'confirmed', reconciliationRequired: false,
        evidence: { db: 'confirmed', git: 'confirmed', inputHash: '3'.repeat(64), commit: 'b'.repeat(40), draftToken } });
    }
    return respond(url, options as { params: Record<string, unknown> });
  });
  render(<WorkflowEditorPage context={{ ...context, userId: 'timed-out-recovery-user' }} workflows={workflows} />);
  await editLocalYaml();
  const dialog = await openRecovery();
  jest.useFakeTimers();
  try {
    confirmRecovery(dialog);
    await waitFor(() => expect(recoveryWrites()).toHaveLength(1));
    await act(async () => { jest.advanceTimersByTime(45_000); });
    expect(recoveryWrites()[0][1].signal.aborted).toBe(true);
    expect(screen.getByRole('alert')).toHaveTextContent(/恢复保存基线超时.*请勿重试/);
    expect(screen.queryByRole('dialog', { name: recoveryDialogName })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试保存基线' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '导出工作流 YAML 备份' })).toBeEnabled();
    expect(screen.getByRole('textbox', { name: '工作流 YAML' })).toHaveValue(editedYaml);
    expectSaveAndPublishDisabled();
    expect(recoveryWrites()).toHaveLength(1);
  } finally {
    jest.useRealTimers();
  }
});

it('opens recovery when Git drifts after editor load and uses the recovered head and unchanged DB token on the next save', async () => {
  const driftedHead = 'b'.repeat(40), recoveredHead = 'c'.repeat(40), savedHead = 'd'.repeat(40);
  const savedToken = '3'.repeat(64);
  let head = draftHead, token = draftToken;
  let database: EditorSpec = spec, git: EditorSpec = spec;
  request.mockImplementation((url: string, options: BackendRequestOptions) => {
    if (url.endsWith('/editor-draft')) return Promise.resolve(draftRow(database, token));
    if (url.endsWith('/pack-version?version=draft')) return Promise.resolve(packSnapshot(git, head));
    if (url.endsWith('/workflows/validate')) {
      return Promise.resolve({ valid: true, issues: [], normalizedSpec: (options.data as { spec: EditorSpec }).spec });
    }
    if (url.endsWith('/unified-save') && options.method === 'GET') return Promise.resolve({ protocol: 'workflow-unified-save-v1' });
    if (url.endsWith('/unified-save') && options.method === 'POST') {
      const { requestId, specJson, preserveDraft } = options.data as { requestId: string; specJson: string; preserveDraft?: true };
      git = JSON.parse(specJson);
      if (preserveDraft === true) {
        head = recoveredHead;
      } else {
        database = git;
        [head, token] = [savedHead, savedToken];
      }
      return Promise.resolve({ requestId, outcome: 'confirmed', reconciliationRequired: false,
        evidence: { db: 'confirmed', git: 'confirmed', inputHash: '3'.repeat(64), commit: head, draftToken: token } });
    }
    return respond(url, options as { params: Record<string, unknown> });
  });
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  await editLocalYaml();
  const save = screen.getByRole('button', { name: '保存工作流' });
  await waitFor(() => expect(save).toBeEnabled());
  head = driftedHead;
  git = driftedGitSpec;
  fireEvent.click(save);
  const dialog = await openRecovery();
  expectSaveAndPublishDisabled();
  expect(recoveryWrites()).toHaveLength(0);
  confirmRecovery(dialog);
  expect(await screen.findByText(/保存基线已恢复并验证/)).toBeVisible();
  expect(screen.getByRole('textbox', { name: '工作流 YAML' })).toHaveValue(editedYaml);
  fireEvent.click(save);
  expect(await screen.findByText('工作流已保存，尚未发布。')).toBeVisible();
  expect(recoveryWrites()).toHaveLength(2);
  expect(recoveryWrites()[0][1].data).toMatchObject({ expectedSavedHead: driftedHead, expectedDraftToken: draftToken, preserveDraft: true });
  expect(recoveryWrites()[1][1].data).toMatchObject({ expectedSavedHead: recoveredHead, expectedDraftToken: draftToken });
  expect(recoveryWrites()[1][1].data).not.toHaveProperty('preserveDraft');
  expect(database.title).toBe('尚未保存的本地编辑');
});

it('does not review a DB draft that changed after initial display, even on a baseline-only refresh', async () => {
  let draftReads = 0;
  request.mockImplementation((url: string, options: BackendRequestOptions) => {
    if (url.endsWith('/editor-draft')) return Promise.resolve(draftRow(draftReads++ === 0 ? spec : { ...spec, title: '新的数据库草稿' }));
    if (url.endsWith('/pack-version?version=draft')) return Promise.resolve(packSnapshot(driftedGitSpec));
    return respond(url, options as { params: Record<string, unknown> });
  });
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  await editLocalYaml();
  expect(await screen.findByRole('alert')).toHaveTextContent('数据库草稿与本会话最后确认的规格不同');
  fireEvent.click(screen.getByRole('button', { name: '重试保存基线' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('数据库草稿与本会话最后确认的规格不同');
  expect(screen.queryByRole('button', { name: recoveryButtonName })).not.toBeInTheDocument();
  expectSaveAndPublishDisabled();
  expect(screen.getByRole('textbox', { name: '工作流 YAML' })).toHaveValue(editedYaml);
  expect(request.mock.calls.every(([, options]) => options.method === 'GET')).toBe(true);
});

it('blocks navigation during recovery and aborts an old identity’s request when the editor is replaced', async () => {
  const history = createMemoryHistory({ initialEntries: ['/evolution-factory/task-escort?view=editor&workflowId=wf'] });
  const oldUser = 'switching-recovery-user';
  let settle!: () => void;
  const pending = new Promise<void>((resolve) => { settle = resolve; });
  request.mockImplementation(async (url: string, options: BackendRequestOptions) => {
    if (url.endsWith('/pack-version?version=draft') && (options.headers as Record<string, string>)['X-User-Id'] === oldUser)
      return packSnapshot(driftedGitSpec);
    if (url.endsWith('/workflows/validate')) return { valid: true, issues: [], normalizedSpec: (options.data as { spec: EditorSpec }).spec };
    if (url.endsWith('/unified-save') && options.method === 'GET') return { protocol: 'workflow-unified-save-v1' };
    if (url.endsWith('/unified-save') && options.method === 'POST') {
      await pending;
      throw new Error('Late response from previous identity');
    }
    return respond(url, options as { params: Record<string, unknown> });
  });
  const editor = (userId: string) => (
    <TaskEscortNavigationProvider history={history}>
      <WorkflowEditorPage context={{ ...context, userId }} workflows={workflows} />
    </TaskEscortNavigationProvider>
  );
  const { rerender } = render(editor(oldUser));
  const dialog = await openRecovery();
  confirmRecovery(dialog);
  await waitFor(() => expect(recoveryWrites()).toHaveLength(1));
  act(() => history.push('/elsewhere'));
  expect(history.location.pathname).toBe('/evolution-factory/task-escort');
  expect(screen.queryByRole('dialog', { name: '有未保存的草稿' })).not.toBeInTheDocument();
  fireEvent.keyDown(dialog, { key: 'Escape' });
  expect(screen.getByRole('dialog', { name: recoveryDialogName })).toBeInTheDocument();

  rerender(editor('another-recovery-user'));
  expect(recoveryWrites()[0][1].signal.aborted).toBe(true);
  await act(async () => settle());
  await waitFor(() => expect(screen.getByRole('button', { name: '保存工作流' })).toBeEnabled());
  expect(screen.queryByRole('dialog', { name: recoveryDialogName })).not.toBeInTheDocument();
  expect(screen.queryByText(/无法确认保存基线是否已恢复/)).not.toBeInTheDocument();
});

it('renders a legacy content-only database draft without granting a save baseline', async () => {
  request.mockImplementation((url: string, options: { params: Record<string, unknown> }) =>
    url.endsWith('/editor-draft')
      ? Promise.resolve({ ...draftRow(spec), specJson: JSON.stringify({ content: editorYaml(spec) }) })
      : respond(url, options),
  );
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  expect(await screen.findByRole('button', { name: /准备数据.*cli-script/ })).toBeInTheDocument();
  expect(await screen.findByRole('button', { name: '重试保存基线' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '保存工作流' })).toBeDisabled();
  expect(request.mock.calls.some(([url]) => url.endsWith('/workflows/wf') || url.endsWith('/unified-save'))).toBe(false);
});

it('shows a stored null version verbatim in YAML without treating it as a valid save baseline', async () => {
  request.mockImplementation((url: string, options: { params: Record<string, unknown> }) =>
    url.endsWith('/editor-draft')
      ? Promise.resolve({ ...draftRow(spec), specJson: JSON.stringify({ ...spec, version: null }) })
      : respond(url, options),
  );
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  expect(await screen.findByRole('button', { name: /准备数据.*cli-script/ })).toBeInTheDocument();
  expect(await screen.findByRole('button', { name: '重试保存基线' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '保存工作流' })).toBeDisabled();
  expect(screen.getByLabelText('工作流标识与版本')).not.toHaveTextContent(/\bv/);
  fireEvent.click(screen.getByRole('button', { name: 'YAML' }));
  expect(screen.getByRole('textbox', { name: '工作流 YAML' })).toHaveValue(editorYaml({ ...spec, version: null }));
  expect(request.mock.calls.some(([url]) => url.endsWith('/workflows/wf') || url.endsWith('/unified-save'))).toBe(false);
});

it('rejects a legacy draft whose wrapper belongs to a different workflow', async () => {
  request.mockImplementation((url: string, options: { params: Record<string, unknown> }) =>
    url.endsWith('/editor-draft')
      ? Promise.resolve({ ...draftRow(spec), specJson: JSON.stringify({ id: 'other', content: editorYaml(spec) }) })
      : respond(url, options),
  );
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  expect(await screen.findByRole('alert')).toHaveTextContent(/身份|规格不属于当前工作流/);
  expect(screen.queryByLabelText('工作流画布')).not.toBeInTheDocument();
  expect(request.mock.calls.some(([url]) => url.endsWith('/workflows/wf'))).toBe(false);
});

it('exposes truncated workflow identity through keyboard tooltips rather than native title attributes', async () => {
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  await screen.findByRole('button', { name: /准备数据.*cli-script/ });
  const toolbar = screen.getByLabelText('编辑器工具栏');
  expect(toolbar.querySelector('[title]')).toBeNull();
  const title = within(toolbar).getByRole('heading', { level: 2, name: spec.title });
  const id = within(toolbar).getByText(spec.id, { exact: true });
  for (const [trigger, text] of [[title, spec.title], [id, spec.id]] as const) {
    expect(trigger).toHaveClass('truncate');
    expect(trigger).toHaveAttribute('tabindex', '0');
    fireEvent.focus(trigger);
    expect(await screen.findByRole('tooltip')).toHaveTextContent(text);
    fireEvent.blur(trigger);
    await waitFor(() => expect(screen.queryByRole('tooltip')).not.toBeInTheDocument());
  }
});

it('keeps authoring guidance left-aligned above the actual canvas, without adopting offline demo promises', async () => {
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  const canvas = await screen.findByRole('region', { name: '工作流画布' });
  const guide = screen.getByText(/从左侧添加节点，连接输出与输入/);
  expect(guide).toHaveClass('text-left');
  expect(guide.compareDocumentPosition(canvas) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(guide).toHaveTextContent('保存与发布需分别确认');
  expect(guide).toHaveTextContent('脚本文件使用独立的 Pack 快照');
  expect(guide).not.toHaveTextContent(/离线 DEMO|刷新后丢失/);
});

it('renders real graph, node selections and preserved advanced/raw fields with permission-gated authoring', async () => {
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  fireEvent.click(await screen.findByRole('button', { name: /准备数据.*cli-script/ }));
  const inspector = screen.getByRole('complementary', { name: '节点属性' });
  expect(within(inspector).getByDisplayValue('scripts/a.sh')).toBeInTheDocument();
  fireEvent.click(within(inspector).getByText('高级配置 / 完整节点 JSON'));
  const rawNode = within(inspector).getByRole('textbox', { name: '完整节点 JSON' });
  expect((rawNode as HTMLTextAreaElement).value).toContain('timeoutMs');
  expect((rawNode as HTMLTextAreaElement).value).toContain('2500');
  expect((rawNode as HTMLTextAreaElement).value).toContain('vendorExtension');
  expect(context.navigate).toHaveBeenCalledWith('editor', expect.objectContaining({ nodeId: 'a' }));
  fireEvent.click(screen.getByRole('button', { name: /结果审核.*approval/ }));
  expect(inspector).toHaveTextContent('结果审核');
  for (const name of ['保存工作流', '发布工作流', 'AI 修改'])
    expect(screen.getByRole('button', { name })).toBeEnabled();
  const add = screen.getByRole('button', { name: '添加AI 处理' });
  expect(add).toBeEnabled();
  fireEvent.click(add);
  expect(await screen.findByRole('button', { name: 'AI 处理 · embedded-agent' })).toBeInTheDocument();
  expect(screen.queryByText(/本轮只读|本轮未接入保存/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'YAML' }));
  expect((screen.getByLabelText('工作流 YAML') as HTMLTextAreaElement).value).toContain('vendorExtension:');
  fireEvent.click(screen.getByRole('button', { name: '对照' }));
  expect(screen.getByLabelText('工作流画布')).toBeInTheDocument();
  expect(screen.getByLabelText('工作流 YAML')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '流程设置' }));
  const dialog = screen.getByRole('dialog', { name: '流程设置' });
  expect(dialog).toHaveTextContent('schema');
  expect(dialog).toHaveTextContent('extension');
  fireEvent.click(within(dialog).getByRole('button', { name: '关闭弹窗' }));
  expect(request.mock.calls.every(([, options]) => options.method === 'GET')).toBe(true);
});

it('loads actual scripts in three panes with provenance, selections and no editor write handlers', async () => {
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  await screen.findByRole('button', { name: /准备数据.*cli-script/ });
  expect(request.mock.calls.some(([url]) => url.endsWith('/pack-scripts'))).toBe(false);
  fireEvent.click(screen.getByRole('button', { name: '脚本文件' }));
  fireEvent.click(await screen.findByRole('button', { name: 'scripts/a.sh' }));
  expect(screen.getByLabelText('脚本内容')).toHaveTextContent('echo actual-content');
  expect(screen.getByRole('complementary', { name: '脚本信息' })).toHaveTextContent('real-pack');
  expect(screen.getByRole('complementary', { name: '脚本信息' })).toHaveTextContent('100755');
  fireEvent.click(screen.getByRole('button', { name: 'scripts/b.py' }));
  expect(screen.getByLabelText('脚本内容')).toHaveTextContent('real-python');
  expect(screen.getByRole('button', { name: '保存脚本' })).toBeDisabled();
});

it('opens release history, exact snapshots and explicitly selected deployment diff', async () => {
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  await screen.findByRole('button', { name: /准备数据.*cli-script/ });
  fireEvent.click(screen.getByRole('button', { name: '发布历史' }));
  expect(await screen.findByText('生效发布 #6')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '查看快照 #7' }));
  expect(await screen.findByLabelText('发布快照 #7')).toHaveTextContent('真实护航');
  fireEvent.click(screen.getByRole('button', { name: '选择对比 #6' }));
  fireEvent.click(screen.getByRole('button', { name: '选择对比 #7' }));
  fireEvent.click(screen.getByRole('button', { name: '对比所选发布' }));
  expect(await screen.findByLabelText('版本差异')).toHaveTextContent('旧标题');
  expect(screen.getByLabelText('版本差异')).toHaveTextContent('新标题');
  expect(screen.getByRole('button', { name: '激活版本' })).toBeDisabled();
});

it('preserves 403/malformed states, prevents scripts reads without edit access, supports retry', async () => {
  request.mockImplementation((url: string, options: { params: Record<string, unknown> }) =>
    url.endsWith('/access')
      ? Promise.resolve({ workflowId: 'wf', canView: true, canEdit: false })
      : respond(url, options),
  );
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  await screen.findByRole('button', { name: /准备数据.*cli-script/ });
  for (const name of ['保存工作流', '发布工作流', 'AI 修改'])
    expect(screen.getByRole('button', { name })).toBeDisabled();
  expect(screen.getByRole('button', { name: '添加AI 处理' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '添加AI 处理' }));
  expect(screen.queryByRole('button', { name: 'AI 处理 · embedded-agent' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'YAML' }));
  expect(screen.queryByRole('textbox', { name: '工作流 YAML' })).not.toBeInTheDocument();
  expect(screen.getByLabelText('工作流 YAML')).toHaveTextContent('vendorExtension');
  fireEvent.click(screen.getByRole('button', { name: '脚本文件' }));
  expect(await screen.findByText(/脚本读取需要工作流编辑权限和 Pack/)).toBeInTheDocument();
  expect(request.mock.calls.some(([url]) => /\/(?:pack-scripts|editor-draft)$/.test(url))).toBe(false);
});

it('restores valid node deep link and resets evidence immediately across identity/workflow changes', async () => {
  const { rerender } = render(<WorkflowEditorPage
      context={{ ...context, query: { nodeId: 'b' } }}
      workflows={workflows}
    />);
  expect(await screen.findByRole('complementary', { name: '节点属性' })).toHaveTextContent('结果审核');
  let resolveNext: (value: unknown) => void = () => {
    throw new Error('deferred not initialized');
  };
  request.mockImplementation(
    () =>
      new Promise((resolve) => {
        resolveNext = resolve;
      }),
  );
  rerender(
    <WorkflowEditorPage
      context={{ ...context, scopeKey: 's2', userId: 'bob', workflowId: 'other', query: {} }}
      workflows={workflows}
    />,
  );
  expect(screen.queryByText('scripts/a.sh')).not.toBeInTheDocument();
  expect(screen.queryByRole('complementary', { name: '节点属性' })).not.toBeInTheDocument();
  await waitFor(() => expect(request.mock.calls.some(([, options]) => options.params?.user_id === 'bob')).toBe(true));
  expect(request.mock.calls[0][1].signal.aborted).toBe(true);
  expect(resolveNext).toEqual(expect.any(Function));
});

it('clears node focus when browser query removes the deep link, without refetching the spec', async () => {
  const { rerender } = render(<WorkflowEditorPage
      context={{ ...context, query: { nodeId: 'b' } }}
      workflows={workflows}
    />);
  const inspector = await screen.findByRole('complementary', { name: '节点属性' });
  expect(inspector).toHaveTextContent('结果审核');
  const calls = request.mock.calls.length;
  rerender(<WorkflowEditorPage
      context={{ ...context, query: {} }}
      workflows={workflows}
    />);
  expect(inspector).toHaveTextContent('选择节点查看配置');
  expect(request).toHaveBeenCalledTimes(calls);
});

it('shows malformed spec error with retry, and does not create fallback graph or nodes', async () => {
  request.mockImplementation((url: string, options: { params: Record<string, unknown> }) =>
    url.endsWith('/editor-draft')
      ? Promise.resolve({ ...draftRow(spec), specJson: JSON.stringify({ ...spec, nodes: null }) })
      : respond(url, options),
  );
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('节点列表');
  expect(screen.queryByLabelText('工作流画布')).not.toBeInTheDocument();
  request.mockImplementation(respond);
  fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
  expect(await screen.findByRole('button', { name: /准备数据.*cli-script/ })).toBeInTheDocument();
});

it('shows server Pack denial honestly and retries only that read', async () => {
  request.mockImplementation((url: string, options: { params: Record<string, unknown> }) =>
    url.endsWith('/pack-scripts')
      ? Promise.reject(Object.assign(new Error('Forbidden'), { status: 403 }))
      : respond(url, options),
  );
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  await screen.findByRole('button', { name: /准备数据.*cli-script/ });
  fireEvent.click(screen.getByRole('button', { name: '脚本文件' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Pack 读取权限');
  expect(screen.queryByLabelText('脚本内容')).not.toBeInTheDocument();
  const workflowCalls = request.mock.calls.filter(([url]) => url.endsWith('/editor-draft')).length;
  request.mockImplementation(respond);
  fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
  expect(await screen.findByLabelText('脚本内容')).toHaveTextContent('echo actual-content');
  expect(request.mock.calls.filter(([url]) => url.endsWith('/editor-draft'))).toHaveLength(workflowCalls);
});

it('never reads spec, history or scripts when view permission is explicitly denied', async () => {
  request.mockResolvedValue({ workflowId: 'wf', canView: false, canEdit: false });
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  expect(await screen.findByText('没有工作流查看权限')).toBeInTheDocument();
  expect(request).toHaveBeenCalledTimes(1);
  expect(request.mock.calls[0][0]).toMatch(/\/access$/);
});

it('uses the source two-workspace structure, toolbar history dialog and desktop side inspector', async () => {
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  await screen.findByRole('button', { name: /准备数据.*cli-script/ });
  const inspector = screen.getByRole('complementary', { name: '节点属性' });
  expect(inspector.parentElement).toHaveClass('editor-workspace-panes');
  const workspace = screen.getByRole('group', { name: '编辑器工作区' });
  expect(within(workspace).getAllByRole('button')).toHaveLength(2);
  expect(within(workspace).getByRole('button', { name: '工作流编排' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '发布历史' }));
  const historyDialog = screen.getByRole('dialog', { name: '发布历史' });
  expect(historyDialog).toBeInTheDocument();
  fireEvent.keyDown(historyDialog, { key: 'Escape' });
  expect(screen.queryByRole('dialog', { name: '发布历史' })).not.toBeInTheDocument();
});

it('shows an Origin-specific inline script error without raw response data and retries only that read', async () => {
  request.mockImplementation((url: string, options: { params: Record<string, unknown> }) =>
    url.endsWith('/pack-scripts')
      ? Promise.reject(
          Object.assign(new Error('Origin not allowed'), {
            status: 403,
            data: { error: 'Origin not allowed', code: 'ORIGIN_NOT_ALLOWED', message: 'untrusted raw body' },
          }),
        )
      : respond(url, options),
  );
  render(<WorkflowEditorPage context={context} workflows={workflows} />);
  await screen.findByRole('button', { name: /准备数据.*cli-script/ });
  fireEvent.click(screen.getByRole('button', { name: '脚本文件' }));
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent('脚本请求来源校验失败，请检查访问地址或联系管理员。');
  expect(alert).not.toHaveTextContent(/Pack 读取权限|Origin not allowed|ORIGIN_NOT_ALLOWED|untrusted raw body/);
  expect(screen.queryByLabelText('脚本内容')).not.toBeInTheDocument();
  const nonScriptCalls = request.mock.calls.filter(([url]) => !url.endsWith('/pack-scripts'));
  request.mockImplementation(respond);
  fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
  expect(await screen.findByLabelText('脚本内容')).toHaveTextContent('echo actual-content');
  expect(request.mock.calls.filter(([url]) => !url.endsWith('/pack-scripts'))).toEqual(nonScriptCalls);
  expect(request.mock.calls.filter(([url]) => url.endsWith('/pack-scripts'))).toHaveLength(2);
  expect(request.mock.calls.every(([, options]) => options.method === 'GET')).toBe(true);
  expect(screen.getByRole('button', { name: '保存脚本' })).toBeDisabled();
});
