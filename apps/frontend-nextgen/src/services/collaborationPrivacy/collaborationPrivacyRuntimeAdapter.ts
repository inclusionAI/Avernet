import type { HumanIdentity, UserProfilePresentation } from '@/capabilities';
import { getCapabilities } from '@/capabilities';
import { selectBotCandidate } from '@/domain/collaborationPrivacy/loadScope';
import type {
  CollaborationBot,
  CollaborationPrivacyOverview,
  CurrentUserIdentity,
  OrganizationSearchEntry,
  PendingPublication,
  PublicConfig,
} from '@/domain/collaborationPrivacy/types';
import {
  getWorkerConfig as fetchWorkerConfig,
  getOrgUser,
  grantTaskClaim,
  listOrgDepts,
  publishBotPublic,
  revokeTaskClaim,
  updateWorkerConfig as saveWorkerConfig,
  type BcsfuseWorkerConfigDto,
  type BcsPublicRequest,
  type BcsPublishResult,
  type CollaborationBotDto,
  type OrgDeptDto,
  type OrgUserDto,
  type ViewDept,
} from '@/services/backendApi';
import { isEnvelopeFailure, type BackendApiEnvelope } from '@/services/backendApi/types';
import { normalizeEmployeeNumber } from '@/utils/employeeNumber';
import {
  collaborationPrivacyApiAdapter,
  type CollaborationPrivacyApiAdapter,
  type ManagedBotListParams,
} from './collaborationPrivacyApiAdapter';
import {
  type CollaborationPrivacyGateway,
  type DirectSettingCommand,
  type PublicationCommand,
  type PublicationResult,
} from './collaborationPrivacyGateway';
import {
  applyExternalBotDtoToDomain,
  stripExternalAgentViewScopeDeps,
  submitExternalPublication,
} from './externalBotPublication';
import {
  buildFriendApprovalAttributesPatch,
  mapFriendApprovalAttributesToDomain,
  readFriendApprovalAttributes,
} from './friendApprovalAttributes';
import {
  mapBotDtoToDomain,
  mapOrgDeptToEntry,
  mapOrgUserToIdentity,
  readDepartmentScopeReferences,
  type DepartmentScopeReference,
} from './mappers';

export interface CollaborationPrivacyRuntimeDependencies {
  apiAdapter: CollaborationPrivacyApiAdapter;
  getOrgUser: typeof getOrgUser;
  listOrgDepts: typeof listOrgDepts;
  publishBotPublic: typeof publishBotPublic;
  taskGrant: {
    grantTaskClaim: typeof grantTaskClaim;
    revokeTaskClaim: typeof revokeTaskClaim;
  };
  getWorkerConfig: typeof fetchWorkerConfig;
  updateWorkerConfig: typeof saveWorkerConfig;
  /** 显式注入的旧 adapter 保持原目录语义；生产装配始终提供运行时能力 getter。 */
  getOrganizationDirectoryEnabled?: () => boolean;
  getUserProfilePresentation?: () => UserProfilePresentation;
  getHumanIdentity?: () => HumanIdentity | null;
}

const internalUserProfilePresentation: UserProfilePresentation = {
  preferAuthenticatedUserProfile: false,
  showDepartment: true,
};

function resolveUserProfilePresentation(
  dependencies: CollaborationPrivacyRuntimeDependencies,
): UserProfilePresentation {
  return dependencies.getUserProfilePresentation?.() ?? internalUserProfilePresentation;
}

function buildAuthenticatedCurrentUser(userId: string, identity?: HumanIdentity | null): CurrentUserIdentity {
  const employeeNumber = normalizeEmployeeNumber(identity?.userId || userId);
  return {
    displayName: identity?.displayName.trim() || employeeNumber,
    employeeNumber,
    departmentPath: [],
    lastSyncedAt: new Date().toISOString(),
  };
}

function assertWorkerConfigResponse(response: BcsfuseWorkerConfigDto, botId: string): boolean {
  if (!response || response.worker_id !== botId || typeof response.fusion_enable !== 'boolean') {
    throw new Error('Bot 画像公开配置接口返回了无法识别的数据');
  }
  return response.fusion_enable;
}

function assertOrgUserResponse(response: BackendApiEnvelope<OrgUserDto>): OrgUserDto {
  if (isEnvelopeFailure(response) || !response.data) {
    throw new Error(response.message || '当前用户组织信息接口返回异常');
  }
  return response.data;
}

