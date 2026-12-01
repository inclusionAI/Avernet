/** @jest-environment jsdom */
/**
 * The status bar's goal line.
 *
 * A run goal can contain a URL or token with no spaces. `break-words` alone does
 * not split those, so the status card used to grow past the viewport and the
 * page gained a horizontal scrollbar. The goal must wrap inside the card.
 */
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';
import AgentComputeRunPage from '@/pages/AgentCompute/Run';

jest.mock('@umijs/max', () => ({
  history: { push: jest.fn() },
  useParams: () => ({ runId: 'run-goal' }),
}));

jest.mock('@/services/agentswarm/service', () => ({
  getRun: jest.fn().mockResolvedValue(null),
  getRunDetail: jest.fn().mockResolvedValue(null),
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

// The page seeds its summary from `polling.run` / `detail.detail` in effects, so
// the mocked hooks must return stable references like the real ones do; a fresh
// object per render re-triggers those effects forever.
jest.mock('@/hooks/useRunPolling', () => {
  const polling = {
    run: {
      run_id: 'run-goal', status: 'COMPLETED', goal_excerpt: `整理${'z'.repeat(2000)}`,
      started_at: 1795771900000, ended_at: 1795771960000,
    },
  };
  return { useRunPolling: () => polling };
});

jest.mock('@/hooks/useRunDetail', () => {
  const detail = {
    detail: {
      run_id: 'run-goal', status: 'COMPLETED', goal: `整理${'z'.repeat(2000)}`,
      rounds: [], agents: [], agent_catalog: [], guards: [],
    },
    phase: 'ready',
    error: null,
    reload: jest.fn(),
  };
  return { useRunDetail: () => detail };
});

describe('运行详情状态条：长目标', () => {
  test('目标换行显示且不撑宽卡片', async () => {
    render(<AgentComputeRunPage />);

    const status = await screen.findByLabelText('运行状态');
    const goal = status.querySelector('p');
    expect(goal).not.toBeNull();

    // 保留换行、可任意断行、纵向滚动、不横向撑开
    expect(goal).toHaveClass('whitespace-pre-wrap');
    expect(goal).toHaveClass('break-words');
    expect(goal).toHaveClass('wrap-anywhere');
    expect(goal).toHaveClass('min-w-0');
    expect(goal).toHaveClass('overflow-auto');
    expect(goal).toHaveTextContent('整理');
  });

  test('状态卡片容器允许收缩，页面无横向滚动容器', async () => {
    render(<AgentComputeRunPage />);

    const status = await screen.findByLabelText('运行状态');
    expect(status).toHaveClass('min-w-0');

    const headerRow = status.querySelector('div');
    expect(headerRow).toHaveClass('min-w-0');

    // 页面上不应出现以横向滚动兜底的容器
    const overflowX = document.querySelectorAll('[class*="overflow-x"]');
    expect(overflowX).toHaveLength(0);
  });
});