/** @jest-environment jsdom */
import RsiWorkbench from '@/pages/RsiWorkbench';
import { Editor } from '@/pages/RsiWorkbench/Editor';
import { backendRequest } from '@/services/backendApi/httpClient';
import { isRsiEnabled } from '@/services/rsi/enabled';

import { createRsiRequestKey } from '@/utils/rsiRequestKey';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
jest.mock('@/services/rsi/enabled', () => ({ isRsiEnabled: jest.fn() }));
jest.mock('@/utils/rsiRequestKey', () => ({ createRsiRequestKey: jest.fn() }));

const caps = { operator: true, publisher: true, pr_delivery: true, experiments: ['aicoding-1207'] };
const config = {
  config_version: 1 as const,
  target: { type: 'aicoding' as const, version: '1207', scope: { ocb: ['skills/**/*.md'] } },
  strategy: { ref: 'sample/strategy@1.0.0' },
  inputs: {},
  evaluation: { enabled: true, mode: 'candidate_only' },
  budget: { max_rounds: 3 },
};
const http = jest.mocked(backendRequest);
const ok = (data: unknown) => ({ code: 200000, data });
// jsdom has no layout. The real Select scrolls the focused option into view.
beforeAll(() => {
  if (!HTMLElement.prototype.scrollIntoView)
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: jest.fn() });
});
async function pickOption(label: string, name: string | RegExp) {
  const button = await screen.findByRole('combobox', { name: label });
  await waitFor(() => expect(button.hasAttribute('disabled')).toBe(false));
  fireEvent.keyDown(button, { key: 'ArrowDown' });
  fireEvent.click(await screen.findByRole('option', { name }));
}
const click = async (name: string) => fireEvent.click(await screen.findByRole('button', { name }));
beforeEach(() => {
  jest.resetAllMocks();
  jest.mocked(isRsiEnabled).mockReturnValue(true);
  let n = 0;
  jest.mocked(createRsiRequestKey).mockImplementation(() => 'req-' + ++n);
});
afterEach(() => jest.restoreAllMocks());

test('disabled environments make no request and bot-only users cannot enter operator forms', async () => {
  jest.mocked(isRsiEnabled).mockReturnValue(false);
  const view = render(<RsiWorkbench />);
  expect(http).not.toHaveBeenCalled();
  jest.mocked(isRsiEnabled).mockReturnValue(true);
  http.mockResolvedValue(ok({ items: [], total: 0, capabilities: { operator: false, publisher: false } }));
  view.rerender(<RsiWorkbench />);
  await screen.findByText('最近任务');
  expect(screen.queryByText('策略管理')).toBeNull();
  expect(screen.queryByText('数据集')).toBeNull();
});

test('reuse keeps the historical tab and submission retries the preview with the same key', async () => {
  let attempts = 0;
  http.mockImplementation(async (path): Promise<any> => {
    if (path.endsWith('/task-config:preview')) return ok(config);
    if (path.endsWith('/runs')) {
      if (!attempts++) throw new Error('响应丢失');
      return ok({ run_id: 'submitted' });
    }
    return ok({ items: [], total: 0 });
  });
  const started = jest.fn();
  render(<Editor config={config} caps={caps} started={started} saved={jest.fn()} back={jest.fn()} />);
  expect(screen.getByRole('button', { name: '12.07 策略实验' }).getAttribute('aria-pressed')).toBe('true');
  await click('预览配置');
  await click('确认发起');
  await screen.findByText('响应丢失');
  await click('确认发起');
  await waitFor(() => expect(started).toHaveBeenCalledWith('submitted'));
  const calls = http.mock.calls.filter(([url]) => url.endsWith('/runs'));
  expect(calls.map(([, options]) => options?.headers?.['Idempotency-Key'])).toEqual(['req-2', 'req-2']);
  expect(calls[0][1]?.data).toEqual(config);
});

