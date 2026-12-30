import { normalizeOpenApiUserId, resolveOpenApiUserId } from '@/domain/userIdentity';
import { useExternalAuthStore } from '@/stores/externalAuthStore';
import { useTaskSidePanelStore } from '@/stores/taskSidePanelStore';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { getCollaborationBotConversationUrl, getCollaborationGroupConversationUrl } from '@/utils/collaborationSquare';
import { Bot, Terminal } from 'lucide-react';
import { AvernetMarkLogo, AvernetWordmarkLogo } from './brandLogos';
import type {
  AdminSections,
  AgentCodingInternalResources,
  AppCapabilities,
  BotEngineOption,
  BotModelBadge,
  CapabilityResult,
  CodingBotConversationHost,
  ConversationInstanceScopeCapability,
  GuideAssistantSpec,
  HumanIdentity,
  InviteCodeGatePolicy,
  LegacyVersionSwitchSpec,
  LoginStrategy,
  MetricsDashboardSpec,
  OpenSourceExperienceNoticeSpec,
  PersonalSpaceInitOptions,
  ProductBrand,
  ReleaseNotesCapability,
  RuntimeEnvironment,
  ShellVisibility,
  TaskClaimGrantStrategy,
  TaskSessionJumpTarget,
  UserProfilePresentation,
  UserSearchCapability,
} from './types';

function unsupported<T>(value: T, reason: string): CapabilityResult<T> {
  return { status: 'unsupported', value, reason };
}

const DEFAULT_TASK_API_BASE = '/openapi/v1/collaboration/tasks';

/**
 * 可选 Backend 增强（BCS 独立好友发现）的本地配置读取：运行时显式设置优先，
 * 其次编译常量 TEAMCLAW_PUBLIC_BOT_BACKEND_ENABLED（config define 注入，缺省全栈 true）。
 * 供 getPublicBotBackendEnabled 与 getShellVisibility 共用同一决策，不从默认能力实现
 * 反向调用 registry 造成循环；页面/Service 不得绕过能力散落环境变量访问。
 */
function publicBotBackendEnabled(): boolean {
  const runtime =
    typeof window === 'undefined'
      ? undefined
      : (window as { AVERNET_RUNTIME_CONFIG?: { PUBLIC_BOT_BACKEND_ENABLED?: unknown } }).AVERNET_RUNTIME_CONFIG;
  // 运行时（部署 profile 写入）只认布尔值；字符串 'false' 不当作关闭。
  if (typeof runtime?.PUBLIC_BOT_BACKEND_ENABLED === 'boolean') return runtime.PUBLIC_BOT_BACKEND_ENABLED;
  if (typeof TEAMCLAW_PUBLIC_BOT_BACKEND_ENABLED === 'boolean') return TEAMCLAW_PUBLIC_BOT_BACKEND_ENABLED;
  return true;
}

function configuredTaskApiBase(): string {
  return typeof TEAMCLAW_TASK_API_BASE !== 'undefined' && TEAMCLAW_TASK_API_BASE
    ? TEAMCLAW_TASK_API_BASE
    : DEFAULT_TASK_API_BASE;
}

function normalizeTaskConversationRouteUrl(routeUrl: string): string | null {
  if (!routeUrl.startsWith('/')) return null;
  const base = new URL(typeof window === 'undefined' ? 'http://localhost' : window.location.origin);
  const parsed = new URL(routeUrl, base);
  if (parsed.origin !== base.origin) return null;
  if (!['/workspace/chat', '/workspace/collaboration'].includes(parsed.pathname)) return null;
  return `${parsed.pathname}${parsed.search}${parsed.hash}`;
}

