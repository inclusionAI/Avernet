/** @jest-environment jsdom */

import TaskEscort from '@/components/BotWorkshop/TaskEscort';
import type { BotDomain } from '@/domain/botWorkshop';
import { useTaskEscort } from '@/hooks/useTaskEscort';
import { useTaskEscortFlowConfig } from '@/hooks/useTaskEscortFlowConfig';
import { taskEscortService } from '@/services/taskEscort';
import '@testing-library/jest-dom';
import { act, render, screen } from '@testing-library/react';

jest.mock('@/hooks/useTaskEscort', () => {
  const actual = jest.requireActual<typeof import('@/hooks/useTaskEscort')>('@/hooks/useTaskEscort');
  return { ...actual, useTaskEscort: jest.fn(actual.useTaskEscort) };
});
jest.mock('@/hooks/useTaskEscortFlowConfig', () => {
  const actual = jest.requireActual<typeof import('@/hooks/useTaskEscortFlowConfig')>('@/hooks/useTaskEscortFlowConfig');
  return { ...actual, useTaskEscortFlowConfig: jest.fn(actual.useTaskEscortFlowConfig) };
});
jest.mock('@/services/taskEscort');
jest.mock('@/components/BotWorkshop/TaskEscortFlowConfig/WorkflowDagView', () => () => null);

const bot: BotDomain = {
  id: 'bot-1',
  entityKey: 'bot-1',
  name: 'Test Bot',
  spaceId: 'space-1',
  spaceKind: 'personal',
  ownership: 'personal',
  deployment: 'cloud',
  serviceMode: 'service',
  canUpgradeToService: false,
  lifecycle: 'draft',
  runtime: {
    engine: 'openclaw',
    isAgentCodingBot: false,
    isDefaultBot: false,
    capabilityProfile: { canPublish: true, canEdit: true, canChat: true, canViewLogs: true },
    visibleInOpenCore: true,
  },
  completeness: 'complete',
  warnings: [],
  actions: [],
  disabledActions: {},
};
const cases: Array<[string, BotDomain | undefined]> = [['with a Bot', bot], ['without a Bot', undefined]];

beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(taskEscortService.listWorkflows).mockResolvedValue([]);
  jest.mocked(taskEscortService.listWorkflowTypes).mockResolvedValue([]);
  jest.mocked(taskEscortService.listFlowRuns).mockResolvedValue([]);
});

test.each(cases)('keeps the task header but removes tabs and all body content %s', async (_label, selectedBot) => {
  let container: HTMLElement;
  await act(async () => {
    ({ container } = render(<TaskEscort bot={selectedBot} />));
  });

  expect(screen.getByRole('heading', { name: '任务护航', level: 2 })).toBeInTheDocument();
  expect(screen.getByText('配置护航流程，跟踪并分析 Bot 任务的执行日志。')).toBeInTheDocument();
  for (const label of ['流程配置', '日志分析', '操作指南', '选择工作流…', '从 YAML 创建工作流', '刷新']) {
    expect(screen.queryByText(label)).not.toBeInTheDocument();
  }
  expect(screen.queryByRole('button')).not.toBeInTheDocument();
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(container!.textContent).toBe('任务护航配置护航流程，跟踪并分析 Bot 任务的执行日志。');
});

test.each(cases)('does not mount task/config hooks or read workflows %s', async (_label, selectedBot) => {
  await act(async () => {
    render(<TaskEscort bot={selectedBot} />);
  });

  expect(useTaskEscort).not.toHaveBeenCalled();
  expect(useTaskEscortFlowConfig).not.toHaveBeenCalled();
  expect(taskEscortService.listWorkflows).not.toHaveBeenCalled();
  expect(taskEscortService.listWorkflowTypes).not.toHaveBeenCalled();
  expect(taskEscortService.listFlowRuns).not.toHaveBeenCalled();
  expect(taskEscortService.getWorkflow).not.toHaveBeenCalled();
  expect(taskEscortService.getFlowRun).not.toHaveBeenCalled();
});
