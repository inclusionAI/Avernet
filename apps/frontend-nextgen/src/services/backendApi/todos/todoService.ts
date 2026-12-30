import type {
  BotTeamDetail,
  BotTeamRecord,
  CompleteTodoStageReviewInput,
  CreateTodoAutoImportRuleInput,
  CreateTodoInput,
  CreateTodoInteractionInput,
  CreateTodoProductInteractionInput,
  DimaImportResult,
  ImportDimaTodosInput,
  SaveBotTeamInput,
  TodoAcceptanceInput,
  TodoArtifact,
  TodoAutoImportRule,
  TodoEvent,
  TodoFollowerState,
  TodoListQuery,
  TodoProductInteraction,
  TodoProductInteractionPage,
  TodoProgress,
  TodoRecord,
  TodoSourceDraft,
  TodoSourceProject,
  TodoSourceWorkItem,
  TodoSpace,
  TodoStatus,
  UpdateTodoAutoImportRuleInput,
} from '@/domain/todos/models';
import {
  createTodoUserActionEventId,
  type TodoUserActionEventInput,
  type TodoUserActionEventResult,
} from '@/domain/todos/userActionEvents';
import { BackendRequestError } from '../httpClient';
import { isEnvelopeSuccess, type BackendApiEnvelope, type BackendApiPage } from '../types';
import {
  archiveBotTeam,
  cancelTodo as cancelTodoRequest,
  cancelTodoProductInteraction as cancelTodoProductInteractionRequest,
  completeTodoStageReview as completeTodoStageReviewRequest,
  createBotTeam,
  createTodo,
  createTodoAutoImportRule as createTodoAutoImportRuleRequest,
  createTodoInteraction,
  createTodoUserActionEvent,
  createTodoProductInteraction,
  downloadTodoArtifactContent as downloadTodoArtifactContentRequest,
  followTodo as followTodoRequest,
  getBotTeam,
  getTodo,
  getTodoProgress,
  getTodoSourceDraft,
  importDimaTodos,
  listBotTeams,
  listTodoArtifacts,
  listTodoAutoImportRules,
  listTodoEvents,
  listTodoInteractions,
  listTodoProductInteractions,
  listTodos,
  listTodoSourceProjects,
  listTodoSourceWorkItems,
  listTodoSpaces,
  runTodo,
  submitTodoAcceptance,
  unfollowTodo as unfollowTodoRequest,
  TODO_ENDPOINTS,
  updateBotTeam,
  updateTodoAutoImportRule as updateTodoAutoImportRuleRequest,
  type BotTeamDetailDto,
  type BotTeamRecordDto,
  type TodoArtifactDto,
  type TodoAutoImportRuleDto,
  type TodoDto,
  type TodoEventDto,
  type TodoProductInteractionDto,
  type TodoProductInteractionPageDto,
  type TodoSourceDraftDto,
  type TodoSourceProjectDto,
  type TodoSourceWorkItemDto,
  type TodoSpaceDto,
  type TodoSpacePageDto,
} from './todoController';
import {
  mapBotTeamDetailDto,
  mapBotTeamRecordDto,
  mapDimaImportResultDto,
  mapTodoArtifactDto,
  mapTodoDto,
  mapTodoEventDto,
  mapTodoFollowerStateDto,
  mapTodoProductInteractionDto,
  mapTodoProductInteractionPageDto,
  mapTodoProgressDto,
} from './todoMapper';

export interface TodoPage {
  items: TodoRecord[];
  total: number;
  page: number;
  pageSize: number;
}

export interface BotTeamPage {
  items: BotTeamRecord[];
  total: number;
  page: number;
  pageSize: number;
}

function invalidResponse(path: string, message: string, response?: unknown): BackendRequestError {
  return new BackendRequestError(message, { apiPath: path, data: response });
}

function unwrap<T>(response: BackendApiEnvelope<T>, path: string): T {
  if (!isEnvelopeSuccess(response) || response.data === undefined || response.data === null) {
    throw invalidResponse(path, response.message || '待办接口响应无效', response);
  }
  return response.data;
}

function readPage(data: BackendApiPage<TodoDto> | TodoDto[], query: TodoListQuery): TodoPage {
  const items = Array.isArray(data) ? data : data.items ?? [];
  const total = Array.isArray(data) ? items.length : data.total ?? items.length;
  return {
    items: items.map(mapTodoDto),
    total,
    page: Array.isArray(data) ? query.page : data.page ?? query.page,
    pageSize: Array.isArray(data) ? query.pageSize : data.pageSize ?? data.page_size ?? query.pageSize,
  };
}

