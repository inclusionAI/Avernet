import { backendRequest } from '../httpClient';
import type { BotRuntimeStage, ResourceRuntimeScope } from '@/domain/botWorkshop';
import type { BackendApiEnvelope, BackendApiPage, BackendUnknownRecord } from '../types';
import { userScopedParams } from './botController';
import type { ChannelDto } from './botEditorChannelDtos';

export interface SkillDto extends BackendUnknownRecord {
  skill_id: string;
  name: string;
  description?: string;
  active: boolean;
  version?: string;
}
export interface CatalogSkillDto extends BackendUnknownRecord {
  id?: string | number;
  skill_id?: string;
  name: string;
  description?: string;
  version?: string;
  latest_published_version?: string;
}
export interface SpaceSkillDto extends BackendUnknownRecord {
  skill_id: string;
  name: string;
  description?: string;
  status?: string;
  latest_published_version?: { version?: number; name?: string };
}
export interface SkillCenterSkillDto extends BackendUnknownRecord {
  skillCode?: string;
  skillName?: string;
  description?: string;
  latestVersionNumber?: string | number;
  homepageUrl?: string;
  /** 官方标记（additive，卡片徽标用；SkillCenter 接口已回传） */
  isOfficial?: boolean | null;
  /** 推荐标记（additive，卡片徽标用；SkillCenter 接口已回传） */
  isRecommended?: boolean | null;
  /** 标签字符串数组（SkillCenter tagList；缺省空数组） */
  tagList?: string[];
  /** 市场展示图标 URL（additive，卡片图标用；SkillCenter 接口已回传） */
  iconUrl?: string | null;
}
export interface SkillCenterReferenceDto extends BackendUnknownRecord {
  reference_id: string;
  status:
    | 'QUEUED'
    | 'RESOLVING_VERSION'
    | 'MATERIALIZING'
    | 'ADDING_TO_SKILL_SET'
    | 'PROJECTING_RUNTIME'
    | 'COMPLETED'
    | 'FAILED';
  error_message?: string | null;
}
export interface ResourceDto extends BackendUnknownRecord {
  path: string;
  absolute_path?: string | null;
  name: string;
  type: 'file' | 'folder';
  size?: number | null;
}
export interface ResourceSearchResultDto extends BackendUnknownRecord {
  items: ResourceDto[];
  truncated: boolean;
}
export interface RoutineDto extends BackendUnknownRecord {
  routine_id: string;
  bot_id: string;
  name: string;
  trigger: { type: 'schedule'; cron: string };
  command: string;
  enabled: boolean;
  timezone?: string;
  model?: string | null;
  timeout_secs?: number | null;
  gmt_modified?: string;
  next_run_at?: string;
}
export interface RoutineWrite {
  name: string;
  trigger: { type: 'schedule'; cron: string };
  command: string;
  enabled: boolean;
  timezone?: string;
  model?: string;
  timeout_secs: number;
}
export interface BotEditorModelDto extends BackendUnknownRecord {
  upstream_provider_id?: string;
  upstream_provider_name?: string;
  model_provider?: string;
  runtime?: string;
  engine?: string[];
  model_id: string;
  name: string;
  provider: string;
}
export interface EngineStatusDto extends BackendUnknownRecord {
  engine: string;
  active_connections: number;
  running: boolean;
}
export interface ApprovalConfigDto extends BackendUnknownRecord {
  should_approval: boolean;
}
export interface BotMcpDto extends BackendUnknownRecord {
  server_code: string;
  active: boolean;
}
export interface SkillSetDto extends BackendUnknownRecord {
  id: string;
  name: string;
  description?: string;
  is_default: boolean;
  is_active: boolean;
}
export interface SkillSetResourceDto extends SkillSetDto {
  mcps: Array<{ server_code: string; name?: string; description?: string }>;
  clis: Array<{
    cli_code?: string;
    cli_name?: string;
    cli_desc?: string;
    resource_code?: string;
    command?: string | null;
    code?: string;
    name?: string;
    description?: string;
  }>;
}
export interface McpServerDto extends BackendUnknownRecord {
  server_code: string;
  name: string;
  description?: string;
  /** 市场展示图标 URL（additive，卡片图标用） */
  icon?: string | null;
  /** 标签字符串数组（additive，卡片 chips 用） */
  tags?: string[];
}
export interface McpPermissionDto extends BackendUnknownRecord {
  has_access: boolean;
  access_level?: string | null;
  tool_permissions: Record<string, unknown>;
}
export interface RenderScreenDto extends BackendUnknownRecord {
  id: number;
  name: string;
  cdn_url: string;
  creator_id: string;
  created_at?: string;
  updated_at?: string;
}
/** 部署失败的单设备明细（backend `/lifecycle` deployment.failure.devices；2026-12-15
 *  「查看发布单」弹窗的失败实例列表逐台渲染 code+message 取自这里）。 */
