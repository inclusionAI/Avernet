/** @jest-environment jsdom */
// ToolStepsView / ThinkingRow —— 回复过程展示：分组与摘要文案、结束后自动收起、出错保持展开、
// 旧格式回退到组件库、思考行输出中展开结束后收起。
import { ThinkingRow, ToolStepsBlock, ToolStepsView } from '@/components/Workspace/ToolSteps';
import {
  describeStep,
  groupToolSteps,
  parseToolSteps,
  summarizeToolSteps,
  type ToolStepView,
} from '@/components/Workspace/ToolSteps/toolStepsPresentation';
import { describe, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom/jest-globals';
import { act, render, screen } from '@testing-library/react';

jest.mock('@tc-chat/ui/es/MarkdownRender/plugins/components', () => ({
  ToolComponent: () => <div data-testid="sdk-tool" />,
}));

const step = (overrides: Partial<ToolStepView>): ToolStepView => ({
  id: overrides.id ?? Math.random().toString(36).slice(2),
  tool: 'exec',
  title: 'exec',
  status: 'success',
  ...overrides,
});
// Raw shapes are accepted on purpose: the parser infers status and duration when they are absent.
const encoded = (steps: object[]) => ({ 'data-steps': encodeURIComponent(JSON.stringify(steps)) });

describe('toolStepsPresentation', () => {
  it('reads steps from the data-steps attribute and from tag body JSON, and returns null for legacy cards', () => {
    expect(parseToolSteps(encoded([step({ id: 'a' })]))?.[0].id).toBe('a');
    expect(parseToolSteps({ children: JSON.stringify({ steps: [{ id: 'b', tool: 'read', title: 'read' }] }) })?.[0].tool).toBe('read');
    expect(parseToolSteps({ 'data-name': 'exec', 'data-success': 'true' })).toBeNull();
    expect(parseToolSteps({ 'data-steps': 'not-json' })).toBeNull();
  });

  it('infers failures from output text when no explicit status is given', () => {
    const steps = parseToolSteps(encoded([{ id: 'a', tool: 'read', title: 'read', output: 'Error: file not found' }]))!;
    expect(steps[0].status).toBe('error');
  });

  it('groups steps by kind in first-appearance order with readable labels', () => {
    const groups = groupToolSteps([
      step({ tool: 'exec' }),
      step({ tool: 'read' }),
      step({ tool: 'exec' }),
      step({ tool: 'process' }),
      step({ tool: 'unknown-kind' }),
    ]);
    expect(groups.map((group) => group.heading)).toEqual(['已运行 2 条命令', '已读取 1 个文件', '已处理 1 个后台进程', '已使用 1 次工具']);
    const running = groupToolSteps([step({ status: 'running' }), step({ tool: 'read' })]);
    expect(running.map((group) => group.heading)).toEqual(['正在运行命令', '已读取 1 个文件']);
  });

  it('describes each step in one line with a short target', () => {
    expect(describeStep(step({ tool: 'exec', input: 'wc -l /a/SKILL.md' }))).toEqual({ text: '已运行命令', target: 'wc -l /a/SKILL.md' });
    expect(describeStep(step({ tool: 'read', input: '/home/admin/.openclaw/workspace/SKILL.md' }))).toEqual({ text: '已读取文件', target: 'SKILL.md' });
    expect(describeStep(step({ tool: 'process' }))).toEqual({ text: '已处理后台进程', target: undefined });
  });

  it('never shows raw JSON arguments as a file name', () => {
    expect(describeStep(step({ tool: 'read', input: JSON.stringify({ encoding: 'utf-8', limit: 10 }) }))).toEqual({
      text: '已读取文件',
      target: undefined,
    });
  });

  it('shows only the verb for history steps, which carry no arguments', () => {
    expect(describeStep(step({ tool: 'exec', title: 'exec' }))).toEqual({ text: '已运行命令', target: undefined });
    expect(describeStep(step({ tool: 'read', title: 'read' }))).toEqual({ text: '已读取文件', target: undefined });
  });

  it('converts millisecond durations from the connector to seconds', () => {
    const [step] = parseToolSteps(encoded([{ id: 'a', tool: 'exec', duration: 10500 }, { id: 'b', tool: 'read', duration: 200 }]))!;
    expect(step.duration).toBe(10.5);
    expect(parseToolSteps(encoded([{ id: 'b', tool: 'read', duration: 200 }]))![0].duration).toBe(0.2);
  });

  it('reads the command or path out of JSON arguments written by the connector', () => {
    expect(describeStep(step({ tool: 'exec', input: JSON.stringify({ command: 'date +%Y-%m-%d' }) }))).toEqual({
      text: '已运行命令',
      target: 'date +%Y-%m-%d',
    });
    expect(describeStep(step({ tool: 'read', input: JSON.stringify({ path: '/home/admin/.openclaw/workspace/SKILL.md' }) }))).toEqual({
      text: '已读取文件',
      target: 'SKILL.md',
    });
    expect(describeStep(step({ tool: 'read', input: JSON.stringify({ file_path: '/usr/lib/node_modules/openclaw/skills/x/SKILL.md' }) }))).toEqual({
      text: '已读取文件',
      target: 'SKILL.md',
    });
  });

  it('summarises running, failed and finished runs', () => {
    const running = groupToolSteps([step({ status: 'success' }), step({ status: 'running' })]);
    const failed = groupToolSteps([step({ status: 'error' }), step({ status: 'success' })]);
    const done = groupToolSteps([step({ status: 'success' }), step({ status: 'success' })]);
    expect(summarizeToolSteps(running)).toEqual({ tone: 'running', text: '执行中 · 已完成 1/2 步' });
    expect(summarizeToolSteps(failed)).toEqual({ tone: 'error', text: '执行异常 · 1 步失败' });
    expect(summarizeToolSteps(done, 15.6)).toEqual({ tone: 'success', text: '已执行 2 步 · 15.6 秒' });
  });
});

describe('ToolStepsView', () => {
  it('starts folded once finished and expands on click', () => {
    render(<ToolStepsView {...encoded([step({ id: 'a', tool: 'exec' })])} data-time="3.2" />);
    expect(screen.getByText('已执行 1 步 · 3.2 秒')).toBeInTheDocument();
    expect(screen.queryByText('已运行命令 · 1 条')).not.toBeInTheDocument();

    act(() => {
      screen.getByRole('button', { name: /已执行 1 步/ }).click();
    });
    expect(screen.getByText('已运行 1 条命令')).toBeInTheDocument();
    expect(screen.getByText('已运行命令')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /收起详情/ })).toBeInTheDocument();
  });

  it('folds a group on the first click because groups start expanded', () => {
    render(<ToolStepsView {...encoded([step({ id: 'a', tool: 'exec' })])} />);
    act(() => {
      screen.getByRole('button', { name: /已执行 1 步/ }).click();
    });
    expect(screen.getByText('已运行命令')).toBeInTheDocument();

    act(() => {
      screen.getByRole('button', { name: /已运行 1 条命令/ }).click();
    });
    expect(screen.queryByText('已运行命令')).not.toBeInTheDocument();

    act(() => {
      screen.getByRole('button', { name: /已运行 1 条命令/ }).click();
    });
    expect(screen.getByText('已运行命令')).toBeInTheDocument();
  });

  it('keeps the state the reader chose during the fold delay', () => {
    jest.useFakeTimers();
    try {
      const { rerender } = render(<ToolStepsView {...encoded([step({ id: 'a', status: 'running' })])} />);
      rerender(<ToolStepsView {...encoded([step({ id: 'a', status: 'success' })])} />);
      act(() => {
        screen.getByRole('button', { name: /已执行 1 步/ }).click();
      });
      act(() => {
        jest.advanceTimersByTime(800);
      });
      // The click collapsed it; the timer must not re-open or re-fold it on its own.
      expect(screen.queryByText('已运行命令')).not.toBeInTheDocument();
    } finally {
      jest.useRealTimers();
    }
  });

  it('stays open while running and folds itself shortly after the run finishes', () => {
    jest.useFakeTimers();
    try {
      const { rerender } = render(<ToolStepsView {...encoded([step({ id: 'a', status: 'running' })])} />);
      expect(screen.getByText('执行中 · 已完成 0/1 步')).toBeInTheDocument();
      expect(screen.getByText('正在运行命令')).toBeInTheDocument();

      rerender(<ToolStepsView {...encoded([step({ id: 'a', status: 'success' })])} />);
      expect(screen.getByText('已运行 1 条命令')).toBeInTheDocument();
      act(() => {
        jest.advanceTimersByTime(800);
      });
      expect(screen.queryByText('已运行命令 · 1 条')).not.toBeInTheDocument();
      expect(screen.getByText('已执行 1 步')).toBeInTheDocument();
    } finally {
      jest.useRealTimers();
    }
  });

  it('keeps a failed run open and marks the failing step', () => {
    render(<ToolStepsView {...encoded([step({ id: 'a', tool: 'read', status: 'error' })])} />);
    expect(screen.getByText('执行异常 · 1 步失败')).toBeInTheDocument();
    expect(screen.getByText('已读取 1 个文件，含失败步骤')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^已读取文件\s.*失败$/ })).toBeInTheDocument();
  });

  it('leaves legacy cards to the SDK component', () => {
    render(<ToolStepsView data-name="exec" data-success="true" data-time="1" />);
    expect(screen.getByTestId('sdk-tool')).toBeInTheDocument();
  });

  it('shows a step detail with duration, input and output when a row is expanded', () => {
    render(
      <ToolStepsView
        {...encoded([step({ id: 'a', tool: 'exec', duration: 2000, input: 'ls', output: 'file' })])}
        data-time="2"
      />,
    );
    act(() => {
      screen.getByRole('button', { name: /已执行 1 步/ }).click();
    });
    act(() => {
      screen.getByRole('button', { name: /已运行命令/ }).click();
    });
    expect(screen.getByText('耗时 2 秒')).toBeInTheDocument();
    expect(screen.getByText('输入：ls')).toBeInTheDocument();
    expect(screen.getByText('输出：file')).toBeInTheDocument();
  });
});