export const defaultCapabilities: AppCapabilities = {
  // Open Core 固定展示体验环境提示；Internal overlay 覆盖为 null。
  getOpenSourceExperienceNotice: (): CapabilityResult<OpenSourceExperienceNoticeSpec | null> => ({
    status: 'available',
    value: {
      version: 'open-source-experience-v1',
      message: '本环境仅供开源版本进行功能体验，不提供正式生产服务。请不要上传敏感数据。',
      acknowledgeLabel: '我已知悉',
    },
  }),
  // Open Core 默认不暴露内部帮助链接，避免内部 URL 泄漏。
  getHelpLinks: () => ({ status: 'available', value: [] }),
  // Open Core 无旧版可切回：不提供版本切换能力，壳层「返回旧版」入口不渲染、启动不发请求不打点。
  getLegacyVersionSwitch: (): CapabilityResult<LegacyVersionSwitchSpec | null> =>
    unsupported(null, '当前部署形态不提供版本切换'),
  openExternal: () => unsupported(null, '当前运行环境暂不支持打开外部链接'),
  // 任务节点联动统一切真实会话路由：URL 与左侧 Bot/群、Session 选中态由既有
  // 路由 hydration 同源更新；TaskPanel 的跨会话保活由 taskConversationNavigationStore 编排。
  navigateToConversation: (target: TaskSessionJumpTarget): CapabilityResult<null> => {
    if (!target.sessionId) {
      return unsupported(null, '会话跳转目标缺少 sessionId');
    }
    const isGroupTarget = target.kind === 'group' || target.sessionId.startsWith('bcs_grp_');
    const routeUrl = target.routeUrl
      ? normalizeTaskConversationRouteUrl(target.routeUrl)
      : isGroupTarget
      ? getCollaborationGroupConversationUrl(target.groupId ?? null, target.sessionId)
      : getCollaborationBotConversationUrl(target.botId ?? '', target.sessionId);
    if (!routeUrl) return unsupported(null, '会话跳转地址不是受支持的站内会话路由');

    useTaskSidePanelStore.getState().closeLinkedSession();
    const currentUrl =
      typeof window === 'undefined'
        ? ''
        : `${window.location.pathname}${window.location.search}${window.location.hash}`;
    if (currentUrl === routeUrl) return { status: 'available', value: null };

    // 懒 require umi history:静态 import 会把 @umijs/max 拉进 jest 依赖图(esbuild 环境不变量崩),
    // 且 capability 求值频率低;只在真正发生路由跳转时取模块。
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const umiHistory = (require('@umijs/max') as { history: { push: (url: string) => void } }).history;
    umiHistory.push(routeUrl);
    return { status: 'available', value: null };
  },
  // Open Core 默认路由重定向：当前无收敛项——/space-admin、/ticket-center 由页面级 getAdminSections
  // 守卫（阿里云形态 spaces=false 时 SpaceAdmin 页 replace 回落 /ticket-center），不在运行期重定向。
  // 返回 null。internal overlay 仍显式 override 为 null 作为防御性回归护栏（见 src/extensions/internal.ts）。
  getRuntimeRouteRedirect: () => ({ status: 'available', value: null }),
  getCurrentOpenApiUserId: (context) => {
    const normalized = normalizeOpenApiUserId(context?.activeIdentityId);
    if (!normalized) return unsupported(undefined, '缺少当前用户身份');
    return { status: 'available', value: normalized };
  },
  // Open Core（oauth-provider 策略）：优先用 /auth/user 解析的外部登录用户（externalAuthStore.user）；
  // 未登录回退 listMyBots me（listMyBots human[0]）。不读 cookie/__TERN__/内部 URL（internal overlay 覆盖）。
  getHumanIdentity: () => {
    const oauthUser = useExternalAuthStore.getState().user;
    if (oauthUser) {
      return {
        status: 'available',
        value: {
          userId: oauthUser.userId,
          displayName: oauthUser.displayName,
          avatarUrl: oauthUser.avatarUrl,
          online: true,
        },
      };
    }
    const { identities } = useWorkspaceStore.getState();
    const me = identities.find((i) => i.kind === 'user') ?? identities[0] ?? null;
    if (!me) return { status: 'available', value: null };
    const userId = resolveOpenApiUserId(me.id).trim();
    if (!userId) return { status: 'available', value: null };
    const identity: HumanIdentity = {
      userId,
      displayName: me.displayName,
      avatarUrl: me.avatarUrl,
      online: me.online,
    };
    return { status: 'available', value: identity };
  },
  // Open Core 使用 /auth/user 的 name/user_id 展示用户身份，不展示内部组织部门信息。
  getUserProfilePresentation: (): CapabilityResult<UserProfilePresentation> => ({
    status: 'available',
    value: { preferAuthenticatedUserProfile: true, showDepartment: false },
  }),
  // Open Core 无雨燕配置数据源 → 版本发布说明不支持（菜单不渲染该项）。
  getReleaseNotesCapability: (): CapabilityResult<ReleaseNotesCapability | null> => ({
    status: 'available',
    value: null,
  }),
  // 产品引导（新版助手）：内源专属功能，Open Core 无此能力（入口不渲染、浮层不挂载）。
  getGuideAssistant: (): CapabilityResult<GuideAssistantSpec | null> => ({
    status: 'available',
    value: null,
  }),
  // Open Core 无员工目录数据源 → 员工搜索不支持（添加成员弹窗降级为手填工号）。
  getUserSearchCapability: (): CapabilityResult<UserSearchCapability | null> => ({
    status: 'available',
    value: null,
  }),
  // Open Core 无内部 AntMonitor 监控大盘数据源 → 平台指标回退静态占位 4 区（PlatformMetricsPanel mock）。
  getMetricsDashboard: (): CapabilityResult<MetricsDashboardSpec> => ({
    status: 'available',
    value: { url: null },
  }),
  // Open Core 不暴露内部应用 Coding 帮助视频；internal overlay 注入真实资源。
  getAppCodingYuqueTokenGuideVideoUrl: (): CapabilityResult<string | null> => ({
    status: 'available',
    value: null,
  }),
  // Open Core 不依赖内部 CodeFuse 模型目录；内部 overlay 注入老版模型接口。
  getCodefuseModelsUrl: (): CapabilityResult<string | null> => ({
    status: 'available',
    value: null,
  }),
  // Open Core 无内源运营配置：模型列表不渲染徽标。
  getModelBadge: (): CapabilityResult<BotModelBadge | null> => ({ status: 'available', value: null }),
  getAgentCodingInternalResources: (): CapabilityResult<AgentCodingInternalResources> => ({
    status: 'available',
    value: {
      templateFactoryUrl: null,
      imageManualUrl: null,
      imageBuildUrl: null,
      workflowRepositoryBaseUrl: null,
      codefuseTokenUrl: null,
      antCodeProjectsApiUrl: null,
      antCodeProjectBaseUrl: null,
      xiaojinCodeProjectsApiUrl: null,
      xiaojinCodeProjectBaseUrl: null,
    },
  }),
  // Open Core 无内网 antwork 照片服务数据源 → 成员头像返回 null，成员行 UI 回退首字母占位。
  // 真实 URL 拼接只在 internal overlay（src/extensions/internal.ts，.internal-paths 剥离）。
  getMemberAvatarUrl: (): CapabilityResult<string | null> => ({ status: 'available', value: null }),
  // Open Core 默认走外部 OAuth provider 登录（开源部署 = 外部用户，无 ACE）；internal overlay 覆盖为 'ace-gateway'（员工）。
  getLoginStrategy: (): CapabilityResult<LoginStrategy> => ({
    status: 'available',
    value:
      typeof TEAMCLAW_LOGIN_STRATEGY !== 'undefined' && TEAMCLAW_LOGIN_STRATEGY === 'ace-gateway'
        ? 'ace-gateway'
        : 'oauth-provider',
  }),
  // Open Core 默认按构建变量识别运行环境；变量缺失时沿用 PRE，不在公开源码写入部署域名。
  getRuntimeEnvironment: (): CapabilityResult<RuntimeEnvironment> => ({
    status: 'available',
    value: typeof TEAMCLAW_DEV_ENV !== 'undefined' ? TEAMCLAW_DEV_ENV : 'PRE',
  }),
  // Open Core（=阿里云外部生产形态）默认激活邀请码门禁——gate 为产品对外准入控制（登录后未绑码则弹不可关闭输入弹窗）。
  // internal overlay 覆盖为 'disabled'（员工形态，ACE 后端无邀请码端点）。门禁生效性由 getLoginStrategy + 本 capability 双门控。
  getInviteCodeGatePolicy: (): CapabilityResult<InviteCodeGatePolicy> => ({ status: 'available', value: 'enabled' }),
  // Open Core 默认走 openapi 公开面；本地排障可通过 TEAMCLAW_TASK_API_BASE 切到 /api/v1 直连 Task Engine。
  // internal overlay 仍可覆盖本 capability，生产默认行为不变。
  getTaskApiBase: (): CapabilityResult<string> => ({ status: 'available', value: configuredTaskApiBase() }),
  // 社区 BBS 已发布到 collaboration task 公开面：
  // Topic 前缀为 /openapi/v1/collaboration/tasks/bbs/topics；订阅列表为
  // /openapi/v1/collaboration/tasks/bbs/browse-subscriptions；单 Bot CRUD 为
  // /openapi/v1/collaboration/tasks/bots/{id}/bbs/browse-subscription。
  getBbsApiBase: (): CapabilityResult<string> => ({
    status: 'available',
    value: `${configuredTaskApiBase()}/bbs/topics`,
  }),
  // Open Core / 开源部署:api-key 直发消息,无 secbaas per-bot 授权闭环 → grant/revoke 短路 no-op,开关只写 BCS task_claim_mode。
  // internal overlay 覆盖为 'secbaas-relay'(经 secbaas 透传人类 Cookie 授权 api-key 调某 bot)。
  getTaskClaimGrantStrategy: (): CapabilityResult<TaskClaimGrantStrategy> => ({ status: 'available', value: 'skip' }),
  // Open Core 默认不暴露内部侧栏导航项（能力工坊/能力市场），符合 open-core-export-plan §5.2
  // 「导航中的内部入口」按开源模式分隔的强约束。internal overlay 经 extensions/internal.ts 覆盖注入。
  getInternalNavigationItems: () => ({ status: 'available', value: [] }),
  // Open Core 默认 null = 沿用 shell/navigation 基线导航数组（不 import 该模块，避免依赖环）；
  // collab 形态经 src/extensions/collab.ts 覆盖为三项。
  getPrimaryNavigationItems: () => ({ status: 'available', value: null }),
  // Open Core 默认不收录内部 route meta（/capability-workshop/*、/market/* 已从 routeMetaList 剥离）。
  getInternalRouteMetas: () => ({ status: 'available', value: [] }),
  // Open Core 引擎可选清单：OpenClaw + 原生 Claude Code 直建入口（阿里云部署依赖原生 claude_code
  // 引擎展示与创建，不可删除）。AgentCoding（管理 CC 模板创建）仍仅由 internal overlay 注入。
  // 引擎领域映射规则属后端契约事实，保留在领域层全量，不随本清单收窄。
  getBotEngineOptions: (): CapabilityResult<BotEngineOption[]> => ({
    status: 'available',
    value: [
      {
        value: 'openclaw',
        label: 'OpenClaw',
        description: '通用 AI 对话助手，适用于日常工作与知识问答',
        icon: Bot,
      },
      {
        value: 'claude_code',
        label: 'Claudecode引擎-原生',
        cardLabel: 'Claude Code',
        description: '原生 Claude Code 引擎',
        icon: Terminal,
      },
    ],
  }),
  // Open Core / 阿里云不具备内部 SkillCenter 与能力工坊产品入口，只展示用户自己的 Skill。
  getBotSkillPickerSources: () => ({ status: 'available', value: ['mine'] }),
  getBotSkillPickerDetailUrl: () => ({ status: 'unsupported', value: null }),
  // Open Core 无内部 MCP/CLI 市场门户，弹窗卡片不渲染外部详情链接（internal overlay 注入）。
  getBotMcpPickerDetailUrl: () => ({ status: 'unsupported', value: null }),
  getBotCliPickerDetailUrl: () => ({ status: 'unsupported', value: null }),
  getBotEditorPanels: () => ({ status: 'available', value: [] }),
  getConversationComposer: () => ({ status: 'available', value: null }),
  getUserMessagePresentation: () => ({ status: 'available', value: null }),
  getBotMcpPickerEnabled: () => ({ status: 'available', value: false }),
  // Open Core 默认全量来源（与既有硬编码 Segmented 行为一致，零变化）；
  // 部署 overlay 可收窄（见 types.getBotMcpPickerSources 契约）。
  getBotMcpPickerSources: () => ({ status: 'available', value: ['internal', 'open-platform'] }),
  // Open Core 品牌：Avernet（横版 wordmark 用于页头；方版 mark 备用于登录/空态方形场景）。
  getProductBrand: (): CapabilityResult<ProductBrand> => ({
    status: 'available',
    value: { name: 'Avernet', Logo: AvernetWordmarkLogo, loginWordmark: AvernetMarkLogo },
  }),
  // Open Core（阿里云部署）初始化个人空间需在 body 携带 skipSC:true；internal overlay 覆盖为 {}
  // （内部后端不消费该字段，保持历史空 body 契约）。
  getPersonalSpaceInitOptions: (): CapabilityResult<PersonalSpaceInitOptions> => ({
    status: 'available',
    value: { skipSC: true },
  }),
  // Open Core（外部部署）提供 Bot 自助接入；internal overlay 覆盖为 false，内部形态不展示入口。
  getBotRegistrationEnabled: (): CapabilityResult<boolean> => ({
    status: 'available',
    value: true,
  }),
  getAdditionalBotRegistrationPanels: () => ({ status: 'available', value: [] }),
  getOpenClawRegistrationEnabled: () => ({ status: 'available', value: true }),
  getDeepSeekHarnessOnboardingCommand: () => ({ status: 'available', value: null }),
  getDeepSeekHarnessRegistrationEnabled: () => ({ status: 'available', value: true }),
  getDeepSeekHarnessRegistrationGuideUrl: () => {
    const runtime =
      typeof window === 'undefined'
        ? undefined
        : (window as { AVERNET_RUNTIME_CONFIG?: { DSH_REGISTRATION_GUIDE_URL?: string } }).AVERNET_RUNTIME_CONFIG;
    const value = runtime?.DSH_REGISTRATION_GUIDE_URL?.trim();
    if (!value) return { status: 'available', value: null };
    try {
      const url = new URL(value);
      if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password) {
        return { status: 'available', value };
      }
    } catch {
      // Invalid optional deployment links must not block the inline onboarding steps.
    }
    return { status: 'available', value: null };
  },
  getQwenWorkBotRegistrationConfig: (bcsEndpoint) => {
    const runtime =
      typeof window === 'undefined'
        ? undefined
        : (window as { AVERNET_RUNTIME_CONFIG?: { QWENWORK_PROVIDER_SLUG?: string } }).AVERNET_RUNTIME_CONFIG;
    const providerSlug = (
      runtime?.QWENWORK_PROVIDER_SLUG ?? (typeof QWENWORK_PROVIDER_SLUG === 'string' ? QWENWORK_PROVIDER_SLUG : '')
    ).trim();
    return {
      status: providerSlug && bcsEndpoint ? 'available' : 'unsupported',
      value: { providerSlug, apiUrl: bcsEndpoint },
    };
  },
  getQwenWorkBridgeInstallation: () => ({ status: 'available', value: null }),
  // Open Core（外部部署）不启用 Poolab 接入：返回 null → BotRegistrationDialog 不渲染 Poolab Tab，
  // PoolabRegistrationPanel 也不会被触及。internal overlay 覆盖为真实脚本/指南 URL。
  getPoolabBridgeInstallation: () => ({ status: 'available', value: null }),
  // Open Core（外部部署）暂不提供群高级配置与内部渠道绑定能力，避免展示不可用配置并发起无效请求。
  getGroupAdvancedConfigEnabled: (): CapabilityResult<boolean> => ({
    status: 'available',
    value: false,
  }),
  // 组织目录是独立数据面，不由身份展示偏好决定；内部全量形态显式开启。
  getOrganizationDirectoryEnabled: (): CapabilityResult<boolean> => ({ status: 'available', value: false }),
  // 引擎目录只用于标签补充；BCN-only collab 在装配根关闭该可选依赖。
  getCollaborationBotEngineLabelEnabled: (): CapabilityResult<boolean> => ({ status: 'available', value: true }),
  // Open Core（外部部署）不提供组织目录限制公开能力；两个公开 audience 仅保留“不公开/全部公开”。
  getRestrictedPublicationScopeEnabled: (): CapabilityResult<boolean> => ({
    status: 'available',
    value: false,
  }),
  // Open Core 不提供组织免审批策略，仅保留无需审批和全部审批。
  getPartialFriendApprovalEnabled: (): CapabilityResult<boolean> => ({
    status: 'available',
    value: false,
  }),
  // Open Core（外部部署）不提供发布审批分组：通用配置弹窗仅保留协作配置分组（collab-permission-entry-migration）。
  getGeneralConfigPublishApprovalEnabled: (): CapabilityResult<boolean> => ({
    status: 'available',
    value: false,
  }),
  // Open Core（阿里云部署）壳层可见性：展示页头通知中心（notificationBell=true）与
  // 侧栏品牌区搜索入口（globalSearch=true），不展示侧栏空间切换器（spaceSwitcher=false）；
  // 空间数据链路（initSpaceContext / 默认个人空间）与此开关无关，不受本默认值影响。
  // internal overlay 覆盖为三项全 true（extensions/internal.ts）。
  // BCS-only 部署形态经同一 publicBotBackendEnabled() 决策隐藏铃铛：Backend 可选增强关闭时
  // 铃铛不挂载，未读轮询随 AppSidebar 条件挂载自然停止（不在 notification service 捕获 404 伪装禁用）。
  // 注：原 adminEntry 已随【管理后台】导航项退役移除（split-admin-space-ticket-pages）。
  getPublicBotBackendEnabled: publicBotBackendEnabled,
  getDiscoveryExpertsEnabled: () => ({ status: 'available', value: true }),
  getCollabFriendRequestsEnabled: () => ({ status: 'available', value: false }),
  getShellVisibility: (): CapabilityResult<ShellVisibility> => ({
    status: 'available',
    value: { spaceSwitcher: false, notificationBell: publicBotBackendEnabled(), globalSearch: true },
  }),
  // Open Core 空间上下文双初始化（挂载 ensurePersonalSpaceOnAppEntry + Bot 分组 initSpaceContext）
  // 默认开启（现状行为零变化）；collab 装配（src/extensions/collab.ts）覆盖为 false，
  // 两条链路在请求发起前整体短路。与 spaceSwitcher 可见性开关正交（见 AppShell 消费用例）。
  getSpaceContextInitializationEnabled: () => ({ status: 'available', value: true }),
  // Open Core bot 授权补偿照常（现状行为零变化）；collab 装配（src/extensions/collab.ts）覆盖为 false。
  getBotGrantReconciliationEnabled: () => ({ status: 'available', value: true }),
  // Open Core（阿里云部署）管理后台页内分区：隐藏【空间管理】Tab、仅保留【通知中心】
  // （管理后台入口已开放，空间管理收敛在页内完成；空间数据链路不受影响）。
  // internal overlay 覆盖为 { spaces:true, workOrders:true }（extensions/internal.ts），内部形态两 Tab 均在。
  getAdminSections: (): CapabilityResult<AdminSections> => ({
    status: 'available',
    value: { spaces: false, workOrders: true },
  }),
  // Open Core 无多实例范围概念:对话菜单不渲染实例行,会话取数不限定实例(行为不变)。
  getConversationInstanceScope: (): CapabilityResult<ConversationInstanceScopeCapability | null> => ({
    status: 'available',
    value: null,
  }),
  // Open Core 没有 AIXCoding 微应用货源:Coding Bot 会话可选择,但工作区显式提示未配置。
  getCodingBotConversationHost: (): CapabilityResult<CodingBotConversationHost | null> => ({
    status: 'available',
    value: null,
  }),
  // SPM 埋点 adapter(add-spm-tracking):Open Core 默认 no-op——零上报、
  // 不加载任何埋点 SDK;internal overlay 注入真实 Tracert 实现(码表在 overlay 侧维护,
  // 开源仓库只见语义点位常量 src/tracking/points.ts)。
  trackerAdapter: {
    click: () => {},
    expo: () => {},
    config: () => {},
  },
  // 性能打点桥:Open Core 默认 no-op——actionStart 恒返回 null(消费方持 null 句柄
  // 即可跳过全部后续标记),mark 系列全静默;internal overlay 注入真实采集实现。
  perfTelemetry: {
    actionStart: () => null,
    markStreamExpected: () => {},
    markFirstFeedback: () => {},
    actionEnd: () => {},
    markRequestReady: () => {},
    markElementReady: () => {},
    markStreamBodyRoot: () => {},
    markStreamPhase: () => {},
    markBodyRenderComplete: () => {},
  },
};