test('approval uses the selected second round even when the last run differs', async () => {
  jest.spyOn(window, 'confirm').mockReturnValue(true);
  const best = {
    run_id: 'second',
    candidate_id: 'candidate',
    evaluation_id: 'second',
    round: 2,
    passed: 47,
    total: 50,
  };
  const row = {
    task_id: 'root',
    run_id: 'last',
    review_status: 'pending',
    status: 'completed',
    kind: 'repo',
    name: '多轮测试',
    round: 3,
    max_rounds: 3,
    rounds: [],
    selection_final: true,
    best_candidate: best,
    started_at: '2026-12-29T00:00:00Z',
  };
  http.mockImplementation(
    async (path): Promise<any> => ok(path.endsWith('/tasks') ? { items: [row], total: 1, capabilities: caps } : row),
  );
  render(<RsiWorkbench />);
  await click('详情');
  fireEvent.change(await screen.findByLabelText('审核意见'), { target: { value: '同意' } });
  await click('批准候选');
  await waitFor(() =>
    expect(http).toHaveBeenCalledWith(
      '/openapi/v1/rsi/runs/second/review',
      expect.objectContaining({
        method: 'POST',
        data: { candidate_id: 'candidate', evaluation_id: 'second', decision: 'approve', reason: '同意' },
      }),
    ),
  );
});

test.each([
  { draft_only: true, auto_draft: { status: 'pending' }, review_status: 'pending', apply: false },
  { draft_only: true, auto_draft: undefined, review_status: 'approve', apply: true },
  { draft_only: false, auto_draft: undefined, review_status: 'approve', apply: false },
])('manual handoff is limited to approved draft-only tasks %j', async ({ apply, ...flags }) => {
  jest.spyOn(window, 'confirm').mockReturnValue(true);
  const row = {
    ...flags,
    task_id: 'root',
    run_id: 'last',
    status: 'completed',
    kind: 'bot',
    name: '草稿测试',
    round: 3,
    max_rounds: 3,
    rounds: [],
    selection_final: true,
    delivery_status: 'not_started',
    best_candidate: { run_id: 'second', round: 2, passed: 4, total: 5 },
    started_at: '2026-12-29T00:00:00Z',
  };
  http.mockImplementation(
    async (path): Promise<any> => ok(path.endsWith('/tasks') ? { items: [row], total: 1, capabilities: caps } : row),
  );
  render(<RsiWorkbench />);
  await click('详情');
  await screen.findByText('草稿测试');
  expect(screen.queryByText('批准候选')).toBeNull();
  const handoff = screen.queryByText('交付到草稿');
  expect(Boolean(handoff)).toBe(apply);
  if (handoff) fireEvent.click(handoff);
  await waitFor(() =>
    expect(
      http.mock.calls.filter(([path, opts]) => path === '/openapi/v1/rsi/runs/second:apply' && opts?.method === 'POST'),
    ).toHaveLength(apply ? 1 : 0),
  );
});

const source = { kind: 'git', repository: 'https://example.invalid/data.git', ref: 'experiments/v2', path: 'tasks' };
const datasetRow = { name: '任务归档', dataset_id: 'ds_one', source };
const dataCatalog = {
  items: [datasetRow],
  total: 1,
  sources: [{ repository: source.repository, ref: '*', path: '*' }],
};
const version = {
  version_id: 'dv_first',
  created_at: '2026-12-29T11:00:00Z',
  status: 'ready',
  file_count: 12,
  archive_sha: 'a'.repeat(40),
};
function mockDatasets() {
  http.mockImplementation(async (path, opts): Promise<any> => {
    if (path.endsWith('/tasks')) return ok({ items: [], total: 0, capabilities: caps });
    if (path.endsWith('/datasets') && opts?.method === 'POST')
      return ok({ dataset_id: 'ds_new', version_id: 'dv_new', status: 'pending' });
    if (path.endsWith('/datasets')) return ok(dataCatalog);
    if (path.endsWith('/versions'))
      return ok({ items: [{ ...version, version_id: 'dv_next', status: 'pending' }, version], total: 2 });
    if (path.endsWith('/task-templates/aicoding-1207')) return ok(config);
    if (path.endsWith('/task-templates/aicoding'))
      return ok({
        ...config,
        target: { ...config.target, version: 'dev' },
        evaluation: { enabled: true, mode: 'paired' },
      });
    if (path.endsWith('/task-config:preview')) return ok(opts?.data);
    return ok({ items: [], total: 0 });
  });
}
test('registers concrete Git source without accepting a URL typed by the user', async () => {
  mockDatasets();
  render(<RsiWorkbench />);
  await click('数据集');
  await screen.findByText('任务归档');
  await click('登记数据集');
  fireEvent.change(screen.getByLabelText('数据集名称'), { target: { value: '第二批' } });
  fireEvent.change(screen.getByLabelText('数据分支'), { target: { value: source.ref } });
  await click('确认导入');
  await waitFor(() =>
    expect(http).toHaveBeenCalledWith(
      '/openapi/v1/rsi/datasets',
      expect.objectContaining({ method: 'POST', data: { name: '第二批', source } }),
    ),
  );
});