describe('ToolStepsBlock', () => {
  it('renders the layered view for tool_execution message blocks, which bypass Markdown', () => {
    render(
      <ToolStepsBlock
        block={{
          type: 'tool_execution',
          steps: [
            { id: 'a', tool: 'exec', title: 'exec', status: 'success', duration: 1500, input: 'date', output: '2026-12-21' },
            { id: 'b', tool: 'read', title: 'read', status: 'success', duration: 500 },
          ],
        }}
      />,
    );
    expect(screen.getByText('已执行 2 步 · 2 秒')).toBeInTheDocument();
    act(() => {
      screen.getByRole('button', { name: /已执行 2 步/ }).click();
    });
    expect(screen.getByText('已运行 1 条命令')).toBeInTheDocument();
    expect(screen.getByText('已读取 1 个文件')).toBeInTheDocument();
  });

  it('renders nothing for an empty block', () => {
    const { container } = render(<ToolStepsBlock block={{ type: 'tool_execution', steps: [] }} />);
    expect(container.querySelector('[data-testid="tool-steps-view"]')).not.toBeInTheDocument();
  });
});

describe('ThinkingRow', () => {
  it('expands while streaming and folds itself once streaming ends', () => {
    jest.useFakeTimers();
    try {
      const { rerender } = render(<ThinkingRow block={{ content: '先找文件再统计', isLoading: true }} />);
      expect(screen.getByText('深度思考中…')).toBeInTheDocument();
      expect(screen.getByText('先找文件再统计')).toBeInTheDocument();

      rerender(<ThinkingRow block={{ content: '先找文件再统计', isLoading: false }} />);
      act(() => {
        jest.advanceTimersByTime(800);
      });
      expect(screen.getByText('深度思考')).toBeInTheDocument();
      expect(screen.queryByText('先找文件再统计')).not.toBeInTheDocument();
    } finally {
      jest.useRealTimers();
    }
  });

  it('starts folded for history and toggles on click', () => {
    render(<ThinkingRow block={{ content: '历史思考内容', isLoading: false }} />);
    expect(screen.queryByText('历史思考内容')).not.toBeInTheDocument();
    act(() => {
      screen.getByRole('button', { name: /深度思考/ }).click();
    });
    expect(screen.getByText('历史思考内容')).toBeInTheDocument();
  });
});