function readList(data: TodoEventDto[]): TodoEvent[] {
  return data.map(mapTodoEventDto);
}

function readArtifacts(data: TodoArtifactDto[]): TodoArtifact[] {
  return data.map(mapTodoArtifactDto).filter((item): item is TodoArtifact => item !== null);
}

function todoSpaceId(dto: TodoSpaceDto): number {
  const raw = dto.space_id ?? dto.id;
  const value = typeof raw === 'number' ? raw : typeof raw === 'string' && raw.trim() ? Number(raw) : Number.NaN;
  if (!Number.isInteger(value) || value <= 0) {
    throw invalidResponse(TODO_ENDPOINTS.spaces, '空间列表响应无效', dto);
  }
  return value;
}

function mapTodoSpace(dto: TodoSpaceDto): TodoSpace {
  const spaceId = todoSpaceId(dto);
  const rawName = dto.space_name ?? dto.name;
  const spaceName = typeof rawName === 'string' && rawName.trim() ? rawName.trim() : `空间 ${spaceId}`;
  const rawType = dto.space_type ?? dto.type;
  const normalizedType = typeof rawType === 'string' ? rawType.trim().toUpperCase() : '';
  const spaceType = normalizedType === 'TEAM' || normalizedType === 'PERSONAL' ? normalizedType : 'UNKNOWN';
  return { spaceId, spaceName, spaceType };
}

function readTodoSpaces(data: TodoSpacePageDto | TodoSpaceDto[]): TodoSpace[] {
  const rows = Array.isArray(data) ? data : data.items ?? data.list ?? data.spaces ?? [];
  return rows.map(mapTodoSpace);
}

export async function loadTodoSpaces(): Promise<TodoSpace[]> {
  return readTodoSpaces(unwrap(await listTodoSpaces(), TODO_ENDPOINTS.spaces));
}

export async function loadTodos(query: TodoListQuery): Promise<TodoPage> {
  const response = await listTodos(query);
  const data = unwrap(response, TODO_ENDPOINTS.list);
  return readPage(data, query);
}

export async function followTodo(todoId: string): Promise<TodoFollowerState> {
  const response = await followTodoRequest(todoId);
  return mapTodoFollowerStateDto(unwrap(response, TODO_ENDPOINTS.follow(todoId)));
}

export async function unfollowTodo(todoId: string): Promise<TodoFollowerState> {
  const response = await unfollowTodoRequest(todoId);
  return mapTodoFollowerStateDto(unwrap(response, TODO_ENDPOINTS.follow(todoId)));
}

export async function loadTodo(todoId: string): Promise<TodoRecord> {
  const response = await getTodo(todoId);
  return mapTodoDto(unwrap(response, TODO_ENDPOINTS.detail(todoId)));
}

export async function loadBotTeams(spaceId: number, status?: 'active' | 'archived'): Promise<BotTeamPage> {
  const data = unwrap<BackendApiPage<BotTeamRecordDto>>(await listBotTeams(spaceId, status), TODO_ENDPOINTS.botTeams);
  const items = Array.isArray(data.items) ? data.items.map(mapBotTeamRecordDto) : [];
  return {
    items,
    total: data.total ?? items.length,
    page: data.page ?? 1,
    pageSize: data.pageSize ?? data.page_size ?? 100,
  };
}

export async function loadBotTeam(botTeamId: string): Promise<BotTeamDetail> {
  return mapBotTeamDetailDto(unwrap<BotTeamDetailDto>(await getBotTeam(botTeamId), TODO_ENDPOINTS.botTeam(botTeamId)));
}

export async function addBotTeam(input: SaveBotTeamInput & { spaceId: number }): Promise<BotTeamDetail> {
  return mapBotTeamDetailDto(unwrap<BotTeamDetailDto>(await createBotTeam(input), TODO_ENDPOINTS.botTeams));
}

export async function saveBotTeam(botTeamId: string, input: SaveBotTeamInput): Promise<BotTeamDetail> {
  return mapBotTeamDetailDto(
    unwrap<BotTeamDetailDto>(await updateBotTeam(botTeamId, input), TODO_ENDPOINTS.botTeam(botTeamId)),
  );
}

export async function archiveTodoBotTeam(botTeamId: string): Promise<BotTeamRecord> {
  return mapBotTeamRecordDto(
    unwrap<BotTeamRecordDto>(await archiveBotTeam(botTeamId), TODO_ENDPOINTS.botTeamArchive(botTeamId)),
  );
}

