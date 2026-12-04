import type { TodoProgress, TodoStageProgress } from '@/domain/todos/models';
import { mergeTodoProgressDetails } from '@/domain/todos/progressMerge';

function stage(code: string, stageRolloutId: number, overrides: Partial<TodoStageProgress> = {}): TodoStageProgress {
  return {
    stageInstanceId: `instance-${code}`,
    code,
    name: code,
    order: 1,
    kind: 'bot',
    status: 'completed',
    ownerUserId: '',
    ownerUserName: '',
    executorSubjectId: 'bot-1',
    executorSubjectName: '待办助手',
    summary: '',
    steps: [],
    outputs: [],
    attemptCount: 1,
    detailsLoaded: false,
    ignoredMessageCount: 0,
    stageRolloutId,
    reviewRequired: false,
    ...overrides,
  };
}

function progress(stages: TodoStageProgress[]): TodoProgress {
  return {
    todoId: 'todo-1',
    status: 'in_progress',
    runtimeKind: 'product_collet',
    runtimeUnavailable: false,
    currentStageCode: 'stage-current',
    rolloutRevision: 3,
    stopped: false,
    stages,
  };
}

test('按需加载历史阶段时保留当前阶段已经加载的详情', () => {
  const previous = progress([
    stage('stage-history', 100, { detailsLoaded: false }),
    stage('stage-current', 101, {
      status: 'in_progress',
      detailsLoaded: true,
      summary: '当前阶段最新摘要',
      currentStep: '正在运行测试',
      steps: [
        {
          stepId: 'step-current',
          name: '已完成编码',
          status: 'completed',
          detail: '',
        },
      ],
      messagesComplete: true,
      ignoredMessageCount: 2,
      updatedAt: '2026-12-01T02:00:00Z',
    }),
  ]);
  const incoming = progress([
    stage('stage-history', 100, {
      detailsLoaded: true,
      summary: '历史详情',
      steps: [
        {
          stepId: 'step-history',
          name: '历史阶段完成',
          status: 'completed',
          detail: '',
        },
      ],
    }),
    stage('stage-current', 101, {
      status: 'in_progress',
      summary: '阶段状态：RUNNING',
    }),
  ]);

  const merged = mergeTodoProgressDetails(previous, incoming);

  expect(merged.stages[0]).toEqual(incoming.stages[0]);
  expect(merged.stages[1]).toEqual(previous.stages[1]);
});

test('轮询当前阶段时保留已经加载的历史阶段详情', () => {
  const previous = progress([
    stage('stage-history', 100, {
      detailsLoaded: true,
      summary: '历史详情',
      steps: [
        {
          stepId: 'step-history',
          name: '历史阶段完成',
          status: 'completed',
          detail: '',
        },
      ],
    }),
    stage('stage-current', 101, { status: 'in_progress' }),
  ]);
  const incoming = progress([
    stage('stage-history', 100),
    stage('stage-current', 101, {
      status: 'in_progress',
      detailsLoaded: true,
      currentStep: '正在运行测试',
    }),
  ]);

  const merged = mergeTodoProgressDetails(previous, incoming);

  expect(merged.stages[0]).toEqual(previous.stages[0]);
  expect(merged.stages[1]).toEqual(incoming.stages[1]);
});

test('stage rollout 改变时不保留旧子步骤', () => {
  const previous = progress([
    stage('stage-history', 100, {
      detailsLoaded: true,
      steps: [
        {
          stepId: 'old-step',
          name: '旧版本步骤',
          status: 'completed',
          detail: '',
        },
      ],
    }),
  ]);
  const incoming = progress([stage('stage-history', 200)]);

  expect(mergeTodoProgressDetails(previous, incoming)).toEqual(incoming);
});

test('接口明确返回已加载空详情时清除旧子步骤', () => {
  const previous = progress([
    stage('stage-history', 100, {
      detailsLoaded: true,
      steps: [
        {
          stepId: 'old-step',
          name: '旧版本步骤',
          status: 'completed',
          detail: '',
        },
      ],
    }),
  ]);
  const incoming = progress([stage('stage-history', 100, { detailsLoaded: true })]);

  expect(mergeTodoProgressDetails(previous, incoming)).toEqual(incoming);
});