function normalizeOrgUser(dto: OrgUserDto): OrgUserDto {
  return {
    ...dto,
    user_id: normalizeEmployeeNumber(dto.user_id),
  };
}

function assertDepartmentResponse(response: BackendApiEnvelope<OrgDeptDto[]>): OrgDeptDto[] {
  if (isEnvelopeFailure(response) || !Array.isArray(response.data)) {
    throw new Error(response.message || '部门搜索接口返回异常');
  }
  return response.data;
}

function toPublicationRequest(command: PublicationCommand): BcsPublicRequest {
  const configuredEntries =
    command.deptEntries ??
    command.config.organizationEntries?.map((entry) => ({
      deptNo: entry.deptNo,
      deptName: entry.path.join(' / '),
    }));
  const viewDepts =
    command.config.scope === 'restricted'
      ? configuredEntries?.map((entry) => ({ deptNo: entry.deptNo, deptName: entry.deptName }))
      : undefined;

  if (
    command.config.scope === 'restricted' &&
    (!viewDepts?.length || viewDepts.some((entry) => !entry.deptNo.trim()))
  ) {
    throw new Error('组织范围缺少部门编码，无法提交 Bot 可见性变更');
  }

  return {
    public_scope: command.audience === 'user' ? 'user' : 'agent',
    // 限定组织可申请 → protected；全部可见 → public；不可见 → private。对用户与对 Bot 受众一致。
    visibility:
      command.config.scope === 'none'
        ? 'private'
        : command.config.scope === 'restricted'
          ? 'protected'
          : 'public',
    view_depts: viewDepts?.length ? viewDepts : null,
  };
}

function assertPublicationResponse(response: BackendApiEnvelope<BcsPublishResult>): BcsPublishResult {
  if (isEnvelopeFailure(response) || !response.data || !response.data.success) {
    throw new Error(response.data?.error_msg || response.message || 'Bot 可见性变更提交失败');
  }
  return response.data;
}

function toSafeApprovalUrl(value: string | null | undefined): string | undefined {
  const url = value?.trim();
  if (!url) return undefined;
  if (url.startsWith('/') && !url.startsWith('//')) return url;

  try {
    return new URL(url).protocol === 'https:' ? url : undefined;
  } catch {
    return undefined;
  }
}

function createPublicationResult(command: PublicationCommand, result: BcsPublishResult): PublicationResult {
  if (command.config.scope === 'none') {
    return { status: 'completed', config: { scope: 'none', organizationPaths: [] } };
  }

  if (result.state === 'CREATED' || result.state === 'PROCESSING') {
    const approvalUrl = toSafeApprovalUrl(result.approval_url);
    const publication: PendingPublication = {
      id: result.puid ?? `PENDING-${command.audience}`,
      audience: command.audience,
      target: structuredClone(command.config),
      submittedAt: new Date().toISOString(),
      ...(approvalUrl ? { approvalUrl } : {}),
    };
    return { status: 'pending', publication };
  }

  if (result.state === 'SKIPPED') {
    // 跳过审批直接通过:工单已直接放行,无审批链接,按本次请求配置生效。
    const config: PublicConfig =
      result.visibility === 'private' ? { scope: 'none', organizationPaths: [] } : structuredClone(command.config);
    return { status: 'completed', config };
  }

  if (result.state !== 'COMPLETED') {
    throw new Error('Bot 可见性接口返回了无法识别的终态');
  }
  if (result.last_operate === 'DISAGREE' || result.last_operate === 'CANCEL') {
    throw new Error('Bot 可见性变更未通过，当前可见性保持不变');
  }

  const config: PublicConfig =
    result.visibility === 'private' ? { scope: 'none', organizationPaths: [] } : structuredClone(command.config);
  return { status: 'completed', config };
}

interface BotDepartmentReferences {
  user: DepartmentScopeReference[];
  bot: DepartmentScopeReference[];
  friendApproval: DepartmentScopeReference[];
}

function readBotDepartmentReferences(dto: CollaborationBotDto): BotDepartmentReferences {
  return {
    user: readDepartmentScopeReferences(dto.friend_ext, 'view_scope_user_friend_deps'),
    bot: readDepartmentScopeReferences(dto.friend_ext, 'view_scope_agent_friend_deps'),
    friendApproval: readDepartmentScopeReferences(dto.friend_ext, 'no_check_scope_friend_deps'),
  };
}

