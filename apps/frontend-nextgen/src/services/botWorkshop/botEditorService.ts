import type {
  BotCapabilitySet,
  BotEditorMcp,
  BotEditorResource,
  BotEditorRoutine,
  BotEditorRoutineInput,
  BotEditorSkill,
  BotEngineConfig,
  BotRenderScreenInput,
  DeviceRetryFailedResult,
  DeviceRetryOutcome,
  PublishProgress,
} from '@/domain/botEditor';
import type { ResourceRuntimeScope } from '@/domain/botWorkshop';
import {
  botEditorController,
  type DeviceRetryFailedResultDto,
  type SkillDto,
  type SpaceSkillDto,
} from '@/services/backendApi/bots/botEditorController';
import { BackendRequestError } from '@/services/backendApi/httpClient';
import { isEnvelopeFailure } from '@/services/backendApi/types';
import { clearBotCdnConfig, splitScopedBotId, storeBotCdnConfigs } from '@/services/bcs/libraryCdnInjector';
import { dataOr, mapPublication, mapResource, mapScreen, mapSkill, toRoutineWrite } from './botEditorMappers';
import { desktopCapabilityPolicy } from './desktopCapabilityPolicy';
import { isImageResourcePath } from './resourcePreview';

async function listAllConsumableSpaceSkills(spaceId: string): Promise<SpaceSkillDto[]> {
  const pageSize = 100;
  const items: SpaceSkillDto[] = [];
  for (let page = 1; ; page += 1) {
    const response = await botEditorController.listConsumableSpaceSkills(spaceId, page, pageSize);
    const pageItems = response.data?.items ?? [];
    items.push(...pageItems);
    const total = response.data?.total;
    if (!pageItems.length || pageItems.length < pageSize || (total !== undefined && items.length >= total)) break;
  }
  return items;
}

// 本地候选必须由服务端按 Bot 上传归属过滤；可达列表也包含共享安装的 Skill。
async function listAllLocalBotSkills(botId: string, ownerId?: string): Promise<SkillDto[]> {
  const pageSize = 20;
  const items: SkillDto[] = [];
  for (let page = 1; ; page += 1) {
    const response = await botEditorController.listSkills(botId, {
      source: 'LOCAL',
      owner_id: ownerId,
      page,
      page_size: pageSize,
    });
    const pageItems = response.data?.items ?? [];
    items.push(...pageItems);
    const total = response.data?.total;
    if (!pageItems.length || pageItems.length < pageSize || (total !== undefined && items.length >= total)) break;
  }
  return items;
}

const routineCreationFlights = new Map<string, ReturnType<typeof botEditorController.createRoutine>>();

/** 退回草稿错误按 HTTP 状态码收敛为一次用户可理解的提示（frontend-interaction.md §6）。 */
function mapResetToDraftError(cause: unknown): Error {
  if (cause instanceof BackendRequestError && typeof cause.status === 'number') {
    switch (cause.status) {
      case 403:
        return new Error('当前身份无操作权限，请刷新后确认登录态与协作权限。');
      case 404:
        return new Error('未找到该版本或无操作权限，请刷新后重试。');
      case 409: {
        // 版本最新性守卫 409 携带具体版本号（「已有更新的版本 vN，不能退回草
        // 稿」），优先透传服务端信封 message；CAS 冲突等其余 409 落回通用文
        // 案（OpenSpec add-reset-draft-newer-version-guard，design D4）。
        const envelope = cause.data as { message?: unknown } | undefined;
        if (typeof envelope?.message === 'string' && envelope.message.trim()) {
          return new Error(envelope.message);
        }
        return new Error('发布状态已更新，请刷新后操作。');
      }
      case 422:
        return new Error('退回请求参数异常，请刷新后重试。');
      case 423:
        return new Error('缺少编辑锁或锁已换持有人，请获取编辑锁后重试。');
    }
  }
  return cause instanceof Error ? cause : new Error('退回草稿失败，请稍后重试');
}

