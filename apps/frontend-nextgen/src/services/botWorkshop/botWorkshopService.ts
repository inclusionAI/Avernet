import { getCapabilities } from '@/capabilities';
import type { LocalBotAuthorizationRequest } from '@/domain/botWorkshop';
import { restartPublishStageOf } from '@/domain/botWorkshop';
import {
  copyBot,
  createBot,
  deleteBot,
  deleteLocalBot,
  deleteServiceDraft,
  getBot,
  listBotInventory,
  pollBotAuthStatus,
  refetchBotEngine,
  restartBot,
  restartBotEngine,
  restartLocalBot,
  retryCopyBot as retryCopyBotApi,
  updateBot,
  upgradeBotToService,
} from '@/services/backendApi/bots/botController';
import type { BotCopyRetryResult } from '@/services/backendApi/bots/botController';
import { BackendRequestError } from '@/services/backendApi/httpClient';
import type { BackendUnknownRecord } from '@/services/backendApi/types';
import { isSameHumanIdentity } from '@/domain/userIdentity';
import { BOT_NAME_MAX_LEN } from '@/utils/botName';
import { runAfterCreateActions } from './agentCodingAfterCreateService';
import { agentCodingTemplateService, type AgentCodingTemplate } from './agentCodingTemplateService';
import { botAvatarService } from './botAvatarService';
import { personalCreateSpace, toBotCreateRequest, validateBotCreate } from './botCreatePolicy';
import { botEditorService } from './botEditorService';
import { mapBotDto, mapBotList } from './botMapper';
import type { BotRestartResponse } from './botRestartTracking';
import { localBotService } from './localBotService';
import type {
  AvernetBotCreateRequest,
  BotCopyInput,
  BotCopyResult,
  BotCreateAuthorizationPollResult,
  BotCreateInput,
  BotCreateResult,
  BotCreateSpace,
  BotDomain,
  BotListQuery,
  BotListResult,
} from './types';

export interface BotWorkshopServiceOverview {
  module: string;
  description: string;
}

type AfterCreateFailure = { key: string; retryable: boolean; message: string };

async function persistCreatedAvatar(
  bot: BotDomain,
  avatarUrl?: string,
): Promise<{ bot: BotDomain; failure?: AfterCreateFailure }> {
  if (!avatarUrl) return { bot };
  try {
    const savedUrl = await botAvatarService.save(bot.id, avatarUrl);
    return { bot: { ...bot, avatarUrl: savedUrl } };
  } catch (error) {
    return {
      bot,
      failure: {
        key: 'avatar',
        retryable: true,
        message: error instanceof Error ? error.message : '头像保存失败',
      },
    };
  }
}

