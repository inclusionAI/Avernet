import type { BotEditorSkill } from '@/domain/botEditor';
import type { ConversationSessionRequestRange } from '@/domain/conversation';
import type { BotHealthCapability } from '@/domain/botHealthCheck';
import type {
  CodingBotSessionArchiveItem,
  CodingBotSessionArchiveRestoreRequestSummary,
  CodingBotSessionArchiveRestoreStatus,
  CodingBotSessionArchiveSource,
  CodingBotSessionArchiveAvailability,
  CodingBotSessionArchivePreviewMessage,
  CodingBotSessionArchivePreviewResult,
  CodingBotRestoredSessionItem,
  ConversationSessionArchiveListState,
} from '@/domain/conversation';
import type { SessionStatusPresentation } from '@/domain/conversation/sessionStatusProtocol';
import type { NavigationItem } from '@/shell/navigation';
import type { RouteMeta } from '@/shell/routeMeta';
import type { ComponentType } from 'react';
import type { ConversationComposerProps } from './conversationComposer';
import type { UserMessagePresenter } from './userMessagePresentation';

export interface BotEditorPanelContext {
  botId: string;
  ownerId: string;
  spaceId: string;
  editable: boolean;
  serviceMode: import('@/domain/botWorkshop').BotServiceMode;
  runtimeStage?: 'draft' | 'verify' | 'online';
}
export interface BotEditorPanelExtension {
  id: string;
  label: string;
  Icon: ComponentType<{ className?: string }>;
  Panel: ComponentType<BotEditorPanelContext>;
}

export type CapabilityStatus = 'available' | 'unsupported';

/**
 * SPM 埋点上报 adapter（add-spm-tracking）。
 * 开源侧消费方只经 `Tracert` facade（src/utils/tracert.ts）传「语义点位常量」
 * （src/tracking/points.ts 声明，值为平台注册的中文点位名），不出现任何 SPM 码；
 * Open Core 默认 no-op（不上报、不加载任何 SDK），internal overlay 注入真实实现
 * （语义常量 → c/d 码映射由 overlay 的 src/internal/tracking 维护，经 window.Tracert 上报）。
 * 接口必须全同步吞错：埋点失败绝不影响业务主流程。
 */
export interface TrackerAdapter {
  /** 手动点击上报；params 为平台点位注册过的扩展参数（bot_id/session_id 等）。 */
  click: (pointKey: string, params?: Record<string, unknown>) => void;
  /** 手动/区块曝光上报；页面级 PV 由 B 位机制自动采集，不走本接口。 */
  expo: (pointKey: string, params?: Record<string, unknown>) => void;
  /** 运行期重配（如临时切换 B 位；常规流程由插件按路由 spmBPos 自动维护，业务不主动调用）。 */
  config: (options: Record<string, unknown>) => void;
}

export interface CapabilityResult<T> {
  status: CapabilityStatus;
  value: T;
  reason?: string;
}

/**
 * 性能打点桥。消费方按"事实回执"语义调用：动作发起/首反馈/终结、核心数据可用、
 * 核心元素就绪；耗时统计、采样、预算判定、归因全部由 capability 实现方自持。
 * 接口必须全同步吞错：打点绝不影响业务主流程（对齐 `TrackerAdapter` 契约）。
 *
 * - `actionStart` 返回 null = 采集未启用/本导航未命中采样，调用方后续可安全省略所有标记。
 * - 句柄对消费方不透明；一次动作生命周期内持有并回传即可。
 */
export interface PerfTelemetry {
  /**
   * 交互动作开始（如 'send_msg'；action 为产品语义常量）。返回动作句柄或 null。
   * dims：产品维度切分（入口/标注等，进 business_dims 只做看板切分）——与
   * sessionKey 的推断语义分开（sessionKey 参与会话视角归因）。
   */
  actionStart: (
    action: string,
    context?: { sessionKey?: string; dims?: Record<string, string | number | boolean> },
  ) => string | null;
  /** 声明该动作伴随流式响应（实现方据此观测流时延；无流动作不调）。 */
  markStreamExpected: (handle: string) => void;
  /**
   * UI 观测级流相位回执：dispatched（发送时刻）/ first-chunk（首条对方消息增量）/
   * completed（请求终了）。WS 传输场景网络层不可见时的流时延兜底口径；
   * fetch-SSE 场景由实现方仲裁（网络精度优先，UI 相位让位，不会双计）。
   * 时刻由实现方自取，消费方只报语义相位。
   */
  markStreamPhase: (handle: string, phase: 'dispatched' | 'first-chunk' | 'completed') => void;
  /** 首个可见反馈（用户可感知的 UI 变化，如消息上屏）。 */
  markFirstFeedback: (handle: string) => void;
  /** 动作终结。failStage 为实现方约定的失败分段词表（如 'request' | 'render'）。 */
  actionEnd: (handle: string, terminal: 'success' | 'failed' | 'cancelled', failStage?: string) => void;
  /**
   * 最终正文渲染完成回执（Q0"完整回复"口径的 response_visible_end 端内侧）。
   * 幂等：首个有效调用置值，后续 no-op；须在动作终结前调用（终结后传出 no-op）。
   */
  markBodyRenderComplete: (handle: string) => void;
  /** 核心数据接口成功回执：业务确认数据"真的可用"时调（空态也须确认过请求成功）。 */
  markRequestReady: (key: string) => void;
  /** 核心元素渲染就绪回执（键由消费方按页面语义命名，实现方按契约集匹配）。 */
  markElementReady: (key: string) => void;
  /**
   * 声明流式正文渲染根（消息列表容器，send 动作的正文观察由实现方自动开合）。
   * ref callback 语义：node 非空即登记；实现方自持"最新根"策略处理多实例与卸载
   * （观察生命周期不归消费方管理，卸载传 null 由实现方择策处理）。
   */
  markStreamBodyRoot: (root: Element | null) => void;
}

export interface RuntimeRouteContext {
  pathname: string;
}

export interface CurrentUserContext {
  activeIdentityId?: string | null;
}

/**
 * 应用运行环境语义。用于运行时按部署形态切换公开/内部行为；具体识别规则由 capability 注入。
 * Open Core 无需感知内部域名，internal overlay 可以安全实现平台级识别。
 */
export type RuntimeEnvironment = 'LOCAL' | 'DEV' | 'PRE' | 'PROD';

/**
 * 当前登录 human 用户身份。由 `getHumanIdentity` 契约解析，AccountBadge 等只读消费。
 * - userId：OpenAPI user_id（去 human_ 前缀，对齐 resolveOpenApiUserId）
 * - displayName：花名/昵称（用于展示）
 * - avatarUrl：头像 URL；缺省时 UI 走渐变圆兜底
 * - online：在线状态快照（不做实时推送）
 */
export interface HumanIdentity {
  userId: string;
  displayName: string;
  avatarUrl?: string;
  online: boolean;
}

