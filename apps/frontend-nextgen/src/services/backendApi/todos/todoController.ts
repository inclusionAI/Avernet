import type {
  CompleteTodoStageReviewInput,
  CreateTodoAutoImportRuleInput,
  CreateTodoInput,
  CreateTodoInteractionInput,
  CreateTodoProductInteractionInput,
  ImportDimaTodosInput,
  SaveBotTeamInput,
  TodoAcceptanceInput,
  TodoAutoImportRuleStatus,
  TodoListQuery,
  UpdateTodoAutoImportRuleInput,
} from '@/domain/todos/models';
import type { TodoUserActionEventInput } from '@/domain/todos/userActionEvents';
import { TASK_READ_API_BASE } from '@/services/tasks/taskConfig';
import { userScopedParams as buildUserScopedParams } from '../bots/botController';
import { backendRequest } from '../httpClient';
import type { BackendApiEnvelope, BackendApiPage, BackendUnknownRecord } from '../types';

// Todo 产品界面默认走产品公开 OpenAPI；仅在本地 direct-Engine 排障时跟随
// /api/v1/collaboration/tasks 配置使用内面镜像。

/**
 * Todo 域请求必须携带显式 user_id。
 *
 * 身份未就绪时不能静默删字段后继续请求（后端会 422）；这里直接抛出。
 */
function userScopedParams(params: BackendUnknownRecord = {}) {
  const scoped = buildUserScopedParams(params);
  if (typeof scoped.user_id !== 'string' || !scoped.user_id.trim()) {
    throw new Error('Todo request requires an authenticated user_id');
  }
  return scoped;
}
const INTERNAL_TASK_API_BASE = '/api/v1/collaboration/tasks';
const INTERNAL_DIRECT_ENGINE = TASK_READ_API_BASE === INTERNAL_TASK_API_BASE;
const TODO_API_BASE = `${TASK_READ_API_BASE}/todos`;
const BOT_TEAM_API_BASE = `${TASK_READ_API_BASE}/bot-teams`;
const TODO_SPACES_API_PATH = INTERNAL_DIRECT_ENGINE ? `${TASK_READ_API_BASE}/spaces` : '/openapi/v1/bots/spaces';
const TODO_BOTS_API_PATH = INTERNAL_DIRECT_ENGINE ? `${TASK_READ_API_BASE}/bots` : '/openapi/v1/bots/all';

export interface BotTeamNodeDto extends BackendUnknownRecord {
  code?: string;
  name?: string;
  bot_ids?: unknown[];
  bot_id?: string;
  approval_required?: boolean;
  completion_gate?: string | { required_artifacts?: Array<BackendUnknownRecord> };
  gate_failure_action?: string;
  stage_instruction?: string;
  review_notify_bot_id?: string | null;
}

export interface BotTeamRecordDto extends BackendUnknownRecord {
  bot_team_id?: string;
  space_id?: number | string;
  name?: string;
  description?: string;
  status?: string;
  pending_action_kind?: string | null;
  state_reason?: string | null;
  published_revision_id?: string | null;
  created_by?: string;
  updated_by?: string;
  created_at?: string;
  updated_at?: string;
}

export interface BotTeamRevisionDto extends BackendUnknownRecord {
  bot_team_revision_id?: string;
  bot_team_id?: string;
  revision_no?: number | string;
  name?: string;
  description?: string;
  nodes?: BotTeamNodeDto[];
  definition_hash?: string;
  product_profile_id?: number | string | null;
  created_by?: string;
  published_by?: string;
  published_at?: string;
  created_at?: string;
  updated_at?: string;
}

export interface BotTeamDetailDto extends BackendUnknownRecord {
  bot_team?: BotTeamRecordDto;
  revisions?: BotTeamRevisionDto[];
}

export interface DimaImportResultDto extends BackendUnknownRecord {
  source_work_item_id?: string;
  status?: string;
  todo_id?: string | null;
  product_runtime_status?: string;
  error_code?: string | null;
  retryable?: boolean;
}

