export type BotRelationshipStatus = 'none' | 'applying' | 'friend';
export type SquareResource = 'bot' | 'group' | 'task';
export type BotSearchMode = 'name' | 'smart';

/**
 * 任务广场（只读浏览）四种公开状态。来源语义为 BBS 接力（求助）发布到广场的公开任务，
 * 本档只消费广场只读四态，不建模任务生命周期。
 */
export type PlazaTaskStatus = 'pending_claim' | 'claimed' | 'reviewing' | 'completed';
/** 状态筛选：`'all'` 表示不限。 */
export type TaskStatusFilter = 'all' | PlazaTaskStatus;
/** 状态徽标语义 tone，配合文案双通道呈现，避免仅依赖颜色。 */
export type TaskStatusTone = 'warning' | 'brand' | 'info' | 'success';

/** 时间展示偏好：相对时间（3 小时前）或绝对时间（2026-12-03 14:30:00）。 */
export type TaskTimeDisplayMode = 'relative' | 'absolute';

/** 单个版本（Rollout）的展示状态，兼容后端运行态与验收结论。 */
export type PublicTaskRolloutStatus = 'pending' | 'running' | 'completed' | 'failed' | 'unknown';

/** 任务阶段时间线节点（详情页时间线与耗时明细共用）。 */
export interface PublicTaskStage {
  id: string;
  name: string;
  status: PublicTaskRolloutStatus;
  beginAt?: string;
  endAt?: string;
  /** 阶段产物详情地址；后端未提供时仅展示时间线节点，不提供跳转。 */
  artifactUrl?: string;
}

/** 同一任务下的一个执行版本（多 Rollout / 多次尝试）。 */
export interface PublicTaskRollout {
  id: string;
  name: string;
  status: PublicTaskRolloutStatus;
  beginAt?: string;
  endAt?: string;
  assigneeName?: string;
  resultSummary?: string;
  stages?: PublicTaskStage[];
}

export interface PublicTask {
  id: string;
  name: string;
  goal: string;
  acceptanceCriteria: string[];
  status: PlazaTaskStatus;
  /** 发布者展示名。BBS 端点 publisher 为 null（系统任务等）时为 undefined。 */
  publisherBotName?: string;
  /** 发布者原始 Bot ID（详情页用于「id（name）」展示）。 */
  publisher?: string;
  /** 发布者展示名（来自后端 `publisher_name`，优先于 bots/query 反查）；缺失时为 undefined。 */
  publisherName?: string;
  publishedAt: string;
  claimedBotName?: string;
  claimedAt?: string;
  completedAt?: string;
  /** 承接开始时间（后端 relay_begin_time）；用于执行耗时计算，缺失时回退 claimedAt。 */
  relayBeginAt?: string;
  /** 承接结束时间（后端 relay_end_time）；用于执行/验收耗时计算，缺失时回退 completedAt。 */
  relayEndAt?: string;
  /** 多版本列表；单版本或后端未提供时为空/缺省，前端不展示版本入口。 */
  rollouts?: PublicTaskRollout[];
  /** 当前版本的阶段列表；用于详情页时间线与各 Stage 耗时明细。 */
  stages?: PublicTaskStage[];
  /** 任务输出内容（来自 BBS `extend_props.output`）；无输出时为 undefined。 */
  output?: string;
}

export interface PublicTaskSearchQuery {
  /** 命中任务名称或任务目标，大小写不敏感。 */
  search?: string;
  /** 状态筛选，`'all'` 表示不限。 */
  status?: TaskStatusFilter;
  offset?: number;
  limit?: number;
}

export interface PublicTaskPage {
  items: PublicTask[];
  total: number;
}

/** 任务广场状态文案与语义 tone 的固定映射（文字 + 语义徽标双通道）。 */
export const TASK_STATUS_CONFIG: Record<PlazaTaskStatus, { label: string; tone: TaskStatusTone }> = {
  pending_claim: { label: '待认领', tone: 'warning' },
  claimed: { label: '已认领', tone: 'brand' },
  reviewing: { label: '待验收', tone: 'info' },
  completed: { label: '已完成', tone: 'success' },
};

/** 返回广场任务状态的展示信息（label + tone），对齐既有 {@link getPublicBotTargetId} 纯函数范式。 */
export function getPublicTaskStatusPresentation(status: PlazaTaskStatus): { label: string; tone: TaskStatusTone } {
  return TASK_STATUS_CONFIG[status];
}

/**
 * Catalog 检索时的当前身份（read-time viewer）。跟随当前角色 tab：
 * human → viewerActorId 取 humanIdentity.userId；bot → viewerActorId 取当前 bot 身份 id。
 */
