import type {
  BotTeamDetail,
  BotTeamNode,
  BotTeamRecord,
  BotTeamRevision,
  DimaImportResult,
  TodoArtifact,
  TodoEvent,
  TodoProductInteraction,
  TodoProductInteractionDeliveryState,
  TodoProductInteractionKind,
  TodoProductInteractionPage,
  TodoProductInteractionSession,
  TodoProductInteractionSessionSpeaker,
  TodoProductInteractionTimeline,
  TodoProductInteractionTimelineEvent,
  TodoProductInteractionTimelineEventType,
  TodoProductInteractionResponseType,
  TodoProgress,
  TodoProgressStageStatus,
  TodoFollowerState,
  TodoRecord,
  TodoStageProgress,
  TodoStatus,
} from '@/domain/todos/models';
import type {
  BotTeamDetailDto,
  BotTeamNodeDto,
  BotTeamRecordDto,
  BotTeamRevisionDto,
  DimaImportResultDto,
  TodoArtifactDto,
  TodoDto,
  TodoEventDto,
  TodoFollowerStateDto,
  TodoProductInteractionDto,
  TodoProductInteractionPageDto,
  TodoProductInteractionSessionDto,
  TodoProductInteractionTimelineDto,
  TodoProductInteractionTimelineEventDto,
  TodoProgressDto,
} from './todoController';

function stringValue(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : value === undefined || value === null ? fallback : String(value);
}

