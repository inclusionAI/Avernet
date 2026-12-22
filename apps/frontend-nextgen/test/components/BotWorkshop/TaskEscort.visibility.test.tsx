/** @jest-environment jsdom */

import TaskEscort from '@/components/BotWorkshop/TaskEscort';
import TaskEscortFlowConfig from '@/components/BotWorkshop/TaskEscortFlowConfig';
import { useTaskEscort } from '@/hooks/useTaskEscort';
import type { BotDomain } from '@/services/botWorkshop';
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';
import React from 'react';

jest.mock('@/components/BotWorkshop/TaskEscortFlowConfig', () => ({
  __esModule: true,
  default: jest.fn(() => <div>工作流配置内容</div>),
}));
jest.mock('@/hooks/useTaskEscort', () => ({
  useTaskEscort: jest.fn().mockReturnValue({ workflowTypes: [], selectedWorkflowId: null }),
}));

const bot = { id: 'bot-1', spaceId: 'space-1', ownerId: 'owner-1', serviceMode: 'service' } as BotDomain;
const mockFlowConfig = jest.mocked(TaskEscortFlowConfig);

beforeEach(() => {
  jest.clearAllMocks();
});

function expectNoTabs() {
  for (const name of ['流程配置', '日志分析', '操作指南']) {
    expect(screen.queryByRole('button', { name })).not.toBeInTheDocument();
    expect(screen.queryByRole('tab', { name })).not.toBeInTheDocument();
  }
}

test('renders workflow configuration directly with the selected Bot scope, without tabs or log loading', () => {
  mockFlowConfig.mockImplementation(function FlowConfigMock({ botId }) {
    const [initialBotId] = React.useState(botId);
    return <div>工作流配置内容：{initialBotId}</div>;
  });
  const { rerender } = render(<TaskEscort bot={bot} editable={false} />);

  expect(screen.getByRole('heading', { name: '任务护航' })).toBeInTheDocument();
  expect(screen.getByText('配置 Bot 的工作流与版本绑定。')).toBeInTheDocument();
  expectNoTabs();
  expect(screen.getByText('工作流配置内容：bot-1')).toBeInTheDocument();
  expect(mockFlowConfig.mock.lastCall?.[0]).toEqual({
    botOwnerId: 'space-1',
    bindingOwnerId: 'owner-1',
    botId: 'bot-1',
    serviceMode: 'service',
    editable: false,
    enabled: true,
  });

  rerender(
    <TaskEscort
      bot={{ ...bot, id: 'bot-2', spaceId: 'space-2', ownerId: 'owner-2', serviceMode: 'non-service' }}
      editable
    />,
  );
  expect(mockFlowConfig.mock.lastCall?.[0]).toEqual({
    botOwnerId: 'space-2',
    bindingOwnerId: 'owner-2',
    botId: 'bot-2',
    serviceMode: 'non-service',
    editable: true,
    enabled: true,
  });
  expect(screen.getByText('工作流配置内容：bot-2')).toBeInTheDocument();
  expect(screen.queryByText('工作流配置内容：bot-1')).not.toBeInTheDocument();
  expect(useTaskEscort).not.toHaveBeenCalled();
});

test('keeps the Bot selection empty state and does not mount workflow configuration without a Bot', () => {
  render(<TaskEscort editable={false} />);

  expect(screen.getByRole('heading', { name: '任务护航' })).toBeInTheDocument();
  expect(screen.getByText('配置 Bot 的工作流与版本绑定。')).toBeInTheDocument();
  expect(screen.getByText('请选择一个 Bot')).toBeInTheDocument();
  expect(screen.getByText('任务护航配置需要绑定具体 Bot。')).toBeInTheDocument();
  expectNoTabs();
  expect(screen.queryByText(/工作流配置内容/)).not.toBeInTheDocument();
  expect(mockFlowConfig).not.toHaveBeenCalled();
  expect(useTaskEscort).not.toHaveBeenCalled();
});