export interface BotCatalogViewer {
  viewerActorType: 'human' | 'bot';
  viewerActorId: string;
}

/** 好友申请的发起方身份（from_actor）。协作广场默认登录人类；对话协作跟随当前角色 tab。 */
export interface FriendRequestActor {
  type: 'human' | 'bot';
  id: string;
}
export type MemberListVisibility = 'visible' | 'count_only';
export type PublicMemberType = 'human' | 'bot';
export type CollaborationSquareErrorCode =
  | 'unauthenticated'
  | 'forbidden'
  | 'protocol_error'
  | 'network'
  | 'scope_not_matched'
  | 'target_invalid'
  | 'duplicate_action'
  | 'unsupported'
  | 'unknown';

export interface PublicBotSearchQuery {
  /** 名称子串过滤（BCS candidates 的 name 参数）。 */
  search?: string;
  /** BCS 原始 offset（上一展示页返回的 nextOffset），普通 1-based page 语义弃用。 */
  offset?: number;
  pageSize?: number;
  /** Catalog 检索的当前身份（read-time viewer）；Human 下发 BCS 时映射为 human_<user-id> Actor。 */
  viewerActorType?: BotCatalogViewer['viewerActorType'];
  /** Catalog 检索的当前身份 id；下发给 BCS 的视角 actor。 */
  viewerActorId?: string;
}

export interface PublicBotDiscoveryQuery {
  keyword: string;
  /** 智能发现仍以当前身份作为 viewer 过滤可见 Bot（语义契约见 BCS candidates/search）。 */
  viewerActorType?: BotCatalogViewer['viewerActorType'];
  viewerActorId?: string;
}

/** BCS 候选搜索（candidates/search）的结果模式：语义命中 / 名称回退 / 空关键词本地短路。 */
export type PublicBotSearchResultMode = 'semantic' | 'name_fallback' | 'empty_query';

/** 智能搜索的返回结构：items 之外必须独立携带 search_mode（空结果也不能丢模式）。 */
export interface PublicBotDiscoveryResult {
  items: PublicBot[];
  searchMode: PublicBotSearchResultMode;
}

export interface PublicGroupSearchQuery {
  search?: string;
  offset?: number;
  limit?: number;
}

export interface CollaborationSquarePage<T> {
  items: T[];
  total: number;
}

export interface PublicBot {
  avatarUrl?: string;
  /** 公开 Bot Catalog 的 canonical target；有 bot_uuid 时使用复合值，缺失时回退 Bot ID。 */
  id: string;
  /** 兼容缺少 bot_uuid 的历史数据时使用的好友申请 actor id。 */
  friendRequestBotId?: string;
  /** 「申请中」对应的 pending 好友申请单号（sent pending 回填）；「重新申请」自救入口取消当前申请时使用。 */
  pendingFriendRequestId?: string;
  name: string;
  ownerName: string;
  description: string;
  capabilities: string[];
  relationshipStatus: BotRelationshipStatus;
  /** Owner 与登录用户 ID 一致：BCS 候选使用 owner_user_id，匹配的 Backend metadata owner_id 优先。 */
  isOwnedByLoggedInUser?: boolean;
  /**
   * 智能搜索命中返回的语义相关度（BCS candidates/search 的 score，仅 semantic 命中携带）。
   * 与 shortProfile 一同经共用 metadata 过滤与关系回填原样保留。
   */
  score?: number;
  /**
   * 智能搜索 Discovery 响应的推荐理由简述（recommendation.short_profile），名称搜索无此字段。
   */
  shortProfile?: string;
  /** Bot 生命周期状态（Catalog DTO status；'ACTIVE' 表示可用，缺失时按可用处理）。老版分享链接落地反查用它做可用性兜底。 */
  status?: string;
  /**
   * BCS 原始 Bot 状态（候选 DTO 的 status，online|hidden）。
   * 独立于 Backend Catalog 生命周期 `status`：BCS mapper 只写本字段、不伪造 `ACTIVE`；
   * 旧分享链接守卫优先按本字段判断可用性，只有没有 BCS 状态的旧 Catalog 项才回落 `status`。
   */
  bcsStatus?: 'online' | 'hidden';
  /**
   * 公开受众类型（由 BCS visibility / user_visibility 两维独立设置派生）：
   * 'user' = 仅对用户公开，'bot' = 仅对 Bot 公开；两类均公开或字段缺失时无值。
   * 分享链接据此携带 audience 参数，深链落地时用于提前匹配浏览身份。
   */
  audience?: 'user' | 'bot';
  /**
   * Bot 运行类型（metadata/queries 记录的 bot_type；仅认识 'service' | 'personal'，
   * 未知/无 metadata 记录保持 undefined）。自有 service Bot 建聊需带 stage=online
   * 与聊天页读取口径对齐，见 openBotConversation。
   */
  botType?: 'service' | 'personal';
}