/**
 * 帮助菜单外链项。openExternal capability 负责打开 href（内部 overlay 用平台 scheme/新开页）。
 * - group=manual：用户手册；group=robot：答疑机器人；group=product：产品获取（TUI/移动端/桌面端）
 * - icon：菜单图标语义键，HelpMenu 内部映射到 lucide 图标（避免在此层依赖具体图标库）
 * Open Core 默认 []（defaultCapabilities），内网 URL 经 internal overlay 注入，不进 Open Core 产物。
 */
export interface HelpLink {
  label: string;
  href: string;
  description?: string;
  icon?: 'manual' | 'robot' | 'tui' | 'mobile' | 'desktop';
  group: 'manual' | 'robot' | 'product';
}

/**
 * 任务副屏 V2 会话联动目标(P4,spec §3.2):节点 → 关联会话跳转。
 * kind=group 应尽量带 groupId；kind=bot/friend 应尽量带 botId。
 * Open Core 默认实现通过真实站内路由切换，使 URL、目录选中态与消息内容保持一致。
 */
export interface TaskSessionJumpTarget {
  sessionId: string;
  /** 根节点恢复任务最初宿主会话时使用的精确站内地址。 */
  routeUrl?: string;
  kind: 'group' | 'bot' | 'friend' | 'unknown';
  groupId?: string | null;
  botId?: string | null;
}

/**
 * 版本发布说明数据（用户须知 + 新版本内容）。由 ReleaseNotesCapability.load 异步拉取，
 * 数据源为内部雨燕配置（teamclaw-release-note_*）。富文本 HTML 来自受信运营平台，UI 用
 * 受约束的富文本渲染器展示。Open Core 无此数据源 → capability 返回 null（菜单不展示该项）。
 */
export interface ReleaseNotesData {
  version?: string;
  date?: string;
  /**
   * 发布标识（可选）：内源实现为 version + date + 内容指纹的组合 stamp，用于精确感知
   * 「内容更新但标识未改」的配置单变更；未提供时消费方回退以 date 为标识比对已读。
   */
  stamp?: string;
  userReadmeHtml?: string;
  releaseNoteHtml?: string;
}

/**
 * 版本发布说明能力。Open Core 返回 null（不支持）；internal overlay 提供实现：
 * - load()：拉雨燕配置，失败/空返回 null（UI 降级「暂无内容」）
 * - markSeen(stamp)：用户「主动关闭」Modal（按钮/ESC/遮罩统一收口）后写入 localStorage
 *   记录已读标识，清除菜单红点（2026-11-10 已读语义拍板：打开不写已读）
 */
export interface ReleaseNotesCapability {
  load(): Promise<ReleaseNotesData | null>;
  markSeen(stamp: string): void;
  /** 读取用户已读版本发布说明的标识记录；null=未读（菜单显示红点）。 */
  getSeenDate(): string | null;
}

/**
 * 产品引导（新版助手）能力插槽。Open Core 返回 null（常驻入口不渲染、浮层不挂载，零行为）；
 * internal overlay 提供实现：
 * - Entry：侧栏底部常驻入口按钮（AppSidebar 渲染；静默关闭欢迎弹层时短暂高亮）
 * - Overlay：全局浮层聚合（欢迎弹层 / 助手面板 / 分步引导，AppShell 挂载）
 */
export interface GuideAssistantSpec {
  Entry: ComponentType;
  Overlay: ComponentType;
}

/**
 * 员工目录搜索结果（Open Core 领域模型，已剥离 Antbu 原始字段，通过 DTO-leak 门禁）。
 * 由 getUserSearchCapability 在内部 overlay 经 antbuservice 搜索后映射得到。
 * Open Core 默认 null（无员工目录数据源）。userId=工号(staffNo)，作为 addSpaceMember
 * 的 member_user_id；displayName=花名/真名，用于头像与标题。
 */
export interface SearchedUser {
  /** 工号(=staffNo)，空间成员接口的 user_id */
  userId: string;
  /** 展示名(花名/真名)，用于头像与标题 */
  displayName: string;
  /** 花名，优先于 realName 展示 */
  nickName?: string;
  /** 真名 */
  realName?: string;
  /** 邮箱，次要展示 */
  email?: string;
}

/**
 * 员工目录搜索能力：按花名/工号/邮箱模糊搜索 Antbu 员工目录。
 * Open Core 默认 null（无员工目录数据源，添加成员弹窗降级为手填工号）；
 * internal overlay 经 src/extensions/internal.ts 注入真实 antbuservice 调用
 * （内部 URL/cookie 仅存在于已剥离的 internal.ts，不进 Open Core 产物）。
 */
export interface UserSearchCapability {
  /** 按关键词搜索员工；关键词为空或目录不可达时返回 []（不抛到 UI）。 */
  search(keyword: string): Promise<SearchedUser[]>;
}

/**
 * 平台指标大盘能力。
 * - url 非空（internal overlay）：AntMonitor 监控大盘 iframe URL，「平台指标」抽屉内嵌入展示（复刻旧 ocb 指标大盘）；
 *   URL 仅存在于内部 overlay（src/internal/help/metricsDashboardCapability.ts），不进 Open Core 产物。
 * - url 为 null（Open Core 默认）：无内部 AntMonitor 数据源，UI 回退静态占位 4 区（PlatformMetricsPanel mock）。
 */
export interface MetricsDashboardSpec {
  /** AntMonitor 监控大盘 URL；null 表示当前形态无大盘数据源，UI 走静态占位回退。 */
  url: string | null;
}

/**
 * 登录策略：决定未登录处置走「ACE 网关登录」还是「外部 OAuth provider 登录」。见 `getLoginStrategy` capability。
 * - `ace-gateway`：员工，跑在 ACE + Tern 后；未登录由 ACE 网关体触发硬跳转（`gateway-login-redirect`）。
 * - `oauth-provider`：Open Core / 外部用户；经 `/auth/*` OAuth provider 登录，拿 `bcs_session` 会话。
 * Open Core 默认 `oauth-provider`；internal overlay 经 `src/extensions/internal.ts` 覆盖为 `ace-gateway`。
 */
export type LoginStrategy = 'ace-gateway' | 'oauth-provider';

/**
 * 邀请码门禁策略（仅外部 `oauth-provider` 形态生效，配合 `getLoginStrategy` 双门控）：
 * - `enabled`：对接后端邀请码准入门禁——登录建身份后未绑码则弹不可关闭输入弹窗，提交有效码后解锁。
 *   Open Core 默认（=阿里云外部生产形态，gate 为产品对外准入控制，对齐既有「Open Core 默认即外部形态」约定）。
 * - `disabled`：不激活门禁（不主动查 `/me`、不弹窗）。internal overlay（员工形态，ACE 后端无邀请码端点）。
 * 反应式识别后端 `invite_code_required` 403 仍无条件于 `oauth-provider` 下生效（不受本 capability 约束，作安全网）。
 * 同步签名，不发请求。
 */
export type InviteCodeGatePolicy = 'enabled' | 'disabled';