function resolveDepartmentEntries(
  references: DepartmentScopeReference[],
  resolvedByDepartmentNo: Map<string, OrganizationSearchEntry>,
): OrganizationSearchEntry[] {
  const entries = references
    .map((reference) =>
      reference.path
        ? { deptNo: reference.deptNo, path: reference.path }
        : resolvedByDepartmentNo.get(reference.deptNo),
    )
    .filter((entry): entry is OrganizationSearchEntry => Boolean(entry?.path.length));
  return [...new Map(entries.map((entry) => [entry.deptNo || entry.path.join('\u0000'), entry])).values()];
}

function applyResolvedDepartmentEntries(
  bot: CollaborationBot,
  references: BotDepartmentReferences,
  resolvedByDepartmentNo: Map<string, OrganizationSearchEntry>,
): CollaborationBot {
  const userEntries = resolveDepartmentEntries(references.user, resolvedByDepartmentNo);
  const botEntries = resolveDepartmentEntries(references.bot, resolvedByDepartmentNo);
  const friendEntries = resolveDepartmentEntries(references.friendApproval, resolvedByDepartmentNo);
  return {
    ...bot,
    publication: {
      user: {
        ...bot.publication.user,
        organizationPaths: bot.publication.user.scope === 'restricted' ? userEntries.map((entry) => entry.path) : [],
        ...(bot.publication.user.scope === 'restricted' && userEntries.length > 0
          ? { organizationEntries: userEntries }
          : {}),
      },
      bot: {
        ...bot.publication.bot,
        organizationPaths: bot.publication.bot.scope === 'restricted' ? botEntries.map((entry) => entry.path) : [],
        ...(bot.publication.bot.scope === 'restricted' && botEntries.length > 0
          ? { organizationEntries: botEntries }
          : {}),
      },
    },
    friendApproval:
      bot.friendApproval.mode === 'partial_exempt'
        ? {
            ...bot.friendApproval,
            exemptOrganizationPaths: friendEntries.map((entry) => entry.path),
            ...(friendEntries.length > 0 ? { exemptOrganizationEntries: friendEntries } : {}),
          }
        : bot.friendApproval,
  };
}

async function hydrateDepartmentScopes(
  dtos: CollaborationBotDto[],
  listDepartments: typeof listOrgDepts,
  directoryEnabled: boolean,
  signal?: AbortSignal,
): Promise<CollaborationBot[]> {
  const referencesByBot = new Map(dtos.map((dto) => [dto.bot_id, readBotDepartmentReferences(dto)]));
  const allReferences = [...referencesByBot.values()].flatMap((references) => [
    ...references.user,
    ...references.bot,
    ...references.friendApproval,
  ]);
  const resolvedByDepartmentNo = new Map<string, OrganizationSearchEntry>();
  allReferences.forEach((reference) => {
    if (reference.deptNo && reference.path) {
      resolvedByDepartmentNo.set(reference.deptNo, { deptNo: reference.deptNo, path: reference.path });
    }
  });
  const departmentNos = [...new Set(allReferences.map((reference) => reference.deptNo).filter(Boolean))].filter(
    (departmentNo) => !resolvedByDepartmentNo.has(departmentNo),
  );

  await Promise.all(
    (directoryEnabled ? departmentNos : []).map(async (departmentNo) => {
      try {
        const departments = assertDepartmentResponse(await listDepartments({ keyword: departmentNo }, signal));
        const exact = departments.find((department) => department.dept_no === departmentNo);
        if (exact) resolvedByDepartmentNo.set(departmentNo, mapOrgDeptToEntry(exact));
      } catch (error) {
        if (signal?.aborted || (error as Error).name === 'AbortError') throw error;
      }
    }),
  );

  return dtos.map((dto) =>
    applyResolvedDepartmentEntries(
      mapBotDtoToDomain(dto),
      referencesByBot.get(dto.bot_id) ?? { user: [], bot: [], friendApproval: [] },
      resolvedByDepartmentNo,
    ),
  );
}

