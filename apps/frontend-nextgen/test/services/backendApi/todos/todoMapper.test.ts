import type { TodoStatus } from '@/domain/todos/models';
import {
  mapBotTeamNodeDto,
  mapTodoDto,
  mapTodoProductInteractionDto,
  mapTodoProductInteractionPageDto,
  mapTodoProgressDto,
  mapTodoStatusHistoryDto,
} from '@/services/backendApi/todos/todoMapper';

const supportedStatuses: TodoStatus[] = [
  'not_started',
  'in_progress',
  'interrupted',
  'pending_action',
  'completed',
  'cancelled',
];

describe('mapTodoDto status contract', () => {
  test.each(supportedStatuses)('preserves supported status %s', (status) => {
    expect(mapTodoDto({ todo_id: 'todo-1', status }).status).toBe(status);
  });

  test.each([undefined, '', 'pending', 'pending_acceptance', ' IN_PROGRESS ', 'COMPLETED', 'unknown'])(
    'rejects unsupported status %p instead of silently changing it',
    (status) => {
      expect(() => mapTodoDto({ todo_id: 'todo-1', status })).toThrow(
        `Unsupported Todo status: ${JSON.stringify(status)}`,
      );
    },
  );
});

const stage = {
  stage_instance_id: 'stage-1',
  stage: 'stage-1',
  code: 'analyze',
  name: '需求分析',
  order: 1,
  kind: 'bot',
  status: 'in_progress',
  owner_user_id: 'human-1',
  owner_user_name: 'Human One',
  executor_subject_id: 'bot-1',
  executor_subject_name: 'Coding Bot',
  summary: '正在分析需求',
  current_step: '需求分析完成',
  steps: [{ step_id: 'm1', name: '需求分析完成', status: 'in_progress', detail: '需求分析完成' }],
  outputs: [{ artifact_id: 'artifact-1', kind: 'text', name: '需求理解', summary: '已形成需求理解' }],
  blocker: { reason: '等待确认', requested_action: '请验收', error_code: null },
  attempt_count: 2,
  details_loaded: true,
  messages_complete: false,
  ignored_message_count: 1,
  updated_at: '2026-11-27T10:00:00Z',
  stage_rollout_id: 1001,
  session_id: 'session-1',
};

describe('mapBotTeamNodeDto gate failure action contract', () => {
  const node = {
    code: 'develop',
    name: '代码开发',
    bot_ids: ['bot-1'],
    approval_required: false,
    completion_gate: '代码已提交并通过测试',
  };

  it('缺失字段时兼容旧数据并默认通知人工', () => {
    expect(mapBotTeamNodeDto(node).gateFailureAction).toBe('human_intervention');
  });

  it('保留自动调整配置并拒绝未知 action', () => {
    expect(
      mapBotTeamNodeDto({ ...node, gate_failure_action: 'automated_replan' })
        .gateFailureAction,
    ).toBe('automated_replan');
    expect(() =>
      mapBotTeamNodeDto({ ...node, gate_failure_action: 'retry_forever' }),
    ).toThrow('Unsupported Bot team gate failure action: "retry_forever"');
  });
});

describe('mapTodoProgressDto contract', () => {
  it('映射稳定产品进度并保留 unknown 状态语义', () => {
    const progress = mapTodoProgressDto({
      todo_id: 'todo-1',
      status: 'in_progress',
      runtime_kind: 'product_collet',
      runtime_unavailable: false,
      current_stage_code: 'analyze',
      rollout_revision: 3,
      stopped: false,
      stages: [stage],
    });

    expect(progress).toEqual({
      todoId: 'todo-1',
      status: 'in_progress',
      runtimeKind: 'product_collet',
      runtimeUnavailable: false,
      runtimeErrorCode: undefined,
      currentStageCode: 'analyze',
      rolloutRevision: 3,
      stopped: false,
      stages: [
        expect.objectContaining({
          code: 'analyze',
          status: 'in_progress',
          detailsLoaded: true,
          stageRolloutId: 1001,
          sessionId: 'session-1',
          messagesComplete: false,
          ignoredMessageCount: 1,
          attemptCount: 2,
          blocker: {
            reason: '等待确认',
            requestedAction: '请验收',
            errorCode: undefined,
          },
        }),
      ],
    });
  });

  it('未知阶段状态直接失败，不默认为未开始', () => {
    expect(() => mapTodoProgressDto({
      todo_id: 'todo-1',
      status: 'in_progress',
      runtime_kind: 'product_collet',
      runtime_unavailable: false,
      stages: [{ ...stage, status: 'weird' }],
    })).toThrow('Unsupported Todo progress stage status: "weird"');
  });
});