export interface DimaImportResponseDto extends BackendUnknownRecord {
  items?: DimaImportResultDto[];
}

export interface TodoFollowerStateDto extends BackendUnknownRecord {
  todo_id?: string;
  user_id?: string;
  is_following?: boolean;
  is_owner?: boolean;
  is_related?: boolean;
  follower_count?: number;
}

export interface TodoDto extends BackendUnknownRecord {
  mode?: string;
  todo_id?: string | number;
  id?: string | number;
  space_id?: number | string;
  title?: string;
  description?: string;
  bot_id?: string;
  bot_name?: string;
  owner_id?: string;
  owner_name?: string;
  is_following?: boolean;
  is_owner?: boolean;
  is_related?: boolean;
  follower_count?: number;
  follower_state?: TodoFollowerStateDto;
  can_cancel?: boolean;
  template_id?: string;
  template_version_id?: string;
  template_name_snapshot?: string;
  status?: string;
  collab_context_id?: string;
  source_type?: 'manual' | 'dima';
  source_import_mode?: 'manual' | 'automatic' | null;
  source_metadata?: Record<string, string> | null;
  source_url?: string | null;
  completed_at?: string | null;
  created_at?: string;
  updated_at?: string;
  gmt_create?: string;
  gmt_modified?: string;
}

export interface TodoEventDto extends BackendUnknownRecord {
  event_id?: string | number;
  event_seq?: number;
  event_type?: string;
  actor_id?: string;
  actor_type?: string;
  content?: string;
  execution_id?: string;
  context_version?: number | null;
  status?: string | null;
  created_at?: string;
  artifacts?: Array<BackendUnknownRecord>;
  payload?: BackendUnknownRecord;
}

export interface TodoArtifactDto extends BackendUnknownRecord {
  artifact_id?: string;
  todo_id?: string;
  todo_execution_id?: string;
  /** @deprecated 兼容旧版响应；Todo 产物标准字段为 todo_execution_id。 */
  execution_id?: string;
  artifact_name?: string;
  kind?: string;
  content?: BackendUnknownRecord;
  created_at?: string;
  stage_code?: string | null;
}

export interface TodoUserActionEventRequestDto {
  event_id: string;
  event_name: string;
  space_id?: number;
  todo_id?: string;
}

export interface TodoUserActionEventResponseDto {
  event_id?: string;
  event_name?: string;
  created?: boolean;
}

export interface TodoUserActionEventPayloadDto extends TodoUserActionEventInput {
  eventId: string;
}

export interface TodoPageDto {
  items?: TodoDto[];
  total?: number;
  page?: number;
  page_size?: number;
  pageSize?: number;
}