test.each(['发起进化', '12.07 实验'])(
  'launches %s from the exact ready version and keeps its pin when switching templates',
  async (label) => {
    mockDatasets();
    render(<RsiWorkbench />);
    await click('数据集');
    fireEvent.click(await screen.findByText('任务归档'));
    await screen.findByText('dv_first');
    expect(screen.getByText('dv_next').closest('tr')?.querySelector('button')).toBeNull();
    const launch = screen.getByText('dv_first').closest('tr')!;
    fireEvent.click(Array.from(launch.querySelectorAll('button')).find((el) => el.textContent === label)!);
    await waitFor(() => expect(screen.getByRole('combobox', { name: '数据版本' }).textContent).toContain('dv_first'));
    expect((screen.getByLabelText('仓库起点') as HTMLInputElement).value).toBe(label === '发起进化' ? 'dev' : '1207');
    await click(label === '发起进化' ? '12.07 策略实验' : 'AICoding 进化');
    await click('预览配置');
    await screen.findByText('配置已通过预检');
    expect(http).toHaveBeenCalledWith(
      '/openapi/v1/rsi/task-config:preview',
      expect.objectContaining({
        data: expect.objectContaining({ inputs: { dataset: { dataset_id: 'ds_one', version_id: 'dv_first' } } }),
      }),
    );
  },
);

test('an older waiting stage cannot override a verified Bot draft or allow another review', async () => {
  const best = { run_id: 'winner', candidate_id: 'changed', round: 2, passed: 5, total: 5, judge_mean: 9.2 };
  const task = {
    task_id: 'first',
    run_id: 'winner',
    name: '多轮草稿',
    kind: 'bot',
    status: 'completed',
    stage: 'await_human_approval',
    review_status: 'approve',
    delivery_status: 'draft',
    selection_final: true,
    best_candidate: best,
    loop_status: 'stopped:all_passed',
    auto_draft: { status: 'submitted' },
    delivery: { status: 'draft', draft_version: 3, version: 2, editor_verified: true },
    round: 2,
    max_rounds: 3,
    started_at: '2026-12-29T00:00:00Z',
    rounds: [{ ...best, status: 'completed', stage: 'await_human_approval', score: best }],
    delivery_decision: {
      eligible: true,
      baseline: { passed: 4, judge_mean: 8.8 },
      explanation: '得分提升。满足草稿交付条件，仍需核验权限和草稿状态。',
    },
  };
  http.mockImplementation(async (path): Promise<any> => {
    if (path.endsWith('/tasks')) return ok({ items: [task], total: 1, capabilities: caps });
    if (path.endsWith('/cases'))
      return ok({
        items: [
          { case_id: 'question', baseline: false, candidate: true, change: 'improved', candidate_grade: { score: 9 } },
        ],
        total: 1,
      });
    if (path.endsWith('/diff'))
      return ok({ genome_patch: { ops: [{ target: 'persona/AGENTS.md', edits: [{ diff: '+新增规则' }] }] } });
    return ok(task);
  });
  render(<RsiWorkbench />);
  await click('详情');
  await screen.findByText('v3 草稿');
  expect(screen.getByText(/自动审核通过，草稿已写入并核验/)).toBeTruthy();
  expect(screen.getByText(/全部通过，提前结束/)).toBeTruthy();
  expect(screen.queryByText(/仍需核验|待审核|批准候选/)).toBeNull();
  await screen.findByText('+新增规则');
  await click('逐题评测');
  await screen.findByText('改善');
  expect(screen.getByText('通过 · 9 分')).toBeTruthy();
  expect(http.mock.calls.every(([, opts]) => !opts?.method || opts.method === 'GET')).toBe(true);
});