/**
 * 任务认领授权策略：决定「任务认领」开关的 grant/revoke 是否经 secbaas 做 per-bot api-key 授权。
 * - `secbaas-relay`：内部部署，api-key 须经 secbaas `allowed-bots/grant` 授权才能调某 bot；grant/revoke 透传人类 Cookie(spanner) 到 secbaas。
 * - `skip`：Open Core / 开源部署，api-key 直发消息无需 per-bot 授权（secbaas 链路不通且无必要）；grant/revoke 短路 no-op，开关只写 BCS `task_claim_mode`。
 * Open Core 默认 `skip`；internal overlay 经 `src/extensions/internal.ts` 覆盖为 `secbaas-relay`。
 */
export type TaskClaimGrantStrategy = 'skip' | 'secbaas-relay';

/**
 * Bot 工坊引擎「可选清单」单项（筛选下拉、创建弹窗共用）。value 与后端 engine 字段
 * 字符串契约一致（openclaw/aicoding/hermes/teclaw），label 为两处消费方
 * 共用的展示文案。选项见 `getBotEngineOptions` capability。
 */
export type BotEngineOptionTag = 'beta' | 'pro';

export interface BotEngineOption {
  value: string;
  label: string;
  /** 创建弹窗卡片短文案；筛选下拉继续读取 label。 */
  cardLabel?: string;
  /** 创建弹窗卡片描述。 */
  description?: string;
  /** 创建弹窗卡片图标。 */
  icon?: ComponentType<{ className?: string }>;
  /** 可选展示角标；本期引擎清单默认不配置。 */
  tag?: BotEngineOptionTag;
  /** 声明该引擎在创建弹窗中需要展开的专属面板。 */
  createPanel?: 'agent-coding';
}

/** Bot 编辑页添加 Skill 时允许展示的来源。 */
export type BotSkillPickerSource = 'market' | 'workshop' | 'mine';

/**
 * Bot 编辑页添加 MCP 时允许展示的一级来源（弹窗 Segmented 选项由
 * `getBotMcpPickerSources` 驱动，组件不得硬编码）。
 */
export type BotMcpPickerSource = 'internal' | 'open-platform';

/** 仅 Internal Overlay 提供的 Agent Coding 外部资源；Open Core 全部为 null。 */
export interface AgentCodingInternalResources {
  templateFactoryUrl: string | null;
  imageManualUrl: string | null;
  imageBuildUrl: string | null;
  workflowRepositoryBaseUrl: string | null;
  codefuseTokenUrl: string | null;
  antCodeProjectsApiUrl: string | null;
  antCodeProjectBaseUrl: string | null;
  xiaojinCodeProjectsApiUrl: string | null;
  xiaojinCodeProjectBaseUrl: string | null;
}

/**
 * 产品品牌语义（名称/页头 Logo/登录视觉）。Open Core 业务代码 不得硬编码产品名或
 * logo 实现，统一经 `getProductBrand` 解析；internal overlay 注入 TeamClaw 现状视觉。
 * Logo 用组件承载：字符串 URL 表达不了内部「色块 + 图标」组合样式，且把形态差异
 * 完全封进 overlay 文件，将来新增形态零消费方改动。
 */
export interface ProductBrand {
  /** 产品名；运行时品牌文案（弹窗标题/欢迎语/toast）以插值消费。 */
  name: string;
  /**
   * 页头品牌视觉组件（接收 className 控制尺寸）。
   * compact：侧栏 rail 等窄容器的紧凑锁版（约 24px mark + 小字号字标）；
   * 不消费该语义的形态实现可安全忽略（可选参数，不影响赋值兼容）。
   * markOnly：仅渲染图形 mark、不渲染字标——收起态 rail（w-14 容器宽度低于
   * compact 锁版预算）等图标位使用；带字标锁版的形态必须消费该语义，
   * 否则字标被容器挤压 truncate 成省略号残迹。
   */
  Logo: ComponentType<{ className?: string; compact?: boolean; markOnly?: boolean }>;
  /** 登录态/空态视觉组件（可选，如方版 mark）；缺省时 UI 回退 Logo。 */
  loginWordmark?: ComponentType<{ className?: string }>;
}

/**
 * 个人空间初始化接口的附加 body 选项（部署形态差异收口）。后端
 * /openapi/v1/bots/spaces/personal/initialize 的 body 契约随部署形态不同：
 * - Open Core（阿里云部署）：后端要求 body 携带 skipSC:true 才能完成初始化；
 * - 内部版：后端不消费该字段，不追加（保持历史「请求体为空」契约）。
 * Open Core 默认 { skipSC: true }（defaultCapabilities）；internal overlay 覆盖为 {}。
 */
export interface PersonalSpaceInitOptions {
  /** 阿里云部署形态后端要求的标志位；内部版不传。 */
  skipSC?: boolean;
}

/**
 * 壳层入口形态级可见性（见 `getShellVisibility` capability）。
 * - `spaceSwitcher`：侧栏管理区域底部的空间切换器（隐藏不影响 initSpaceContext 空间数据链路）
 * - `notificationBell`：页头右上角通知中心（未读轮询随组件不挂载自然停止）
 * 注：原 `adminEntry` 已随【管理后台】导航项退役移除（split-admin-space-ticket-pages：
 * 管理域拆分至 /space-admin、/ticket-center 独立路由，不占导航位；形态开关归 getAdminSections）。
 */
export interface ShellVisibility {
  spaceSwitcher: boolean;
  notificationBell: boolean;
}

/**
 * 管理后台页内分区（Tab）形态级可见性（见 `getAdminSections` capability）。
 * - `spaces`：【空间管理】Tab（空间卡片/创建/成员管理视图）
 * - `workOrders`：【通知中心】Tab（标识符沿用 `workOrders`，与后端 work-orders 端点对齐）
 * Open Core（阿里云部署）默认 `{ spaces:false, workOrders:true }`——管理后台入口开放后，
 * 仅暴露通知中心，空间管理 Tab 收敛（空间数据链路不受影响）；internal overlay 覆盖为全 true。
 * 消费方（`src/pages/Admin`）按本结果过滤 Tab 与默认/深链回退，MUST NOT 以 `if (isInternal)` 替代。
 */
export interface AdminSections {
  spaces: boolean;
  workOrders: boolean;
}

/** 用户身份展示策略。部署形态差异必须由 capability 收口，页面不得读取环境变量。 */
export interface UserProfilePresentation {
  /** true=名称与 userId 优先读取认证 User 接口解析出的 HumanIdentity。 */
  preferAuthenticatedUserProfile: boolean;
  /** 是否展示组织部门路径与同步入口。 */
  showDepartment: boolean;
}

/** Open Core 体验环境提示；null 表示当前部署形态不展示。 */
export interface OpenSourceExperienceNoticeSpec {
  version: string;
  message: string;
  acknowledgeLabel: string;
}

/**
 * 「返回旧版」入口的灰度决策数据（OpenSpec add-gray-release-nextgen-switch 跨版本切流）。
 * 由 capability 实现方（internal overlay）拉取并附带打点副作用；Open Core 无旧版形态不提供。
 */
