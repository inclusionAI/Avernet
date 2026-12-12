/** @jest-environment jsdom */
/**
 * The run detail page's long-payload presentation.
 *
 * A real run dispatches agents with instructions far wider than the log card,
 * and their outputs can open with blank lines or carry tables. All three used to
 * break the 运行记录 and 执行详情 views: the collapsed row grew past the card, and
 * a leading newline produced a blank preview that read as a rendering fault.
 * This fixture mirrors such a run and pins the behavior of both tabs.
 */
import '@testing-library/jest-dom';
import { fireEvent, render, screen, within } from '@testing-library/react';
import AgentComputeRunPage from '@/pages/AgentCompute/Run';

jest.mock('@umijs/max', () => ({
  history: { push: jest.fn() },
  useParams: () => ({ runId: 'run-long' }),
}));

jest.mock('@/services/agentswarm/service', () => ({
  getRun: jest.fn().mockResolvedValue(null),
  getRunDetail: jest.fn(),
  listRuns: jest.fn().mockResolvedValue({ items: [], total: 0, page: 1, page_size: 10 }),
  cancelRun: jest.fn(),
  submitRun: jest.fn(),
  listDefinitions: jest.fn().mockResolvedValue({ items: [], total: 0, page: 1, page_size: 9 }),
  createDefinition: jest.fn(),
  updateDefinition: jest.fn(),
  deleteDefinition: jest.fn(),
  getDefinition: jest.fn(),
}));

jest.mock('@/pages/Workspace/hooks/useOwnedBots', () => ({
  useOwnedBots: () => ({ chatBots: [], isLoading: false, error: null, hasAgentCodingBots: false, reload: jest.fn() }),
}));

const getDetail = () => jest.requireMock('@/services/agentswarm/service').getRunDetail as jest.Mock;

const LONG_INSTRUCTION = `产出季度报告：${'x'.repeat(1200)}`;
/** Opens with two blank lines: the collapsed preview must skip them. */
const BLANK_LEADING_OUTPUT = '\n\n这是真正的第一行正文\n第二行';
const WIDE_TABLE = [
  '| 维度 | 数值 |',
  '| --- | --- |',
  ...Array.from({ length: 8 }, (_, i) => `| 指标 ${i} | ${'9'.repeat(80)} |`),
].join('\n');

const RUN_GOAL = `整理全部数据${'z'.repeat(2000)}`;

function longDetail() {
  return {
    run_id: 'run-long', row_id: 1, status: 'COMPLETED', goal: RUN_GOAL, provider: 'default',
    started_at: 1795771900000, ended_at: 1795771960000,
    final_answer: 'done',
    rounds: [{ round_id: 'r0', stage_index: 0, orchestrator_steps: 1,
      slowest_attempt_steps: 1, cohort_agent_ids: ['writer'],
      started_at: 1795771903859, ended_at: 1795771960000 }],
    agent_catalog: [{ name: 'writer', role: '写手', kind: 'llm' }],
    agents: [{
      agent_id: 'id-writer', name: 'writer', catalog_name: 'writer', role: '写手',
      kind: 'llm', status: 'COMPLETED', depth: 0, spawn_round: 0,
      idempotency_key: 'k-writer', attempts: 1,
      output: `${BLANK_LEADING_OUTPUT}\n\n${WIDE_TABLE}`,
      objective: LONG_INSTRUCTION,
      attempt_ledger: [{ claim_epoch: 1, slice_retry_index: 1, executor_kind: 'llm',
        executor_id: 'e-writer', executor_name: 'writer', binding_state: 'bound',
        result_status: 'COMPLETED', started_at: 1795771903855 }],
    }],
    guards: [],
  };
}

async function openLog() {
  render(<AgentComputeRunPage />);
  fireEvent.click(await screen.findByRole('button', { name: '运行记录' }));
  return screen.findByLabelText('运行记录');
}

/** Every rendered 指令/输出 trigger inside a container. */
function payloadTriggers(root: HTMLElement, label: string): HTMLElement[] {
  return within(root)
    .getAllByRole('button')
    .filter((button) => button.textContent?.trim().startsWith(label));
}

describe('运行详情：长指令与长输出的呈现', () => {
  beforeEach(() => {
    getDetail().mockResolvedValue(longDetail());
  });

  test('运行记录：指令与输出都渲染为可截断的单行预览', async () => {
    const log = await openLog();

    const instruction = payloadTriggers(log, '指令');
    const output = payloadTriggers(log, '输出');
    expect(instruction).toHaveLength(1);
    expect(output).toHaveLength(1);

    // 标签可见，触发器被宽度约束
    expect(instruction[0]).toHaveTextContent('指令');
    expect(output[0]).toHaveTextContent('输出');
    expect(instruction[0]).toHaveClass('w-full', 'min-w-0', 'max-w-full');
    expect(output[0]).toHaveClass('w-full', 'min-w-0', 'max-w-full');
    expect(instruction[0]).not.toHaveClass('flex-wrap');

    // 预览 span 可省略（truncate + min-w-0）
    const preview = output[0].lastElementChild as HTMLElement;
    expect(preview).toHaveClass('truncate', 'min-w-0', 'flex-1');
  });

  test('运行记录：结构化输出折叠时显示紧凑 JSON，而不是单个 `{`', async () => {
    const log = await openLog();

    const output = payloadTriggers(log, '输出')[0];
    const preview = output.lastElementChild as HTMLElement;
    // 载荷是对象 ⇒ 预览从第一个键开始，且在一行内
    expect(preview.textContent).not.toBe('{');
    expect(preview.textContent).toContain('这是真正的第一行正文');
  });

  test('执行详情：Agent 面板同样截断长指令并跳过空行预览', async () => {
    render(<AgentComputeRunPage />);
    const pane = await screen.findByLabelText('Agent 详情');

    const output = payloadTriggers(pane, '输出')[0];
    expect(output).toHaveClass('w-full', 'min-w-0');
    expect(output.lastElementChild).toHaveClass('truncate');
    expect(output.lastElementChild?.textContent).not.toBe('{');
  });

  test('运行记录：展开结构化输出，内容为纯代码块且限定在块内', async () => {
    const log = await openLog();
    const output = payloadTriggers(log, '输出')[0];

    fireEvent.click(output);
    const pre = output.parentElement?.querySelector('pre');
    expect(pre).toBeInTheDocument();
    expect(pre).toHaveClass('overflow-auto', 'whitespace-pre');
    // 块内不再叠加按钮
    expect(pre?.querySelector('button')).toBeNull();
  });

  test('执行详情：最终结果以代码块呈现，无多余内边距', async () => {
    render(<AgentComputeRunPage />);

    const final = await screen.findByText('最终结果');
    const section = final.parentElement as HTMLElement;
    const pre = section.querySelector('pre');
    expect(pre).toBeInTheDocument();
    expect(pre?.textContent).toBe('done');
    // 代码块本身就是容器：外面不再套一层带内边距的卡片
    expect(section.querySelector('.p-4')).toBeNull();
    expect(pre?.closest('.rounded-xl')).toBeNull();
  });
});