test.each([
  [{ ...config, target: { type: 'bot', bot_id: 'service' } }, 'Bot 进化'],
  [{ ...config, target: { ...config.target, version: 'dev' }, evaluation: { mode: 'paired' } }, 'AICoding 进化'],
])('a pasted config cannot silently switch the historical target to %s', async (body, tab) => {
  http.mockResolvedValue(ok({ items: [], total: 0 }));
  render(<Editor config={config} caps={caps} started={jest.fn()} saved={jest.fn()} back={jest.fn()} />);
  await click('编辑完整 JSON');
  fireEvent.change(screen.getByLabelText('完整任务配置'), { target: { value: JSON.stringify(body) } });
  await click('预览配置');
  expect(await screen.findByText(new RegExp('请切换到「' + tab + '」'))).toBeTruthy();
  expect(http.mock.calls.some(([path]) => path.endsWith(':preview') || path.endsWith('/runs'))).toBe(false);
});

test.each([
  ['bot', true, '达标后写入草稿，正式发布仍由你确认'],
  ['bot', false, '不自动写入草稿'],
  ['paired', true, '审核通过后创建 PR，不自动合并'],
  ['paired', false, '不自动创建 PR'],
  ['candidate_only', false, '仅评候选，不创建 PR'],
])('confirmation reflects the normalized %s delivery flag %s', async (mode, enabled, text) => {
  const bot = mode === 'bot';
  const normalized = {
    ...config,
    target: bot
      ? { type: 'bot' as const, bot_id: 'service', scope: ['persona/*.md'] }
      : { ...config.target, version: mode === 'paired' ? 'dev' : '1207' },
    delivery: bot ? { auto_apply_best_to_draft: enabled } : { create_pr_after_approval: enabled },
    evaluation: { enabled: true, mode },
  };
  http.mockImplementation(
    async (path): Promise<any> => ok(path.endsWith(':preview') ? normalized : { items: [], total: 0 }),
  );
  render(<Editor config={normalized} caps={caps} started={jest.fn()} saved={jest.fn()} back={jest.fn()} />);
  await click('预览配置');
  await screen.findByText(text);
  expect(http.mock.calls.some(([path]) => path.endsWith('/runs'))).toBe(false);
});

test('a manual dataset selection follows both repo templates without carrying the evaluation mode', async () => {
  mockDatasets();
  render(<Editor template="aicoding" caps={caps} started={jest.fn()} saved={jest.fn()} back={jest.fn()} />);
  await pickOption('输入数据集', /任务归档/);
  await pickOption('数据版本', /dv_first/);
  await click('12.07 策略实验');
  await click('预览配置');
  await screen.findByText('仅评候选，不创建 PR');
  const payload = () => http.mock.calls.filter(([url]) => url.endsWith(':preview')).at(-1)?.[1]?.data;
  expect(payload()).toMatchObject({
    inputs: { dataset: { dataset_id: 'ds_one', version_id: 'dv_first' } },
    evaluation: { mode: 'candidate_only' },
  });
  await click('返回修改');
  await pickOption('数据版本', '最新就绪版本');
  await click('AICoding 进化');
  await click('预览配置');
  await screen.findByText('不自动创建 PR');
  expect(payload()).toMatchObject({ inputs: { dataset: { dataset_id: 'ds_one' } }, evaluation: { mode: 'paired' } });
  expect((payload() as typeof config & { inputs: { dataset: object } }).inputs.dataset).not.toHaveProperty(
    'version_id',
  );
});

test('shows live case progress before a round has a final score', async () => {
  const round = { run_id: 'r1', status: 'running', outcome: 'candidate', stage: 'eval_queued', round: 1 };
  const task = {
    ...round,
    task_id: 'r1',
    name: '评测进度',
    kind: 'bot',
    max_rounds: 2,
    started_at: '2026-12-29T00:00:00Z',
    rounds: [round],
  };
  http.mockImplementation(async (path): Promise<any> => {
    if (path.endsWith('/tasks')) return ok({ items: [task], total: 1, capabilities: caps });
    if (path.endsWith('/cases'))
      return ok({ items: [{ case_id: 'question', status: 'pending', change: 'unknown' }], total: 1 });
    return ok(task);
  });
  render(<RsiWorkbench />);
  await click('详情');
  await screen.findByText('评测中');
  await click('逐题评测');
  await screen.findByText('待处理');
  expect(screen.queryByText('不可比')).toBeNull();
  expect(screen.queryByText('评测反馈')).toBeNull();
});