export interface LegacyVersionDecision {
  /** 旧版入口 URL；空串表示当前不可切回（不渲染入口）。 */
  oldUrl: string;
  /** 命中的灰度规则类型（preference / user_whitelist / dept_whitelist / percent / default / fail_open），供启动打点。 */
  hitRule: string;
}

/**
 * 版本切换（逃生舱）能力。「体验新版 / 返回旧版」跨版本切流的数据源与写口收口：
 * - Open Core 默认 null（无旧版可切回，壳层不渲染入口、启动不发请求不打点）；
 * - internal overlay 经 `src/extensions/internal.ts` 注入灰度判定实现（agentclaw
 *   `/api/v1/gray/**` 判定接口；内部域名/信封细节只存在 overlay，不进 Open Core 产物）。
 * UI（shell/LegacyVersionSwitch）只知道「拉取决策 + 写偏好 + 成功才跳转」，零后端知识。
 */
export interface LegacyVersionSwitchSpec {
  /**
   * 启动只读拉取灰度判定（含打点副作用：记录 hitRule；任何失败静默返回 null——
   * 不弹错误提示、不影响任何渲染）。同会话内幂等缓存，避免重复请求。
   */
  loadLegacyVersionDecision(): Promise<LegacyVersionDecision | null>;
  /**
   * 写逃生舱偏好（幂等）；返回是否成功。协议层默认失败提示已由实现方静默取消，
   * 失败文案与是否阻断跳转由调用方决定。
   */
  saveLegacyVersionPreference(version: 'old' | 'new'): Promise<boolean>;
}

/**
 * 实例范围 Bot 入参:capability 依赖的最小 Bot 结构(ChatBotView 结构满足,类型不跨层引用 Service)。
 */
export interface ConversationInstanceScopeBot {
  /** 会话键(复合形态,Store 域键)。 */
  botId: string;
  /** 容器接口调用的真实 Bot ID(复合形态头段)。 */
  realBotId: string;
  /** Bot 类型('service' 触发实例范围链路)。 */
  botType?: string;
  /** 引擎枚举；实例能力须跳过不支持容器查询的引擎（如 TEClaw）。 */
  engine?: string;
  /** 好友 Bot 不支持实例选择(后端既有约束,f_user_id 场景不限定实例)。 */
  isFriendBot?: boolean;
}

/**
 * 对话菜单多实例服务 Bot 的实例范围状态快照(见 `getConversationInstanceScope`)。
 */
export interface ConversationInstanceScopeState {
  /** 服务 Bot(botType=service 且非好友 Bot)。 */
  service: boolean;
  /** 多实例(实例清单数 ≥2,已确认)。 */
  multiInstance: boolean;
  /** 实例范围已就绪:清单已解析(单实例/无实例无需选择)或多实例已有选中实例;
   *  未就绪(清单加载中/失败)时检索输入禁用。 */
  ready: boolean;
}

/**
 * Coding Bot 对话工作区宿主 props。只暴露 AIXCoding Embedded 需要的领域输入,
 * 不包含 TeamClaw URL、内部应用地址或部署信息。
 */
export interface CodingBotConversationHostProps {
  /** Suspend the primary runtime while retaining workspace-level services. Defaults to true. */
  workspaceActive?: boolean;
  /** Host sidebar identity (may be compound); optional for older/custom hosts. */
  conversationBotId?: string;
  /**
   * AIXCoding runtime Bot ID. This is the head of TeamClaw's compound view ID
   * (`realBotId`); callers must not pass the URL identity `bot.botId`.
   */
  botId: string;
  /** 当前选中 Session;缺省时由 Embedded 宿主展示空态,不自动新建。 */
  sessionId?: string;
  ownerId?: string;
  /**
   * 当前登录人的 canonical OpenAPI user_id。Embedded runtime 用它初始化
   * AIXCoding user store、会话归属与会话锁，必须由宿主显式传入；
   * 不允许从复合 Session ID 反推当前浏览器用户。
   */
  userId: string;
  /** 当前登录人显示名，用于 AIXCoding runtime identity 初始化。 */
  nickName?: string;
  publishId?: string | number;
  /** 服务 Bot 发布元数据;必须与 publishId 成对出现。 */
  stage?: 'verify' | 'online';
  /** Explicit service instance, shared with the host session-list range. */
  deviceUuid?: string;
  /** Embedded 模式是唯一支持的宿主形态,由 Open 边界固定传入。 */
  mode: 'embed';
}

export type CodingBotSessionAction =
  | { type: 'rename'; sessionId: string; title: string }
  | { type: 'clear'; sessionId: string }
  | { type: 'delete'; sessionId: string }
  | { type: 'favorite'; sessionId: string; favorite: boolean }
  | { type: 'share'; sessionId: string }
  | { type: 'logs'; sessionId: string }
  | { type: 'dima'; sessionId: string };

export interface CodingBotSessionSummary {
  sessionId: string;
  title?: string;
  messageCount?: number;
  gmtModified?: string;
  gmtCreate?: string;
  model?: string;
}

export interface CodingBotSessionActionInput {
  botId: string;
  userId: string;
  ownerId?: string;
  action: CodingBotSessionAction;
}

export interface CodingBotSessionCreateInput {
  botId: string;
  userId: string;
  ownerId?: string;
  title?: string;
}

export type CodingBotSessionActionErrorCode =
  | 'RUNTIME_TIMEOUT'
  | 'RUNTIME_CANCELLED'
  | 'RUNTIME_MISMATCH'
  | 'RUNTIME_INIT_FAILED'
  | 'CREATE_FAILED';

export type CodingBotSessionActionResult =
  | { ok: true; session?: CodingBotSessionSummary; favorite?: boolean }
  | { ok: false; message: string; code?: CodingBotSessionActionErrorCode };

export type {
  CodingBotSessionArchiveItem,
  CodingBotSessionArchiveRestoreRequestSummary,
  CodingBotSessionArchiveRestoreStatus,
  CodingBotSessionArchiveSource,
  CodingBotRestoredSessionItem,
  CodingBotSessionArchivePreviewMessage,
  CodingBotSessionArchivePreviewResult,
  ConversationSessionArchiveListState,
};

export interface CodingBotSessionArchiveListInput {
  botId: string;
  ownerId?: string;
  userId?: string;
  publishId?: string | number;
  stage?: 'verify' | 'online';
  cursor?: string | null;
  limit?: number;
  /** 恢复轮询专用：按 operationId 查询恢复结果，不拉普通归档首页。 */
  operationId?: string;
}

export interface CodingBotSessionArchiveListResultOk {
  ok: true;
  items: CodingBotSessionArchiveItem[];
  nextCursor: string | null;
  catalogRevision: number | null;
  availability: CodingBotSessionArchiveAvailability;
  restoreAvailability: CodingBotSessionArchiveAvailability;
}

export type CodingBotSessionArchiveListResult =
  | CodingBotSessionArchiveListResultOk
  | { ok: false; message: string };

export interface CodingBotSessionArchiveRestoreInput {
  botId: string;
  ownerId?: string;
  userId?: string;
  publishId?: string | number;
  stage?: 'verify' | 'online';
  sessionKeys: string[];
}

