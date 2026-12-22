import type { TodoStatus } from '@/domain/todos/models';
import {
  mapBotTeamNodeDto,
  mapTodoDto,
  mapTodoArtifactDto,
  mapTodoProductInteractionDto,
  mapTodoProductInteractionPageDto,
  mapTodoProgressDto,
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

describe('mapTodoArtifactDto stage ownership contract', () => {
  const fileArtifact = {
    artifact_id: 'artifact-1',
    todo_id: 'todo-1',
    todo_execution_id: 'execution-1',
    artifact_name: '需求分析报告',
    kind: 'file',
    content: {
      file_name: 'analysis.md',
      file_type: 'text/markdown',
      size: 1024,
    },
  } as const;

  it('保留产物 stage_code，旧产物缺失时保持 undefined', () => {
    expect(mapTodoArtifactDto({ ...fileArtifact, stage_code: 'analysis' })).toMatchObject({
      artifactId: 'artifact-1',
      stageCode: 'analysis',
      kind: 'file',
    });
    expect(mapTodoArtifactDto(fileArtifact)?.stageCode).toBeUndefined();
  });
});

describe('mapTodoDto cancellation permission contract', () => {
  it('maps caller-specific can_cancel', () => {
    expect(mapTodoDto({
      todo_id: 'todo-1',
      status: 'in_progress',
      can_cancel: true,
    }).canCancel).toBe(true);
    expect(mapTodoDto({
      todo_id: 'todo-1',
      status: 'in_progress',
      can_cancel: false,
    }).canCancel).toBe(false);
  });

  it('keeps list payloads without can_cancel compatible', () => {
    expect(mapTodoDto({
      todo_id: 'todo-1',
      status: 'in_progress',
    }).canCancel).toBeUndefined();
  });
});

describe('mapTodoDto Dima import mode contract', () => {
  const base = { todo_id: 'todo-1', status: 'not_started' } as const;

  it('maps automatic Dima imports and defaults legacy Dima rows to manual', () => {
    expect(mapTodoDto({
      ...base,
      source_type: 'dima',
      source_import_mode: 'automatic',
    }).sourceImportMode).toBe('automatic');
    expect(mapTodoDto({ ...base, source_type: 'dima' }).sourceImportMode).toBe('manual');
  });

  it('does not expose an import mode for manually created Todos', () => {
    expect(mapTodoDto({
      ...base,
      source_type: 'manual',
      source_import_mode: 'automatic',
    }).sourceImportMode).toBeUndefined();
  });
});

describe('mapTodoDto Dima source URL contract', () => {
  const base = { todo_id: 'todo-1', status: 'not_started' } as const;

  it('maps a captured Dima source URL into the domain model', () => {
    expect(mapTodoDto({
      ...base,
      source_type: 'dima',
      source_url: 'https://dima.example/items/work-1',
    }).sourceUrl).toBe('https://dima.example/items/work-1');
  });

  it('omits missing, null, and blank source URLs', () => {
    expect(mapTodoDto({ ...base, source_type: 'dima' }).sourceUrl).toBeUndefined();
    expect(mapTodoDto({ ...base, source_type: 'dima', source_url: null }).sourceUrl).toBeUndefined();
    expect(mapTodoDto({ ...base, source_type: 'dima', source_url: '   ' }).sourceUrl).toBeUndefined();
  });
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
  steps: [{ step_id: 'm1', name: '需求分析完成', detail: '需求分析完成' }],
  outputs: [{ artifact_id: 'artifact-1', kind: 'text', name: '需求理解', summary: '已形成需求理解' }],
  blocker: { reason: '等待确认', requested_action: '请验收', error_code: null },
  attempt_count: 2,
  details_loaded: true,
  messages_complete: false,
  ignored_message_count: 1,
  updated_at: '2026-11-27T10:00:00Z',
  stage_rollout_id: 1001,
  session_id: 'session-1',
  session_assignee_id: 'bot-1:owner-1',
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
    const mapped = mapBotTeamNodeDto(node);
    expect(mapped.gateFailureAction).toBe('human_intervention');
    expect(mapped.stageInstruction).toBe('');
  });

  it('保留节点附加指令', () => {
    expect(
      mapBotTeamNodeDto({
        ...node,
        stage_instruction: '执行本节点前先阅读需求文档。',
      }).stageInstruction,
    ).toBe('执行本节点前先阅读需求文档。');
  });

  it('保留审核通知 Bot，审批关闭时清空', () => {
    const base = mapBotTeamNodeDto(node);
    expect(base.reviewNotifyBotId).toBe('');

    expect(
      mapBotTeamNodeDto({
        ...node,
        approval_required: true,
        review_notify_bot_id: 'bot-notify',
      }).reviewNotifyBotId,
    ).toBe('bot-notify');

    expect(
      mapBotTeamNodeDto({
        ...node,
        approval_required: false,
        review_notify_bot_id: 'bot-notify',
      }).reviewNotifyBotId,
    ).toBe('');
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
          sessionAssigneeId: 'bot-1:owner-1',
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
      artifacts: [],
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

  it('映射需求确认问题和配对结果事件', () => {
    const page = mapTodoProductInteractionPageDto({
      items: [],
      can_send: true,
      timeline: {
        events: [
          {
            event_id: 'required-1',
            todo_id: 'todo-1',
            event_type: 'clarification_required',
            occurred_at: '2026-12-09T01:00:00Z',
            title: '需要确认需求',
            clarification_ref: 'evt_0123456789abcdef0123456789abcdef',
            clarification_question: '是否包含历史数据？',
            clarification_context: '需求澄清阶段',
          },
          {
            event_id: 'result-1',
            todo_id: 'todo-1',
            event_type: 'clarification_result',
            occurred_at: '2026-12-09T02:00:00Z',
            title: '需求确认完成',
            clarification_ref: 'evt_0123456789abcdef0123456789abcdef',
            clarification_result: 'confirmed',
            clarification_conclusion: '包含最近三个月数据',
            clarification_participants: ['149844'],
            confirmed_at: '2026-12-09T10:00:00+08:00',
          },
        ],
        sessions: [],
      },
    });

    expect(page.timeline.events[0]).toMatchObject({
      eventType: 'clarification_required',
      clarificationQuestion: '是否包含历史数据？',
      clarificationContext: '需求澄清阶段',
    });
    expect(page.timeline.events[1]).toMatchObject({
      eventType: 'clarification_result',
      clarificationResult: 'confirmed',
      clarificationConclusion: '包含最近三个月数据',
      clarificationParticipants: ['149844'],
    });
  });

  it('缺失 timeline 时严格失败', () => {
    expect(() =>
      mapTodoProductInteractionPageDto({ items: [], can_send: false, blocking_interaction_id: null }),
    ).toThrow('Todo Product timeline identity fields are missing');
  });

});