test('a scoreless terminal round switches from cases to the first non-paged tab', async () => {
  let failed = false;
  http.mockImplementation(async (path): Promise<any> => {
    const round = {
      run_id: 'r1',
      round: 1,
      status: failed ? 'failed' : 'running',
      stage: failed ? 'failed' : 'eval_queued',
    };
    const task = { ...round, task_id: 'r1', kind: 'repo', max_rounds: 1, rounds: [round] };
    if (path.endsWith('/tasks')) return ok({ items: [task], total: 1, capabilities: caps });
    if (path.endsWith('/cases')) return ok({ items: [], total: 0 });
    if (path.endsWith('/strategy-input')) return ok({ proof: 'snapshot' });
    return ok(task);
  });
  render(<RsiWorkbench />);
  await click('详情');
  await click('逐题评测');
  await waitFor(() => expect(http.mock.calls.some(([p]) => p.endsWith('/cases'))).toBe(true));
  failed = true;
  await click('刷新');
  await waitFor(() => expect(screen.queryByText('逐题评测')).toBeNull());
  expect(screen.getByRole('button', { name: '策略输入' }).getAttribute('aria-pressed')).toBe('true');
  await screen.findByText(/snapshot/);
});

test('a failed list and detail refresh preserves unsaved approval text and blocks stale decisions', async () => {
  let offline = false;
  const task = {
    task_id: 'r1',
    run_id: 'r1',
    status: 'completed',
    review_status: 'pending',
    kind: 'repo',
    max_rounds: 1,
    selection_final: true,
    round: 1,
    rounds: [],
    best_candidate: { run_id: 'r1', candidate_id: 'c', evaluation_id: 'r1', round: 1, passed: 2, total: 2 },
  };
  http.mockImplementation(async (path): Promise<any> => {
    if (offline) throw new Error('临时断开');
    return ok(path.endsWith('/tasks') ? { items: [task], total: 1, capabilities: caps } : task);
  });
  render(<RsiWorkbench />);
  await click('详情');
  fireEvent.change(await screen.findByLabelText('审核意见'), { target: { value: '再核对一下' } });
  offline = true;
  await click('刷新');
  await screen.findAllByText(/临时断开/);
  expect((screen.getByLabelText('审核意见') as HTMLTextAreaElement).value).toBe('再核对一下');
  expect((screen.getByRole('button', { name: '批准候选' }) as HTMLButtonElement).matches(':disabled')).toBe(true);
  offline = false;
  await click('刷新');
  await waitFor(() => expect(screen.queryAllByText(/临时断开/)).toHaveLength(0));
  expect((screen.getByLabelText('审核意见') as HTMLTextAreaElement).value).toBe('再核对一下');
});

test('a removed registration source requires explicit reselection instead of silently switching repositories', async () => {
  const other = { ...source, repository: 'https://example.invalid/other.git' };
  let sources = [source, other];
  http.mockImplementation(
    async (path): Promise<any> =>
      ok(path.endsWith('/tasks') ? { items: [], total: 0, capabilities: caps } : { ...dataCatalog, sources }),
  );
  render(<RsiWorkbench />);
  await click('数据集');
  await screen.findByText('任务归档');
  await click('登记数据集');
  fireEvent.change(screen.getByLabelText('数据集名称'), { target: { value: '保留名称' } });
  await pickOption('数据仓库', /other[.]git/);
  sources = [source];
  await click('刷新');
  await screen.findByText(/原数据源已不可用/);
  expect((screen.getByLabelText('数据集名称') as HTMLInputElement).value).toBe('保留名称');
  expect((screen.getByRole('button', { name: '确认导入' }) as HTMLButtonElement).matches(':disabled')).toBe(true);
});