export async function importTodoDimaItems(input: ImportDimaTodosInput): Promise<DimaImportResult[]> {
  const data = unwrap(await importDimaTodos(input), TODO_ENDPOINTS.dimaImports);
  return (Array.isArray(data.items) ? data.items : []).map(mapDimaImportResultDto);
}

export async function loadTodoProgress(
  todoId: string,
  options?: { expandedStageCode?: string; messageLimit?: number },
): Promise<TodoProgress> {
  const response = await getTodoProgress(todoId, options);
  return mapTodoProgressDto(unwrap(response, TODO_ENDPOINTS.progress(todoId)));
}

interface TodoUserActionEventResultDto {
  event_id?: string;
  event_name?: string;
  created?: boolean;
}

export async function reportTodoUserActionEvent(
  input: TodoUserActionEventInput,
): Promise<TodoUserActionEventResult> {
  const eventId = createTodoUserActionEventId(input.eventName);
  const data = unwrap<TodoUserActionEventResultDto>(
    await createTodoUserActionEvent({ ...input, eventId }),
    TODO_ENDPOINTS.userActionEvents,
  );
  return {
    eventId,
    eventName: input.eventName,
    created: data.created === true,
  };
}

export async function addTodo(input: CreateTodoInput): Promise<TodoRecord> {
  const response = await createTodo(input);
  return mapTodoDto(unwrap(response, TODO_ENDPOINTS.list));
}

export async function acceptTodo(todoId: string, input: TodoAcceptanceInput): Promise<TodoRecord> {
  const response = await submitTodoAcceptance(todoId, input);
  return mapTodoDto(unwrap(response, TODO_ENDPOINTS.acceptance(todoId)));
}

export async function cancelTodo(todoId: string, reason?: string): Promise<TodoRecord> {
  const response = await cancelTodoRequest(todoId, reason);
  return mapTodoDto(unwrap(response, TODO_ENDPOINTS.cancel(todoId)));
}

export async function loadTodoInteractions(todoId: string): Promise<TodoEvent[]> {
  const response = await listTodoInteractions(todoId);
  const data = unwrap(response, TODO_ENDPOINTS.interactions(todoId));
  return readList(data);
}

export async function addTodoInteraction(todoId: string, input: CreateTodoInteractionInput): Promise<TodoEvent> {
  const response = await createTodoInteraction(todoId, input);
  const data = unwrap(response, TODO_ENDPOINTS.interactions(todoId));
  return mapTodoEventDto(data);
}

export async function loadTodoProductInteractionPage(
  todoId: string,
  page = 1,
  pageSize = 100,
): Promise<TodoProductInteractionPage> {
  const path = TODO_ENDPOINTS.productInteractions(todoId);
  return mapTodoProductInteractionPageDto(
    unwrap<TodoProductInteractionPageDto>(await listTodoProductInteractions(todoId, page, pageSize), path),
  );
}

export async function completeTodoStageReview(
  todoId: string,
  stageInstanceId: string,
  idempotencyKey: string,
  input: CompleteTodoStageReviewInput,
): Promise<TodoRecord> {
  const response = await completeTodoStageReviewRequest(todoId, stageInstanceId, idempotencyKey, input);
  return mapTodoDto(unwrap(response, TODO_ENDPOINTS.stageComplete(todoId, stageInstanceId)));
}

export async function addTodoProductInteraction(
  todoId: string,
  input: CreateTodoProductInteractionInput,
): Promise<TodoProductInteraction> {
  const path = TODO_ENDPOINTS.productInteractions(todoId);
  const data = unwrap<TodoProductInteractionDto>(await createTodoProductInteraction(todoId, input), path);
  return mapTodoProductInteractionDto(data);
}

export async function stopTodoProductInteraction(
  todoId: string,
  interactionId: string,
): Promise<TodoProductInteraction> {
  const path = TODO_ENDPOINTS.productInteractionCancel(todoId, interactionId);
  const data = unwrap<TodoProductInteractionDto>(
    await cancelTodoProductInteractionRequest(todoId, interactionId),
    path,
  );
  return mapTodoProductInteractionDto(data);
}

export async function loadTodoEvents(todoId: string): Promise<TodoEvent[]> {
  const response = await listTodoEvents(todoId);
  const data = unwrap(response, TODO_ENDPOINTS.events(todoId));
  return readList(data);
}