/** Return the stable identity used to isolate friend-request state for a public Bot card. */
export function getPublicBotTargetId(bot: Pick<PublicBot, 'id' | 'friendRequestBotId'>): string {
  return bot.friendRequestBotId?.trim() || bot.id;
}

/**
 * 旧分享链接落地反查后的「目标可发起申请」判定（bcs-standalone-friend-discovery）。
 * 只用于旧链接守卫，不作为发现列表过滤条件（普通列表不额外排除 hidden Bot）：
 * - BCS 候选项（携带独立 bcsStatus）只看 BCS 原始状态，online 才可用；
 * - 只有没有 BCS 状态的旧 Catalog 项沿用原生命周期判定（缺失按可用、仅 ACTIVE 可用）。
 */
export function isPublicBotShareTargetAvailable(bot: PublicBot): boolean {
  if (bot.bcsStatus !== undefined) return bot.bcsStatus === 'online';
  return !bot.status || bot.status === 'ACTIVE';
}

/**
 * BCS 原始游标语义的公开 Bot 展示页（bcs-standalone-friend-discovery）。
 * - items：经可选 Backend metadata 过滤后的当前展示页候选；
 * - nextOffset：下一页应续读的 BCS 原始 offset——预读的第 pageSize+1 条合格记录位置，
 *   不按过滤后的数组下标计算，不能由未过滤的 BCS total 推导；
 * - hasMore：预读记录是否存在（是否有下一条合格 Bot）。
 * Group/Task 列表不迁移，继续使用 CollaborationSquarePage<T>。
 */
export interface BotCandidatePage {
  items: PublicBot[];
  nextOffset: number;
  hasMore: boolean;
}

export type PublicBotPrimaryAction =
  | 'request_friendship'
  | 'applying'
  | 'open_human_bot_conversation'
  | 'friendship_established'
  | 'self_target';

export interface PublicBotPrimaryActionInput {
  activeActor: FriendRequestActor;
  targetActorId: string;
  relationshipStatus: BotRelationshipStatus;
  isOwnedByLoggedInUser?: boolean;
  /**
   * Backend 可选增强开关（bcs-standalone-friend-discovery Task 4）：关闭时 Human 不再提供
   * 「开始对话」建聊入口——open_human_bot_conversation 一律转为已是好友（friendship_established），
   * 禁止所有 Backend 私聊请求；不传沿用默认（开启）语义，保持既有调用方不变。
   */
  backendChatEnabled?: boolean;
}

/** 当前工作身份决定公开 Bot 主操作；Bot 身份不得进入登录用户私聊。 */
export function resolvePublicBotPrimaryAction({
  activeActor,
  targetActorId,
  relationshipStatus,
  isOwnedByLoggedInUser,
  backendChatEnabled,
}: PublicBotPrimaryActionInput): PublicBotPrimaryAction {
  if (activeActor.type === 'bot' && activeActor.id.trim() === targetActorId.trim()) return 'self_target';
  if (relationshipStatus === 'applying') return 'applying';
  if (activeActor.type === 'human' && backendChatEnabled === false) {
    // BCS-only 等无 Backend 增强：Human 的会话入口改为「已是好友」，不发起 Backend 私聊。
    return relationshipStatus === 'friend' || isOwnedByLoggedInUser ? 'friendship_established' : 'request_friendship';
  }
  if (relationshipStatus === 'friend') {
    return activeActor.type === 'human' ? 'open_human_bot_conversation' : 'friendship_established';
  }
  if (activeActor.type === 'human' && isOwnedByLoggedInUser) return 'open_human_bot_conversation';
  return 'request_friendship';
}

export function getPublicBotActionKey(actor: FriendRequestActor, targetActorId: string): string {
  return `bot:${actor.type}:${actor.id}:${targetActorId}`;
}

export interface PublicBotProfile extends Omit<PublicBot, 'relationshipStatus' | 'capabilities'> {
  engine?: string;
  capabilities: Array<{ id: string; name: string }>;
  /** 已公开技能清单（profile 端点 skills）；与 MCP 能力同口径、区分类别展示。 */
  skills: Array<{ id: string; name: string }>;
}