export interface CodingBotSessionArchiveRestoreResultOk {
  ok: true;
  requested: CodingBotSessionArchiveRestoreRequestSummary[];
  operationIds: string[];
}

export type CodingBotSessionArchiveRestoreResult =
  | CodingBotSessionArchiveRestoreResultOk
  | { ok: false; message: string };

export interface CodingBotSessionArchivePreviewInput {
  botId: string;
  ownerId?: string;
  userId?: string;
  publishId?: string | number;
  stage?: 'verify' | 'online';
  sessionKey: string;
  archiveId: string;
}

export interface CodingBotRestoredSessionListInput {
  botId: string;
  ownerId?: string;
  userId?: string;
  publishId?: string | number;
  stage?: 'verify' | 'online';
}

export interface CodingBotRestoredSessionListResultOk {
  ok: true;
  items: CodingBotRestoredSessionItem[];
}

export type CodingBotRestoredSessionListResult =
  | CodingBotRestoredSessionListResultOk
  | { ok: false; message: string };

export interface CodingBotSessionStatusQueryInput {
  /** The sidebar/compound Bot identity used by the conversation store. */
  viewBotId: string;
  /** The real AICoding engine Bot ID (without the TeamClaw owner suffix). */
  botId: string;
  /** The current canonical OpenAPI user ID. */
  userId: string;
  /** Optional Bot owner, used by the internal legacy connection resolver. */
  ownerId?: string;
  /** All currently loaded full session keys for the expanded Bot. */
  sessionIds: string[];
  /** Cancellation is mandatory when the active expanded Bot changes. */
  signal?: AbortSignal;
}

export type CodingBotSessionStatusQueryResult =
  | {
      ok: true;
      items: Array<{
        sessionId: string;
        status: SessionStatusPresentation | null;
      }>;
    }
  | { ok: false; message: string };

export interface CodingBotSessionStatusHost {
  query(input: CodingBotSessionStatusQueryInput): Promise<CodingBotSessionStatusQueryResult>;
}

export interface CodingBotSessionArchiveHost {
  list(input: CodingBotSessionArchiveListInput): Promise<CodingBotSessionArchiveListResult>;
  restore(input: CodingBotSessionArchiveRestoreInput): Promise<CodingBotSessionArchiveRestoreResult>;
  preview(input: CodingBotSessionArchivePreviewInput): Promise<CodingBotSessionArchivePreviewResult>;
  listRestored(input: CodingBotRestoredSessionListInput): Promise<CodingBotRestoredSessionListResult>;
}

/**
 * Coding Bot 对话工作区宿主能力。Open Core 默认 null;internal overlay 注入
 * 真实微应用 Stage。开源侧只依赖该组件合同,不感知任何内部 URL。
 */
export interface CodingBotConversationHost {
  Stage: ComponentType<CodingBotConversationHostProps>;
  /** Opt in only when Stage and its child implement workspaceActive. */
  supportsWorkspaceSuspension?: boolean;
  /**
   * 内部会话的可见性策略。Open Core 不注入时列表保留全部会话；
   * TeamClaw 内部部署用它隐藏内部系统生成的 Coding 会话，不影响其他 Bot。
   */
  isSessionHidden?: (session: { title?: unknown }) => boolean;
  /**
   * 页面在识别出 Coding Bot、但目标 Session 详情尚未就绪时，可先触发宿主
   * 定向预载微应用入口资产。该函数必须幂等且不要求返回 Promise；Open Core
   * 可不注入，内部 overlay 才提供实现。
   */
  preload?: () => void;
  /**
   * Coding Bot 会话创建/写操作委托给已挂载的 AIXCoding runtime。该 runtime
   * 继续持有 model/runtime、git author、内部会话列表与消息状态等原路由语义；
   * Coding Bot 不允许回退 generic OpenAPI；桥接未就绪时必须显式失败。
   */
  createSession?: (input: CodingBotSessionCreateInput) => Promise<CodingBotSessionActionResult>;
  runSessionAction?: (input: CodingBotSessionActionInput) => Promise<CodingBotSessionActionResult>;
  /** Coding Bot 外层会话状态查询能力。Open Core 不注实现；旧 Child bridge 继续兜底。 */
  sessionStatus?: CodingBotSessionStatusHost;
  /** Coding Bot 会话归档能力。Open Core 不注实现；旧 Child 缺方法时必须返回 unsupported。 */
  sessionArchive?: CodingBotSessionArchiveHost;
}

/**
 * 会话实例范围能力:对话菜单多实例服务 Bot 的实例选择与按实例取数。
 * Open Core 默认 null(对话菜单无实例概念,会话查看与检索行为不变);
 * internal overlay 注入实现(实例清单拉取/自动选中/实例下拉组件/请求范围推导)。
 * 选中实例值经 conversationStore.setBotInstanceSelection 写入(复用过滤代次与列表缓存失效机制),
 * 本能力实现只读 Store 选择值与自管的实例清单状态;多实例解析经代次变化驱动重拉,
 * 单实例/无实例服务 Bot 与好友 Bot 维持现状行为。
 */
export interface ConversationInstanceScopeCapability {
  /** 实例选择行组件:渲染于检索输入行上方;内部承载加载/失败态与实例下拉(按 botId 从实现侧 Store 取数)。 */
  InstancePicker: ComponentType<{ botId: string }>;
  /** 同步读取该 Bot 的实例范围状态。 */
  getState(bot: ConversationInstanceScopeBot): ConversationInstanceScopeState;
  /** 订阅实例范围状态变化(返回取消函数)。 */
  subscribe(botId: string, listener: () => void): () => void;
  /** 幂等触发实例清单加载(服务 Bot 专用,其余 no-op);失败后不自动重试(由实例行的显式重试发起)。 */
  ensureInstancesLoaded(bot: ConversationInstanceScopeBot): void;
  /** 会话请求范围(device_uuid 与 stage);无选中实例时返回 null。 */
  getSessionRange(bot: ConversationInstanceScopeBot): ConversationSessionRequestRange | null;
}

/** 会话模型选择器的模型徽标（运营展示增强，如「推荐」）。 */
export interface BotModelBadge {
  /** 徽标文案，如「推荐」。 */
  label: string;
  /** 徽标跳转链接（新窗口打开）；缺省时徽标纯展示、不可点击。 */
  link?: string;
}

/** getModelBadge 入参：模型列表项基础字段。 */
export interface BotModelBadgeContext {
  modelId: string;
  provider: string;
}