export async function startTodoRun(todoId: string): Promise<TodoRecord> {
  const response = await runTodo(todoId);
  const data = unwrap(response, TODO_ENDPOINTS.run(todoId));
  return mapTodoDto(data);
}

export type { TodoUserActionEventInput, TodoUserActionEventResult };
export type { TodoStatus };

export async function loadTodoArtifacts(todoId: string): Promise<TodoArtifact[]> {
  const response = await listTodoArtifacts(todoId);
  const data = unwrap(response, TODO_ENDPOINTS.artifacts(todoId));
  return readArtifacts(data);
}

export function downloadTodoArtifactContent(
  todoId: string,
  artifactId: string,
  disposition: 'inline' | 'attachment' = 'attachment',
): Promise<Blob> {
  return downloadTodoArtifactContentRequest(todoId, artifactId, disposition);
}

function positiveInteger(value: unknown, path: string, response: unknown): number {
  const parsed =
    typeof value === 'number' ? value : typeof value === 'string' && value.trim() ? Number(value) : Number.NaN;
  if (!Number.isInteger(parsed) || parsed <= 0) {
    throw invalidResponse(path, 'Dima 自动导入规则响应无效', response);
  }
  return parsed;
}

function requiredText(value: unknown, path: string, response: unknown): string {
  if (typeof value !== 'string' && typeof value !== 'number') {
    throw invalidResponse(path, 'Dima 待办来源响应无效', response);
  }
  const text = String(value).trim();
  if (!text) throw invalidResponse(path, 'Dima 待办来源响应无效', response);
  return text;
}

function sourceCategory(value: unknown, path: string, response: unknown): 'req' | 'task' | 'bug' {
  if (value === 'req' || value === 'task' || value === 'bug') return value;
  throw invalidResponse(path, 'Dima 待办来源响应无效', response);
}

function sourceMetadata(value: unknown, path: string, response: unknown): Record<string, string> {
  if (value === undefined || value === null) return {};
  if (typeof value !== 'object' || Array.isArray(value)) {
    throw invalidResponse(path, 'Dima 待办来源响应无效', response);
  }
  const metadata: Record<string, string> = {};
  for (const [key, item] of Object.entries(value)) {
    if (typeof item !== 'string') throw invalidResponse(path, 'Dima 待办来源响应无效', response);
    metadata[key] = item;
  }
  return metadata;
}

function mapSourceProject(dto: TodoSourceProjectDto, path: string): TodoSourceProject {
  const id = requiredText(dto.id, path, dto);
  const kind =
    dto.kind === 'workspace' || dto.kind === 'project'
      ? dto.kind
      : id.toUpperCase().startsWith('W')
      ? 'workspace'
      : 'project';
  return { id, name: requiredText(dto.name, path, dto), kind };
}

function mapSourceWorkItem(dto: TodoSourceWorkItemDto, path: string): TodoSourceWorkItem {
  const workItem: TodoSourceWorkItem = {
    id: requiredText(dto.id, path, dto),
    projectId: requiredText(dto.project_id, path, dto),
    category: sourceCategory(dto.category, path, dto),
    title: requiredText(dto.title, path, dto),
    alreadyImported: dto.already_imported === true,
  };
  if (typeof dto.status === 'string' && dto.status.trim()) workItem.status = dto.status;
  if (typeof dto.updated_at === 'string' && dto.updated_at.trim()) workItem.updatedAt = dto.updated_at;
  if (typeof dto.priority_name === 'string' && dto.priority_name.trim()) workItem.priorityName = dto.priority_name;
  if (typeof dto.source_url === 'string' && dto.source_url.trim()) workItem.sourceUrl = dto.source_url;
  if (typeof dto.created_at === 'string' && dto.created_at.trim()) workItem.createdAt = dto.created_at;
  return workItem;
}

function mapSourceDraft(dto: TodoSourceDraftDto, path: string): TodoSourceDraft {
  if (dto.source_type !== 'dima') throw invalidResponse(path, 'Dima 待办来源响应无效', dto);
  return {
    sourceType: 'dima',
    projectId: requiredText(dto.project_id, path, dto),
    workItemId: requiredText(dto.work_item_id, path, dto),
    category: sourceCategory(dto.category, path, dto),
    title: requiredText(dto.title, path, dto),
    description: typeof dto.description === 'string' ? dto.description : '',
    sourceUrl: typeof dto.source_url === 'string' && dto.source_url.trim() ? dto.source_url : undefined,
    sourceUpdatedAt:
      typeof dto.source_updated_at === 'string' && dto.source_updated_at.trim() ? dto.source_updated_at : undefined,
    metadata: sourceMetadata(dto.metadata, path, dto),
  };
}

