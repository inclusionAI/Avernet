/** @jest-environment jsdom */
import type {
  TodoProductInteraction,
  TodoProductInteractionTimeline,
} from '@/domain/todos/models';
import { TodoProductInteractionTimelineView } from '@/pages/Lab/Todos/components/product-interaction/TodoProductInteractionTimeline';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen, within } from '@testing-library/react';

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
      eventId: 'stage-started',
      todoId: 'todo-1',
      eventType: 'stage_started',
      occurredAt: '2026-11-30T05:55:00Z',
      title: '阶段开始',
      stageName: '事件分析',
      description: '阶段内部说明',
    },
    {
      eventId: 'artifact-created',
      todoId: 'todo-1',
      eventType: 'artifact',
      occurredAt: '2026-11-30T06:05:00Z',
      title: '事件分析报告',
      stageName: '事件分析',
      triggerInteractionId: 'interaction-1',
    },
  ],
  sessions: [
    {
      sessionId: 'assistant-session',
      speaker: 'todo_assistant',
      startedAt: '2026-11-30T05:55:00Z',
      interactionIds: [],
      eventIds: ['stage-started'],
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

function renderTimeline(currentTimeline = timeline) {
  return (
    <TodoProductInteractionTimelineView
      timeline={currentTimeline}
      interactions={[interaction]}
      loading={false}
      humanName="风太"
      onCancel={jest.fn()}
    />
  );
}

describe('TodoProductInteractionTimelineView', () => {
  it('刷新时间线后保留人工展开的历史会话', () => {
    const view = render(renderTimeline());
    const assistantSession = screen.getByRole('button', { name: /待办助手/ });

    expect(assistantSession).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(assistantSession);
    expect(assistantSession).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('开始事件分析')).toBeInTheDocument();
    expect(screen.queryByText('阶段内部说明')).not.toBeInTheDocument();
    expect(screen.queryByText(/进度：/)).not.toBeInTheDocument();

    const refreshedTimeline: TodoProductInteractionTimeline = {
      ...timeline,
      events: [
        ...timeline.events,
        {
          eventId: 'progress-updated',
          todoId: 'todo-1',
          eventType: 'progress',
          occurredAt: '2026-11-30T05:58:00Z',
          title: '已完成信息收集',
          stageName: '事件分析',
        },
      ],
      sessions: timeline.sessions.map((session) =>
        session.sessionId === 'assistant-session'
          ? { ...session, eventIds: [...session.eventIds, 'progress-updated'] }
          : { ...session },
      ),
    };

    view.rerender(renderTimeline(refreshedTimeline));

    expect(screen.getByRole('button', { name: /待办助手/ })).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    expect(screen.getByText('进度：已完成信息收集')).toBeInTheDocument();
  });

  it('只把人工消息标记为 Human，运行事件和产物显示为待办助手消息', () => {
    render(renderTimeline());

    const humanSessionButton = screen.getByRole('button', { name: /风太/ });
    const humanSession = humanSessionButton.closest('.overflow-hidden') as HTMLElement;

    expect(within(humanSession).getByText('请补充最近一周的数据')).toBeInTheDocument();
    expect(within(humanSession).getAllByText('风太').length).toBeGreaterThan(0);
    const artifactMessage = within(humanSession)
      .getByText('产出产物「事件分析报告」')
      .closest('li') as HTMLElement;
    expect(within(artifactMessage).getByText('待办助手')).toBeInTheDocument();
    expect(artifactMessage.querySelector('time')).toHaveAttribute(
      'datetime',
      '2026-11-30T06:05:00Z',
    );
  });

  it('同一对话框回复留在原 session，最外层消息新开 session', () => {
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
          interactionIds: [
            interaction.interactionId,
            secondInteraction.interactionId,
            thirdInteraction.interactionId,
          ],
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
        interactions={[
          interaction,
          secondInteraction,
          thirdInteraction,
          outerInteraction,
        ]}
        loading={false}
        humanName="风太"
        onCancel={jest.fn()}
      />,
    );

    const humanSessionButtons = screen.getAllByRole('button', { name: /风太/ });
    expect(humanSessionButtons).toHaveLength(2);
    expect(humanSessionButtons[0]).toHaveAttribute('aria-expanded', 'false');
    expect(humanSessionButtons[1]).toHaveAttribute('aria-expanded', 'true');

    fireEvent.click(humanSessionButtons[0]);
    const firstSession = humanSessionButtons[0].closest('.overflow-hidden') as HTMLElement;
    const secondSession = humanSessionButtons[1].closest('.overflow-hidden') as HTMLElement;
    expect(within(firstSession).getByText('请补充最近一周的数据')).toBeInTheDocument();
    expect(within(firstSession).getByText('再补充同类产品的价格变化')).toBeInTheDocument();
    expect(within(firstSession).getByText('不用回复，我测试下')).toBeInTheDocument();
    expect(within(firstSession).getByText('不用调整方案')).toBeInTheDocument();
    expect(within(secondSession).getByText('开启另一项分析')).toBeInTheDocument();

    const content = firstSession.textContent ?? '';
    expect(content.indexOf('请补充最近一周的数据')).toBeLessThan(
      content.indexOf('产出产物「事件分析报告」'),
    );
    expect(content.indexOf('产出产物「事件分析报告」')).toBeLessThan(
      content.indexOf('再补充同类产品的价格变化'),
    );
    expect(content.indexOf('再补充同类产品的价格变化')).toBeLessThan(
      content.indexOf('进度：已完成补充维度'),
    );
    expect(content.indexOf('进度：已完成补充维度')).toBeLessThan(
      content.indexOf('不用回复，我测试下'),
    );
  });
});
