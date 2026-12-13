/** @jest-environment jsdom */
import type {
  TodoArtifact,
  TodoProductInteraction,
  TodoProductInteractionTimeline,
  TodoStageProgress,
} from '@/domain/todos/models';
import { TodoProductInteractionTimelineView } from '@/pages/Lab/Todos/components/product-interaction/TodoProductInteractionTimeline';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

const interaction: TodoProductInteraction = {
  interactionId: 'interaction-1',
  todoId: 'todo-1',
  kind: 'human_message',
  actorId: 'human-1',
  actorName: '风太',
  requestMessage: '请补充最近一周的数据',
  deliveryState: 'succeeded',
  productColletId: 1,
  response: { type: 'RE_DO', message: '已收到，正在重新分析。' },
  createdAt: '2026-11-30T06:00:00Z',
  updatedAt: '2026-11-30T06:00:01Z',
};

const timeline: TodoProductInteractionTimeline = {
  events: [
    {
      eventId: 'todo-started',
      todoId: 'todo-1',
      eventType: 'todo_started',
      occurredAt: '2026-11-30T05:54:00Z',
      title: '待办开始',
      description: '事件分析任务',
    },
    {
      eventId: 'stage-started',
      todoId: 'todo-1',
      eventType: 'stage_started',
      occurredAt: '2026-11-30T05:55:00Z',
      title: '阶段开始',
      stageName: '事件分析',
      description: '阶段内部说明',
    },
    {
      eventId: 'chart-progress',
      todoId: 'todo-1',
      eventType: 'progress',
      occurredAt: '2026-11-30T05:58:00Z',
      title: '已生成数据图表',
      stageName: '图表生成',
    },
    {
      eventId: 'artifact-created',
      todoId: 'todo-1',
      eventType: 'artifact',
      occurredAt: '2026-11-30T06:05:00Z',
      title: '事件分析报告',
      stageName: '事件分析',
      description: 'file',
      triggerInteractionId: 'interaction-1',
    },
  ],
  sessions: [
    {
      sessionId: 'assistant-session',
      speaker: 'todo_assistant',
      startedAt: '2026-11-30T05:54:00Z',
      interactionIds: [],
      eventIds: ['todo-started', 'stage-started', 'chart-progress'],
    },
    {
      sessionId: 'human-session',
      speaker: 'human',
      startedAt: '2026-11-30T06:00:00Z',
      actorId: 'human-1',
      actorName: '风太',
      interactionIds: ['interaction-1'],
      eventIds: ['artifact-created'],
    },
  ],
};

const fileArtifact: TodoArtifact = {
  artifactId: 'artifact-file',
  todoId: 'todo-1',
  executionId: 'execution-1',
  artifactName: '事件分析报告',
  kind: 'file',
  content: {
    fileName: '事件分析报告.md',
    fileType: 'text/markdown',
    size: 128,
    isFinalArtifact: true,
  },
  createdAt: '2026-11-30T06:05:00Z',
};

function renderTimeline(
  currentTimeline = timeline,
  options: {
    artifacts?: TodoArtifact[];
    onReadArtifact?: (artifactId: string, disposition: 'inline' | 'attachment') => Promise<Blob>;
  } = {},
) {
  return (
    <TodoProductInteractionTimelineView
      timeline={currentTimeline}
      interactions={[interaction]}
      artifacts={options.artifacts ?? []}
      onReadArtifact={options.onReadArtifact ?? jest.fn()}
      onCancel={jest.fn()}
    />
  );
}

function stageButtons() {
  return screen.getAllByRole('button', { name: /阶段执行详情/ });
}