function mapAutoImportRule(dto: TodoAutoImportRuleDto, path: string): TodoAutoImportRule {
  const spaceId = Number(dto.space_id);
  if (!Number.isInteger(spaceId) || spaceId <= 0) {
    throw invalidResponse(path, 'Dima 自动导入规则响应无效', dto);
  }
  if (!Array.isArray(dto.source_container_ids) || dto.source_container_ids.length === 0) {
    throw invalidResponse(path, 'Dima 自动导入规则响应无效', dto);
  }
  const sourceContainerIds = dto.source_container_ids.map((item) => requiredText(item, path, dto));
  if (dto.status !== 'enabled' && dto.status !== 'disabled') {
    throw invalidResponse(path, 'Dima 自动导入规则响应无效', dto);
  }
  const scheduleType = dto.schedule_type;
  if (scheduleType !== 'interval' && scheduleType !== 'cron') {
    throw invalidResponse(path, 'Dima 自动导入规则响应无效', dto);
  }
  return {
    ruleId: requiredText(dto.rule_id, path, dto),
    spaceId,
    name: requiredText(dto.name, path, dto),
    sourceContainerIds,
    filterText: requiredText(dto.filter_text, path, dto),
    botId: requiredText(dto.bot_id, path, dto),
    schedulerBotId:
      typeof dto.scheduler_bot_id === 'string' && dto.scheduler_bot_id.trim() ? dto.scheduler_bot_id : undefined,
    triggerIntervalSeconds: positiveInteger(dto.trigger_interval_seconds, path, dto),
    scheduleType,
    cronExpression: requiredText(dto.cron_expression, path, dto),
    timeoutSecs: positiveInteger(dto.timeout_secs, path, dto),
    status: dto.status,
    createdBy: requiredText(dto.created_by, path, dto),
    cursorUpdatedAt:
      typeof dto.cursor_updated_at === 'string' && dto.cursor_updated_at.trim() ? dto.cursor_updated_at : undefined,
    createdAt: requiredText(dto.created_at, path, dto),
    updatedAt: requiredText(dto.updated_at, path, dto),
  };
}

export async function loadTodoSourceProjects(): Promise<TodoSourceProject[]> {
  const path = TODO_ENDPOINTS.dimaProjects;
  return unwrap(await listTodoSourceProjects(), path).map((item) => mapSourceProject(item, path));
}

export async function loadTodoSourceWorkItems(
  projectId: string,
  options: { spaceId: number; query?: string },
): Promise<TodoSourceWorkItem[]> {
  const path = TODO_ENDPOINTS.dimaWorkItems(projectId);
  return unwrap(await listTodoSourceWorkItems(projectId, options), path).map((item) => mapSourceWorkItem(item, path));
}

export async function loadTodoSourceDraft(projectId: string, workItemId: string): Promise<TodoSourceDraft> {
  const path = TODO_ENDPOINTS.dimaWorkItem(projectId, workItemId);
  return mapSourceDraft(unwrap(await getTodoSourceDraft(projectId, workItemId), path), path);
}

const AUTO_IMPORT_RULES_PATH = TODO_ENDPOINTS.dimaAutoImportRules;

export async function createTodoAutoImportRule(input: CreateTodoAutoImportRuleInput): Promise<TodoAutoImportRule> {
  return mapAutoImportRule(
    unwrap(await createTodoAutoImportRuleRequest(input), AUTO_IMPORT_RULES_PATH),
    AUTO_IMPORT_RULES_PATH,
  );
}

export async function loadTodoAutoImportRules(spaceId: number): Promise<TodoAutoImportRule[]> {
  return unwrap(await listTodoAutoImportRules(spaceId), AUTO_IMPORT_RULES_PATH).map((item) =>
    mapAutoImportRule(item, AUTO_IMPORT_RULES_PATH),
  );
}

export async function updateTodoAutoImportRule(
  ruleId: string,
  input: UpdateTodoAutoImportRuleInput,
): Promise<TodoAutoImportRule> {
  const path = `${AUTO_IMPORT_RULES_PATH}/${encodeURIComponent(ruleId)}`;
  return mapAutoImportRule(unwrap(await updateTodoAutoImportRuleRequest(ruleId, input), path), path);
}