export interface ServiceDeploymentFailureDeviceDto extends BackendUnknownRecord {
  instance_id?: string | null;
  code?: string | null;
  message?: string | null;
  execution?: string | null;
  exit_code?: number | null;
}
export interface ServiceDeploymentFailureDto extends BackendUnknownRecord {
  code?: string | null;
  message?: string | null;
  step?: string | null;
  action?: string | null;
  stage?: string | null;
  occurred_at?: string | null;
  failed_count?: number | null;
  devices?: ServiceDeploymentFailureDeviceDto[] | null;
}
export interface ServiceDeploymentDto extends BackendUnknownRecord {
  action: string;
  target: string;
  status: string;
  error_message?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  failure?: ServiceDeploymentFailureDto | null;
}
export interface ServicePublicationDto extends BackendUnknownRecord {
  publication_id: number;
  card_id: string;
  version: number;
  status: string;
  internal_status: string;
  live_version?: number;
  available_actions: string[];
  deployment?: ServiceDeploymentDto;
  approval?: BackendUnknownRecord;
  created_at: string;
  updated_at: string;
}
/** 发布失败设备级重试受理响应（backend service_publications 契约，interaction.md §3；
 *  409 时同一形状经 BackendRequestError.data 的信封 data 透出）。 */
export interface DeviceRetryFailedResultDto extends BackendUnknownRecord {
  publication_id: number;
  baas_publish_id?: number | string | null;
  publish_id?: number | string | null;
  requested?: number;
  accepted_count: number;
  skipped_count: number;
  max_manual_retries?: number;
  coordination_status?: string;
  accepted?: DeviceRetryAcceptedDto[];
  skipped?: DeviceRetrySkippedDto[];
}
export interface DeviceRetryAcceptedDto extends BackendUnknownRecord {
  record_id?: number;
  device_uuid?: string;
  /** 受理后的累计手动重试次数（每设备预算上限的计数口径，非本次增量） */
  publish_manual_retry_count?: number;
}
export interface DeviceRetrySkippedDto extends BackendUnknownRecord {
  record_id?: number;
  device_uuid?: string;
  error_code?: string;
  message?: string;
}
export interface EditLockDto extends BackendUnknownRecord {
  locked: boolean;
  acquired?: boolean | null;
  holder_user_id?: string | null;
  holder_name?: string | null;
  locked_at?: string | null;
  acquired_at?: string | null;
  created_at?: string | null;
  has_collaborators: boolean;
  is_owner_holder: boolean;
  need_lock: boolean;
  can_edit?: boolean;
}
export interface RoutineRunDto extends BackendUnknownRecord {
  run_id: string;
  routine_id: string;
  status: string;
  started_at?: string;
  finished_at?: string;
}
export interface IdentityFileInfoDto {
  type: string;
  exists: boolean;
  file_path: string;
}
export interface IdentityFileDto {
  type: string;
  bot_id: string;
  content: string;
  file_path: string;
}
const path = (botId: string, group: string) => `/openapi/v1/bots/${botId}/${group}`;
/**
 * 会话侧只读资源目录的运行环境寻址（openspec add-chat-drawer-bot-resource-tab）：
 * workshop 编辑面不传时条件展开不落键，请求形态与既有逐字节一致。
 * 类型本体在 @/domain/botWorkshop（分层：Controller/Service/Hook 均自 Domain 取型）。
 */