export interface AppCapabilities {
  resolveRoutineExtension?: import('./routines').ResolveRoutineExtension;
  /** Optional deployment preparation for a cloud Coding Bot's draft/default restart.
   * Returns extra_configs additions; rejection aborts restart. Never called for
   * local bots, engine-only actions, or published-service lifecycle restarts.
   * Must preserve owner/operator identity and must not restart or poll itself.
   */
  prepareCodingBotRestart?: (target: {
    botId: string;
    ownerId?: string;
    userId?: string;
  }) => Promise<Record<string, unknown>>;
  /** Optional deployment-only submit hook for a prepared Coding Bot restart.
   * It must route the engine-owned `extra_configs` envelope to a backend contract
   * that persists and applies it before restart. Rejection aborts without
   * falling back to a confirmation-only restart. It must not poll or update UI.
   */
  submitCodingBotRestart?: (target: {
    botId: string;
    ownerId?: string;
    userId?: string;
    extraConfigs: Record<string, unknown>;
  }) => Promise<{ success?: boolean; message?: string; data?: unknown }>;
  /** Open Core 返回版本化提示配置；Internal 返回 null，且不得访问知悉状态。 */
  getOpenSourceExperienceNotice: () => CapabilityResult<OpenSourceExperienceNoticeSpec | null>;
  /**
   * 版本切换（逃生舱）能力。Open Core 默认 null（无旧版可切回，壳层入口不渲染）；
   * internal overlay 注入灰度判定实现（agentclaw /api/v1/gray/**）。
   */
  getLegacyVersionSwitch: () => CapabilityResult<LegacyVersionSwitchSpec | null>;
  getHelpLinks: () => CapabilityResult<HelpLink[]>;
  openExternal: (href: string) => CapabilityResult<null>;
  /** 任务副屏 V2 会话联动(P4,spec §3.2):跳转到任务节点关联会话;Open Core 默认站内会话路由。 */
  navigateToConversation: (target: TaskSessionJumpTarget) => CapabilityResult<null>;
  getRuntimeRouteRedirect: (context: RuntimeRouteContext) => CapabilityResult<string | null>;
  getBotHealthCapability: () => CapabilityResult<BotHealthCapability>;
  /** Whether the deployment provides the session recovery API. Unavailable when omitted. */
  getSessionRecoveryEnabled?: () => CapabilityResult<boolean>;
  /** Deployment-specific practice guide and service Bot contacts for recovery settings. */
  getSessionRecoverySettingsGuide?: () => CapabilityResult<{ practiceUrl: string; serviceContacts: string }>;
  /** Conversation host for the recovery target environment; omitted hosts keep same-origin routing. */
  getSessionRecoveryConversationOrigin?: (environment: 'pre' | 'prod') => CapabilityResult<string | undefined>;
  getCurrentOpenApiUserId: (context?: CurrentUserContext) => CapabilityResult<string | undefined>;
  /**
   * 当前登录 human 身份（花名/头像/在线）。Open Core 默认读 workspaceStore.identities
   * 的 me（listMyBots human[0]）；内部 overlay 读 staff_id cookie + __TERN__.user。
   * 返回 null = 未登录/未就绪；status==='unsupported' = 当前形态不支持解析。
   * 同步签名：capability 不发请求，返回当前已解析缓存；异步解析由 useHumanIdentity 编排。
   */
  getHumanIdentity: () => CapabilityResult<HumanIdentity | null>;
  /**
   * 用户身份展示策略。Open Core 优先认证 User 名称且隐藏部门；Internal 保留组织用户名称与部门。
   */
  getUserProfilePresentation: () => CapabilityResult<UserProfilePresentation>;
  /**
   * 版本发布说明能力。Open Core 默认 null（不支持，菜单不渲染该项）；
   * internal overlay 经 src/internal/help 提供 yuyan 配置实现。
   */
  getReleaseNotesCapability: () => CapabilityResult<ReleaseNotesCapability | null>;
  getGuideAssistant: () => CapabilityResult<GuideAssistantSpec | null>;
  /**
   * 员工目录搜索能力（花名/工号/邮箱）。Open Core 默认 null（不支持，添加成员弹窗降级为手填工号）；
   * internal overlay 经 src/extensions/internal.ts 注入 antbuservice 实现。
   */
  getUserSearchCapability: () => CapabilityResult<UserSearchCapability | null>;
  /**
   * 按 userId（工号）解析空间成员头像 URL。
   * Open Core 默认返回 null（UI 回退首字母占位）；internal overlay 按工号拼 antwork 照片 URL，
   * 与 getHumanIdentity 的头像兜底同源（buildAntworkAvatarUrl）——内网 URL 常量只在
   * src/extensions/internal.ts（.internal-paths 剥离），不进 Open Core 产物。
   * 返回 null = 当前形态无成员头像数据源，UI 走首字母占位。
   */
  getMemberAvatarUrl: (userId: string) => CapabilityResult<string | null>;
  /**
   * 平台指标大盘。Open Core 默认 url=null（「平台指标」抽屉回退静态占位 4 区）；
   * internal overlay 注入 AntMonitor 监控大盘 URL（iframe 嵌入，复刻旧 ocb 指标大盘）。
   * 同步签名：capability 不发请求，直接返回当前形态的大盘 URL（或 null 回退）。
   */
  getMetricsDashboard: () => CapabilityResult<MetricsDashboardSpec>;
  /** 应用 Coding 的语雀 Token 获取指引视频；Open Core 默认不提供，internal overlay 注入。 */
  getAppCodingYuqueTokenGuideVideoUrl: () => CapabilityResult<string | null>;
  /** CodeFuse 模型目录接口地址；Open Core 无内部目录时返回 null。 */
  getCodefuseModelsUrl: () => CapabilityResult<string | null>;
  /**
   * 会话模型选择器的模型徽标（运营展示增强，如「推荐」+ 对比页跳转）。
   * Open Core 默认 null（模型列表不渲染徽标）；internal overlay 注入内源运营配置。
   * 返回 null = 该模型无徽标。同步签名，不发请求。
   */
  getModelBadge: (model: BotModelBadgeContext) => CapabilityResult<BotModelBadge | null>;
  getAgentCodingInternalResources: () => CapabilityResult<AgentCodingInternalResources>;
  /**
   * 登录策略（见 `LoginStrategy`）：Open Core 默认 `oauth-provider`；internal overlay `ace-gateway`。
   * `status==='unsupported'` 时调用方按 `ace-gateway` 兜底。同步签名，不发请求。
   */
  getLoginStrategy: () => CapabilityResult<LoginStrategy>;
  /**
   * 当前运行环境。开发/预发/内部部署的识别规则可能依赖平台细节，统一通过 capability 承载。
   * Open Core 默认按公开构建变量读取，变量缺失时回落 PRE；internal overlay 可注入真实 hostname 判断。
   * 同步签名，不发请求。
   */
  getRuntimeEnvironment: () => CapabilityResult<RuntimeEnvironment>;
  /**
   * 邀请码门禁策略（见 `InviteCodeGatePolicy`）：Open Core 默认 `enabled`（=阿里云外部形态）；
   * internal overlay 覆盖为 `disabled`（员工形态）。`ace-gateway` 策略下门禁完全不激活（与 capability 双门控）。
   * 同步签名，不发请求；门禁生效性经 `getLoginStrategy()` + 本 capability 双门控，禁止散落 `if(isInternal)`。
   */
  getInviteCodeGatePolicy: () => CapabilityResult<InviteCodeGatePolicy>;
  /**
   * 任务模块内部写接口 API 路径前缀（execute/grant/revoke 共用；dashboard/list/bbs/list 读接口统一走 TASK_READ_API_BASE，不纳入本 capability）。
   * Open Core 默认 `/openapi/v1/collaboration/tasks`（后端 openapi_v1/task 公开面，经 gateway spanner 鉴权；admission 已 OPEN execute/dashboard/list/grant/revoke）；
   * internal overlay 覆盖为 `/api/v1/collaboration/tasks`（内面，不经 spanner，内部网关直连 task 引擎）。
   * 同步签名：不发请求；taskController/taskGrantController 拼端点路径时读取（请求期调用，避免启动期 capability 未装填）。
   */
  getTaskApiBase: () => CapabilityResult<string>;
  /**
   * 社区 BBS Topic API 前缀（list/get/posts/create/close 共用）。
   * 当前部署已切换公开 task 域 `/openapi/v1/collaboration/tasks/bbs/topics`；
   * 写口 body 声明 author_type/author_id，列表支持 author_id 过滤。
   * 同步签名：不发请求；communityController 拼端点路径时读取（请求期调用，避免启动期 capability 未装填）。
   */
  getBbsApiBase: () => CapabilityResult<string>;
  /**
   * 任务认领授权策略（见 `TaskClaimGrantStrategy`）。
   * Open Core 默认 `skip`（api-key 直发,grant/revoke 短路 no-op）；internal overlay 覆盖为 `secbaas-relay`（经 secbaas 透传人类 Cookie 授权）。
   * 同步签名：不发请求；taskGrantController 在 grant/revoke 出口读取决定是否短路,避免开源部署打到不通的 secbaas 端点。
   */
  getTaskClaimGrantStrategy: () => CapabilityResult<TaskClaimGrantStrategy>;
  /**
   * 内部专属侧栏一级导航项（Open Core 不应展示的内部入口）。
   * 返回项 MUST 携带 `section`（'collab' | 'bot'），合并点按同名产品分组末尾追加
   * （`getMergedNavigationItems`，refactor-global-nav-shell）。存量页面只保留直接 URL 访问，
   * 不得借由该 capability 重新进入产品侧栏。
   * Open Core 默认 `[]`（不渲染任何内部导航项，符合 open-core-export-plan §5.2
   * 「导航中的内部入口」必须按开源模式分隔的强约束）；
   * internal overlay 经 `src/extensions/internal.ts` 注入「能力管理」「能力市场」两项（section: 'bot'），
   * 字面量与图标实例随 overlay 物理剥离（`.internal-paths`），不进 Open Core 产物。
   * AppShell 合并 `navigationItems`（Open Core 基线）与本能力返回值后渲染侧栏。
   */
  getInternalNavigationItems: () => CapabilityResult<NavigationItem[]>;
  /**
   * 内部专属 route meta 列表（Open Core 不应收录的内部路由元数据）。
   * Open Core 默认 `[]`（与 `routeMetaList` 已剥离内部项一致）；
   * internal overlay 注入 `/capability-workshop/*`、`/market/*` 等内部路由 meta，
   * 字面量随 overlay 物理剥离，不进 Open Core 产物。
   * `getRouteMeta` 消费本能力与基线 `routeMetaList` 合并后的链表做高亮/分组解析。
   */
  getInternalRouteMetas: () => CapabilityResult<RouteMeta[]>;
  /**
   * Bot 工坊引擎可选清单（筛选下拉、创建弹窗的唯一事实源，组件不得自行硬编码）。
   * Open Core 默认 `openclaw` + `claude_code`（保留原生 CC 直建入口，阿里云部署依赖）；
   * internal overlay 覆盖为 4 项（CC 创建由 AgentCoding 接管，剥离原生入口）。
   * 注意：引擎领域映射规则（服务化矩阵、cluster_name、AgentCoding 家族、WS 路径等）
   * 是后端契约事实，MUST 保留全量，不随本清单收窄。
   */
  getBotEngineOptions: () => CapabilityResult<BotEngineOption[]>;
  /** Open Core/阿里云仅本地 Skill；internal overlay 可开放市场和能力工坊来源。 */
  getBotSkillPickerSources: () => CapabilityResult<BotSkillPickerSource[]>;
  /** 内部市场与工坊 Skill 的详情链接；Open Core 默认不提供。 */
  getBotSkillPickerDetailUrl: (skill: BotEditorSkill) => CapabilityResult<string | null>;
  /** Deployment-owned editor panels; empty by default, no business-specific imports. */
  getBotEditorPanels: () => CapabilityResult<BotEditorPanelExtension[]>;
  /** Optional single-Bot composer decorator; public default is absent. */
  getConversationComposer: () => CapabilityResult<ComponentType<ConversationComposerProps> | null>;
  /** Optional synchronous, zero-I/O user-message display projection; public default is pass-through. */
  getUserMessagePresentation: () => CapabilityResult<UserMessagePresenter | null>;
  /** Bot 编辑页添加 MCP 仅属于 Internal Overlay；Open Core / 阿里云不展示入口也不请求市场接口。 */
  getBotMcpPickerEnabled: () => CapabilityResult<boolean>;
  /**
   * Bot 编辑页添加 MCP 时的可选一级来源清单（弹窗 Segmented 选项的唯一事实源）。
   * Open Core 默认全量 `['internal','open-platform']`（与既有硬编码行为一致，零变化）；
   * 部署 overlay 可收窄（如内部形态仅 `['internal']`，特定来源不透出）。
   * 同步签名，不发请求；当前选中值不在清单内时组件回落首个允许项，搜索只发允许来源。
   */
  getBotMcpPickerSources: () => CapabilityResult<BotMcpPickerSource[]>;
  /**
   * 产品品牌语义（名称/页头 Logo/登录视觉，见 `ProductBrand`）。
   * Open Core 默认 `Avernet` + 横版 wordmark；internal overlay 覆盖为 `TeamClaw` +
   * 现状蓝底 AppWindow 视觉（样式块随 overlay 剥离，Open Core 产物不背内部样式）。
   */
  getProductBrand: () => CapabilityResult<ProductBrand>;
  /**
   * 初始化个人空间接口的附加 body 选项（见 `PersonalSpaceInitOptions`；部署形态差异收口点）。
   * 统一由 adminService.ensurePersonalSpace 消费注入 Controller，Controller 不感知形态。
   * 同步签名，不发请求。
   */
  getPersonalSpaceInitOptions: () => CapabilityResult<PersonalSpaceInitOptions>;
  /**
   * 外部部署版本的 Bot 自助接入入口。Open Core 默认开启；internal overlay 覆盖为 false。
   * 同步签名，组件仅消费可见性，不感知部署环境。
   */
  getBotRegistrationEnabled: () => CapabilityResult<boolean>;
  /** Whether the deployment offers OpenClaw onboarding; enabled by default. */
  getOpenClawRegistrationEnabled: () => CapabilityResult<boolean>;
  /** Whether the deployment offers DeepSeek Harness onboarding. */
  getDeepSeekHarnessRegistrationEnabled: () => CapabilityResult<boolean>;
  /** Deployment-owned DSH guide link; null hides the optional link, preserving inline steps. */
  getDeepSeekHarnessRegistrationGuideUrl: () => CapabilityResult<string | null>;
  /** Optional deployment-owned complete DSH onboarding command. */
  getDeepSeekHarnessOnboardingCommand: () => CapabilityResult<
    | ((input: { token: string; botName: string; profile: string; bcsEndpoint: string; environment: string }) => string)
    | null
  >;
  /** Additional deployment-owned onboarding panels; public deployments default to none. */
  getAdditionalBotRegistrationPanels: () => CapabilityResult<
    {
      id: string;
      label: string;
      Panel: ComponentType<{ open: boolean }>;
    }[]
  >;
  getQwenWorkBotRegistrationConfig: (bcsEndpoint: string) => CapabilityResult<{ providerSlug: string; apiUrl: string }>;
  /** Optional deployment-managed installer and executable; null uses the public release installer. */
  getQwenWorkBridgeInstallation: () => CapabilityResult<{
    installCommand: string;
    /** Optional deployment preflight that locates/installs Bridge and updates this shell's PATH. */
    prepareCommand?: string;
    /** Deployment-owned complete onboarding command; default uses the shared Bridge flow. */
    buildOnboardingCommand?: (input: {
      token: string;
      botName: string;
      apiUrl: string;
      bcsEndpoint: string;
      environment: string;
      profile?: string;
    }) => string;
    binary: string;
    profiles?: boolean;
    guideUrl?: string;
    personalizeBotName?: boolean;
  } | null>;
  /**
   * Poolab 一键接入脚本与公开指南地址（部署差异）。Open Core 默认 `null`，表示该部署未启用
   * Poolab 接入；internal overlay 覆盖为 `{ oneClickScriptUrl, guideUrl }` 以开放 Poolab Tab。
   * `null` 同时也向 BotRegistrationDialog 表明 Poolab 选项不应渲染。
   * 同步签名，不发请求。
   */
  getPoolabBridgeInstallation: () => CapabilityResult<{ oneClickScriptUrl: string; guideUrl: string } | null>;