async function hydrateProfilePublic(
  bots: CollaborationBot[],
  getWorkerConfig: typeof fetchWorkerConfig,
  signal?: AbortSignal,
): Promise<CollaborationBot[]> {
  const states = await Promise.all(
    bots.map(async (bot) => {
      try {
        const response = await getWorkerConfig(bot.id, signal);
        return { botId: bot.id, enabled: assertWorkerConfigResponse(response, bot.id) };
      } catch (error) {
        if (signal?.aborted || (error as Error).name === 'AbortError') throw error;
        return { botId: bot.id, enabled: false, unavailable: true };
      }
    }),
  );
  const statesByBotId = new Map(states.map((state) => [state.botId, state]));
  return bots.map((bot) => {
    const state = statesByBotId.get(bot.id);
    return {
      ...bot,
      profilePublic: state?.enabled ?? false,
      profilePublicStatus: state?.unavailable ? 'unavailable' : 'ready',
    };
  });
}

/**
 * 按调用方最初的分页参数逐页收集 mine 实体 Bot 候选（按完整 bot_id 去重）。
 * 首屏参数保持原样；后续页仅沿用返回的 offset/limit 推进。服务端未推进 offset/limit
 * （或返回空页/零页长）时立即终止，绝不为寻找目标而无进展轮询。
 */
async function loadManagedBotCandidates(
  apiAdapter: CollaborationPrivacyApiAdapter,
  params: ManagedBotListParams,
  signal?: AbortSignal,
  stopWhen?: (rows: readonly CollaborationBotDto[]) => boolean,
): Promise<CollaborationBotDto[]> {
  const rows: CollaborationBotDto[] = [];
  const seen = new Set<string>();
  const collect = (items: CollaborationBotDto[]) => {
    items.forEach((item) => {
      if (seen.has(item.bot_id)) return;
      seen.add(item.bot_id);
      rows.push(item);
    });
  };

  let isFirstPage = true;
  let offset = params.offset ?? 0;
  let limit = params.limit;
  for (;;) {
    // 首屏必须沿用调用方原参数（mine 的既有首屏口径），续页才显式带上 offset/limit。
    const page = await apiAdapter.listManagedBots(
      isFirstPage ? params : { ...params, offset, ...(limit !== undefined ? { limit } : {}) },
      signal,
    );
    isFirstPage = false;
    collect(page.items);
    if (stopWhen?.(rows)) break;

    const pageLimit = limit ?? page.limit;
    if (pageLimit <= 0 || page.items.length === 0) break;
    const nextOffset = page.offset + pageLimit;
    // 服务端忽略分页参数（返回同一 offset）时 nextOffset 不会前进，直接终止。
    if (nextOffset <= offset || nextOffset >= page.total) break;
    offset = nextOffset;
    limit = pageLimit;
  }
  return rows;
}

function assertFriendApprovalPatchResponse(
  bot: CollaborationBotDto,
  expectedPatch: ReturnType<typeof buildFriendApprovalAttributesPatch>,
) {
  const friendExt = bot.friend_ext;
  if (
    !friendExt ||
    typeof friendExt !== 'object' ||
    Array.isArray(friendExt) ||
    !Object.prototype.hasOwnProperty.call(friendExt, 'no_check_scope_friend_deps') ||
    bot.friend_check_in_strategy === undefined
  ) {
    throw new Error('Bot 更新接口未返回已生效的好友审批策略');
  }

  const confirmed = mapFriendApprovalAttributesToDomain({
    friend_ext: friendExt,
    friend_check_in_strategy: bot.friend_check_in_strategy,
  });
  const expectedEntries = expectedPatch.friend_ext.no_check_scope_friend_deps as ViewDept[];
  const confirmedEntries = readFriendApprovalAttributes({
    friend_ext: friendExt,
    friend_check_in_strategy: bot.friend_check_in_strategy,
  }).noCheckScopeDepartmentEntries;
  if (
    bot.friend_check_in_strategy !== expectedPatch.friend_check_in_strategy ||
    JSON.stringify(confirmedEntries) !== JSON.stringify(expectedEntries)
  ) {
    throw new Error('Bot 更新接口未返回已生效的好友审批策略');
  }
  return confirmed;
}