describe('TodoProductInteractionTimelineView', () => {
  it('历史互动缺少名称时展示 Actor 身份，不冒充当前登录用户', () => {
    const interactionWithoutName = {
      ...interaction,
      actorId: '149844',
      actorName: undefined,
    };
    const timelineWithoutName = {
      ...timeline,
      sessions: timeline.sessions.map((session) =>
        session.speaker === 'human' ? { ...session, actorId: '149844', actorName: undefined } : session,
      ),
    };

    render(
      <TodoProductInteractionTimelineView
        timeline={timelineWithoutName}
        interactions={[interactionWithoutName]}
        onCancel={jest.fn()}
      />,
    );

    expect(screen.getByText('149844')).toBeInTheDocument();
    expect(screen.queryByText('当前查看者')).not.toBeInTheDocument();
  });

  it('执行轨迹与产物在 session 卡内按 stage 分组，不再外挂执行情况块', () => {
    render(renderTimeline());

    expect(screen.getAllByText('开始处理待办「事件分析任务」')).toHaveLength(1);
    expect(screen.queryByText('执行情况')).not.toBeInTheDocument();

    const buttons = stageButtons();
    expect(buttons).toHaveLength(3);
    expect(screen.getAllByText('事件分析').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('图表生成')).toBeInTheDocument();

    const analysisButton = stageButtons()[0];
    expect(analysisButton).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(analysisButton);
    expect(analysisButton).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('开始事件分析')).toBeInTheDocument();

    const artifactMessage = screen.getByText('产出产物「事件分析报告」');
    const stageSection = artifactMessage.closest('section');
    expect(stageSection).not.toBeNull();
    expect(stageSection).toHaveAttribute('aria-label', '事件分析 阶段执行情况');
  });

  it('stage 分组折叠状态在刷新后保留人工展开状态', () => {
    const view = render(renderTimeline());
    const analysisButton = stageButtons()[0];

    expect(analysisButton).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(analysisButton);
    expect(analysisButton).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('开始事件分析')).toBeInTheDocument();

    const refreshedTimeline: TodoProductInteractionTimeline = {
      ...timeline,
      events: [
        ...timeline.events,
        {
          eventId: 'progress-updated',
          todoId: 'todo-1',
          eventType: 'progress',
          occurredAt: '2026-11-30T05:59:00Z',
          title: '已完成信息收集',
          stageName: '事件分析',
        },
      ],
      sessions: timeline.sessions.map((session) =>
        session.sessionId === 'assistant-session'
          ? {
              ...session,
              eventIds: [...session.eventIds, 'progress-updated'],
            }
          : { ...session },
      ),
    };

    view.rerender(renderTimeline(refreshedTimeline));

    expect(stageButtons()[0]).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('进度：已完成信息收集')).toBeInTheDocument();
  });

  it('互动保持 Human 与待办助手对话，stage 产物在对应分组内展示', () => {
    render(renderTimeline());

    expect(screen.getByText('请补充最近一周的数据')).toBeInTheDocument();
    expect(screen.getAllByText('风太').length).toBeGreaterThan(0);
    expect(screen.getByText('已收到，正在重新分析。')).toBeInTheDocument();

    const artifactMessage = screen.getByText('产出产物「事件分析报告」').closest('li');
    expect(artifactMessage).not.toBeNull();
    expect(within(artifactMessage as HTMLElement).queryByText('待办助手')).not.toBeInTheDocument();
    expect(artifactMessage?.querySelector('time')).toHaveAttribute('datetime', '2026-11-30T06:05:00Z');
    expect(screen.queryByText('file')).not.toBeInTheDocument();
  });

  it('历史文件产物可以从 stage 分组中打开预览', async () => {
    const onReadArtifact = jest.fn().mockResolvedValue(new Blob(['# 分析报告']));
    const timelineWithArtifactId: TodoProductInteractionTimeline = {
      ...timeline,
      events: timeline.events.map((event) =>
        event.eventId === 'artifact-created' ? { ...event, artifactId: fileArtifact.artifactId } : event,
      ),
    };

    render(renderTimeline(timelineWithArtifactId, { artifacts: [fileArtifact], onReadArtifact }));

    fireEvent.click(screen.getByRole('button', { name: '预览' }));

    await waitFor(() => expect(onReadArtifact).toHaveBeenCalledWith(fileArtifact.artifactId, 'inline'));
  });

  it('自动门禁调整以待办助手会话合并展示并承接新一轮执行', () => {
    const gateFailureInteraction: TodoProductInteraction = {
      interactionId: 'gate-failure-interaction',
      todoId: 'todo-1',
      kind: 'gate_failure',
      actorId: 'todo-assistant',
      actorName: '待办助手',
      requestMessage: '原始门禁失败协议消息不应展示',
      deliveryState: 'succeeded',
      productColletId: 1,
      response: { type: 'OPTIMIZE', message: '原始规划决策协议消息不应展示' },
      createdAt: '2026-11-30T06:10:00Z',
      updatedAt: '2026-11-30T06:10:01Z',
    };
    const failedGateFailureInteraction: TodoProductInteraction = {
      ...gateFailureInteraction,
      interactionId: 'failed-gate-failure-interaction',
      requestMessage: '失败的原始门禁协议消息也不应展示',
      deliveryState: 'failed',
      response: undefined,
      failureCode: 'gate_failure_not_replanned',
      createdAt: '2026-11-30T06:12:00Z',
      updatedAt: '2026-11-30T06:12:01Z',
    };
    const automaticTimeline: TodoProductInteractionTimeline = {
      events: [
        timeline.events[0],
        {
          eventId: 'automatic-adjustment',
          todoId: 'todo-1',
          eventType: 'automatic_adjustment',
          occurredAt: '2026-11-30T06:10:00Z',
          title: '自动调整执行方案',
          stageName: '代码开发',
          description:
            '代码开发门禁未通过。我收到以下反馈：\n- 代码开发：空值场景未处理\n\n因此我调整了执行方案：\n- 代码开发：修复空值问题并补充测试',
          rolloutId: 12,
        },
        {
          eventId: 'automatic-progress',
          todoId: 'todo-1',
          eventType: 'progress',
          occurredAt: '2026-11-30T06:11:00Z',
          title: '已开始修复空值问题',
          stageName: '代码开发',
          rolloutId: 12,
        },
      ],
      sessions: [
        {
          sessionId: 'assistant-session',
          speaker: 'todo_assistant',
          startedAt: '2026-11-30T05:54:00Z',
          interactionIds: [],
          eventIds: ['todo-started'],
        },
        {
          sessionId: 'automatic-session',
          speaker: 'todo_assistant',
          startedAt: '2026-11-30T06:10:00Z',
          interactionIds: [gateFailureInteraction.interactionId],
          eventIds: ['automatic-adjustment', 'automatic-progress'],
        },
      ],
    };

    render(
      <TodoProductInteractionTimelineView
        timeline={automaticTimeline}
        interactions={[gateFailureInteraction, failedGateFailureInteraction]}
        onCancel={jest.fn()}
      />,
    );

    expect(screen.getByText(/代码开发门禁未通过。我收到以下反馈/)).toHaveTextContent('因此我调整了执行方案');
    expect(screen.getAllByText('待办助手')).toHaveLength(2);
    expect(screen.queryByText('风太')).not.toBeInTheDocument();
    expect(stageButtons()).toHaveLength(1);
    expect(stageButtons()[0]).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('进度：已开始修复空值问题')).toBeInTheDocument();
    expect(screen.queryAllByText(/代码开发门禁未通过。我收到以下反馈/)).toHaveLength(1);
    expect(screen.queryByText('原始门禁失败协议消息不应展示')).not.toBeInTheDocument();
    expect(screen.queryByText('原始规划决策协议消息不应展示')).not.toBeInTheDocument();
    expect(screen.queryByText('失败的原始门禁协议消息也不应展示')).not.toBeInTheDocument();
    expect(screen.queryByText('失败码：gate_failure_not_replanned')).not.toBeInTheDocument();
  });

  it('同框多轮互动与 stage 分组按时间穿插展示', () => {
    const secondInteraction: TodoProductInteraction = {
      ...interaction,
      interactionId: 'interaction-2',
      requestMessage: '再补充同类产品的价格变化',
      response: { type: 'RE_DO', message: '已收到，正在补充分析。' },
      targetInteractionId: interaction.interactionId,
      createdAt: '2026-11-30T14:10:00+08:00',
      updatedAt: '2026-11-30T14:10:01+08:00',
    };
    const thirdInteraction: TodoProductInteraction = {
      ...interaction,
      interactionId: 'interaction-3',
      requestMessage: '不用回复，我测试下',
      response: { type: 'DO_NOTHING', message: '不用调整方案' },
      targetInteractionId: secondInteraction.interactionId,
      createdAt: '2026-11-30T14:20:00+08:00',
      updatedAt: '2026-11-30T14:20:01+08:00',
    };
    const outerInteraction: TodoProductInteraction = {
      ...interaction,
      interactionId: 'interaction-4',
      requestMessage: '开启另一项分析',
      response: { type: 'RE_DO', message: '已开始另一项分析。' },
      createdAt: '2026-11-30T06:30:00Z',
      updatedAt: '2026-11-30T06:30:01Z',
    };
    const groupedTimeline: TodoProductInteractionTimeline = {
      ...timeline,
      events: [
        ...timeline.events,
        {
          eventId: 'supplement-progress',
          todoId: 'todo-1',
          eventType: 'progress',
          occurredAt: '2026-11-30T06:25:00Z',
          title: '已完成补充维度',
          stageName: '事件分析',
          triggerInteractionId: secondInteraction.interactionId,
        },
      ],
      sessions: [
        timeline.sessions[0],
        {
          ...timeline.sessions[1],
          interactionIds: [interaction.interactionId, secondInteraction.interactionId, thirdInteraction.interactionId],
          eventIds: ['artifact-created', 'supplement-progress'],
        },
        {
          sessionId: 'outer-human-session',
          speaker: 'human',
          startedAt: outerInteraction.createdAt,
          actorId: outerInteraction.actorId,
          actorName: outerInteraction.actorName,
          interactionIds: [outerInteraction.interactionId],
          eventIds: [],
        },
      ],
    };

    render(
      <TodoProductInteractionTimelineView
        timeline={groupedTimeline}
        interactions={[interaction, secondInteraction, thirdInteraction, outerInteraction]}
        onCancel={jest.fn()}
      />,
    );

    expect(stageButtons()).toHaveLength(3);
    expect(screen.getByText('请补充最近一周的数据')).toBeInTheDocument();
    expect(screen.getByText('再补充同类产品的价格变化')).toBeInTheDocument();
    expect(screen.getByText('不用回复，我测试下')).toBeInTheDocument();
    expect(screen.getByText('不用调整方案')).toBeInTheDocument();
    expect(screen.getByText('开启另一项分析')).toBeInTheDocument();

    const content = document.body.textContent ?? '';
    expect(content.indexOf('请补充最近一周的数据')).toBeLessThan(content.indexOf('产出产物「事件分析报告」'));
    expect(content.indexOf('产出产物「事件分析报告」')).toBeLessThan(content.indexOf('进度：已完成补充维度'));
    expect(content.indexOf('进度：已完成补充维度')).toBeLessThan(content.indexOf('再补充同类产品的价格变化'));
    expect(content.indexOf('再补充同类产品的价格变化')).toBeLessThan(content.indexOf('不用回复，我测试下'));
  });

  it('同名 stage 按 rollout 分开展示，人工介入挂在最新一轮而不是被旧轮次合并', () => {
    const repeatedStageTimeline: TodoProductInteractionTimeline = {
      events: [
        {
          eventId: 'develop-rollout-10',
          todoId: 'todo-1',
          eventType: 'stage_started',
          occurredAt: '2026-12-12T06:29:40Z',
          title: '阶段开始',
          stageCode: 'develop',
          stageName: '代码开发',
          rolloutId: 10,
        },
        {
          eventId: 'develop-progress-10',
          todoId: 'todo-1',
          eventType: 'progress',
          occurredAt: '2026-12-12T06:49:10Z',
          title: '第一轮开发完成',
          stageCode: 'develop',
          stageName: '代码开发',
          rolloutId: 10,
        },
        {
          eventId: 'develop-rollout-11',
          todoId: 'todo-1',
          eventType: 'stage_started',
          occurredAt: '2026-12-12T09:52:35Z',
          title: '阶段开始',
          stageCode: 'develop',
          stageName: '代码开发',
          rolloutId: 11,
        },
        {
          eventId: 'develop-progress-11',
          todoId: 'todo-1',
          eventType: 'progress',
          occurredAt: '2026-12-12T10:11:06Z',
          title: '第二轮开发完成',
          stageCode: 'develop',
          stageName: '代码开发',
          rolloutId: 11,
        },
      ],
      sessions: [
        {
          sessionId: 'assistant-session',
          speaker: 'todo_assistant',
          startedAt: '2026-12-12T06:29:40Z',
          interactionIds: [],
          eventIds: ['develop-rollout-10', 'develop-progress-10', 'develop-rollout-11', 'develop-progress-11'],
        },
      ],
    };
    const activeStage: TodoStageProgress = {
      stageInstanceId: 'develop-stage-instance',
      code: 'develop',
      name: '代码开发',
      order: 2,
      kind: 'bot',
      status: 'pending_action',
      ownerUserId: 'human-1',
      ownerUserName: '风太',
      executorSubjectId: 'bot-1',
      executorSubjectName: '开发助手',
      summary: '等待人工介入',
      steps: [],
      outputs: [],
      attemptCount: 2,
      detailsLoaded: true,
      ignoredMessageCount: 0,
      stageRolloutId: 999,
      reviewRequired: true,
      reviewStageInstanceId: 'review-stage-instance',
    };

    render(
      <TodoProductInteractionTimelineView
        timeline={repeatedStageTimeline}
        interactions={[]}
        activeStage={activeStage}
        renderActiveStageFooter={<div>当前轮次人工介入</div>}
        onCancel={jest.fn()}
      />,
    );

    const sections = screen.getAllByRole('region', { name: '代码开发 阶段执行情况' });
    expect(sections).toHaveLength(2);
    expect(within(sections[0]).queryByText('当前轮次人工介入')).not.toBeInTheDocument();
    expect(within(sections[1]).getByText('当前轮次人工介入')).toBeInTheDocument();

    fireEvent.click(within(sections[0]).getByRole('button', { name: '代码开发阶段执行详情' }));
    expect(within(sections[0]).getByText('进度：第一轮开发完成')).toBeInTheDocument();
    expect(within(sections[0]).queryByText('进度：第二轮开发完成')).not.toBeInTheDocument();
    expect(within(sections[1]).getByText('进度：第二轮开发完成')).toBeInTheDocument();
  });

  it('Human session 始终先展示触发消息及助手响应，再展示该消息触发的重跑 stage', () => {
    const reworkInteraction: TodoProductInteraction = {
      ...interaction,
      interactionId: 'rework-interaction',
      requestMessage: '请按新口径重跑代码开发',
      response: { type: 'RE_DO', message: '已接受补充要求，正在重跑。' },
      createdAt: '2026-12-12T10:00:00Z',
      updatedAt: '2026-12-12T10:00:01Z',
    };
    const reworkTimeline: TodoProductInteractionTimeline = {
      events: [
        {
          eventId: 'rerun-stage-started',
          todoId: 'todo-1',
          eventType: 'stage_started',
          // Deliberately older to reproduce runtime timestamps arriving out of causal order.
          occurredAt: '2026-12-12T09:59:59Z',
          title: '阶段开始',
          stageCode: 'develop',
          stageName: '代码开发',
          rolloutId: 22,
          triggerInteractionId: reworkInteraction.interactionId,
        },
      ],
      sessions: [
        {
          sessionId: 'rework-session',
          speaker: 'human',
          startedAt: reworkInteraction.createdAt,
          actorId: reworkInteraction.actorId,
          actorName: reworkInteraction.actorName,
          interactionIds: [reworkInteraction.interactionId],
          eventIds: ['rerun-stage-started'],
        },
      ],
    };

    render(
      <TodoProductInteractionTimelineView
        timeline={reworkTimeline}
        interactions={[reworkInteraction]}
        onCancel={jest.fn()}
      />,
    );

    const content = document.body.textContent ?? '';
    expect(content.indexOf('请按新口径重跑代码开发')).toBeLessThan(content.indexOf('已接受补充要求，正在重跑。'));
    expect(content.indexOf('已接受补充要求，正在重跑。')).toBeLessThan(content.indexOf('开始代码开发'));
  });
});
