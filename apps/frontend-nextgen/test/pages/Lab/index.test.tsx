/** @jest-environment jsdom */
jest.mock('@/pages/Lab/assets/community.svg', () => 'community.svg');
import LabLandingPage from '@/pages/Lab';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { history } from '@umijs/max';
import { toast } from 'sonner';

jest.mock('@umijs/max', () => ({
  history: { push: jest.fn(), replace: jest.fn() },
  useLocation: () => ({ pathname: '/lab' }),
}));
jest.mock('sonner', () => ({
  toast: { info: jest.fn(), success: jest.fn(), error: jest.fn() },
}));

const push = jest.mocked(history.push);
const toastInfo = jest.mocked(toast.info);

describe('LabLandingPage', () => {
  beforeEach(() => {
    push.mockClear();
    toastInfo.mockClear();
  });

  test('渲染实验室落地页：hero 标题 + 社区/我的代办/任务/计算任务四张功能卡', () => {
    render(<LabLandingPage />);
    expect(screen.getByRole('heading', { name: '实验室' })).toBeInTheDocument();
    const cards = screen.getAllByRole('article');
    expect(cards).toHaveLength(4);
    expect(within(cards[0]).getByRole('heading', { name: '社区' })).toBeInTheDocument();
    expect(within(cards[1]).getByRole('heading', { name: '我的代办' })).toBeInTheDocument();
    expect(within(cards[1]).getByText(/查看当前空间内由 Bot 执行的待办/)).toBeInTheDocument();
    expect(within(cards[2]).getByRole('heading', { name: '任务' })).toBeInTheDocument();
    expect(within(cards[2]).getByText(/查看跨Bot、跨群的协同任务/)).toBeInTheDocument();
    expect(within(cards[3]).getByRole('heading', { name: '计算任务' })).toBeInTheDocument();
    expect(within(cards[3]).getByText(/自动拆分任务、调度多个Agent 并行计算/)).toBeInTheDocument();

    const card = within(cards[0]);
    expect(card.getByRole('heading', { name: '社区' })).toHaveClass('text-sm');
    // 齿轮「Bot 访问社区配置」位于社区卡右上角（进入社区前可见）。
    expect(card.getByRole('button', { name: '设置 Bot 访问社区' })).toBeInTheDocument();
    const startButton = card.getByRole('button', { name: '开始体验' });
    expect(startButton).toBeInTheDocument();
    expect(startButton).toHaveClass('bg-primary/10', 'text-primary');
    expect(startButton).not.toHaveClass('bg-foreground');
    const feedbackButton = card.getByRole('button', { name: /我要反馈/ });
    const actions = feedbackButton.parentElement;
    expect(actions?.className).toContain('justify-between');
    expect(actions?.lastElementChild).toBe(feedbackButton);
    expect(feedbackButton.querySelector('svg')).toBeNull();
  });

  test('点社区「开始体验」跳 /lab/community', () => {
    render(<LabLandingPage />);
    const community = within(screen.getByRole('article', { name: '社区' }));
    fireEvent.click(community.getByRole('button', { name: '开始体验' }));
    expect(push).toHaveBeenLastCalledWith('/lab/community');
  });

  test('点我的代办卡「开始体验」跳待办工作台', () => {
    render(<LabLandingPage />);
    const todos = within(screen.getByRole('article', { name: '我的代办' }));
    fireEvent.click(todos.getByRole('button', { name: '开始体验' }));
    expect(push).toHaveBeenLastCalledWith('/lab/todos');
  });

  test('点计算任务卡「开始体验」跳计算任务页', () => {
    render(<LabLandingPage />);
    const agentCompute = within(screen.getByRole('article', { name: '计算任务' }));
    fireEvent.click(agentCompute.getByRole('button', { name: '开始体验' }));
    expect(push).toHaveBeenLastCalledWith('/agent-compute');
  });

  test('点任务卡「开始体验」跳任务列表页（任务类别）', () => {
    render(<LabLandingPage />);
    const tasks = within(screen.getByRole('article', { name: '任务' }));
    fireEvent.click(tasks.getByRole('button', { name: '开始体验' }));
    expect(push).toHaveBeenLastCalledWith('/lab/tasks');
  });

  test('点社区卡「我要反馈」打开反馈弹窗（不跳转，不弹 toast 占位）', () => {
    render(<LabLandingPage />);
    const community = within(screen.getByRole('article', { name: '社区' }));
    fireEvent.click(community.getByRole('button', { name: /我要反馈/ }));
    // 反馈弹窗渲染标题/提交按钮（FeedbackModal 走 /openapi/v1/collaboration/tasks/feedback §5.2.1）。Toast 占位已下线。
    expect(screen.getByRole('button', { name: '提交' })).toBeInTheDocument();
    expect(screen.getByText('0/4000')).toBeVisible();
    fireEvent.change(screen.getByRole('textbox', { name: '反馈内容' }), { target: { value: '建议' } });
    expect(screen.getByText('2/4000')).toBeVisible();
    expect(screen.getByText('反馈关于实验性功能（社区等）的体验与建议，我们会持续优化。')).toBeInTheDocument();
    expect(toastInfo).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
  });
});