export const botEditorService = {
  async getCallerContext(botId: string, ownerId?: string, options?: { suppressErrorNotification?: boolean }) {
    // options 缺省时按原形态(两参)透传,编辑器等既有调用方零扰动。
    const response = await (options
      ? botEditorController.getCallerContext(botId, ownerId, options)
      : botEditorController.getCallerContext(botId, ownerId));
    return {
      editable: response.data?.editable ?? false,
      // 聚合 Caller 判定透传(openspec add-session-files-caller-runtime-target D6);缺省 undefined=非 caller
      botCallType: response.data?.bot_call_type,
      mcpCallTypes: response.data?.mcp_call_types ?? {},
      cliCallTypes: response.data?.cli_call_types ?? {},
    };
  },
  async updateMcpCallType(botId: string, serverCode: string, callType: 'caller' | 'owner', ownerId?: string) {
    const response = await botEditorController.updateMcpCallType(botId, serverCode, callType, ownerId);
    if (!response.data) throw new Error('修改调用身份后未返回结果');
    return response.data.call_type;
  },
  async registerRenderScreenLibraries(botId: string, ownerId?: string) {
    if (!botId) return 0;
    // botId 可能是复合 `botId:ownerId` 形态；ownerId 显式入参优先，复合后缀兜底。
    const scoped = splitScopedBotId(botId);
    const resolvedOwnerId = ownerId ?? scoped.ownerId;
    try {
      const response = await botEditorController.listRenderScreens(scoped.botId, resolvedOwnerId);
      const screens = response.data?.items ?? [];
      storeBotCdnConfigs(scoped.botId, resolvedOwnerId, screens);
      return screens.length;
    } catch {
      clearBotCdnConfig(scoped.botId, resolvedOwnerId);
      return 0;
    }
  },
  async load(botId: string, ownerId?: string, deployment = 'cloud', engine = '', skipResources = false) {
    const policy = desktopCapabilityPolicy(deployment, engine);
    const [skills, skillSetResources, resources, screens, engineStatus, mcps] = await Promise.allSettled([
      listAllLocalBotSkills(botId, ownerId),
      botEditorController.listSkillSetResources(botId, ownerId),
      skipResources ? Promise.resolve([] as BotEditorResource[]) : botEditorService.listResources(botId, '', ownerId),
      policy.screens ? botEditorController.listRenderScreens(botId, ownerId) : Promise.resolve({ data: { items: [] } }),
      botEditorController.getEngineStatus(botId, ownerId),
      botEditorController.listBotMcps(botId, ownerId),
    ]);
    const sets: BotCapabilitySet[] = [];
    let skillSetDetailErrors = 0;
    if (skillSetResources.status === 'fulfilled') {
      const details = await Promise.all(
        (skillSetResources.value.data ?? []).map(async (set) => {
          const setSkills = await Promise.allSettled([
            botEditorController.listSkillSetSkills(botId, set.id, ownerId),
          ]).then(([result]) => result);
          skillSetDetailErrors += Number(setSkills.status === 'rejected');
          return {
            id: set.id,
            name: set.is_default ? '默认能力集' : set.name,
            description: set.description,
            isDefault: set.is_default,
            active: set.is_active,
            skills: (setSkills.status === 'fulfilled' ? setSkills.value.data ?? [] : []).map((item) => ({
              id: item.skill_id,
              name: item.name,
              description: item.description,
              active: true,
            })),
            mcps: (set.mcps ?? []).map((item) => ({
              serverCode: item.server_code,
              name: item.name || item.server_code,
              description: item.description,
              active: true,
            })),
            clis: (set.clis ?? []).flatMap((item) => {
              const code = item.cli_code ?? item.resource_code ?? item.code;
              if (!code) return [];
              return [{
                code,
                name: item.name || code,
                description: item.description,
                ...(item.command ? { command: item.command } : {}),
              }];
            }),
          } satisfies BotCapabilitySet;
        }),
      );
      sets.push(...details);
    }
    const capabilityFailures = [
      ...(skills.status === 'rejected'
        ? [`本地 Skill：${skills.reason instanceof Error ? skills.reason.message : '加载失败'}`]
        : []),
      ...(mcps.status === 'rejected'
        ? [`MCP：${mcps.reason instanceof Error ? mcps.reason.message : '加载失败'}`]
        : []),
    ];
    return {
      skills: skills.status === 'fulfilled' ? skills.value.map(mapSkill) : [],
      skillSets: sets,
      mcps:
        mcps.status === 'fulfilled'
          ? (mcps.value.data ?? []).map(
              (item): BotEditorMcp => ({
                serverCode: item.server_code,
                name: item.server_code,
                active: item.active,
              }),
            )
          : [],
      availableMcps: [],
      marketSkills: [],
      workshopSkills: [],
      resources: resources.status === 'fulfilled' ? resources.value : [],
      screens: screens.status === 'fulfilled' ? dataOr(screens.value.data?.items, []).map(mapScreen) : [],
      routines: [] as BotEditorRoutine[],
      engineStatus:
        engineStatus.status === 'fulfilled'
          ? {
              engine: engineStatus.value.data?.engine ?? '',
              activeConnections: engineStatus.value.data?.active_connections ?? 0,
              running: engineStatus.value.data?.running ?? false,
            }
          : undefined,
      ...(capabilityFailures.length ? { capabilityLoadError: capabilityFailures.join('；') } : {}),
      errors:
        [skills, skillSetResources, resources, screens, engineStatus, mcps].filter((item) => item.status === 'rejected')
          .length + skillSetDetailErrors,
    };
  },
  async searchSkillCenterSkills(keyword: string, page: number, pageSize = 20) {
    const skillCenterSkills = await botEditorController.listSkillCenterSkills(keyword, page, pageSize);
    const items = dataOr(skillCenterSkills.data?.items, []).flatMap((item): BotEditorSkill[] => {
      if (!item.skillCode) return [];
      return [
        {
          id: item.skillCode,
          name: item.skillName || item.skillCode,
          description: item.description,
          version: item.latestVersionNumber === undefined ? undefined : String(item.latestVersionNumber),
          homepageUrl: item.homepageUrl,
          source: 'skillcenter-market',
          active: false,
          // 与 /market/skill MarketItemCard 的徽标语义一致：官方紫、推荐橙、tagList 拼为单 chip
          isOfficial: item.isOfficial === true ? true : undefined,
          isRecommended: item.isRecommended === true ? true : undefined,
          tags: Array.isArray(item.tagList) ? item.tagList.map((tag) => String(tag)) : undefined,
          iconUrl: item.iconUrl || undefined,
        },
      ];
    });
    const data = skillCenterSkills.data;
    const hasMore =
      data?.hasMore ??
      (typeof data?.total === 'number' ? page * pageSize < data.total : (data?.items?.length ?? 0) >= pageSize);
    return { items, hasMore: Boolean(hasMore) && (data?.items?.length ?? 0) > 0 };
  },
  async loadCapabilityCandidates(
    botId: string,
    spaceId: string | undefined,
    kind: 'skill' | 'mcp',
    mcpQuery?: { source: 'internal' | 'open-platform'; keyword?: string; page?: number },
    ownerId?: string,
  ) {
    if (kind === 'mcp') {
      // MCP 市场弹窗滚动加载：每页 20 条（后端 page_size 上限 100，20 为其默认值），
      // hasMore 与 searchSkillCenterSkills 同口径：优先显式 hasMore，否则 total 比较。
      const pageSize = 20;
      const page = mcpQuery?.page ?? 1;
      const [boundMcps, mcpServers] = await Promise.all([
        botEditorController.listBotMcps(botId, ownerId),
        botEditorController.searchMarketMcpServers({
          keyword: mcpQuery?.keyword || undefined,
          tenants: mcpQuery?.source === 'open-platform' ? ['THIRD_PARTNER'] : undefined,
          page,
          pageSize,
        }),
      ]);
      const data = mcpServers.data;
      const hasMore =
        data?.hasMore ??
        (typeof data?.total === 'number'
          ? page * pageSize < data.total
          : (data?.items?.length ?? 0) >= pageSize);
      return {
        availableMcps: dataOr(mcpServers.data?.items, []).map(
          (item): BotEditorMcp => ({
            serverCode: item.server_code,
            name: item.name || item.server_code,
            description: item.description,
            active: Boolean(boundMcps.data?.some((bound) => bound.server_code === item.server_code && bound.active)),
            icon: item.icon || undefined,
            tags: Array.isArray(item.tags) ? item.tags.map((tag) => String(tag)) : undefined,
          }),
        ),
        hasMore: Boolean(hasMore) && (mcpServers.data?.items?.length ?? 0) > 0,
        marketSkills: [] as BotEditorSkill[],
        skillCenterSkills: [] as BotEditorSkill[],
        workshopSkills: [] as BotEditorSkill[],
      };
    }
    const [repositorySkills, spaceSkills] = await Promise.all([
      botEditorController.listRepositorySkills(),
      spaceId ? listAllConsumableSpaceSkills(spaceId) : Promise.resolve([]),
    ]);
    return {
      availableMcps: [] as BotEditorMcp[],
      hasMore: false,
      marketSkills: dataOr(repositorySkills.data?.items, []).map(
        (item): BotEditorSkill => ({
          id: String(item.skill_id ?? item.id ?? ''),
          name: item.name,
          description: item.description,
          version: item.latest_published_version ?? item.version,
          source: 'teamclaw-market',
          active: false,
        }),
      ),
      skillCenterSkills: [] as BotEditorSkill[],
      workshopSkills: spaceSkills.map(
        (item): BotEditorSkill => ({
          id: item.skill_id,
          name: item.name,
          description: item.description,
          version: item.latest_published_version?.version ? `V${item.latest_published_version.version}` : undefined,
          source: 'workshop',
          active: false,
        }),
      ),
    };
  },
  toggleSkill: (botId: string, skill: BotEditorSkill, ownerId?: string) =>
    botEditorController.setSkillActive(botId, skill.id, !skill.active, ownerId),
  deleteSkill: (botId: string, skillId: string, ownerId?: string) =>
    botEditorController.deleteSkill(botId, skillId, ownerId),
  async uploadSkill(botId: string, file: File, ownerId?: string): Promise<BotEditorSkill | undefined> {
    const body = await file.arrayBuffer();
    const response = await botEditorController.uploadSkill(botId, body, ownerId);
    const skill = response?.data?.skill;
    return skill?.skill_id ? { ...mapSkill(skill), source: 'local' as const } : undefined;
  },
  async uploadSkillFolder(botId: string, files: File[], ownerId?: string) {
    const response = await botEditorController.uploadSkillFolder(botId, files, ownerId);
    const skill = response.data?.skill;
    if (!skill?.skill_id) throw new Error('目录上传成功，但响应中缺少 skill_id');
    return { ...mapSkill(skill), source: 'local' as const };
  },
  setMcpActive: (botId: string, mcp: BotEditorMcp, active: boolean, ownerId?: string) =>
    botEditorController.setMcpActive(botId, mcp.serverCode, active, ownerId),
  async createSkillSet(botId: string, name: string, ownerId?: string) {
    const created = await botEditorController.createSkillSet(botId, { name }, ownerId);
    const setId = created.data?.id;
    if (!setId) throw new Error('能力集已创建，但响应缺少能力集标识，无法自动启用');
    // 新建空集默认已启用，无需再次触发完整运行时投影；兼容旧服务端的未启用响应。
    if (created.data?.is_active !== true) {
      await botEditorController.setSkillSetActive(botId, setId, true, ownerId);
    }
    return created;
  },
  updateSkillSet: (botId: string, id: string, name: string, ownerId?: string) => botEditorController.updateSkillSet(botId, id, { name }, ownerId),
  deleteSkillSet: (botId: string, id: string, ownerId?: string) => botEditorController.deleteSkillSet(botId, id, ownerId),
  async setSkillSetActive(botId: string, set: BotCapabilitySet, active: boolean, ownerId?: string) {
    const response = await botEditorController.setSkillSetActive(botId, set.id, active, ownerId);
    if (
      isEnvelopeFailure(response) ||
      !response.data ||
      response.data.id !== set.id ||
      typeof response.data.is_active !== 'boolean'
    ) {
      throw new Error(response.message || '能力集状态未确认，请刷新后查看');
    }
    return { id: response.data.id, active: response.data.is_active };
  },
  setSkillSetSkill: (botId: string, setId: string, skillId: string, active: boolean, ownerId?: string) =>
    botEditorController.setSkillSetSkill(botId, setId, skillId, active, ownerId),
  async addSkillCenterReferences(botId: string, setId: string, skillCodes: string[], ownerId?: string) {
    const distinct = [...new Set(skillCodes)];
    if (distinct.length > 20) throw new Error('一次最多添加 20 个 Skill');
    const created = await botEditorController.createSkillCenterReferences(botId, setId, distinct, ownerId);
    const requestId = created.data?.request_id;
    if (!requestId) throw new Error('SkillCenter 引用已提交，但响应缺少轮询标识');
    for (let attempt = 0; attempt < 60; attempt += 1) {
      const result = await botEditorController.listSkillCenterReferences(botId, setId, requestId, ownerId);
      const items = result.data?.items ?? [];
      const failed = items.find((item) => item.status === 'FAILED');
      if (failed) throw new Error(failed.error_message || 'SkillCenter Skill 添加失败');
      if (items.length > 0 && items.every((item) => item.status === 'COMPLETED')) return;
      await new Promise((resolve) => {
        setTimeout(resolve, 2_000);
      });
    }
    throw new Error('SkillCenter Skill 仍在添加中，请稍后刷新查看');
  },
  async setSkillSetMcp(botId: string, setId: string, serverCode: string, active: boolean, ownerId?: string, isOwner = true) {
    // The personal permission endpoint only checks the caller. For collaborators the PUT checks the Bot owner.
    if (active && isOwner) {
      const permission = await botEditorController.getMcpPermission(serverCode);
      if (!permission.data?.has_access) {
        throw new Error('无法添加，请去 MCP 详情页申请权限后重试');
      }
    }
    return botEditorController.setSkillSetMcp(botId, setId, serverCode, active, ownerId);
  },
  createDirectory: (botId: string, path: string, ownerId?: string) =>
    botEditorController.createDirectory(botId, path, ownerId),
  async listResources(botId: string, directory = '', ownerId?: string, suppressErrorNotification = false, scope?: ResourceRuntimeScope) {
    return (
      (await botEditorController.listResources(botId, directory, ownerId, suppressErrorNotification, scope)).data?.items?.map(
        (item) => mapResource(item, directory),
      ) ?? []
    );
  },
  async searchResources(botId: string, keyword: string, ownerId?: string, scope?: ResourceRuntimeScope) {
    const data = (await botEditorController.searchResources(botId, keyword, ownerId, scope)).data;
    return { items: (data?.items ?? []).map((item) => mapResource(item)), truncated: data?.truncated ?? false };
  },
  deleteResource: (botId: string, path: string, ownerId?: string) =>
    botEditorController.deleteResource(botId, path, ownerId),
  uploadResource: (botId: string, path: string, file: File, overwrite = false, ownerId?: string) =>
    file.arrayBuffer().then((body) => botEditorController.uploadResource(botId, path, body, overwrite, ownerId)),
  async previewResource(botId: string, path: string, ownerId?: string, scope?: ResourceRuntimeScope) {
    if (isImageResourcePath(path)) {
      const blob = await botEditorController.downloadResource(botId, path, ownerId, scope);
      return { kind: 'image' as const, blob, contentType: blob.type || 'application/octet-stream' };
    }
    const preview = (await botEditorController.previewResource(botId, path, ownerId, scope)).data;
    return {
      kind: 'text' as const,
      content: preview?.content ?? '',
      contentType: preview?.content_type ?? 'text/plain',
    };
  },
  downloadResource: (botId: string, path: string, ownerId?: string, scope?: ResourceRuntimeScope) =>
    botEditorController.downloadResource(botId, path, ownerId, scope),
  downloadResourceDirectory: (botId: string, path: string, ownerId?: string, scope?: ResourceRuntimeScope) =>
    botEditorController.downloadResourceDirectory(botId, path, ownerId, scope),
  createScreen: (botId: string, input: BotRenderScreenInput, ownerId?: string) =>
    botEditorController.createRenderScreen(botId, { name: input.name, cdn_url: input.cdnUrl }, ownerId),
  updateScreen: (botId: string, id: number, input: BotRenderScreenInput, ownerId?: string) =>
    botEditorController.updateRenderScreen(botId, id, { name: input.name, cdn_url: input.cdnUrl }, ownerId),
  deleteScreen: (botId: string, id: number, ownerId?: string) =>
    botEditorController.deleteRenderScreen(botId, id, ownerId),
  async listLifecycle(botId: string, ownerId?: string, options?: { suppressErrorNotification?: boolean }) {
    return (await botEditorController.getLifecycle(botId, ownerId, options)).data?.items.map(mapPublication) ?? [];
  },
  upgradeLifecycle: (botId: string, publicationId: number, ownerId?: string) =>
    botEditorController.upgradeLifecycle(botId, publicationId, ownerId),
  advanceLifecycle: (botId: string, stage: 'prestable' | 'online', ownerId?: string) =>
    botEditorController.advanceLifecycle(botId, stage, ownerId),
  restartLifecycle: (botId: string, stage: 'prestable' | 'online', ownerId?: string) =>
    botEditorController.restartLifecycle(botId, stage, ownerId),
  cancelStaging: (botId: string, ownerId?: string) => botEditorController.cancelStaging(botId, ownerId),
  offlineLifecycle: (botId: string, ownerId?: string) => botEditorController.offlineLifecycle(botId, ownerId),
  retryLifecycle: (botId: string, ownerId?: string) => botEditorController.retryLifecycle(botId, ownerId),
  /**
   * 发布失败设备级重试（service-bot-retry-failed-devices，interaction.md §4）。
   * 请求层 suppressErrorNotification 自持错误呈现；本方法按响应语义返回三种 outcome：
   * - 'accepted'：HTTP 200，受理数/跳过数/明细由调用方分支展示（零受理也是 200）。
   * - 'coordination-failed'：HTTP 409 且信封 data 含受理设备（accepted_count>0）——
   *   受理已发生、状态同步异常，必须保留受理结果（不得提示"未执行请重试"）。
   * - 'refused'：HTTP 409 无受理数据——服务端拒绝（无资格契约，候选入口由其裁决）。
   * 其它异常（网络/5xx/解析）原样上抛，由调用方按「结果待确认」处理；调用方自担防重复提交。
   */
  async retryFailedDevices(
    botId: string,
    publicationId: number,
    ownerId?: string,
    maxManualRetries?: number,
  ): Promise<DeviceRetryFailedResult> {
    const toResult = (data: DeviceRetryFailedResultDto, outcome: DeviceRetryOutcome): DeviceRetryFailedResult => ({
      outcome,
      publicationId: data.publication_id,
      baasPublishId: data.baas_publish_id ?? data.publish_id ?? undefined,
      requested: data.requested,
      acceptedCount: data.accepted_count,
      skippedCount: data.skipped_count,
      maxManualRetries: data.max_manual_retries,
      coordinationStatus: data.coordination_status,
      accepted: (data.accepted ?? []).map((record) => ({
        recordId: record.record_id,
        deviceUuid: record.device_uuid,
        publishManualRetryCount: record.publish_manual_retry_count,
      })),
      skipped: (data.skipped ?? []).map((record) => ({
        recordId: record.record_id,
        deviceUuid: record.device_uuid,
        errorCode: record.error_code,
        message: record.message,
      })),
    });
    try {
      const envelope = await botEditorController.retryFailedDevices(botId, publicationId, ownerId, maxManualRetries);
      if (!envelope.data) throw new Error('设备重试受理响应缺少数据');
      return toResult(envelope.data, 'accepted');
    } catch (cause) {
      if (!(cause instanceof BackendRequestError) || cause.status !== 409) throw cause;
      // BackendRequestError.data 为完整信封；有受理设备（accepted_count>0）说明受理已发生
      //（协调同步异常），否则按服务端拒绝返回 refused 供调用方走固定拒绝文案。
      const data = (cause.data as { data?: unknown } | undefined)?.data;
      if (data && typeof data === 'object' && 'accepted_count' in data) {
        const result = toResult(data as DeviceRetryFailedResultDto, 'refused');
        if (result.acceptedCount > 0) return { ...result, outcome: 'coordination-failed' };
        return result;
      }
      return {
        outcome: 'refused',
        publicationId,
        acceptedCount: 0,
        skippedCount: 0,
        accepted: [],
        skipped: [],
      };
    }
  },
  /**
   * 失败版本退回草稿（frontend-interaction.md §3/§6）：
   * - 必须显式 entity_id（契约字段，不传 owner_id 别名）；缺失由调用方阻断提示。
   * - HTTP 非 2xx 由协议层抛 BackendRequestError，按状态码映射一次友好文案；
   *   HTTP 2xx 但信封非成功段（code≠2xx000）同样按失败处理。
   */
  async resetToDraft(botId: string, version: number, entityId?: string) {
    // 契约 entity_id 必填：缺失时前端阻断提交，不猜值（frontend-interaction.md §3）。
    if (!entityId) throw new Error('Bot 数据缺少 entity_id，请刷新列表后重试。');
    try {
      const response = await botEditorController.resetToDraftLifecycle(botId, version, entityId, {
        suppressErrorNotification: true,
      });
      if (isEnvelopeFailure(response) || !response.data) {
        throw new Error('退回草稿失败，服务返回了异常响应。');
      }
      return mapPublication(response.data);
    } catch (cause) {
      throw mapResetToDraftError(cause);
    }
  },
  deleteLifecycleDraft: (botId: string, ownerId?: string) => botEditorController.deleteLifecycleDraft(botId, ownerId),
  async getPublishProgress(
    botId: string,
    publicationId: number,
    ownerId?: string,
    options?: { suppressErrorNotification?: boolean },
  ): Promise<PublishProgress | undefined> {
    const response = await botEditorController.getPublishProgress(botId, publicationId, ownerId, options);
    return response.data as PublishProgress | undefined;
  },
  /** 成功时版本回滚资格(只读):带 target_version 给确认弹窗。 */
  async canRollbackPublication(
    botId: string,
    publicationId: number,
    ownerId?: string,
  ): Promise<{ canRollback: boolean; targetPublishId?: number; targetVersion?: number; reason?: string } | undefined> {
    const response = await botEditorController.canRollbackPublication(botId, publicationId, ownerId);
    const data = response.data;
    if (!data) return undefined;
    return {
      canRollback: data.can_rollback,
      targetPublishId: data.target_publish_id,
      targetVersion: data.target_version,
      reason: data.reason,
    };
  },
  /** 成功时回滚到上一正式版本(202);返回 target_publish_id 供前端切发布单进度轮询。 */
  async rollbackPublication(
    botId: string,
    publicationId: number,
    ownerId?: string,
  ): Promise<{ rolledBackPublishId: number; targetPublishId: number; targetVersion?: number; targetStatus?: string }> {
    const response = await botEditorController.rollbackPublication(botId, publicationId, ownerId, {
      suppressErrorNotification: true,
    });
    if (isEnvelopeFailure(response) || !response.data) {
      throw new Error('回滚失败，服务返回了异常响应。');
    }
    return {
      rolledBackPublishId: response.data.rolled_back_publish_id,
      targetPublishId: response.data.target_publish_id,
      targetVersion: response.data.target_version,
      targetStatus: response.data.target_status,
    };
  },
  createRoutine(botId: string, input: BotEditorRoutineInput, ownerId?: string) {
    const key = `${botId}\u0000${ownerId ?? ''}\u0000${input.name.trim()}\u0000${
      input.cron
    }\u0000${input.command.trim()}\u0000${input.model ?? ''}\u0000${input.timeoutSecs}`;
    const inFlight = routineCreationFlights.get(key);
    if (inFlight) return inFlight;
    const request = botEditorController.createRoutine(botId, toRoutineWrite({ ...input, enabled: true }), ownerId);
    routineCreationFlights.set(key, request);
    void request.finally(() => routineCreationFlights.delete(key)).catch(() => undefined);
    return request;
  },
  updateRoutine: (botId: string, id: string, input: BotEditorRoutineInput, ownerId?: string) =>
    botEditorController.updateRoutine(botId, id, toRoutineWrite(input), ownerId),
  deleteRoutine: (botId: string, id: string, ownerId?: string) => botEditorController.deleteRoutine(botId, id, ownerId),
  runRoutine: (botId: string, id: string, ownerId?: string) => botEditorController.runRoutine(botId, id, ownerId),
  async listRoutineRuns(botId: string, id: string, ownerId?: string) {
    const response = await botEditorController.listRoutineRuns(botId, id, ownerId);
    return (response.data?.items ?? []).map((run) => ({
      id: run.run_id,
      status: run.status,
      startedAt: run.started_at,
      finishedAt: run.finished_at,
    }));
  },
  async listRoutineModels(botId: string, ownerId?: string) {
    const response = await botEditorController.listModels(botId, ownerId);
    return (response.data?.items ?? []).map((item) => ({
      ...(item.runtime ? { runtime: item.runtime } : {}),
      ...(item.engine ? { engine: item.engine } : {}),
      id: item.model_id,
      name: item.name || item.model_id,
      provider: item.provider,
      ...(item.upstream_provider_id ? { upstream_provider_id: item.upstream_provider_id } : {}),
      ...(item.upstream_provider_name ? { upstream_provider_name: item.upstream_provider_name } : {}),
      ...(item.model_provider ? { model_provider: item.model_provider } : {}),
    }));
  },
  saveEngineConfig: (botId: string, config: BotEngineConfig, ownerId?: string) =>
    botEditorController.updateEngineConfig(botId, config, ownerId),
  async loadEngineConfig(botId: string, ownerId?: string) {
    const response = await botEditorController.getEngineConfig(botId, ownerId);
    return dataOr(response.data, {}) as BotEngineConfig;
  },
  async loadDefaultEngineConfig(botId: string, ownerId?: string) {
    const response = await botEditorController.getEngineDefaultConfig(botId, ownerId);
    return dataOr(response.data?.config, {}) as BotEngineConfig;
  },
  async loadApproval(botId: string, ownerId?: string) {
    const response = await botEditorController.getApprovalConfig(botId, ownerId);
    return Boolean(response.data?.should_approval);
  },
  saveApproval: (botId: string, enabled: boolean, ownerId?: string) =>
    botEditorController.updateApprovalConfig(botId, enabled, ownerId),
};

/** 发布类操作报错的确定性判定：非 5xx 的 BackendRequestError（403 权限/404 不存在/422 校验/
 * 423 编辑锁）视为服务端已裁决失败，可直接展示其 message；其余（网络/超时/5xx/解析）视为
 * 结果不确定。组件层据它分流文案，不直连 API 层的错误类型（Component → Service 分层）。
 */
export function isDefiniteBackendRejection(cause: unknown): boolean {
  return cause instanceof BackendRequestError && cause.status !== undefined && cause.status < 500;
}