  /**
   * 协作群高级配置（当前为钉钉绑定）。Open Core 默认关闭；internal overlay 覆盖为 true。
   * 同步签名，面板与渠道绑定加载均消费本能力，不感知部署环境。
   */
  getGroupAdvancedConfigEnabled: () => CapabilityResult<boolean>;
  /**
   * Bot 可见性编辑器是否提供“限定组织可申请”。Open Core 默认关闭；internal overlay 保持开启。
   * 同步签名，两个 audience 共用，组件不得按部署环境自行判断。
   */
  getRestrictedPublicationScopeEnabled: () => CapabilityResult<boolean>;
  /**
   * 好友审批编辑器是否提供“部分组织免审批”。Open Core 默认关闭；internal overlay 保持开启。
   * 同步签名，组件不得按部署环境自行判断。
   */
  getPartialFriendApprovalEnabled: () => CapabilityResult<boolean>;
  /**
   * BotWorkshop「通用配置」弹窗是否提供「发布审批」分组（共同编辑者发布需 Owner 审批）。
   * Open Core 默认关闭（不渲染本组）；internal overlay 开启（叠加团队空间 Bot 判定）。
   * 同步签名，组件不得按部署环境自行判断（collab-permission-entry-migration §10）。
   */
  getGeneralConfigPublishApprovalEnabled: () => CapabilityResult<boolean>;
  /**
   * 可选 Backend 增强（BCS 独立好友发现）是否启用：身份 engine/botType 补充、公开 Bot 的
   * metadata 服务发布过滤与 Human 建聊跳转共用本开关；壳层
   * `getShellVisibility().value.notificationBell` 从同一决策派生（关闭时铃铛不挂载，
   * 未读轮询随挂载自然停止）。默认全栈未显式关闭时为 true；
   * 运行时 `window.AVERNET_RUNTIME_CONFIG.PUBLIC_BOT_BACKEND_ENABLED === false`
   * （由部署 profile 写入，布尔值）或编译常量 TEAMCLAW_PUBLIC_BOT_BACKEND_ENABLED=false
   * 时为 false，运行时显式设置优先。同步签名，不发请求。
   */
  getPublicBotBackendEnabled: () => boolean;
  /**
   * 壳层入口可见性（空间切换器 / 通知中心，见 `ShellVisibility`）。
   * Open Core（阿里云部署）默认 `notificationBell=true`、`spaceSwitcher=false`
   * （defaultCapabilities：展示通知中心，不展示侧栏空间切换器）；
   * internal overlay 经 `src/extensions/internal.ts` 覆盖为全 true——内部形态渲染结果与改造前一致。
   * 同步签名，不发请求。消费方（SidebarNavList / AppSidebar）不得以 `if (isInternal)` 替代。
   */
  getShellVisibility: () => CapabilityResult<ShellVisibility>;
  /**
   * 管理后台页内分区（Tab）可见性（空间管理 / 通知中心，见 `AdminSections`）。
   * Open Core（阿里云部署）默认 `{ spaces:false, workOrders:true }`——管理后台入口开放后仅暴露通知中心，
   * 空间管理 Tab 收敛；internal overlay 经 `src/extensions/internal.ts` 覆盖为 `{ spaces:true, workOrders:true }`，
   * 内部形态两 Tab 均在（与改造前一致）。同步签名，不发请求。
   * 消费方（`src/pages/Admin/index.tsx`）按本结果过滤 Tab、选择默认 Tab 并对隐藏/非法 `?tab=` 深链回落首项。
   */
  getAdminSections: () => CapabilityResult<AdminSections>;
  /**
   * 对话菜单多实例服务 Bot 的实例范围能力。Open Core 默认 null(无实例选择,
   * 会话取数与检索行为不变);internal overlay 注入实例清单/下拉与按实例取数实现,
   * 选中实例经 conversationStore.setBotInstanceSelection 写入(代次/缓存失效走 Store 既有机制)。
   */
  getConversationInstanceScope: () => CapabilityResult<ConversationInstanceScopeCapability | null>;
  /**
   * Coding Bot 对话工作区宿主（见 `CodingBotConversationHost`）。
   * Open Core 默认 null（显示未配置状态）；internal overlay 注入真实 AIXCoding 微应用 Stage。
   */
  getCodingBotConversationHost: () => CapabilityResult<CodingBotConversationHost | null>;
  /**
   * SPM 埋点上报 adapter（见 `TrackerAdapter`）。
   * Open Core 默认 no-op（零上报、零内部资源）；internal overlay 注入真实 Tracert 实现。
   * 消费方统一经 `Tracert` facade 调用，禁止业务代码直取本 capability。
   */
  trackerAdapter: TrackerAdapter;
  /**
   * 性能打点桥（见 `PerfTelemetry`）。Open Core 默认 no-op（actionStart 返回 null，
   * 调用方持 null 句柄即可跳过全部后续标记）；internal overlay 注入真实采集实现。
   * 消费语义与 `Tracert` 同规：打点失败绝不影响业务主流程，页面/动作归因由实现方自持。
   */
  perfTelemetry: PerfTelemetry;
}