function numberValue(value: unknown, fallback = 0): number {
  const parsed = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function optionalNumber(value: unknown): number | undefined {
  return value === undefined || value === null ? undefined : numberValue(value);
}

function recordValue(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {};
}

const TODO_STATUSES = new Set<TodoStatus>([
  'not_started',
  'in_progress',
  'interrupted',
  'pending_action',
  'completed',
  'cancelled',
]);

function statusValue(value: unknown): TodoStatus {
  if (typeof value === 'string' && TODO_STATUSES.has(value as TodoStatus)) {
    return value as TodoStatus;
  }
  throw new Error(`Unsupported Todo status: ${JSON.stringify(value)}`);
}

export function mapTodoDto(dto: TodoDto): TodoRecord {
  const collabContextId = stringValue(dto.collab_context_id);
  const pendingActionKind = stringValue(dto.pending_action_kind);
  const stateReason = stringValue(dto.state_reason);
  return {
    mode: dto.mode === 'platform_auto' ? 'platform_auto' : 'manual',
    todoId: stringValue(dto.todo_id ?? dto.id),
    spaceId: numberValue(dto.space_id),
    title: stringValue(dto.title, '未命名待办'),
    description: stringValue(dto.description),
    botId: stringValue(dto.bot_id),
    botName: stringValue(dto.bot_name) || undefined,
    ownerId: stringValue(dto.owner_id) || undefined,
    ownerName: stringValue(dto.owner_name) || undefined,
    isFollowing: optionalBoolean(dto.follower_state?.is_following ?? dto.is_following),
    isOwner: optionalBoolean(dto.follower_state?.is_owner ?? dto.is_owner),
    isRelated: optionalBoolean(dto.follower_state?.is_related ?? dto.is_related),
    followerCount: optionalNumber(dto.follower_state?.follower_count ?? dto.follower_count),
    canCancel: typeof dto.can_cancel === 'boolean' ? dto.can_cancel : undefined,
    templateId: stringValue(dto.template_id) || undefined,
    templateVersionId: stringValue(dto.template_version_id) || undefined,
    templateName: stringValue(dto.template_name_snapshot) || undefined,
    status: statusValue(dto.status),
    ...(pendingActionKind ? { pendingActionKind } : {}),
    ...(stateReason ? { stateReason } : {}),
    collabContextId: collabContextId || undefined,
    sourceType: dto.source_type === 'dima' ? 'dima' : 'manual',
    sourceImportMode: dto.source_type === 'dima'
      ? dto.source_import_mode === 'automatic' ? 'automatic' : 'manual'
      : undefined,
    sourceMetadata: dto.source_metadata ?? {},
    sourceUrl: stringValue(dto.source_url).trim() || undefined,
    completedAt: stringValue(dto.completed_at) || undefined,
    createdAt: stringValue(dto.created_at ?? dto.gmt_create),
    updatedAt: stringValue(dto.updated_at ?? dto.gmt_modified),
  };
}

const BOT_TEAM_STATUSES = new Set<BotTeamRecord['status']>(['active', 'archived']);
const DIMA_IMPORT_STATUSES = new Set<DimaImportResult['status']>(['imported', 'duplicate', 'failed']);
const PRODUCT_RUNTIME_STATUSES = new Set<DimaImportResult['productRuntimeStatus']>([
  'ready',
  'retryable_failure',
  'not_applicable',
  'binding_conflict',
  'invalid_binding',
]);

function requiredString(value: unknown, field: string): string {
  const result = stringValue(value).trim();
  if (!result) throw new Error(`Bot 小队字段缺失: ${field}`);
  return result;
}

function positiveInteger(value: unknown, field: string): number {
  const result = numberValue(value);
  if (!Number.isInteger(result) || result <= 0) throw new Error(`Bot 小队字段无效: ${field}`);
  return result;
}

export function mapBotTeamNodeDto(dto: BotTeamNodeDto): BotTeamNode {
  const rawBotIds = Array.isArray(dto.bot_ids) ? dto.bot_ids : dto.bot_id ? [dto.bot_id] : [];
  const botIds = rawBotIds.map((item) => requiredString(item, 'node.bot_ids'));
  if (botIds.length === 0) throw new Error('Bot 小队字段缺失: node.bot_ids');

  let completionGate = typeof dto.completion_gate === 'string' ? dto.completion_gate : '';
  if (!completionGate && dto.completion_gate && typeof dto.completion_gate === 'object') {
    const artifacts = Array.isArray(dto.completion_gate.required_artifacts)
      ? dto.completion_gate.required_artifacts
      : [];
    completionGate = artifacts
      .map((item) => {
        const artifactType = requiredString(item.artifact_type ?? item.type, 'completion_gate.artifact_type');
        const artifactState = requiredString(item.artifact_state ?? item.state, 'completion_gate.artifact_state');
        const minCount = positiveInteger(item.min_count, 'completion_gate.min_count');
        return `artifact ${artifactType} must reach state ${artifactState} with min_count ${minCount}`;
      })
      .join('; ');
  }
  const rawGateFailureAction = stringValue(dto.gate_failure_action);
  const gateFailureAction = rawGateFailureAction || 'human_intervention';
  if (gateFailureAction !== 'human_intervention' && gateFailureAction !== 'automated_replan') {
    throw new Error(`Unsupported Bot team gate failure action: ${JSON.stringify(dto.gate_failure_action)}`);
  }
  return {
    code: requiredString(dto.code, 'node.code'),
    name: requiredString(dto.name, 'node.name'),
    botIds,
    approvalRequired: Boolean(dto.approval_required),
    completionGate,
    gateFailureAction,
    stageInstruction: stringValue(dto.stage_instruction),
    reviewNotifyBotId: Boolean(dto.approval_required) ? stringValue(dto.review_notify_bot_id) : '',
  };
}


export function mapBotTeamRecordDto(dto: BotTeamRecordDto): BotTeamRecord {
  const status = stringValue(dto.status);
  if (!BOT_TEAM_STATUSES.has(status as BotTeamRecord['status'])) {
    throw new Error(`Unsupported Bot team status: ${JSON.stringify(dto.status)}`);
  }
  const publishedRevisionId = stringValue(dto.published_revision_id);
  return {
    botTeamId: requiredString(dto.bot_team_id, 'bot_team_id'),
    spaceId: positiveInteger(dto.space_id, 'space_id'),
    name: requiredString(dto.name, 'name'),
    description: stringValue(dto.description),
    status: status as BotTeamRecord['status'],
    publishedRevisionId: publishedRevisionId || undefined,
    createdBy: stringValue(dto.created_by),
    updatedBy: stringValue(dto.updated_by),
    createdAt: stringValue(dto.created_at),
    updatedAt: stringValue(dto.updated_at),
  };
}

export function mapBotTeamRevisionDto(dto: BotTeamRevisionDto): BotTeamRevision {
  const productProfileId = dto.product_profile_id === undefined || dto.product_profile_id === null
    ? undefined
    : positiveInteger(dto.product_profile_id, 'product_profile_id');
  return {
    botTeamRevisionId: requiredString(dto.bot_team_revision_id, 'bot_team_revision_id'),
    botTeamId: requiredString(dto.bot_team_id, 'bot_team_id'),
    revisionNo: positiveInteger(dto.revision_no, 'revision_no'),
    name: requiredString(dto.name, 'name'),
    description: stringValue(dto.description),
    nodes: (Array.isArray(dto.nodes) ? dto.nodes : []).map(mapBotTeamNodeDto),
    definitionHash: stringValue(dto.definition_hash),
    productProfileId,
    createdBy: stringValue(dto.created_by),
    publishedBy: stringValue(dto.published_by),
    publishedAt: stringValue(dto.published_at),
    createdAt: stringValue(dto.created_at),
    updatedAt: stringValue(dto.updated_at),
  };
}

export function mapBotTeamDetailDto(dto: BotTeamDetailDto): BotTeamDetail {
  if (!dto.bot_team) throw new Error('Bot 小队详情缺少 bot_team');
  return {
    botTeam: mapBotTeamRecordDto(dto.bot_team),
    revisions: (Array.isArray(dto.revisions) ? dto.revisions : []).map(mapBotTeamRevisionDto),
  };
}

export function mapDimaImportResultDto(dto: DimaImportResultDto): DimaImportResult {
  const status = stringValue(dto.status);
  const productRuntimeStatus = stringValue(dto.product_runtime_status);
  if (!DIMA_IMPORT_STATUSES.has(status as DimaImportResult['status'])) {
    throw new Error(`Unsupported Dima import status: ${JSON.stringify(dto.status)}`);
  }
  if (!PRODUCT_RUNTIME_STATUSES.has(productRuntimeStatus as DimaImportResult['productRuntimeStatus'])) {
    throw new Error(`Unsupported Product runtime status: ${JSON.stringify(dto.product_runtime_status)}`);
  }
  return {
    sourceWorkItemId: requiredString(dto.source_work_item_id, 'source_work_item_id'),
    status: status as DimaImportResult['status'],
    todoId: stringValue(dto.todo_id) || undefined,
    productRuntimeStatus: productRuntimeStatus as DimaImportResult['productRuntimeStatus'],
    errorCode: stringValue(dto.error_code) || undefined,
    retryable: Boolean(dto.retryable),
  };
}

function mapArtifact(value: Record<string, unknown>): TodoEvent['artifacts'][number] | null {
  const url = stringValue(value.url ?? value.address);
  const name = stringValue(value.name ?? value.artifact_name, '未命名产物');
  if (!url) return null;
  return {
    artifactId: stringValue(value.artifact_id ?? value.artifactId) || undefined,
    name,
    url,
  };
}

export function mapTodoEventDto(dto: TodoEventDto): TodoEvent {
  const artifacts = Array.isArray(dto.artifacts)
    ? dto.artifacts
        .map(recordValue)
        .map(mapArtifact)
        .filter((item): item is TodoEvent['artifacts'][number] => item !== null)
    : [];
  const status = stringValue(dto.status);
  return {
    eventId: stringValue(dto.event_id),
    eventSeq: numberValue(dto.event_seq),
    eventType: stringValue(dto.event_type, 'event'),
    actorId: stringValue(dto.actor_id),
    actorType: stringValue(dto.actor_type).toLowerCase() || 'human',
    content: stringValue(dto.content),
    executionId: stringValue(dto.execution_id),
    contextVersion:
      dto.context_version === null || dto.context_version === undefined ? undefined : numberValue(dto.context_version),
    status: status || undefined,
    createdAt: stringValue(dto.created_at),
    artifacts,
    payload: recordValue(dto.payload),
  };
}

export function mapTodoArtifactDto(dto: TodoArtifactDto): TodoArtifact | null {
  const artifactId = stringValue(dto.artifact_id);
  const todoId = stringValue(dto.todo_id);
  const executionId = stringValue(dto.todo_execution_id ?? dto.execution_id);
  const artifactName = stringValue(dto.artifact_name, '未命名产物');
  const createdAt = stringValue(dto.created_at);
  const kind = stringValue(dto.kind).toLowerCase();
  const content = recordValue(dto.content);
  const isFinalArtifact = Boolean(content.is_final_artifact);
  const stageCode = typeof dto.stage_code === 'string' && dto.stage_code ? dto.stage_code : undefined;
  const base = { artifactId, todoId, executionId, artifactName, createdAt, stageCode };

  if (!artifactId || !todoId || !executionId) return null;
  if (kind === 'text') {
    return {
      ...base,
      kind,
      content: { text: stringValue(content.text), isFinalArtifact },
    };
  }
  if (kind === 'file') {
    return {
      ...base,
      kind,
      content: {
        fileName: stringValue(content.file_name, artifactName),
        fileType: stringValue(content.file_type, 'application/octet-stream'),
        size: numberValue(content.size),
        isFinalArtifact,
      },
    };
  }
  if (kind === 'url_link') {
    const type = stringValue(content.type);
    return {
      ...base,
      kind,
      content: {
        url: stringValue(content.url),
        type: type || undefined,
        isFinalArtifact,
      },
    };
  }
  if (kind === 'code') {
    const prLink = stringValue(content.pr_link);
    const prDesc = stringValue(content.pr_desc);
    return {
      ...base,
      kind,
      content: {
        codeBaseName: stringValue(content.code_base_name, artifactName),
        codeBaseAddress: stringValue(content.code_base_address),
        prLink: prLink || undefined,
        prDesc: prDesc || undefined,
        isFinalArtifact,
      },
    };
  }
  return null;
}

const TODO_PRODUCT_INTERACTION_KINDS = new Set<TodoProductInteractionKind>([
  'human_message',
  'stop_request',
  'gate_failure',
]);

const TODO_PRODUCT_INTERACTION_STATES = new Set<TodoProductInteractionDeliveryState>([
  'sending',
  'delivery_unknown',
  'succeeded',
  'failed',
  'cancel_requested',
  'cancelled',
]);

const TODO_PRODUCT_RESPONSE_TYPES = new Set<TodoProductInteractionResponseType>([
  'DO_NOTHING',
  'OPTIMIZE',
  'RE_DO',
  'SHUTDOWN',
]);

const TODO_PROGRESS_STAGE_STATUSES = new Set<TodoProgressStageStatus>([
  'not_started',
  'in_progress',
  'pending_action',
  'reviewing',
  'interrupted',
  'completed',
  'cancelled',
  'unknown',
]);

const TODO_PROGRESS_RUNTIME_KINDS = new Set<TodoProgress['runtimeKind']>([
  'product_collet',
  'product_runtime_pending',
  'legacy_context',
  'invalid_binding',
]);

function optionalString(value: unknown): string | undefined {
  const result = stringValue(value);
  return result || undefined;
}

function optionalBoolean(value: unknown): boolean | undefined {
  return typeof value === 'boolean' ? value : undefined;
}

function progressStatus(value: unknown): TodoProgressStageStatus {
  if (typeof value === 'string' && TODO_PROGRESS_STAGE_STATUSES.has(value as TodoProgressStageStatus)) {
    return value as TodoProgressStageStatus;
  }
  throw new Error(`Unsupported Todo progress stage status: ${JSON.stringify(value)}`);
}

function mapTodoProgressStageDto(dto: Record<string, unknown>): TodoStageProgress {
  if (!stringValue(dto.stage_instance_id) || !stringValue(dto.code) || !stringValue(dto.name)) {
    throw new Error('Todo progress stage identity fields are missing');
  }
  const blockerValue = recordValue(dto.blocker ?? {});
  const blocker: TodoStageProgress['blocker'] = Object.keys(blockerValue).length
    ? {
        reason: optionalString(blockerValue.reason),
        requestedAction: optionalString(blockerValue.requested_action),
        errorCode: optionalString(blockerValue.error_code),
      }
    : undefined;
  return {
    stageInstanceId: stringValue(dto.stage_instance_id),
    code: stringValue(dto.code),
    name: stringValue(dto.name),
    order: numberValue(dto.order),
    kind: stringValue(dto.kind),
    status: progressStatus(dto.status),
    ownerUserId: stringValue(dto.owner_user_id),
    ownerUserName: stringValue(dto.owner_user_name),
    executorSubjectId: stringValue(dto.executor_subject_id),
    executorSubjectName: stringValue(dto.executor_subject_name),
    summary: stringValue(dto.summary),
    currentStep: optionalString(dto.current_step),
    steps: (Array.isArray(dto.steps) ? dto.steps : []).map(recordValue).map((step) => ({
      stepId: stringValue(step.step_id),
      name: stringValue(step.name),
      detail: stringValue(step.detail),
      occurredAt: optionalString(step.occurred_at),
    })),
    outputs: (Array.isArray(dto.outputs) ? dto.outputs : []).map(recordValue).map((output) => ({
      artifactId: optionalString(output.artifact_id),
      kind: stringValue(output.kind, 'artifact'),
      name: stringValue(output.name),
      summary: stringValue(output.summary),
    })),
    blocker,
    attemptCount: numberValue(dto.attempt_count),
    detailsLoaded: Boolean(dto.details_loaded),
    messagesComplete: optionalBoolean(dto.messages_complete),
    ignoredMessageCount: numberValue(dto.ignored_message_count),
    updatedAt: optionalString(dto.updated_at),
    stageRolloutId: optionalNumber(dto.stage_rollout_id),
    sessionId: optionalString(dto.session_id),
    sessionAssigneeId: optionalString(dto.session_assignee_id),
    reviewRequired: Boolean(dto.review_required),
    reviewStageInstanceId: optionalString(dto.review_stage_instance_id),
  };
}

export function mapTodoProgressDto(dto: TodoProgressDto): TodoProgress {
  const runtimeKind = stringValue(dto.runtime_kind);
  if (!TODO_PROGRESS_RUNTIME_KINDS.has(runtimeKind as TodoProgress['runtimeKind'])) {
    throw new Error(`Unsupported Todo runtime kind: ${JSON.stringify(dto.runtime_kind)}`);
  }
  const status = statusValue(dto.status);
  if (!stringValue(dto.todo_id)) throw new Error('Todo progress identity is missing');
  return {
    todoId: stringValue(dto.todo_id),
    status,
    runtimeKind: runtimeKind as TodoProgress['runtimeKind'],
    runtimeUnavailable: Boolean(dto.runtime_unavailable),
    runtimeErrorCode: optionalString(dto.runtime_error_code),
    currentStageCode: optionalString(dto.current_stage_code),
    rolloutRevision: dto.rollout_revision === null || dto.rollout_revision === undefined ? undefined : numberValue(dto.rollout_revision),
    stopped: optionalBoolean(dto.stopped),
    stages: (Array.isArray(dto.stages) ? dto.stages : []).map(recordValue).map(mapTodoProgressStageDto),
  };
}

function productInteractionKind(value: unknown): TodoProductInteractionKind {
  if (typeof value !== 'string' || !TODO_PRODUCT_INTERACTION_KINDS.has(value as TodoProductInteractionKind)) {
    throw new Error(`Unsupported Todo Product interaction kind: ${JSON.stringify(value)}`);
  }
  return value as TodoProductInteractionKind;
}

function productInteractionState(value: unknown): TodoProductInteractionDeliveryState {
  if (
    typeof value !== 'string' ||
    !TODO_PRODUCT_INTERACTION_STATES.has(value as TodoProductInteractionDeliveryState)
  ) {
    throw new Error(`Unsupported Todo Product interaction state: ${JSON.stringify(value)}`);
  }
  return value as TodoProductInteractionDeliveryState;
}

function productInteractionResponse(value: unknown): TodoProductInteraction['response'] {
  const record = recordValue(value);
  if (!Object.keys(record).length) return undefined;
  const type = stringValue(record.type);
  if (!TODO_PRODUCT_RESPONSE_TYPES.has(type as TodoProductInteractionResponseType)) {
    throw new Error(`Unsupported Todo Product interaction response: ${JSON.stringify(record.type)}`);
  }
  return {
    type: type as TodoProductInteractionResponseType,
    message: stringValue(record.message),
  };
}

export function mapTodoProductInteractionDto(dto: TodoProductInteractionDto): TodoProductInteraction {
  const interactionId = stringValue(dto.interaction_id);
  const todoId = stringValue(dto.todo_id);
  const actorId = stringValue(dto.actor_id);
  const requestMessage = stringValue(dto.request_message);
  const createdAt = stringValue(dto.created_at);
  const updatedAt = stringValue(dto.updated_at);
  if (!interactionId || !todoId || !actorId || !requestMessage || !createdAt || !updatedAt) {
    throw new Error('Todo Product interaction identity fields are missing');
  }
  const productColletId = numberValue(dto.product_collet_id);
  if (productColletId <= 0) throw new Error('Todo Product interaction identity fields are missing');
  return {
    interactionId,
    clientRequestId: optionalString(dto.client_request_id),
    todoId,
    kind: productInteractionKind(dto.kind),
    actorId,
    actorName: optionalString(dto.actor_name),
    requestMessage,
    deliveryState: productInteractionState(dto.delivery_state),
    productColletId,
    colletRolloutId: optionalNumber(dto.collet_rollout_id),
    expectedRevision: optionalNumber(dto.expected_revision),
    targetInteractionId: optionalString(dto.target_interaction_id),
    response: productInteractionResponse(dto.response),
    failureCode: optionalString(dto.failure_code),
    createdAt,
    updatedAt,
  };
}

const TODO_PRODUCT_TIMELINE_EVENT_TYPES = new Set<TodoProductInteractionTimelineEventType>([
  'todo_started',
  'automatic_adjustment',
  'stage_started',
  'progress',
  'artifact',
  'clarification_required',
  'clarification_result',
]);

function mapTodoProductTimelineEventDto(
  dto: TodoProductInteractionTimelineEventDto,
): TodoProductInteractionTimelineEvent {
  const eventId = stringValue(dto.event_id);
  const todoId = stringValue(dto.todo_id);
  const occurredAt = stringValue(dto.occurred_at);
  const title = stringValue(dto.title);
  const eventType = stringValue(dto.event_type);
  if (
    !eventId ||
    !todoId ||
    !occurredAt ||
    !title ||
    !TODO_PRODUCT_TIMELINE_EVENT_TYPES.has(eventType as TodoProductInteractionTimelineEventType)
  ) {
    throw new Error('Todo Product timeline identity fields are missing');
  }
  const clarificationParticipants = Array.isArray(dto.clarification_participants)
    ? dto.clarification_participants.map((value) => stringValue(value)).filter(Boolean)
    : [];
  const clarificationRef = optionalString(dto.clarification_ref);
  const clarificationQuestion = optionalString(dto.clarification_question);
  const clarificationContext = optionalString(dto.clarification_context);
  const clarificationResult = optionalString(dto.clarification_result);
  const clarificationConclusion = optionalString(dto.clarification_conclusion);
  const confirmedAt = optionalString(dto.confirmed_at);
  return {
    eventId,
    todoId,
    eventType: eventType as TodoProductInteractionTimelineEventType,
    occurredAt,
    title,
    stageCode: optionalString(dto.stage_code),
    stageName: optionalString(dto.stage_name),
    description: optionalString(dto.description),
    artifactId: optionalString(dto.artifact_id),
    rolloutId: optionalNumber(dto.rollout_id),
    triggerInteractionId: optionalString(dto.trigger_interaction_id),
    ...(clarificationRef ? { clarificationRef } : {}),
    ...(clarificationQuestion ? { clarificationQuestion } : {}),
    ...(clarificationContext ? { clarificationContext } : {}),
    ...(clarificationResult ? { clarificationResult } : {}),
    ...(clarificationConclusion ? { clarificationConclusion } : {}),
    ...(clarificationParticipants.length ? { clarificationParticipants } : {}),
    ...(confirmedAt ? { confirmedAt } : {}),
  };
}

const TODO_PRODUCT_SESSION_SPEAKERS = new Set<TodoProductInteractionSessionSpeaker>([
  'todo_assistant',
  'human',
]);

function mapTodoProductSessionDto(
  dto: TodoProductInteractionSessionDto,
): TodoProductInteractionSession {
  const sessionId = stringValue(dto.session_id);
  const speaker = stringValue(dto.speaker);
  const startedAt = stringValue(dto.started_at);
  if (
    !sessionId ||
    !startedAt ||
    !TODO_PRODUCT_SESSION_SPEAKERS.has(speaker as TodoProductInteractionSessionSpeaker)
  ) {
    throw new Error('Todo Product interaction session identity fields are missing');
  }
  return {
    sessionId,
    speaker: speaker as TodoProductInteractionSessionSpeaker,
    startedAt,
    actorId: optionalString(dto.actor_id),
    actorName: optionalString(dto.actor_name),
    interactionIds: Array.isArray(dto.interaction_ids)
      ? dto.interaction_ids.map((value) => stringValue(value)).filter(Boolean)
      : [],
    eventIds: Array.isArray(dto.event_ids)
      ? dto.event_ids.map((value) => stringValue(value)).filter(Boolean)
      : [],
  };
}

function mapTodoProductTimelineDto(
  dto: TodoProductInteractionTimelineDto,
): TodoProductInteractionTimeline {
  return {
    events: (Array.isArray(dto.events) ? dto.events : []).map(mapTodoProductTimelineEventDto),
    sessions: (Array.isArray(dto.sessions) ? dto.sessions : []).map(mapTodoProductSessionDto),
    errorCode: optionalString(dto.error_code),
  };
}

export function mapTodoProductInteractionPageDto(
  dto: TodoProductInteractionPageDto,
): TodoProductInteractionPage {
  const timeline = dto.timeline;
  if (!timeline) {
    throw new Error('Todo Product timeline identity fields are missing');
  }
  return {
    items: (Array.isArray(dto.items) ? dto.items : []).map(mapTodoProductInteractionDto),
    canSend: Boolean(dto.can_send),
    blockingInteractionId: optionalString(dto.blocking_interaction_id),
    timeline: mapTodoProductTimelineDto(timeline),
    artifacts: (Array.isArray(dto.artifacts) ? dto.artifacts : [])
      .map(mapTodoArtifactDto)
      .filter((artifact): artifact is TodoArtifact => artifact !== null),
  };
}


export function mapTodoFollowerStateDto(dto: TodoFollowerStateDto): TodoFollowerState {
  return {
    todoId: stringValue(dto.todo_id),
    userId: stringValue(dto.user_id),
    isFollowing: dto.is_following === true,
    isOwner: dto.is_owner === true,
    isRelated: dto.is_related === true,
    followerCount: numberValue(dto.follower_count),
  };
}