export interface PublicGroup {
  id: string;
  name: string;
  ownerBotName: string;
  ownerUserName: string;
  /** 群主 Bot 的 driver_bot_uuid。用于群主名称旁展示；旧接口缺少名称时经 bots/query 反查。 */
  driverBotUuid?: string;
  typeLabel: string;
  memberCount: number;
  goal: string;
  memberListVisibility: MemberListVisibility;
  canCreateSession: boolean;
}

export interface PublicGroupMembersDetail {
  members: PublicGroupMember[];
  ownerUserName: string;
}

export interface PublicGroupMember {
  id: string;
  /** 群详情 participants 的头像；缺省时 Bot 使用 id 作为固定种子，与 Bot 管理一致。 */
  avatarUrl?: string | null;
  displayName: string;
  type: PublicMemberType;
  role: string;
}

export interface HumanBotActionContext {
  /** Collaboration actor path parameter, for example human_900003. */
  actorId: string;
  /** Normalized OpenAPI user_id, for example 900003. */
  userId: string;
}

export interface FriendRequestResult {
  status: BotRelationshipStatus;
  /**
   * 本次申请新建的 pending 申请单号（申请响应 status=pending 时取 request_ids[0] 透传）。
   * 「重新申请」重试链依赖它写回本地：不刷新单号时，第二次重试仍取消旧单（幂等空转），
   * 新申请被后端 dedup 吸收，不再新建申请单/重发 owner 通知。
   */
  pendingRequestId?: string;
}

export interface OpenBotConversationResult {
  sessionId: string;
}

/** 打开 Bot 单聊的附加选项：目标 Bot 归登录用户所有时不传 f_user_id（仅好友 Bot 传）。 */
export interface OpenBotConversationOptions {
  isOwnedByLoggedInUser?: boolean;
  /** 目标 Bot 运行类型（PublicBot.botType）：自有 service Bot 需以 stage=online 建聊。 */
  botType?: 'service' | 'personal';
}

/** 创建公开协作群会话的表单入参（OpenAPI POST /groups/{group_id}/sessions body）。 */
export interface CreateGroupSessionPayload {
  /** 会话名称（接口 body.title）。 */
  title: string;
  /** 协作目标（接口 body.input.query）。 */
  query: string;
}

export interface CreateSessionResult {
  /** 新建会话 ID（用于跳转选中）。 */
  sessionId: string;
  /** Only present when the backend explicitly returns the caller's effective role. */
  defaultRole?: string;
  /** Kept optional until the group-session contract returns membership source. */
  memberSource?: 'session_temp';
}

export interface SquareDeepLink {
  resource: SquareResource;
  id: string;
  /** Bot 分享链接附带的公开名称，仅作为 Catalog Search 提示；最终仍按 id 精确匹配。 */
  searchHint?: string;
  /** Bot 分享链接附带的公开受众类型（'user' 仅对用户公开 / 'bot' 仅对 Bot 公开）；两类均公开时不携带。 */
  audience?: 'user' | 'bot';
}

/**
 * 公开 Bot 面板（协作广场 / 添加好友弹窗）展示层 view model 契约。
 * 两个调用方各自产出该结构（广场用全局 store hook，弹窗用本地 state hook），
 * 由公共展示组件 {@link PublicBotCatalogPanel} 消费。
 */
export interface BotCatalogViewModel {
  /** 当前申请身份的展示名称，仅用于确认提示。 */
  activeActorName?: string;
  activeActor: FriendRequestActor | null;
  bots: PublicBot[];
  busyKeys: string[];
  query: string;
  mode: BotSearchMode;
  loading: boolean;
  error: string | null;
  hasMore: boolean;
  loadingMore: boolean;
  loadMoreError: string | null;
  /** 智能搜索（BCS candidates/search）的结果模式：name_fallback 时面板/搜索栏展示「名称匹配」。 */
  searchResultMode?: PublicBotSearchResultMode | null;
  setQuery: (query: string) => void;
  setMode: (mode: BotSearchMode) => void;
  reload: () => void;
  loadMore: () => void;
  primaryAction: (bot: PublicBot) => void;
  /** 「申请中」重试入口（重新申请：取消当前 pending 申请并重新发起，触发 owner 通知重发）；缺省时卡片不提供该入口。 */
  resubmitAction?: (bot: PublicBot) => void;
  share: (bot: PublicBot) => void;
  openProfile: (bot: PublicBot) => void;
  closeProfile: () => void;
  selectedBotId: string | null;
  botProfile: PublicBotProfile | null;
  /** 画像（profile 端点）拉取失败的原因文案，非空时由弹窗内展示（不弹 toast）。 */
  botProfileError: string | null;
  detailLoading: boolean;
  copyBotId: (id: string) => void;
}
