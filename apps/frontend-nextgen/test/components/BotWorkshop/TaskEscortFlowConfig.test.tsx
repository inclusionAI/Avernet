/** @jest-environment jsdom */

import TaskEscortFlowConfig from '@/components/BotWorkshop/TaskEscortFlowConfig';
import { useTaskEscortFlowConfig } from '@/hooks/useTaskEscortFlowConfig';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('@/hooks/useTaskEscortFlowConfig');
jest.mock('@/components/BotWorkshop/TaskEscortFlowConfig/WorkflowDagView', () => () => null);

const mockedUseTaskEscortFlowConfig = useTaskEscortFlowConfig as jest.MockedFunction<typeof useTaskEscortFlowConfig>;

beforeEach(() => {
  HTMLElement.prototype.hasPointerCapture = jest.fn(() => false);
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
  HTMLElement.prototype.scrollIntoView = jest.fn();
});

test('opens the YAML creation dialog and submits the form', async () => {
  const createWorkflowFromYaml = jest.fn().mockResolvedValue({ ok: true });
  mockedUseTaskEscortFlowConfig.mockReturnValue({
    workflows: [],
    selectedWorkflowId: null,
    spec: null,
    isLoadingList: false,
    isLoadingSpec: false,
    isCreatingWorkflow: false,
    isSaving: false,
    error: null,
    dirty: false,
    selectWorkflow: jest.fn(),
    refreshList: jest.fn().mockResolvedValue(undefined),
    createWorkflowFromYaml,
    updateSpec: jest.fn(),
    saveSpec: jest.fn().mockResolvedValue({ ok: true }),
  });

  render(<TaskEscortFlowConfig botOwnerId="space-1" botId="bot-1" enabled />);

  fireEvent.click(screen.getByRole('button', { name: '从工作流配置文本创建工作流' }));
  expect(screen.getByRole('dialog', { name: '从工作流配置文本创建工作流' })).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText('粘贴工作流配置文本（YAML）'), {
    target: { value: 'id: risk-processor' },
  });
  fireEvent.change(screen.getByLabelText('命令（可选）'), { target: { value: 'risk_processor' } });
  fireEvent.change(screen.getByLabelText('备注（可选）'), { target: { value: '稳定版' } });
  fireEvent.click(screen.getByRole('button', { name: '创建' }));

  await waitFor(() =>
    expect(createWorkflowFromYaml).toHaveBeenCalledWith({
      yaml: 'id: risk-processor',
      command: 'risk_processor',
      remark: '稳定版',
    }),
  );
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
});

test('dirty editor requires confirmation before opening YAML creation', () => {
  const confirm = jest.spyOn(window, 'confirm').mockReturnValue(false);
  mockedUseTaskEscortFlowConfig.mockReturnValue({
    workflows: [],
    selectedWorkflowId: 'wf-a',
    spec: { id: 'wf-a' } as never,
    isLoadingList: false,
    isLoadingSpec: false,
    isCreatingWorkflow: false,
    isSaving: false,
    error: null,
    dirty: true,
    selectWorkflow: jest.fn(),
    refreshList: jest.fn().mockResolvedValue(undefined),
    createWorkflowFromYaml: jest.fn().mockResolvedValue({ ok: true }),
    updateSpec: jest.fn(),
    saveSpec: jest.fn().mockResolvedValue({ ok: true }),
  });
  render(<TaskEscortFlowConfig botOwnerId="space-1" botId="bot-1" enabled />);
  const trigger = screen.getByRole('button', { name: '从工作流配置文本创建工作流' });
  fireEvent.click(trigger);
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole('dialog', { name: '从工作流配置文本创建工作流' })).not.toBeInTheDocument();
  confirm.mockReturnValue(true);
  fireEvent.click(trigger);
  expect(screen.getByRole('dialog', { name: '从工作流配置文本创建工作流' })).toBeInTheDocument();
  confirm.mockRestore();
});