const resourceScopeParams = (scope?: ResourceRuntimeScope): BackendUnknownRecord =>
  scope?.stage || scope?.deviceUuid
    ? {
        ...(scope.stage ? { stage: scope.stage } : {}),
        ...(scope.deviceUuid ? { device_uuid: scope.deviceUuid } : {}),
      }
    : {};
/** 锁操作专属请求选项：锁失败由 useBotWorkshopLocks 的 loading→error toast 单独呈现，抑制全局默认错误投递。 */
export interface EditLockRequestOptions {
  suppressErrorNotification?: boolean;
}
const request = <T>(
  url: string,
  method = 'GET',
  params: BackendUnknownRecord = {},
  data?: unknown,
  requestOptions?: EditLockRequestOptions,
) =>
  backendRequest<BackendApiEnvelope<T>>(url, {
    method,
    params: userScopedParams(params),
    data,
    ...requestOptions,
  });

export const botEditorController = {
  listSkills: (
    botId: string,
    options: { source?: 'LOCAL'; owner_id?: string; user_id?: string; page?: number; page_size?: number } = {},
  ) => request<BackendApiPage<SkillDto>>(path(botId, 'skills'), 'GET', { page: 1, page_size: 100, ...options }),
  setSkillActive: (botId: string, skillId: string, active: boolean, ownerId?: string) =>
    request(path(botId, `skills/${skillId}/${active ? 'activate' : 'deactivate'}`), 'POST', { owner_id: ownerId }),
  deleteSkill: (botId: string, skillId: string, ownerId?: string) =>
    request(path(botId, `skills/${skillId}`), 'DELETE', { owner_id: ownerId }),
  uploadSkill: (botId: string, packageBody: ArrayBuffer, ownerId?: string) =>
    backendRequest<BackendApiEnvelope<{ skill: SkillDto; operation: string }>>(path(botId, 'skills'), {
      method: 'POST',
      params: userScopedParams({ owner_id: ownerId }),
      rawBody: packageBody,
      headers: { 'Content-Type': 'application/zip' },
    }),
  uploadSkillFolder: (botId: string, files: File[], ownerId?: string) => {
    const body = new FormData();
    const paths = files.map((file) => (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name);
    files.forEach((file) => body.append('files', file, file.name));
    body.append('file_paths', JSON.stringify(paths));
    return backendRequest<BackendApiEnvelope<{ skill: SkillDto; operation: string }>>(
      path(botId, 'skills/upload-folder'),
      { method: 'POST', params: userScopedParams({ owner_id: ownerId }), rawBody: body },
    );
  },
  listBotMcps: (botId: string, ownerId?: string) =>
    request<BotMcpDto[]>(path(botId, 'mcps'), 'GET', { owner_id: ownerId }),
  listMcpServers: () =>
    request<BackendApiPage<McpServerDto>>('/openapi/v1/bots/mcp/servers', 'GET', { page: 1, page_size: 100 }),
  // 请求体 key 须与后端 McpMarketSearchRequest 严格一致（page_num/page_size，_STRICT 模型
  // 多余字段直接 422）；这里收外层 page/pageSize 口径并归一，不把多余 key 透传进 body。
  searchMarketMcpServers: (params: { keyword?: string; tenants?: string[]; page?: number; pageSize?: number } = {}) => {
    const { page, pageSize, ...rest } = params;
    return request<BackendApiPage<McpServerDto>>('/openapi/v1/bots/market/mcp-servers', 'POST', {}, {
      page_num: page ?? 1,
      page_size: pageSize ?? 20,
      ...rest,
    });
  },
  getMcpPermission: (serverCode: string) =>
    request<McpPermissionDto>(`/openapi/v1/bots/mcp/servers/${encodeURIComponent(serverCode)}/permissions`),
  listRepositorySkills: () =>
    request<BackendApiPage<CatalogSkillDto>>('/openapi/v1/bots/skills/repository', 'GET', {
      page: 1,
      page_size: 100,
      sort: 'latest',
    }),
  listSkillCenterSkills: (keyword = '', pageNum = 1, pageSize = 20) =>
    request<BackendApiPage<SkillCenterSkillDto>>(
      '/openapi/v1/bots/market/skill-center/skills',
      'POST',
      {},
      {
        keyword,
        pageNum,
        pageSize,
        sortBy: 'latest',
        tagList: [],
        creatorName: null,
        creatorWorkNo: null,
        belongTo: null,
        isOfficial: null,
        isRecommended: null,
      },
    ),
  listConsumableSpaceSkills: (spaceId: string, page = 1, pageSize = 100) =>
    request<BackendApiPage<SpaceSkillDto>>(
      `/openapi/v1/bots/spaces/${encodeURIComponent(spaceId)}/skills/consumable`,
      'GET',
      {
        page,
        page_size: pageSize,
      },
    ),
  createSkillCenterReferences: (botId: string, setId: string, skillCodes: string[], ownerId?: string) =>
    backendRequest<BackendApiEnvelope<{ request_id: string; reference_ids: string[] }>>(
      path(botId, `skill-sets/${setId}/skill-center-references`),
      {
        method: 'POST',
        params: { ...userScopedParams(), owner_id: ownerId },
        data: { skill_codes: skillCodes },
        headers: { 'Idempotency-Key': globalThis.crypto?.randomUUID?.() ?? `${botId}-${setId}-${Date.now()}` },
      },
    ),
  listSkillCenterReferences: (botId: string, setId: string, requestId: string, ownerId?: string) =>
    request<BackendApiPage<SkillCenterReferenceDto>>(
      path(botId, `skill-sets/${setId}/skill-center-references`),
      'GET',
      { request_id: requestId, page: 1, page_size: 20, owner_id: ownerId },
    ),
  setMcpActive: (botId: string, serverCode: string, active: boolean, ownerId?: string) =>
    request<BotMcpDto>(
      path(botId, `mcps/${encodeURIComponent(serverCode)}/${active ? 'activate' : 'deactivate'}`),
      'POST',
      { owner_id: ownerId },
    ),
  listSkillSets: (botId: string) => request<SkillSetDto[]>(path(botId, 'skill-sets')),
  listSkillSetResources: (botId: string, ownerId?: string) =>
    request<SkillSetResourceDto[]>(path(botId, 'skill-sets/resources'), 'GET', { owner_id: ownerId }),
  createSkillSet: (botId: string, body: { name: string; description?: string }, ownerId?: string) =>
    backendRequest<BackendApiEnvelope<SkillSetDto>>(path(botId, 'skill-sets'), {
      method: 'POST',
      params: { ...userScopedParams(), owner_id: ownerId },
      data: body,
      headers: { 'Idempotency-Key': `${botId}-${Date.now()}-${Math.random().toString(36).slice(2)}` },
    }),
  updateSkillSet: (botId: string, setId: string, body: { name?: string; description?: string }, ownerId?: string) =>
    request<SkillSetDto>(path(botId, `skill-sets/${setId}`), 'PUT', { owner_id: ownerId }, body),
  deleteSkillSet: (botId: string, setId: string, ownerId?: string) => request(path(botId, `skill-sets/${setId}`), 'DELETE', { owner_id: ownerId }),
  setSkillSetActive: (botId: string, setId: string, active: boolean, ownerId?: string) =>
    request<SkillSetDto>(path(botId, `skill-sets/${setId}/${active ? 'activate' : 'deactivate'}`), 'POST', { owner_id: ownerId }),
  listSkillSetSkills: (botId: string, setId: string, ownerId?: string) =>
    request<Array<{ skill_id: string; name: string; description?: string }>>(
      path(botId, `skill-sets/${setId}/skills`),
      'GET',
      { owner_id: ownerId },
    ),
  setSkillSetSkill: (botId: string, setId: string, skillId: string, active: boolean, ownerId?: string) =>
    request(path(botId, `skill-sets/${setId}/skills/${skillId}`), active ? 'PUT' : 'DELETE', { owner_id: ownerId }),
  listSkillSetMcps: (botId: string, setId: string) =>
    request<Array<{ server_code: string; name: string; description?: string }>>(
      path(botId, `skill-sets/${setId}/mcps`),
    ),
  setSkillSetMcp: (botId: string, setId: string, serverCode: string, active: boolean, ownerId?: string) =>
    request(path(botId, `skill-sets/${setId}/mcps/${encodeURIComponent(serverCode)}`), active ? 'PUT' : 'DELETE', { owner_id: ownerId }),
  listResources: (botId: string, directory = '', ownerId?: string, suppressErrorNotification = false, scope?: ResourceRuntimeScope) =>
    backendRequest<BackendApiEnvelope<BackendApiPage<ResourceDto>>>(path(botId, 'resources'), {
      method: 'GET',
      params: userScopedParams({ path: directory, page: 1, page_size: 100, owner_id: ownerId, ...resourceScopeParams(scope) }),
      suppressErrorNotification,
    }),
  searchResources: (botId: string, keyword: string, ownerId?: string, scope?: ResourceRuntimeScope) =>
    request<ResourceSearchResultDto>(path(botId, 'resources/search'), 'GET', {
      keyword,
      owner_id: ownerId,
      ...resourceScopeParams(scope),
    }),
  createDirectory: (botId: string, resourcePath: string, ownerId?: string) =>
    request<ResourceDto>(path(botId, 'resources/mkdir'), 'POST', { path: resourcePath, owner_id: ownerId }),
  deleteResource: (botId: string, resourcePath: string, ownerId?: string) =>
    request(path(botId, 'resources'), 'DELETE', { path: resourcePath, owner_id: ownerId }),
  uploadResource: (botId: string, resourcePath: string, content: ArrayBuffer, overwrite = false, ownerId?: string) =>
    backendRequest<BackendApiEnvelope<ResourceDto>>(path(botId, 'resources/upload'), {
      method: 'POST',
      params: userScopedParams({ path: resourcePath, overwrite, owner_id: ownerId }),
      rawBody: content,
      headers: { 'Content-Type': 'application/octet-stream' },
    }),
  previewResource: (botId: string, resourcePath: string, ownerId?: string, scope?: ResourceRuntimeScope) =>
    request<{ path: string; content_type: string; content: string }>(path(botId, 'resources/preview'), 'GET', {
      path: resourcePath,
      owner_id: ownerId,
      ...resourceScopeParams(scope),
    }),
  downloadResource: (botId: string, resourcePath: string, ownerId?: string, scope?: ResourceRuntimeScope) =>
    backendRequest<Blob>(path(botId, 'resources/download'), {
      method: 'GET',
      params: userScopedParams({ path: resourcePath, owner_id: ownerId, ...resourceScopeParams(scope) }),
      responseType: 'blob',
    }),
  downloadResourceDirectory: (botId: string, resourcePath: string, ownerId?: string, scope?: ResourceRuntimeScope) =>
    backendRequest<Blob>(path(botId, 'resources/download-dir'), {
      method: 'GET',
      params: userScopedParams({ path: resourcePath, owner_id: ownerId, ...resourceScopeParams(scope) }),
      responseType: 'blob',
    }),
  listRoutines: (botId: string, ownerId?: string) =>
    request<BackendApiPage<RoutineDto>>(path(botId, 'routines'), 'GET', {
      page: 1,
      page_size: 100,
      owner_id: ownerId,
    }),
  listModels: (botId: string, ownerId?: string) =>
    request<BackendApiPage<BotEditorModelDto>>(path(botId, 'models'), 'GET', {
      page: 1,
      page_size: 100,
      owner_id: ownerId,
    }),
  createRoutine: (botId: string, body: RoutineWrite, ownerId?: string) =>
    request<RoutineDto>(path(botId, 'routines'), 'POST', { owner_id: ownerId }, body),
  updateRoutine: (botId: string, routineId: string, body: Partial<RoutineWrite>, ownerId?: string) =>
    request<RoutineDto>(path(botId, `routines/${routineId}`), 'PATCH', { owner_id: ownerId }, body),
  deleteRoutine: (botId: string, routineId: string, ownerId?: string) =>
    request(path(botId, `routines/${routineId}`), 'DELETE', { owner_id: ownerId }),
  runRoutine: (botId: string, routineId: string, ownerId?: string) =>
    request(path(botId, `routines/${routineId}/run`), 'POST', { owner_id: ownerId }),
  listRoutineRuns: (botId: string, routineId: string, ownerId?: string) =>
    request<BackendApiPage<RoutineRunDto>>(path(botId, `routines/${routineId}/runs`), 'GET', {
      page: 1,
      page_size: 20,
      owner_id: ownerId,
    }),
  listIdentityFiles: (botId: string, ownerId?: string, stage?: BotRuntimeStage) =>
    request<{ bot_id: string; files: IdentityFileInfoDto[] }>(path(botId, 'identity'), 'GET', {
      owner_id: ownerId,
      stage,
    }),
  getIdentityFile: (botId: string, type: string, ownerId?: string, stage?: BotRuntimeStage) =>
    request<IdentityFileDto>(path(botId, `identity/${type}`), 'GET', { owner_id: ownerId, stage }),
  updateIdentityFile: (botId: string, type: string, content: string, ownerId?: string) =>
    request(path(botId, `identity/${type}`), 'PUT', { owner_id: ownerId, stage: 'draft' }, { content }),
  listChannels: (botId: string, ownerId?: string) =>
    request<ChannelDto[] | BackendApiPage<ChannelDto>>(path(botId, 'channels'), 'GET', {
      page: 1,
      page_size: 100,
      stage: 'draft',
      owner_id: ownerId,
    }),
  createChannel: (botId: string, body: BackendUnknownRecord, ownerId?: string) =>
    request<ChannelDto>(path(botId, 'channels'), 'POST', { owner_id: ownerId }, body),
  updateChannel: (botId: string, channelId: number, body: BackendUnknownRecord, ownerId?: string) =>
    request<ChannelDto>(path(botId, `channels/${channelId}`), 'PATCH', { owner_id: ownerId }, body),
  setChannelStatus: (botId: string, channelId: number, status: 'active' | 'inactive', ownerId?: string) =>
    request<ChannelDto>(path(botId, `channels/${channelId}/status`), 'PUT', { owner_id: ownerId }, { status }),
  deleteChannel: (botId: string, channelId: number, ownerId?: string) =>
    request(path(botId, `channels/${channelId}`), 'DELETE', { owner_id: ownerId }),
  getCallerContext: (botId: string, ownerId?: string, options?: { suppressErrorNotification?: boolean }) =>
    backendRequest<BackendApiEnvelope<{
      editable: boolean;
      /**
       * 聚合 Caller 判定:任一 MCP/CLI 以 caller 身份执行即为 'caller'。
       * 编辑器「调用身份配置」与定时任务 caller_mode 由此判定;
       * 可选以兼容旧网关/mock。后端 CallerContext 必回。
       */
      bot_call_type?: 'caller' | 'owner';
      mcp_call_types: Record<string, 'caller' | 'owner'>;
      cli_call_types: Record<string, 'caller' | 'owner'>;
    }>>(path(botId, 'caller-context'), {
      method: 'GET',
      params: userScopedParams({ stage: 'draft', owner_id: ownerId }),
      // 2026-11-19 二轮勘误:本接口授权 owner/collaborator-only,「空间成员但非协作」等形态按契约
      // 正常 404(非故障),运行时判定语义的探测请求失败一律零提示(不投 httpClient 默认错误 toast)。
      suppressErrorNotification: options?.suppressErrorNotification,
    }),
  updateMcpCallType: (botId: string, serverCode: string, callType: 'caller' | 'owner', ownerId?: string) =>
    request<{ server_code: string; call_type: 'caller' | 'owner'; bot_call_type: 'caller' | 'owner' }>(
      path(botId, `mcps/${encodeURIComponent(serverCode)}/call-type`),
      'PATCH',
      { owner_id: ownerId },
      { call_type: callType },
    ),
  getEngineConfig: (botId: string, ownerId?: string) =>
    request<BackendUnknownRecord>(path(botId, 'engine/config'), 'GET', { owner_id: ownerId }),
  getEngineDefaultConfig: (botId: string, ownerId?: string) =>
    request<{ config: BackendUnknownRecord }>(path(botId, 'engine/default-config'), 'GET', { owner_id: ownerId }),
  getEngineStatus: (botId: string, ownerId?: string) =>
    request<EngineStatusDto>(path(botId, 'engine/status'), 'GET', { owner_id: ownerId }),
  updateEngineConfig: (botId: string, body: BackendUnknownRecord, ownerId?: string) =>
    request<BackendUnknownRecord>(path(botId, 'engine/config'), 'PUT', { owner_id: ownerId }, body),
  getApprovalConfig: (botId: string, ownerId?: string) =>
    request<ApprovalConfigDto>(path(botId, 'lifecycle/approval'), 'GET', { owner_id: ownerId }),
  updateApprovalConfig: (botId: string, enabled: boolean, ownerId?: string) =>
    request<ApprovalConfigDto>(
      path(botId, 'lifecycle/approval'),
      'PUT',
      { owner_id: ownerId },
      {
        should_approval: enabled,
      },
    ),
  listRenderScreens: (botId: string, ownerId?: string) =>
    request<{ total: number; items: RenderScreenDto[] }>(path(botId, 'render-screens'), 'GET', { owner_id: ownerId }),
  createRenderScreen: (botId: string, body: { name: string; cdn_url: string }, ownerId?: string) =>
    request<RenderScreenDto>(path(botId, 'render-screens'), 'POST', { owner_id: ownerId }, body),
  updateRenderScreen: (botId: string, id: number, body: { name: string; cdn_url: string }, ownerId?: string) =>
    request<RenderScreenDto>(path(botId, `render-screens/${id}`), 'PATCH', { owner_id: ownerId }, body),
  deleteRenderScreen: (botId: string, id: number, ownerId?: string) =>
    request(path(botId, `render-screens/${id}`), 'DELETE', { owner_id: ownerId }),
  getLifecycle: (botId: string, ownerId?: string, options?: { suppressErrorNotification?: boolean }) =>
    request<{ bot_id: string; items: ServicePublicationDto[] }>(
      path(botId, 'lifecycle'),
      'GET',
      { owner_id: ownerId },
      undefined,
      options,
    ),
  upgradeLifecycle: (botId: string, publicationId: number, ownerId?: string, userId?: string) =>
    request<ServicePublicationDto>(path(botId, `lifecycle/${publicationId}/upgrade`), 'POST', {
      owner_id: ownerId,
      user_id: userId,
    }),
  advanceLifecycle: (botId: string, stage: 'prestable' | 'online', ownerId?: string) =>
    request(path(botId, 'lifecycle/advance'), 'POST', { owner_id: ownerId }, { stage }),
  restartLifecycle: (botId: string, stage: 'prestable' | 'online', ownerId?: string) =>
    request(path(botId, 'lifecycle/restart'), 'POST', { owner_id: ownerId }, { stage }),
  cancelStaging: (botId: string, ownerId?: string) => request(path(botId, 'lifecycle/cancel-staging'), 'POST', { owner_id: ownerId }),
  offlineLifecycle: (botId: string, ownerId?: string) => request(path(botId, 'lifecycle/offline'), 'POST', { owner_id: ownerId }),
  retryLifecycle: (botId: string, ownerId?: string) => request(path(botId, 'lifecycle/retry'), 'POST', { owner_id: ownerId }),
  /**
   * 发布失败设备级重试（service-bot-retry-failed-devices，interaction.md §3）：精确
   * publication_id，原工作流内仅重试符合条件的失败设备。body 可省略（默认预算 3）。
   * 候选入口策略：本接口无资格契约（available_actions 不下发），409 由调用层分流
   * （BackendRequestError.data 保留受理信封）——故 suppressErrorNotification 由调用方自持。
   */
  retryFailedDevices: (
    botId: string,
    publicationId: number,
    ownerId?: string,
    maxManualRetries?: number,
  ) =>
    request<DeviceRetryFailedResultDto>(
      path(botId, `lifecycle/${publicationId}/devices/retry-failed`),
      'POST',
      { owner_id: ownerId },
      maxManualRetries === undefined ? undefined : { max_manual_retries: maxManualRetries },
      { suppressErrorNotification: true },
    ),
  /**
   * 失败版本退回草稿（frontend-interaction.md §3）：契约要求 query 显式 entity_id
   * （owner_id 为其退役别名，不再传递）；body 仅 version。错误由调用层统一呈现。
   */
  resetToDraftLifecycle: (
    botId: string,
    version: number,
    entityId: string,
    options?: EditLockRequestOptions,
  ) =>
    request<ServicePublicationDto>(
      path(botId, 'lifecycle/reset-to-draft'),
      'POST',
      { entity_id: entityId },
      { version },
      options,
    ),
  deleteLifecycleDraft: (botId: string, ownerId?: string) => request(path(botId, 'lifecycle'), 'DELETE', { owner_id: ownerId }),
  getPublishProgress: (botId: string, publicationId: number, ownerId?: string, options?: EditLockRequestOptions) =>
    request<BackendUnknownRecord>(path(botId, `lifecycle/${publicationId}/progress`), 'GET', { owner_id: ownerId }, undefined, options),
  /**
   * 成功时版本回滚资格查询(只读,ADMIN 门控):仅 SUCCESS 且六条件满足时
   * can_rollback=true,带 target_publish_id/target_version 给确认弹窗命名目标版本。
   */
  canRollbackPublication: (botId: string, publicationId: number, ownerId?: string) =>
    request<{ can_rollback: boolean; target_publish_id?: number; target_version?: number; reason?: string }>(
      path(botId, `lifecycle/${publicationId}/can-rollback`),
      'GET',
      { owner_id: ownerId },
    ),
  /** 成功时回滚到上一正式版本(ADMIN,带 EDIT_LOCK);202 接受,返回 target_publish_id 供前端切进度轮询。 */
  rollbackPublication: (botId: string, publicationId: number, ownerId?: string, options?: EditLockRequestOptions) =>
    request<{ rolled_back_publish_id: number; target_publish_id: number; target_version?: number; target_status?: string }>(
      path(botId, `lifecycle/${publicationId}/rollback`),
      'POST',
      { owner_id: ownerId },
      undefined,
      options,
    ),
  getEditLock: (botId: string, ownerId?: string, requestOptions?: EditLockRequestOptions) =>
    request<EditLockDto>(path(botId, 'edit-lock'), 'GET', { owner_id: ownerId }, undefined, requestOptions),
  /** 成功响应也可能 acquired=false；抢占必须另经用户确认。 */
  acquireEditLock: (botId: string, ownerId?: string, requestOptions?: EditLockRequestOptions) =>
    request<EditLockDto>(path(botId, 'edit-lock'), 'POST', { owner_id: ownerId }, undefined, requestOptions),
  stealEditLock: (botId: string, ownerId?: string, requestOptions?: EditLockRequestOptions) =>
    request<EditLockDto>(path(botId, 'edit-lock/steal'), 'POST', { owner_id: ownerId }, undefined, requestOptions),
  releaseEditLock: (botId: string, ownerId?: string, requestOptions?: EditLockRequestOptions) =>
    request<{ released: boolean }>(path(botId, 'edit-lock'), 'DELETE', { owner_id: ownerId }, undefined, requestOptions),
};