export function createCollaborationPrivacyRuntimeAdapter(
  dependencies: CollaborationPrivacyRuntimeDependencies = {
    apiAdapter: collaborationPrivacyApiAdapter,
    getOrgUser,
    listOrgDepts,
    publishBotPublic,
    taskGrant: { grantTaskClaim, revokeTaskClaim },
    getWorkerConfig: fetchWorkerConfig,
    updateWorkerConfig: saveWorkerConfig,
    getOrganizationDirectoryEnabled: () => getCapabilities().getOrganizationDirectoryEnabled().value,
    getUserProfilePresentation: () => getCapabilities().getUserProfilePresentation().value,
    getHumanIdentity: () => getCapabilities().getHumanIdentity().value,
  },
): CollaborationPrivacyGateway {
  let overview: CollaborationPrivacyOverview | undefined;
  let isExternalOverview = false;
  let activeRawUserId: string | undefined;
  let latestLoadId = 0;
  let managedBotSnapshots = new Map<string, CollaborationBotDto>();
  const organizationDirectoryEnabled = () => dependencies.getOrganizationDirectoryEnabled?.() ?? true;
  const hydrateBotScopes = (dtos: CollaborationBotDto[], signal?: AbortSignal) =>
    // 即使不接目录也保留 DTO 自带的名称路径；仅跳过远端解引用。
    hydrateDepartmentScopes(dtos, dependencies.listOrgDepts, organizationDirectoryEnabled(), signal);

  return {
    async loadOverview(userId, signal, loadScope = { target: 'allBots' }) {
      const loadId = ++latestLoadId;
      const rawUserId = userId.trim();
      const userProfilePresentation = resolveUserProfilePresentation(dependencies);
      const currentUser =
        !organizationDirectoryEnabled() || userProfilePresentation.preferAuthenticatedUserProfile
          ? buildAuthenticatedCurrentUser(userId, dependencies.getHumanIdentity?.())
          : mapOrgUserToIdentity(
              normalizeOrgUser(
                assertOrgUserResponse(await dependencies.getOrgUser(normalizeEmployeeNumber(rawUserId), signal)),
              ),
            );
      // 用户身份入口只渲染身份卡：不请求 Bot 列表，部门回显与 BCSFuse config 的 N+1 自然归零。
      if (loadScope.target === 'currentUser') {
        const userScopedOverview: CollaborationPrivacyOverview = { currentUser, organizationOptions: [], bots: [] };
        if (loadId === latestLoadId) {
          managedBotSnapshots = new Map();
          activeRawUserId = rawUserId;
          overview = userScopedOverview;
          isExternalOverview = false;
        }
        return structuredClone(userScopedOverview);
      }
      const managedBotParams: ManagedBotListParams = { kind: 'bot', user_id: rawUserId };
      // activeBot 目标可能不在 mine 首屏：沿原分页参数精确查找；其余范围维持既有单页读取。
      const managedBots =
        loadScope.target === 'activeBot'
          ? await loadManagedBotCandidates(
              dependencies.apiAdapter,
              managedBotParams,
              signal,
              (rows) => rows.some((row) => row.bot_id === loadScope.botId),
            )
          : (await dependencies.apiAdapter.listManagedBots(managedBotParams, signal)).items;
      const physicalBots = managedBots.filter((item) => item.kind === 'bot');
      // 外部 Bot 通用配置弹窗：对 Bot 可见性按外部合同归一（名称字符串、无审批态），由 loadScope 显式声明。
      const isExternalLoad = loadScope.target === 'activeBot' && loadScope.external === true;
      // Bot 身份入口只渲染命中的那一张卡，故 hydrate 前先收敛读取范围：避免为不渲染的 Bot 付部门搜索与
      // config 调用（慢 Bot 会拖长当前卡首屏，非 404 失败还会为无关 Bot 弹 toast）。命中不到时按空列表处理，
      // 页面沿用既有局部空态，不升级为整页加载失败。
      // 完整 ID 精确命中优先；只有无创建锚点的旧平台行才允许短 ID 回退，且必须唯一。
      // 无法唯一确定目标时返回空列表：不 hydrate、不读取任何 Policy，页面沿用局部空态。
      const selectedActiveBot =
        loadScope.target === 'activeBot'
          ? selectBotCandidate(physicalBots, loadScope.botId, loadScope.exactOnly === true)
          : undefined;
      const hydratableBots = loadScope.target === 'activeBot'
        ? selectedActiveBot
          ? [selectedActiveBot]
          : []
        : physicalBots;
      // 部门回显和画像公开配置是两条独立链路；并行启动，避免部门搜索慢/失败时看不到 BCSFuse 请求。
      const baseBots = hydratableBots.map(mapBotDtoToDomain);
      const [botsWithDepartments, botsWithProfile] = await Promise.all([
        hydrateBotScopes(isExternalLoad ? hydratableBots.map(stripExternalAgentViewScopeDeps) : hydratableBots, signal),
        // 外部 Bot 不提供画像公开能力，不查询 BCSFuse Worker 配置。
        isExternalLoad ? baseBots : hydrateProfilePublic(baseBots, dependencies.getWorkerConfig, signal),
      ]);
      const profileByBotId = new Map(botsWithProfile.map((bot) => [bot.id, bot]));
      const nextOverview: CollaborationPrivacyOverview = {
        currentUser,
        organizationOptions: [],
        bots: botsWithDepartments.map((bot, index) => {
          const scopeBot = isExternalLoad
            ? applyExternalBotDtoToDomain(bot, hydratableBots[index])
            : bot;
          const profile = profileByBotId.get(bot.id);
          return profile
            ? { ...scopeBot, profilePublic: profile.profilePublic, profilePublicStatus: profile.profilePublicStatus }
            : scopeBot;
        }),
      };
      if (loadId === latestLoadId) {
        managedBotSnapshots = new Map(hydratableBots.map((item) => [item.bot_id, structuredClone(item)]));
        activeRawUserId = rawUserId;
        overview = nextOverview;
        isExternalOverview = isExternalLoad;
      }
      return structuredClone(nextOverview);
    },

    async refreshManagedBot(botId, signal) {
      if (!overview) throw new Error('协作权限数据尚未加载');
      const isExternalBot = isExternalOverview;
      const dto = await dependencies.apiAdapter.getManagedBot(botId, signal);
      if (dto.kind !== 'bot') throw new Error('目标不是可配置的物理 Bot');
      const previousDto = managedBotSnapshots.get(botId);
      const dtoWithPreservedEngine =
        dto.engine?.trim() || !previousDto?.engine ? dto : { ...dto, engine: previousDto.engine };
      const [refreshedBot] = await hydrateBotScopes(
        [isExternalBot ? stripExternalAgentViewScopeDeps(dtoWithPreservedEngine) : dtoWithPreservedEngine],
        signal,
      );
      if (!refreshedBot) throw new Error('Bot 详情接口未返回可配置的 Bot');
      // 刷新沿用加载时的显式外部范围，不能重新发起已跳过的画像查询。
      const [refreshedBotWithProfile] = isExternalBot
        ? [applyExternalBotDtoToDomain(refreshedBot, dtoWithPreservedEngine)]
        : await hydrateProfilePublic([refreshedBot], dependencies.getWorkerConfig, signal);
      managedBotSnapshots.set(botId, structuredClone(dtoWithPreservedEngine));
      overview.bots = overview.bots.map((bot) => (bot.id === botId ? refreshedBotWithProfile : bot));
      return structuredClone(refreshedBotWithProfile);
    },

    async syncDepartment(userId, signal) {
      const userProfilePresentation = resolveUserProfilePresentation(dependencies);
      if (!organizationDirectoryEnabled() || !userProfilePresentation.showDepartment) {
        return buildAuthenticatedCurrentUser(userId, dependencies.getHumanIdentity?.());
      }
      const userResponse = await dependencies.getOrgUser(normalizeEmployeeNumber(userId), signal);
      return mapOrgUserToIdentity(normalizeOrgUser(assertOrgUserResponse(userResponse)));
    },

    async searchDepartments(keyword, signal) {
      if (!organizationDirectoryEnabled()) return [];
      return assertDepartmentResponse(await dependencies.listOrgDepts({ keyword }, signal)).map(mapOrgDeptToEntry);
    },

    async updateDirectSetting(command: DirectSettingCommand, signal) {
      if (command.setting === 'taskClaimingEnabled') {
        // 防御性断言：任务认领开关必须经 enable/disableTaskClaim（grant/revoke + PATCH task_claim_mode 双写）提交；
        // 技术细节只留在注释与日志，不进用户可见文案。
        throw new Error('任务认领设置暂时无法保存，请稍后重试');
      }

      if (command.setting === 'dreamModelEnabled') {
        await dependencies.apiAdapter.patchManagedBot(
          command.botId,
          { task_dream_mode: Boolean(command.value) },
          signal,
        );
        return command.value;
      }

      if (command.setting === 'profilePublic') {
        const response = await dependencies.updateWorkerConfig(
          command.botId,
          { fusion_enable: Boolean(command.value) },
          signal,
        );
        return assertWorkerConfigResponse(response, command.botId);
      }
      await dependencies.apiAdapter.patchManagedBot(
        command.botId,
        { status: command.value as 'online' | 'hidden' },
        signal,
      );
      return command.value;
    },

    async submitPublication(command, signal) {
      if (!overview || !activeRawUserId) throw new Error('协作权限数据尚未加载');
      // 外部 Bot 直改路由：显式由指令声明选中，绝不从 Bot ID 猜测；TC 走既有审批链路（不加 GET、不动快照）。
      if (command.isExternalBot) {
        const { result, patchedBot } = await submitExternalPublication(dependencies.apiAdapter, command, signal);
        // 直改已落库：用校验过的响应 DTO 刷新快照，后续好友审批等 friend_ext 整体替换写不会用加载时旧值覆盖新可见性范围。
        managedBotSnapshots.set(command.botId, structuredClone(patchedBot));
        return result;
      }
      const result = assertPublicationResponse(
        await dependencies.publishBotPublic(command.botId, activeRawUserId, toPublicationRequest(command), signal),
      );
      return createPublicationResult(command, result);
    },

    async updateFriendApproval(command, signal) {
      if (!overview) throw new Error('协作权限数据尚未加载');
      const currentBot = managedBotSnapshots.get(command.botId);
      if (!currentBot) throw new Error('未找到要更新好友审批策略的 Bot');
      const patch = buildFriendApprovalAttributesPatch(currentBot, command.config);
      const patchedBot = await dependencies.apiAdapter.patchManagedBot(command.botId, patch, signal);
      const confirmed = assertFriendApprovalPatchResponse(patchedBot, patch);
      managedBotSnapshots.set(
        command.botId,
        structuredClone({
          ...patchedBot,
          friend_ext: { ...patch.friend_ext, ...patchedBot.friend_ext },
          friend_check_in_strategy: patchedBot.friend_check_in_strategy,
        }),
      );
      return {
        mode: confirmed.mode,
        exemptOrganizationPaths:
          confirmed.mode === 'partial_exempt' ? structuredClone(command.config.exemptOrganizationPaths) : [],
        exemptDepartmentNos: confirmed.exemptDepartmentNos,
        ...(confirmed.mode === 'partial_exempt' && command.config.exemptOrganizationEntries?.length
          ? { exemptOrganizationEntries: structuredClone(command.config.exemptOrganizationEntries) }
          : {}),
      };
    },
    async enableTaskClaim(botId: string, signal?: AbortSignal) {
      if (!overview) throw new Error('协作权限数据尚未加载');
      const bot = overview.bots.find((item) => item.id === botId);
      if (!bot) throw new Error('未找到目标 Bot');
      const resp = await dependencies.taskGrant.grantTaskClaim({ bcs_bot_id: bot.id }, signal);
      if (isEnvelopeFailure(resp) || !resp.data) throw new Error(resp.message || '任务认领授权失败');
      try {
        await dependencies.apiAdapter.patchManagedBot(botId, { task_claim_mode: true }, signal);
      } catch (error) {
        await dependencies.taskGrant.revokeTaskClaim({ bcs_bot_id: bot.id }, signal).catch(() => undefined);
        throw error;
      }
      const updated: CollaborationBot = { ...bot, taskClaimingEnabled: true, taskClaimStatus: 'authorized' };
      overview.bots = overview.bots.map((item) => (item.id === botId ? updated : item));
      return structuredClone(updated);
    },
    async disableTaskClaim(botId: string, signal?: AbortSignal) {
      if (!overview) throw new Error('协作权限数据尚未加载');
      const bot = overview.bots.find((item) => item.id === botId);
      if (!bot) throw new Error('未找到目标 Bot');
      const resp = await dependencies.taskGrant.revokeTaskClaim({ bcs_bot_id: bot.id }, signal);
      if (isEnvelopeFailure(resp) || !resp.data) throw new Error(resp.message || '任务认领撤销失败');
      try {
        await dependencies.apiAdapter.patchManagedBot(botId, { task_claim_mode: false }, signal);
      } catch (error) {
        await dependencies.taskGrant.grantTaskClaim({ bcs_bot_id: bot.id }, signal).catch(() => undefined);
        throw error;
      }
      const updated: CollaborationBot = { ...bot, taskClaimingEnabled: false, taskClaimStatus: 'unauthorized' };
      overview.bots = overview.bots.map((item) => (item.id === botId ? updated : item));
      return structuredClone(updated);
    },
  };
}