describe('mapTodoProductInteractionDto contract', () => {
  const interaction = {
    interaction_id: 'pi-1',
    client_request_id: 'client-request-1',
    todo_id: 'todo-1',
    kind: 'human_message',
    actor_id: '149844',
    actor_name: 'Human One',
    request_message: '请补充价格来源',
    delivery_state: 'succeeded',
    product_collet_id: 1,
    collet_rollout_id: 10,
    expected_revision: 3,
    response: { type: 'RE_DO', message: '已接受处理要求。' },
    created_at: '2026-11-27T10:00:00Z',
    updated_at: '2026-11-27T10:00:01Z',
  };

  it('映射 Product 互动并保留协议响应', () => {
    expect(mapTodoProductInteractionDto(interaction)).toEqual({
      interactionId: 'pi-1',
      clientRequestId: 'client-request-1',
      todoId: 'todo-1',
      kind: 'human_message',
      actorId: '149844',
      actorName: 'Human One',
      requestMessage: '请补充价格来源',
      deliveryState: 'succeeded',
      productColletId: 1,
      colletRolloutId: 10,
      expectedRevision: 3,
      targetInteractionId: undefined,
      response: { type: 'RE_DO', message: '已接受处理要求。' },
      failureCode: undefined,
      createdAt: '2026-11-27T10:00:00Z',
      updatedAt: '2026-11-27T10:00:01Z',
    });
  });

  it('未知互动类型、投递状态和响应类型全部严格失败', () => {
    expect(() => mapTodoProductInteractionDto({ ...interaction, kind: 'Unknown' })).toThrow(
      'Unsupported Todo Product interaction kind: "Unknown"',
    );
    expect(() => mapTodoProductInteractionDto({ ...interaction, delivery_state: 'unknown' })).toThrow(
      'Unsupported Todo Product interaction state: "unknown"',
    );
    expect(() => mapTodoProductInteractionDto({ ...interaction, response: { type: 'Nope' } })).toThrow(
      'Unsupported Todo Product interaction response: "Nope"',
    );
  });

  it('映射页面写入锁和待办助手历史', () => {
    expect(
      mapTodoProductInteractionPageDto({
        items: [],
        can_send: false,
        blocking_interaction_id: null,
        timeline: {
          events: [
            {
              event_id: 'timeline-1',
              todo_id: 'todo-1',
              event_type: 'stage_started',
              occurred_at: '2026-11-27T09:55:00Z',
              title: '阶段开始',
              stage_code: 'analysis',
              stage_name: '需求分析',
              description: '已完成需求澄清。',
              artifact_id: null,
              rollout_id: 10,
              trigger_interaction_id: 'interaction-1',
            },
          ],
          sessions: [
            {
              session_id: 'session-assistant',
              speaker: 'todo_assistant',
              started_at: '2026-11-27T09:50:00Z',
              actor_id: null,
              actor_name: null,
              interaction_ids: [],
              event_ids: ['timeline-1'],
            },
          ],
          error_code: null,
        },
      }),
    ).toEqual({
      items: [],
      canSend: false,
      blockingInteractionId: undefined,
      timeline: {
        events: [
          {
            eventId: 'timeline-1',
            todoId: 'todo-1',
            eventType: 'stage_started',
            occurredAt: '2026-11-27T09:55:00Z',
            title: '阶段开始',
            stageCode: 'analysis',
            stageName: '需求分析',
            description: '已完成需求澄清。',
            artifactId: undefined,
            rolloutId: 10,
            triggerInteractionId: 'interaction-1',
          },
        ],
        sessions: [
          {
            sessionId: 'session-assistant',
            speaker: 'todo_assistant',
            startedAt: '2026-11-27T09:50:00Z',
            actorId: undefined,
            actorName: undefined,
            interactionIds: [],
            eventIds: ['timeline-1'],
          },
        ],
        errorCode: undefined,
      },
    });
  });

  it('缺失 timeline 时严格失败', () => {
    expect(() =>
      mapTodoProductInteractionPageDto({ items: [], can_send: false, blocking_interaction_id: null }),
    ).toThrow('Todo Product timeline identity fields are missing');
  });

});

describe('Todo completion time contract', () => {
  it('maps list and detail completion facts without changing their values', () => {
    const mapped = mapTodoDto({
      todo_id: 'todo-1',
      status: 'completed',
      completed_at: '2026-12-04T09:30:00Z',
      completion_synced_at: '2026-12-04T09:40:00Z',
      completion_source: 'product_event',
      completion_event_id: 'product-runtime:1001:ACCEPTANCE_SUCCEED',
    });

    expect(mapped.completedAt).toBe('2026-12-04T09:30:00Z');
    expect(mapped.completionSyncedAt).toBe('2026-12-04T09:40:00Z');
    expect(mapped.completionSource).toBe('product_event');
    expect(mapped.completionEventId).toBe('product-runtime:1001:ACCEPTANCE_SUCCEED');
  });

  it('projects the same completion fact through progress', () => {
    const progress = mapTodoProgressDto({
      todo_id: 'todo-1',
      status: 'completed',
      runtime_kind: 'legacy_context',
      runtime_unavailable: false,
      completed_at: '2026-12-04T09:30:00Z',
      completion_synced_at: '2026-12-04T09:40:00Z',
      completion_source: 'product_event',
      completion_event_id: 'product-runtime:1001:ACCEPTANCE_SUCCEED',
      stages: [],
    });

    expect(progress.completedAt).toBe('2026-12-04T09:30:00Z');
    expect(progress.completionSyncedAt).toBe('2026-12-04T09:40:00Z');
    expect(progress.completionSource).toBe('product_event');
  });

  it('maps status history audit columns', () => {
    const history = mapTodoStatusHistoryDto({
      history_id: 'history-1',
      todo_id: 'todo-1',
      from_status: 'in_progress',
      to_status: 'completed',
      trigger_source: 'product_state_sync',
      occurred_at: '2026-12-04T09:30:00Z',
      synced_at: '2026-12-04T09:40:00Z',
      completed_at: '2026-12-04T09:30:00Z',
      completion_source: 'product_event',
      completion_event_id: 'product-runtime:1001:ACCEPTANCE_SUCCEED',
      created_at: '2026-12-04T09:40:00Z',
    });

    expect(history.fromStatus).toBe('in_progress');
    expect(history.toStatus).toBe('completed');
    expect(history.triggerSource).toBe('product_state_sync');
    expect(history.occurredAt).toBe('2026-12-04T09:30:00Z');
    expect(history.syncedAt).toBe('2026-12-04T09:40:00Z');
  });
});