export const botWorkshopService = {
  getOverview(): BotWorkshopServiceOverview {
    return { module: 'botWorkshop', description: 'Bot 管理通过领域 Service 统一承载列表查询、映射和能力隔离。' };
  },
  async list(query: BotListQuery = {}): Promise<BotListResult> {
    const response = await listBotInventory(
      {
        keyword: query.keyword || undefined,
        engine: query.engine || undefined,
        deploy_mode: query.deployment,
        is_service: query.serviceMode === undefined ? undefined : query.serviceMode === 'service',
        page: query.page ?? 1,
        page_size: query.pageSize ?? 20,
      },
      query.spaceId || undefined,
    );
    const result = mapBotList(response.data, query.currentUserId);
    const visible = result.items.filter((item) => item.runtime.visibleInOpenCore);
    const pageNumber = query.page ?? result.page;
    const pageSize = query.pageSize ?? result.pageSize;
    return {
      ...result,
      items: visible,
      total: result.total,
      page: pageNumber,
      pageSize,
      hasMore: result.hasMore,
    };
  },
  async detail(id: string, ownerId?: string, currentUserId?: string): Promise<BotDomain | undefined> {
    const response = await getBot(id, ownerId);
    const dto = response.data;
    if (!dto) return undefined;
    const result = mapBotDto(dto as BackendUnknownRecord, id);
    if (!result.item.runtime.visibleInOpenCore) return undefined;
    if (
      result.item.avatarUrl ||
      !currentUserId ||
      !isSameHumanIdentity(result.item.ownerId, currentUserId, 'human')
    )
      return result.item;
    // 详情接口尚未稳定回传 avatar_url；复用头像资源接口，保证编辑页与列表展示同一份 Bot 头像。
    try {
      const avatarUrl = await botAvatarService.get(id);
      return avatarUrl.trim() ? { ...result.item, avatarUrl } : result.item;
    } catch {
      // 头像接口不可用不应阻塞编辑页加载，交由 BotAvatar 使用既有兜底样式。
      return result.item;
    }
  },
  getCreateSpaces(
    scenario: BotCreateInput['scenario'],
    currentSpaceId?: string,
    localUserId?: string,
    currentSpace?: BotCreateSpace,
  ): BotCreateSpace[] {
    const personal = personalCreateSpace(localUserId);
    if (scenario === 'local') return [personal];
    if (currentSpace) return [currentSpace];
    const spaces = personal.canCreate ? [personal] : [];
    if (currentSpaceId && currentSpaceId !== personal.id) {
      spaces.push({ id: currentSpaceId, name: '当前空间', ownership: 'team', canCreate: true });
    }
    return spaces;
  },
  validateCreate: validateBotCreate,
  toCreateRequest: toBotCreateRequest,
  async listAgentCodingTemplates() {
    return agentCodingTemplateService.list();
  },
  async create(input: BotCreateInput): Promise<BotCreateResult> {
    validateBotCreate(input);
    const normalized: BotCreateInput =
      input.scenario === 'local'
        ? { ...input, spaceId: personalCreateSpace().id, ownership: 'personal', serviceMode: 'non-service' }
        : input;
    const request = normalized.scenario === 'cloud' ? toBotCreateRequest(normalized) : undefined;
    if (normalized.scenario === 'local') {
      const localResult = await localBotService.create(normalized);
      if (localResult.type === 'authorization_required') {
        return normalized.avatarUrl ? { ...localResult, avatarUrl: normalized.avatarUrl } : localResult;
      }
      const avatar = await persistCreatedAvatar(localResult.bot, normalized.avatarUrl);
      const failures = [
        ...(localResult.type === 'created_with_pending_after_create' ? localResult.afterCreateFailures : []),
        ...(avatar.failure ? [avatar.failure] : []),
      ];
      return failures.length
        ? { type: 'created_with_pending_after_create', bot: avatar.bot, afterCreateFailures: failures }
        : { type: 'created', bot: avatar.bot };
    }
    const response = await createBot(request as unknown as BackendUnknownRecord);
    const dto = response.data;
    if (!dto) throw new Error('创建接口未返回 Bot 数据');
    if ('iframe_url' in dto || 'redirect_url' in dto) {
      const botId = typeof dto.bot_id === 'string' ? dto.bot_id : '';
      const iframeUrl = typeof dto.iframe_url === 'string' ? dto.iframe_url : '';
      const redirectUrl = typeof dto.redirect_url === 'string' ? dto.redirect_url : '';
      if (!botId || (!iframeUrl && !redirectUrl)) throw new Error('授权信息不完整，请稍后重试创建');
      return {
        type: 'authorization_required',
        botId,
        iframeUrl,
        redirectUrl,
        request: request!,
        agentCoding: normalized.agentCoding,
        ...(normalized.avatarUrl ? { avatarUrl: normalized.avatarUrl } : {}),
      };
    }
    let bot = mapBotDto(dto).item;
    const afterCreateFailures: AfterCreateFailure[] = [];
    if (normalized.agentCoding?.template) {
      const failures = await runAfterCreateActions({
        botId: bot.id,
        ownerId: bot.ownerId,
        template: normalized.agentCoding.template as AgentCodingTemplate,
        values: normalized.agentCoding.values,
      });
      afterCreateFailures.push(
        ...failures.map((failure) => ({
          key: failure.action.key,
          retryable: failure.action.retryable,
          message: failure.error.message,
        })),
      );
    }
    const avatar = await persistCreatedAvatar(bot, normalized.avatarUrl);
    bot = avatar.bot;
    if (avatar.failure) afterCreateFailures.push(avatar.failure);
    if (afterCreateFailures.length > 0) return { type: 'created_with_pending_after_create', bot, afterCreateFailures };
    return { type: 'created', bot };
  },
  async pollCreateAuthorization(
    botId: string,
    request: AvernetBotCreateRequest | LocalBotAuthorizationRequest,
    agentCoding?: BotCreateInput['agentCoding'],
    avatarUrl?: string,
  ): Promise<BotCreateAuthorizationPollResult> {
    let response;
    try {
      if ('machine_id' in request) {
        const result = await localBotService.poll(botId, request);
        if (result.status !== 'ISSUED' || !result.bot) return result;
        const avatar = await persistCreatedAvatar(result.bot, avatarUrl);
        return {
          ...result,
          bot: avatar.bot,
          afterCreateFailures: avatar.failure ? [avatar.failure] : undefined,
        };
      }
      response = await pollBotAuthStatus(botId, request as unknown as BackendUnknownRecord);
    } catch (error) {
      if (error instanceof BackendRequestError && error.data && typeof error.data === 'object') {
        const data = 'data' in error.data ? error.data.data : undefined;
        if (data && typeof data === 'object' && 'status' in data && typeof data.status === 'string') {
          return {
            status: data.status,
            message: 'message' in data && typeof data.message === 'string' ? data.message : error.message,
          };
        }
      }
      throw error;
    }
    const dto = response.data;
    if (!dto?.status) throw new Error('授权状态接口未返回有效状态');
    let bot = dto.bot ? mapBotDto(dto.bot, botId).item : undefined;
    if (dto.status === 'ISSUED' && bot) {
      const failures: AfterCreateFailure[] = [];
      if (agentCoding?.template) {
        const actionFailures = await runAfterCreateActions({
          botId: bot.id,
          ownerId: bot.ownerId,
          template: agentCoding.template as AgentCodingTemplate,
          values: agentCoding.values,
        });
        failures.push(
          ...actionFailures.map((failure) => ({
            key: failure.action.key,
            retryable: failure.action.retryable,
            message: failure.error.message,
          })),
        );
      }
      const avatar = await persistCreatedAvatar(bot, avatarUrl);
      bot = avatar.bot;
      if (avatar.failure) failures.push(avatar.failure);
      return {
        status: dto.status,
        message: dto.message,
        bot,
        afterCreateFailures: failures.length ? failures : undefined,
      };
    }
    return { status: dto.status, message: dto.message, bot };
  },
  /**
   * 复制 Bot:名称/描述由用户编辑,其余字段(引擎/空间/服务模式/头像)从源 Bot 只读透传;
   * 后端 `BotCopyResponse` 按 `type` 判别:
   * - `success` —— 复制已提交,dst bot 由 create_job 异步创建;响应只回 bot_id,FE 刷
   *   列表即可见并跟随 copy_state。avatar 在此刻 best-effort 持久化(以 bot_id 为键,
   *   与 create 同款 botAvatarService.save),失败降级为默认头像,不阻断复制。
   * - `auth_required` —— 内网 AgentPass 授权闸 pending,回 iframe/redirect。**与创建
   *   同款处理**:携带 `request` 交由 `useBotCreateAuthorization` 轮询 dst bot 的
   *   auth-status,ISSUED 后收敛(dst bot 已注册,auth-status 端点对 copy dst 同样适用)。
   * 源 Bot 的协作者/外部渠道/工具授权/密钥不继承。
   */
  async copyBot(input: BotCopyInput): Promise<BotCopyResult> {
    const name = input.name.trim();
    if (!name) throw new Error('请输入 Bot 名称');
    if (name.includes('@')) throw new Error('Bot 名称不能包含 @');
    if (name.length > BOT_NAME_MAX_LEN) throw new Error(`Bot 名称不能超过 ${BOT_NAME_MAX_LEN} 个字符`);
    const description = input.description.trim();
    // 后端 extra="forbid":excludes 必须进 request_detail,avatar_url 不进 body。
    const request_detail = input.excludes.length ? { excludes: input.excludes } : undefined;
    const response = await copyBot({
      source_bot_id: input.sourceBotId,
      source_owner_id: input.sourceOwnerId ?? '',
      bot_name: name,
      bot_desc: description,
      ...(request_detail ? { request_detail } : {}),
    });
    const dto = response.data;
    if (!dto || !dto.type || !dto.bot_id || !dto.operation_id) {
      throw new Error('复制接口返回结构异常');
    }
    if (dto.type === 'auth_required') {
      const iframeUrl = dto.iframe_url ?? '';
      const redirectUrl = dto.redirect_url ?? '';
      if (!iframeUrl && !redirectUrl) throw new Error('授权信息不完整,请稍后重试复制');
      // request 用于复用 useBotCreateAuthorization 轮询 auth-status —— 与创建 iframe
      // url 的处理完全一致;不携带 agentCoding(复制不继承源 Bot 的工具/模板配置)。
      return {
        type: 'authorization_required',
        botId: dto.bot_id,
        iframeUrl,
        redirectUrl,
        request: {
          bot_name: name,
          bot_desc: description,
          engine: input.engine ?? 'openclaw',
          cluster_name: 'ACRA',
          bot_type: input.serviceMode === 'service' ? 'service' : 'personal',
        },
        ...(input.avatarUrl ? { avatarUrl: input.avatarUrl } : {}),
      };
    }
    // The destination is created asynchronously; the caller saves its avatar
    // after the destination becomes readable.
    return { type: 'issued', botId: dto.bot_id, operationId: dto.operation_id };
  },
  /**
   * 重试复制(dst bot_id):后端 cas_retry 60s 节流,CONVERGED 直接返回 terminal 拒绝。
   * 调方按 result 决定 toast 文案;re_enqueued 后通常触发列表刷新跟随 copy_state。
   */
  async retryCopyBot(botId: string): Promise<{ operationId: string; result: BotCopyRetryResult }> {
    const response = await retryCopyBotApi(botId);
    const dto = response.data;
    if (!dto || !dto.operation_id || !dto.result) {
      throw new Error('重试接口返回结构异常');
    }
    return { operationId: dto.operation_id, result: dto.result };
  },
  async update(id: string, values: { name?: string; description?: string }) {
    const response = await updateBot(id, { bot_name: values.name, bot_desc: values.description });
    if (!response.data) throw new Error('更新接口未返回 Bot 数据');
    return mapBotDto(response.data).item;
  },
  async remove(bot: BotDomain) {
    if (bot.deployment === 'local') await deleteLocalBot(bot.id);
    else if (bot.serviceMode === 'service') await deleteServiceDraft(bot.id);
    else await deleteBot(bot.id);
  },
  async restart(bot: BotDomain, userId?: string): Promise<BotRestartResponse | undefined> {
    if (bot.deployment === 'local') {
      await restartLocalBot(bot.id);
      return undefined;
    }
    // AgentCoding 的 Bot 管理页重启等价于用户确认后执行模板重载。沿用 open-claw
    // 的既有 wire 契约传字符串 'true'；其他引擎保持无 body 重启，不受影响。
    let target: Parameters<typeof restartBot>[1];
    if (bot.runtime.isAgentCodingBot) {
      const prepared =
        (await getCapabilities().prepareCodingBotRestart?.({ botId: bot.id, ownerId: bot.ownerId, userId })) ?? {};
      const extraConfigs = { ...prepared, confirmed_template_update: 'true' };
      // OpenAPI restart has no request-body contract and silently drops
      // `extra_configs`; a Configured snapshot needs the legacy management route.
      if (prepared.template_config) {
        const submit = getCapabilities().submitCodingBotRestart;
        if (!submit) throw new Error('当前部署不支持 Coding Bot 模板重启');
        const response = await submit({ botId: bot.id, ownerId: bot.ownerId, userId, extraConfigs });
        return (response.data ?? undefined) as unknown as BotRestartResponse | undefined;
      }
      target = { userId: userId ?? '', ownerId: bot.ownerId, extraConfigs };
    }
    const response = await restartBot(bot.id, target);
    // restart 接口返回已落库的 Bot 记录：同步引擎（openclaw）此时已是 PENDING，
    // coding 引擎携带 ext.aicoding.restart journal，由前端据此启动重启追踪。
    return (response.data ?? undefined) as unknown as BotRestartResponse | undefined;
  },
  async restartEngine(id: string) {
    await restartBotEngine(id);
  },
  async refetchEngine(id: string) {
    await refetchBotEngine(id);
  },
  /**
   * 重启发布的服务 runtime（`POST /bots/{id}/lifecycle/restart`，复用 botEditorService 既有封装）。
   * 动作名即路由键：`restart_publish` 只在服务预发/上线卡由后端授权，stage 推导收敛在
   * `restartPublishStageOf`（domain 单一事实源，确认弹窗文案同源消费）。
   */
  async restartPublish(bot: BotDomain) {
    const stage = restartPublishStageOf(bot.lifecycle);
    if (!stage) throw new Error('当前发布状态不支持重启发布');
    await botEditorService.restartLifecycle(bot.id, stage, bot.ownerId);
  },
  async enableService(id: string) {
    await upgradeBotToService(id);
  },
};
