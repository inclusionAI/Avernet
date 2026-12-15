/** @jest-environment jsdom */
import type { TodoProgress, TodoStageProgress } from '@/domain/todos/models';
import { TodoProgressPanel } from '@/pages/Lab/Todos/components/TodoProgressPanel';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { render, screen } from '@testing-library/react';

const stage: TodoStageProgress = {
  stageInstanceId: 'stage-instance-1',
  code: 'stage_1',
  name: '需求分析',
  order: 1,
  kind: 'bot',
  status: 'completed',
  ownerUserId: '',
  ownerUserName: '',
  executorSubjectId: 'bot-1',
  executorSubjectName: '待办助手',
  summary: '',
  currentStep: undefined,
  steps: [],
  outputs: [],
  attemptCount: 1,
  detailsLoaded: false,
  ignoredMessageCount: 0,
  reviewRequired: false,
};

const progress: TodoProgress = {
  todoId: 'todo-1',
  status: 'in_progress',
  runtimeKind: 'product_collet',
  runtimeUnavailable: false,
  currentStageCode: 'stage_2',
  rolloutRevision: 1,
  stopped: false,
  stages: [stage],
};

test('阶段子步骤加载失败时展示可重试提示', () => {
  render(
    <TodoProgressPanel
      progress={{ ...progress, runtimeErrorCode: 'product_stage_details_unavailable' }}
      ownerBotUserIdMap={{}}
      botNameMap={{}}
      loading={false}
      error={null}
      onRetry={jest.fn()}
      onExpandStage={jest.fn()}
    />,
  );

  expect(screen.getByText('子步骤加载失败，请重试。')).toBeInTheDocument();
});