export interface TodoProductInteractionDto extends BackendUnknownRecord {
  interaction_id?: string;
  client_request_id?: string | null;
  todo_id?: string;
  kind?: string;
  actor_id?: string;
  actor_name?: string | null;
  request_message?: string;
  delivery_state?: string;
  product_collet_id?: number | string;
  collet_rollout_id?: number | string | null;
  expected_revision?: number | string | null;
  target_interaction_id?: string | null;
  response?: BackendUnknownRecord | null;
  failure_code?: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface TodoProductInteractionTimelineEventDto extends BackendUnknownRecord {
  event_id?: string;
  todo_id?: string;
  event_type?: string;
  occurred_at?: string;
  title?: string;
  stage_code?: string | null;
  stage_name?: string | null;
  description?: string | null;
  artifact_id?: string | null;
  rollout_id?: number | string | null;
  trigger_interaction_id?: string | null;
  clarification_ref?: string | null;
  clarification_question?: string | null;
  clarification_context?: string | null;
  clarification_result?: string | null;
  clarification_conclusion?: string | null;
  clarification_participants?: string[];
  confirmed_at?: string | null;
}

export interface TodoProductInteractionSessionDto extends BackendUnknownRecord {
  session_id?: string;
  speaker?: string;
  started_at?: string;
  actor_id?: string | null;
  actor_name?: string | null;
  interaction_ids?: string[];
  event_ids?: string[];
}

export interface TodoProductInteractionTimelineDto extends BackendUnknownRecord {
  events?: TodoProductInteractionTimelineEventDto[];
  sessions?: TodoProductInteractionSessionDto[];
  error_code?: string | null;
}

export interface TodoProductInteractionPageDto extends BackendUnknownRecord {
  items?: TodoProductInteractionDto[];
  can_send?: boolean;
  blocking_interaction_id?: string | null;
  timeline?: TodoProductInteractionTimelineDto;
  artifacts?: TodoArtifactDto[];
}

export interface TodoProgressDto extends BackendUnknownRecord {
  todo_id?: string;
  status?: string;
  runtime_kind?: string;
  runtime_unavailable?: boolean;
  runtime_error_code?: string | null;
  current_stage_code?: string | null;
  rollout_revision?: number | null;
  stopped?: boolean | null;
  stages?: Array<BackendUnknownRecord>;
}

export interface TodoSpaceDto extends BackendUnknownRecord {
  space_id?: number | string;
  id?: number | string;
  space_name?: string;
  name?: string;
  space_type?: string;
  type?: string;
}

export interface TodoSpacePageDto extends BackendApiPage<TodoSpaceDto> {
  list?: TodoSpaceDto[];
  spaces?: TodoSpaceDto[];
  page_no?: number;
}

export interface TodoSourceProjectDto extends BackendUnknownRecord {
  id?: string | number;
  name?: string;
  kind?: string;
}

export interface TodoSourceWorkItemDto extends BackendUnknownRecord {
  id?: string | number;
  project_id?: string | number;
  category?: string;
  title?: string;
  status?: string | null;
  updated_at?: string | null;
  priority_name?: string | null;
  source_url?: string | null;
  created_at?: string | null;
  already_imported?: boolean;
}

export interface TodoSourceDraftDto extends BackendUnknownRecord {
  source_type?: string;
  project_id?: string | number;
  work_item_id?: string | number;
  category?: string;
  title?: string;
  description?: string;
  source_url?: string | null;
  source_updated_at?: string | null;
  metadata?: BackendUnknownRecord;
}

export interface TodoAutoImportRuleDto extends BackendUnknownRecord {
  rule_id?: string;
  space_id?: number | string;
  name?: string;
  source_container_ids?: unknown[];
  filter_text?: string;
  bot_id?: string;
  scheduler_bot_id?: string | null;
  trigger_interval_seconds?: number | string;
  schedule_type?: string;
  cron_expression?: string;
  timeout_secs?: number | string;
  status?: string;
  created_by?: string;
  cursor_updated_at?: string | null;
  created_at?: string;
  updated_at?: string;
}

export const TODO_ENDPOINTS = {
  spaces: TODO_SPACES_API_PATH,
  spaceMembers: (spaceId: number | string) => `${TODO_SPACES_API_PATH}/${encodeURIComponent(String(spaceId))}/members`,
  bots: TODO_BOTS_API_PATH,
  list: TODO_API_BASE,
  detail: (todoId: string) => `${TODO_API_BASE}/${encodeURIComponent(todoId)}`,
  userActionEvents: `${TODO_API_BASE}/user-action-events`,
  cancel: (todoId: string) => `${TODO_API_BASE}/${encodeURIComponent(todoId)}/cancel`,
  follow: (todoId: string) => `${TODO_API_BASE}/${encodeURIComponent(todoId)}/follow`,
  progress: (todoId: string) => `${TODO_API_BASE}/${encodeURIComponent(todoId)}/progress`,
  productInteractions: (todoId: string) => `${TODO_API_BASE}/${encodeURIComponent(todoId)}/product-interactions`,
  productInteractionCancel: (todoId: string, interactionId: string) =>
    `${TODO_API_BASE}/${encodeURIComponent(todoId)}/product-interactions/${encodeURIComponent(interactionId)}/cancel`,
  acceptance: (todoId: string) => `${TODO_API_BASE}/${encodeURIComponent(todoId)}/acceptance`,
  stageComplete: (todoId: string, stageInstanceId: string) =>
    `${TODO_API_BASE}/${encodeURIComponent(todoId)}/stages/${encodeURIComponent(stageInstanceId)}/complete`,
  interactions: (todoId: string) => `${TODO_API_BASE}/${encodeURIComponent(todoId)}/interactions`,
  events: (todoId: string) => `${TODO_API_BASE}/${encodeURIComponent(todoId)}/events`,
  run: (todoId: string) => `${TODO_API_BASE}/${encodeURIComponent(todoId)}/run`,
  artifacts: (todoId: string) => `${TODO_API_BASE}/${encodeURIComponent(todoId)}/artifacts`,
  artifactContent: (todoId: string, artifactId: string) =>
    `${TODO_API_BASE}/${encodeURIComponent(todoId)}/artifacts/${encodeURIComponent(artifactId)}/content`,
  dimaProjects: `${TODO_API_BASE}/sources/dima/projects`,
  dimaWorkItems: (projectId: string) =>
    `${TODO_API_BASE}/sources/dima/projects/${encodeURIComponent(projectId)}/work-items`,
  dimaWorkItem: (projectId: string, workItemId: string) =>
    `${TODO_API_BASE}/sources/dima/projects/${encodeURIComponent(projectId)}/work-items/${encodeURIComponent(
      workItemId,
    )}`,
  dimaAutoImportRules: `${TODO_API_BASE}/sources/dima/auto-import-rules`,
  dimaAutoImportRule: (ruleId: string) =>
    `${TODO_API_BASE}/sources/dima/auto-import-rules/${encodeURIComponent(ruleId)}`,
  dimaImports: `${TODO_API_BASE}/products/dima-imports`,
  botTeams: BOT_TEAM_API_BASE,
  botTeam: (botTeamId: string) => `${BOT_TEAM_API_BASE}/${encodeURIComponent(botTeamId)}`,
  botTeamArchive: (botTeamId: string) => `${BOT_TEAM_API_BASE}/${encodeURIComponent(botTeamId)}/archive`,
};

export function listTodoSpaces() {
  return backendRequest<BackendApiEnvelope<TodoSpacePageDto | TodoSpaceDto[]>>(TODO_ENDPOINTS.spaces, {
    method: 'GET',
    params: userScopedParams({ page_no: 1, page_size: 100, scope: 'accessible' }),
    operation: 'list-todo-spaces',
    retryOnTransient: true,
  });
}

export function listTodoSpaceMembers(spaceId: number | string, page = 1) {
  return backendRequest<BackendApiEnvelope<BackendApiPage<BackendUnknownRecord>>>(
    TODO_ENDPOINTS.spaceMembers(spaceId),
    {
      method: 'GET',
      params: userScopedParams({ page_no: page, page_size: 100 }),
      operation: 'list-todo-space-members',
      retryOnTransient: true,
    },
  );
}

export function listTodoBotInventory(spaceId: number | string) {
  return backendRequest<BackendApiEnvelope<BackendApiPage<BackendUnknownRecord>>>(TODO_ENDPOINTS.bots, {
    method: 'GET',
    params: userScopedParams({ page: 1, page_size: 100 }),
    headers: { 'X-Space-Id': String(spaceId) },
    operation: 'list-todo-bots',
    retryOnTransient: true,
  });
}

export function listTodos(query: TodoListQuery) {
  const listingParams: BackendUnknownRecord = {
    space_id: query.spaceId,
    page: query.page,
    page_size: query.pageSize,
  };
  if (query.keyword) listingParams.keyword = query.keyword;
  if (query.status) listingParams.status = query.status;
  if (query.botId) listingParams.bot_id = query.botId;
  if (query.templateId) listingParams.template_id = query.templateId;
  if (query.relatedUserId) listingParams.related_user_id = query.relatedUserId;

  return backendRequest<BackendApiEnvelope<BackendApiPage<TodoDto> | TodoDto[]>>(TODO_ENDPOINTS.list, {
    method: 'GET',
    params: userScopedParams(listingParams),
    operation: 'list-todos',
    retryOnTransient: true,
  });
}

export function followTodo(todoId: string) {
  return backendRequest<BackendApiEnvelope<TodoFollowerStateDto>>(TODO_ENDPOINTS.follow(todoId), {
    method: 'POST',
    params: userScopedParams(),
    operation: 'follow-todo',
  });
}

export function unfollowTodo(todoId: string) {
  return backendRequest<BackendApiEnvelope<TodoFollowerStateDto>>(TODO_ENDPOINTS.follow(todoId), {
    method: 'DELETE',
    params: userScopedParams(),
    operation: 'unfollow-todo',
  });
}

export function getTodo(todoId: string) {
  return backendRequest<BackendApiEnvelope<TodoDto>>(TODO_ENDPOINTS.detail(todoId), {
    method: 'GET',
    params: userScopedParams(),
    operation: 'get-todo',
    retryOnTransient: true,
  });
}

export function createTodoUserActionEvent(input: TodoUserActionEventPayloadDto) {
  const data: TodoUserActionEventRequestDto = {
    event_id: input.eventId,
    event_name: input.eventName,
  };
  if (input.spaceId !== undefined) data.space_id = input.spaceId;
  if (input.todoId !== undefined) data.todo_id = input.todoId;

  return backendRequest<BackendApiEnvelope<TodoUserActionEventResponseDto>>(
    TODO_ENDPOINTS.userActionEvents,
    {
      method: 'POST',
      params: userScopedParams(),
      data,
      operation: 'record-todo-user-action',
      retryOnTransient: true,
    },
  );
}

export function cancelTodo(todoId: string, reason?: string) {
  return backendRequest<BackendApiEnvelope<TodoDto>>(TODO_ENDPOINTS.cancel(todoId), {
    method: 'POST',
    params: userScopedParams(),
    data: reason ? { reason } : {},
    operation: 'cancel-todo',
  });
}

export function getTodoProgress(todoId: string, options?: { expandedStageCode?: string; messageLimit?: number }) {
  const progressParams: BackendUnknownRecord = {};
  if (options?.expandedStageCode) progressParams.expanded_stage_code = options.expandedStageCode;
  if (options?.messageLimit) progressParams.message_limit = options.messageLimit;
  return backendRequest<BackendApiEnvelope<TodoProgressDto>>(TODO_ENDPOINTS.progress(todoId), {
    method: 'GET',
    params: userScopedParams(progressParams),
    operation: 'get-todo-progress',
    retryOnTransient: true,
  });
}

function executorData(input: NonNullable<CreateTodoInput['executor']>): BackendUnknownRecord {
  return {
    type: input.type,
    id: input.id,
    ...(input.revisionId ? { revision_id: input.revisionId } : {}),
  };
}

export function createTodo(input: CreateTodoInput) {
  const platformAuto = input.mode === 'platform_auto';
  if (!platformAuto && !input.executor) throw new Error('Todo executor is required');
  const data: BackendUnknownRecord = {
    space_id: input.spaceId,
    title: input.title,
    description: input.description,
    ...(platformAuto
      ? { mode: 'platform_auto' }
      : {
          ...(input.executor?.type === 'bot' ? { bot_id: input.executor.id } : {}),
          executor: executorData(input.executor!),
        }),
    owner: { user_id: input.owner.userId, user_name: input.owner.userName },
  };
  if (input.source) {
    data.source = {
      type: input.source.type,
      container_id: input.source.containerId,
      item_id: input.source.itemId,
      url: input.source.url,
      updated_at: input.source.updatedAt,
      metadata: input.source.metadata,
    };
  }
  return backendRequest<BackendApiEnvelope<TodoDto>>(TODO_ENDPOINTS.list, {
    method: 'POST',
    params: userScopedParams(),
    data,
    operation: 'create-todo',
  });
}

export function listTodoProductInteractions(todoId: string, page = 1, pageSize = 20) {
  return backendRequest<BackendApiEnvelope<TodoProductInteractionPageDto>>(TODO_ENDPOINTS.productInteractions(todoId), {
    method: 'GET',
    params: userScopedParams({ page, page_size: pageSize }),
    operation: 'list-todo-product-interactions',
    retryOnTransient: true,
  });
}

export function createTodoProductInteraction(todoId: string, input: CreateTodoProductInteractionInput) {
  const data: BackendUnknownRecord = {
    client_request_id: input.clientRequestId,
    message: input.message,
  };
  if (input.replyToInteractionId) data.reply_to_interaction_id = input.replyToInteractionId;
  return backendRequest<BackendApiEnvelope<TodoProductInteractionDto>>(TODO_ENDPOINTS.productInteractions(todoId), {
    method: 'POST',
    params: userScopedParams(),
    data,
    operation: 'create-todo-product-interaction',
  });
}

export function completeTodoStageReview(
  todoId: string,
  stageInstanceId: string,
  idempotencyKey: string,
  input: CompleteTodoStageReviewInput,
) {
  const summary = input.approved ? input.reason?.trim() || '人工审核通过' : input.reason?.trim() || '人工审核不通过';
  return backendRequest<BackendApiEnvelope<TodoDto>>(TODO_ENDPOINTS.stageComplete(todoId, stageInstanceId), {
    method: 'POST',
    params: userScopedParams(),
    data: {
      summary,
      idempotency_key: idempotencyKey,
      result: { approved: input.approved, reason: summary },
    },
    operation: 'complete-todo-stage-review',
  });
}

export function cancelTodoProductInteraction(todoId: string, interactionId: string) {
  return backendRequest<BackendApiEnvelope<TodoProductInteractionDto>>(
    TODO_ENDPOINTS.productInteractionCancel(todoId, interactionId),
    {
      method: 'POST',
      params: userScopedParams(),
      operation: 'cancel-todo-product-interaction',
    },
  );
}

export function submitTodoAcceptance(todoId: string, input: TodoAcceptanceInput) {
  return backendRequest<BackendApiEnvelope<TodoDto>>(TODO_ENDPOINTS.acceptance(todoId), {
    method: 'POST',
    params: userScopedParams(),
    data: {
      decision_id: input.decisionId,
      verdict: input.verdict,
      message: input.message || undefined,
      targets: input.targets.map((target) => ({
        kind: target.kind,
        id: target.id,
        floor: target.floor,
      })),
    },
    operation: 'accept-todo',
  });
}

export function listTodoInteractions(todoId: string) {
  return backendRequest<BackendApiEnvelope<TodoEventDto[]>>(TODO_ENDPOINTS.interactions(todoId), {
    method: 'GET',
    params: userScopedParams(),
    operation: 'list-todo-interactions',
    retryOnTransient: true,
  });
}

export function createTodoInteraction(todoId: string, input: CreateTodoInteractionInput) {
  const data: BackendUnknownRecord = { message: input.message };
  if (input.replyToEventId) data.reply_to_event_id = input.replyToEventId;
  if (input.mentions?.length) {
    data.mentions = input.mentions.map((mention) => ({
      actor_type: mention.actorType,
      actor_id: mention.actorId,
    }));
  }
  return backendRequest<BackendApiEnvelope<TodoEventDto>>(TODO_ENDPOINTS.interactions(todoId), {
    method: 'POST',
    params: userScopedParams(),
    data,
    operation: 'create-todo-interaction',
  });
}

export function listTodoEvents(todoId: string) {
  return backendRequest<BackendApiEnvelope<TodoEventDto[]>>(TODO_ENDPOINTS.events(todoId), {
    method: 'GET',
    params: userScopedParams(),
    operation: 'list-todo-events',
    retryOnTransient: true,
  });
}

export function runTodo(todoId: string) {
  return backendRequest<BackendApiEnvelope<TodoDto>>(TODO_ENDPOINTS.run(todoId), {
    method: 'POST',
    params: userScopedParams(),
    operation: 'run-todo',
  });
}

export function listTodoArtifacts(todoId: string) {
  return backendRequest<BackendApiEnvelope<TodoArtifactDto[]>>(TODO_ENDPOINTS.artifacts(todoId), {
    method: 'GET',
    params: userScopedParams(),
    operation: 'list-todo-artifacts',
    retryOnTransient: true,
  });
}

export function downloadTodoArtifactContent(
  todoId: string,
  artifactId: string,
  disposition: 'inline' | 'attachment' = 'attachment',
): Promise<Blob> {
  return backendRequest<Blob>(TODO_ENDPOINTS.artifactContent(todoId, artifactId), {
    method: 'GET',
    params: userScopedParams({ disposition }),
    responseType: 'blob',
    operation: 'download-todo-artifact-content',
  });
}

export function listTodoSourceProjects() {
  return backendRequest<BackendApiEnvelope<TodoSourceProjectDto[]>>(TODO_ENDPOINTS.dimaProjects, {
    method: 'GET',
    params: userScopedParams(),
    operation: 'list-todo-source-projects',
    retryOnTransient: true,
  });
}

export function listTodoSourceWorkItems(projectId: string, options: { spaceId: number; query?: string }) {
  return backendRequest<BackendApiEnvelope<TodoSourceWorkItemDto[]>>(TODO_ENDPOINTS.dimaWorkItems(projectId), {
    method: 'GET',
    params: userScopedParams({
      space_id: options.spaceId,
      ...(options.query?.trim() ? { query: options.query.trim() } : {}),
    }),
    operation: 'list-todo-source-work-items',
    retryOnTransient: true,
  });
}

export function getTodoSourceDraft(projectId: string, workItemId: string) {
  return backendRequest<BackendApiEnvelope<TodoSourceDraftDto>>(TODO_ENDPOINTS.dimaWorkItem(projectId, workItemId), {
    method: 'GET',
    params: userScopedParams(),
    operation: 'get-todo-source-draft',
    retryOnTransient: true,
  });
}

export function createTodoAutoImportRule(input: CreateTodoAutoImportRuleInput) {
  return backendRequest<BackendApiEnvelope<TodoAutoImportRuleDto>>(TODO_ENDPOINTS.dimaAutoImportRules, {
    method: 'POST',
    params: userScopedParams(),
    data: {
      space_id: input.spaceId,
      name: input.name,
      source_container_ids: input.sourceContainerIds,
      filter_text: input.filterText,
      bot_id: input.botId,
      scheduler_bot_id: input.schedulerBotId,
      trigger_interval_seconds: input.triggerIntervalSeconds,
      schedule_type: input.scheduleType,
      cron_expression: input.cronExpression,
      timeout_secs: input.timeoutSecs,
    },
    operation: 'create-todo-auto-import-rule',
  });
}

export function listTodoAutoImportRules(spaceId: number, status?: TodoAutoImportRuleStatus) {
  return backendRequest<BackendApiEnvelope<TodoAutoImportRuleDto[]>>(TODO_ENDPOINTS.dimaAutoImportRules, {
    method: 'GET',
    params: userScopedParams({
      space_id: spaceId,
      ...(status ? { status } : {}),
    }),
    operation: 'list-todo-auto-import-rules',
    retryOnTransient: true,
  });
}

export function updateTodoAutoImportRule(ruleId: string, input: UpdateTodoAutoImportRuleInput) {
  const data: BackendUnknownRecord = {};
  if (input.name !== undefined) data.name = input.name;
  if (input.sourceContainerIds) data.source_container_ids = input.sourceContainerIds;
  if (input.filterText !== undefined) data.filter_text = input.filterText;
  if (input.botId !== undefined) data.bot_id = input.botId;
  if (input.schedulerBotId !== undefined) data.scheduler_bot_id = input.schedulerBotId;
  if (input.triggerIntervalSeconds !== undefined) data.trigger_interval_seconds = input.triggerIntervalSeconds;
  if (input.scheduleType !== undefined) data.schedule_type = input.scheduleType;
  if (input.cronExpression !== undefined) data.cron_expression = input.cronExpression;
  if (input.timeoutSecs !== undefined) data.timeout_secs = input.timeoutSecs;
  if (input.status !== undefined) data.status = input.status;
  return backendRequest<BackendApiEnvelope<TodoAutoImportRuleDto>>(TODO_ENDPOINTS.dimaAutoImportRule(ruleId), {
    method: 'PATCH',
    params: userScopedParams(),
    data,
    operation: 'update-todo-auto-import-rule',
  });
}

function botTeamDefinitionData(input: SaveBotTeamInput): BackendUnknownRecord {
  return {
    name: input.name,
    description: input.description,
    nodes: input.nodes.map((node) => ({
      code: node.code,
      name: node.name,
      bot_ids: node.botIds,
      approval_required: node.approvalRequired,
      completion_gate: node.completionGate,
      gate_failure_action: node.gateFailureAction,
      stage_instruction: node.stageInstruction,
      review_notify_bot_id: node.approvalRequired ? node.reviewNotifyBotId || null : null,
    })),
  };
}

export function listBotTeams(spaceId: number, status?: 'active' | 'archived') {
  return backendRequest<BackendApiEnvelope<BackendApiPage<BotTeamRecordDto>>>(TODO_ENDPOINTS.botTeams, {
    method: 'GET',
    params: userScopedParams({ space_id: spaceId, page: 1, page_size: 100, ...(status ? { status } : {}) }),
    operation: 'list-todo-bot-teams',
    retryOnTransient: true,
  });
}

export function getBotTeam(botTeamId: string) {
  return backendRequest<BackendApiEnvelope<BotTeamDetailDto>>(TODO_ENDPOINTS.botTeam(botTeamId), {
    method: 'GET',
    params: userScopedParams(),
    operation: 'get-todo-bot-team',
    retryOnTransient: true,
  });
}

export function createBotTeam(input: SaveBotTeamInput & { spaceId: number }) {
  return backendRequest<BackendApiEnvelope<BotTeamDetailDto>>(TODO_ENDPOINTS.botTeams, {
    method: 'POST',
    params: userScopedParams(),
    data: { space_id: input.spaceId, ...botTeamDefinitionData(input) },
    operation: 'create-todo-bot-team',
  });
}

export function updateBotTeam(botTeamId: string, input: SaveBotTeamInput) {
  return backendRequest<BackendApiEnvelope<BotTeamDetailDto>>(TODO_ENDPOINTS.botTeam(botTeamId), {
    method: 'PUT',
    params: userScopedParams(),
    data: botTeamDefinitionData(input),
    operation: 'update-todo-bot-team',
  });
}

export function archiveBotTeam(botTeamId: string) {
  return backendRequest<BackendApiEnvelope<BotTeamRecordDto>>(TODO_ENDPOINTS.botTeamArchive(botTeamId), {
    method: 'POST',
    params: userScopedParams(),
    operation: 'archive-todo-bot-team',
  });
}

export function importDimaTodos(input: ImportDimaTodosInput) {
  return backendRequest<BackendApiEnvelope<DimaImportResponseDto>>(TODO_ENDPOINTS.dimaImports, {
    method: 'POST',
    params: userScopedParams(),
    data: {
      space_id: input.spaceId,
      executor: executorData(input.executor),
      owner: { user_id: input.owner.userId, user_name: input.owner.userName },
      items: input.items.map((item) => ({
        title: item.title,
        description: item.description,
        source: {
          type: item.source.type,
          container_id: item.source.containerId,
          item_id: item.source.itemId,
          url: item.source.url,
          updated_at: item.source.updatedAt,
          metadata: item.source.metadata,
        },
      })),
    },
    operation: 'import-dima-todos',
  });
}
