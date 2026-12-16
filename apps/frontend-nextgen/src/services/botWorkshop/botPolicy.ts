import type { BotInventoryAction } from '@/domain/botWorkshop';
import type { BotAction, BotActionAvailability, BotDomain } from './types';

export interface BotPolicyContext {
  canEdit?: boolean;
  canView?: boolean;
  apiReady?: Partial<Record<BotAction, boolean>>;
}

export function isServiceVerification(bot: BotDomain): boolean {
  return bot.serviceMode === 'service' && bot.lifecycle === 'prestable';
}

function canValidateServiceBot(bot: BotDomain): boolean {
  return isServiceVerification(bot) &&
    ['edit', 'publish_online', 'cancel_staging', 'restart_publish'].some((action) => bot.actions.includes(action));
}

/**
 * 进入配置详情页必须是 Owner，或由后端明确授予 view_config/edit 的协作者。
 * 单独的 view action 只允许查看列表基础信息，不能触发详情页的子资源请求。
 */
export function canEnterBotDetail(bot: BotDomain, currentUserId?: string): boolean {
  if (!currentUserId) return false;
  return (
    bot.ownerId === currentUserId ||
    bot.actions.includes('view_config') ||
    bot.actions.includes('edit') ||
    canValidateServiceBot(bot)
  );
}

function canEditServiceBot(
  bot: BotDomain,
  currentUserId?: string,
): boolean {
  return Boolean(
    currentUserId &&
      bot.serviceMode === 'service' &&
      (bot.ownerId === currentUserId || bot.actions.includes('edit')),
  );
}

/** 服务 Bot 评测菜单仅对 Owner 或显式编辑协作者可见。 */
export function canOpenServiceBotEvalHistory(
  bot: BotDomain,
  currentUserId?: string,
): boolean {
  return canEditServiceBot(bot, currentUserId);
}

/** 草稿服务 Bot 的【发起评测】只对 Owner 或显式编辑协作者开放。 */
export function canOpenServiceBotEvaluation(
  bot: BotDomain,
  currentUserId?: string,
): boolean {
  return bot.lifecycle === 'draft' && canEditServiceBot(bot, currentUserId);
}

/**
 * TeamClaw's managed chat directory only exposes online service bots. For a
 * service Coding Bot that is still draft/prestable, AIXCoding owns the usable
 * runtime and is reached through its standalone route instead.
 */
export function isDraftOrPrestableServiceCodingBot(bot: BotDomain): boolean {
  return Boolean(
    bot.runtime?.isAgentCodingBot &&
      bot.serviceMode === 'service' &&
      (bot.lifecycle === 'draft' || bot.lifecycle === 'prestable'),
  );
}

/**
 * Draft/verify Coding Chat is an authoring/verification surface, not the
 * normal managed-chat action. Keep it aligned with Bot detail access: Owner,
 * explicit edit collaborator, or a backend-granted service verification
 * operator.
 */
export function canOpenDraftOrPrestableServiceCodingBot(bot: BotDomain, currentUserId?: string): boolean {
  return isDraftOrPrestableServiceCodingBot(bot) && canEnterBotDetail(bot, currentUserId);
}

export function buildDraftOrPrestableServiceCodingBotChatHref(bot: BotDomain): string {
  const params = new URLSearchParams({ botId: bot.id });
  if (bot.ownerId) params.set('ownerId', bot.ownerId);

  // AIXCoding maps prestable to stage=verify and requires a valid publish ID
  // when a stage is selected. If the list DTO omits it, keep the direct Bot
  // URL and let the runtime surface its own bootstrap error.
  const publishId = Number(bot.harnessContext?.botPublishId);
  if (bot.lifecycle === 'prestable' && Number.isInteger(publishId) && publishId > 0) {
    params.set('publishId', String(publishId));
    params.set('stage', 'verify');
  }
  return `/coding/coding-chat?${params.toString()}`;
}
const actions: BotAction[] = [
  'view',
  'edit',
  'chat',
  'publish',
  'offline',
  'restart',
  'logs',
  'instances',
  'evaluation',
  'activate',
  'claim-lock',
  'authorize',
];

const blockedEntryReasons: Partial<Record<BotDomain['lifecycle'], string>> = {
  deploying: 'Bot 部署中，暂不能进入',
  prestable: 'Bot 预发布中，暂不能进入',
  offline: 'Bot 已离线，请恢复运行后再进入',
  failed: 'Bot 状态异常，请修复后再进入',
  unknown: 'Bot 状态未知，请刷新后重试',
};

export function getBotEntryAvailability(bot: BotDomain): BotActionAvailability {
  const disabledReason = bot.pendingRestart
    ? bot.pendingRestart.status === 'FAILED'
      ? '本次重启失败，请查看日志或重试'
      : 'Bot 正在重启，请就绪后再进入'
    : isServiceVerification(bot) ? undefined : blockedEntryReasons[bot.lifecycle];
  return {
    action: 'view',
    visible: true,
    enabled: !disabledReason,
    disabledReason,
  };
}

export function getBotActionAvailability(bot: BotDomain, context: BotPolicyContext = {}): BotActionAvailability[] {
  return actions.map((action) => {
    let enabled = true;
    let disabledReason: string | undefined;
    let visible = true;
    if (['view', 'edit', 'chat'].includes(action)) {
      const entry = getBotEntryAvailability(bot);
      if (!entry.enabled) {
        enabled = false;
        disabledReason = entry.disabledReason;
      }
    }
    if (action === 'logs') {
      if (bot.lifecycle === 'offline') {
        visible = false;
        enabled = false;
        disabledReason = 'Bot 已下线或回收';
      } else if (!bot.runtime.capabilityProfile.canViewLogs) {
        enabled = false;
        disabledReason = '当前 Bot 暂不支持日志查询';
      }
    }
    if (action === 'view' && context.canView === false) {
      enabled = false;
      disabledReason = '无查看权限';
    }
    if (action === 'edit' && context.canEdit === false) {
      enabled = false;
      disabledReason = '无编辑权限';
    }
    if (['edit', 'publish', 'offline', 'restart', 'activate', 'claim-lock', 'authorize'].includes(action)) {
      if (!bot.runtime.capabilityProfile.canEdit) {
        enabled = false;
        disabledReason = bot.runtime.engine === 'unknown' ? '引擎未识别' : '当前引擎不支持该操作';
      }
      if (bot.lifecycle === 'deploying' || (bot.pendingRestart && bot.pendingRestart.status !== 'FAILED')) {
        enabled = false;
        disabledReason = 'Bot 部署中';
      }
    }
    if (bot.lock?.status === 'other' && ['edit', 'publish', 'offline', 'restart'].includes(action)) {
      enabled = false;
      disabledReason = '该 Bot 正被他人编辑，请先抢锁';
    }
    if (bot.lifecycle === 'offline' && !['view', 'activate'].includes(action)) {
      enabled = false;
      disabledReason = 'Bot 已下线或回收';
    }
    if (context.apiReady?.[action] === false) {
      enabled = false;
      disabledReason = '接口尚未接入，暂不能执行此操作';
    }
    return { action, visible, enabled, disabledReason, dangerous: ['offline', 'restart'].includes(action) };
  });
}

/** 新增通用协作只覆盖团队空间中的普通云端个人 Bot；Coding 保留既有定制链路。 */
export function isTeamPersonalCollaborationBot(bot: BotDomain): boolean {
  const engine = bot.runtime.engine.toLowerCase().replace(/[\s_-]/g, '');
  return bot.serviceMode === 'non-service' && bot.deployment === 'cloud' &&
    bot.spaceKind === 'team' && !bot.runtime.isAgentCodingBot &&
    !['aicoding', 'applicationcoding', 'claudecode'].includes(engine) &&
    !['personalcoding', 'applicationcoding', 'generalcc'].includes(bot.runtime.templateType?.trim().toLowerCase() ?? '');
}

export function canEnterPersonalBotEditorAfterLock(bot: BotDomain): boolean {
  return isTeamPersonalCollaborationBot(bot) && bot.lifecycle === 'running' && bot.actions.includes('edit');
}

export function getInventoryActionAvailability(bot: BotDomain, action: BotInventoryAction): BotActionAvailability {
  if (bot.pendingRestart && bot.pendingRestart.status !== 'FAILED' && ['edit', 'restart', 'engine_restart'].includes(action))
    return { action: action as BotAction, visible: bot.actions.includes(action), enabled: false, disabledReason: 'Bot 正在重启' };
  // The validation entry opens a read-only editor; it does not grant config writes.
  if (action === 'edit' && canValidateServiceBot(bot)) {
    return { action: 'edit', visible: true, enabled: true };
  }
  if (action === 'edit' && isTeamPersonalCollaborationBot(bot) &&
      bot.actions.includes('edit') && bot.needsEditLock && bot.lock?.status !== 'mine') {
    return { action: 'edit', visible: true, enabled: false, disabledReason: '请先获取编辑锁' };
  }
  const backendReason = bot.disabledActions[action];
  const declaredEnabled = bot.actions.includes(action);
  const visible = declaredEnabled || Boolean(backendReason);
  if (!visible) return { action: action as BotAction, visible: false, enabled: false };
  if (['view', 'edit', 'chat'].includes(action)) {
    const entry = getBotEntryAvailability(bot);
    if (!entry.enabled) {
      return {
        action: action as BotAction,
        visible: true,
        enabled: false,
        disabledReason: entry.disabledReason,
      };
    }
  }
  if (bot.lock?.status === 'other' && ['edit', 'restart'].includes(action)) {
    return {
      action: action as BotAction,
      visible: true,
      enabled: false,
      disabledReason: '该 Bot 正被他人编辑，请先抢锁',
    };
  }
  return {
    action: action as BotAction,
    visible: true,
    enabled: declaredEnabled,
    disabledReason: declaredEnabled ? undefined : backendReason,
  };
}

export type BotCollaborationMode = 'authorize' | 'request';

// VIEW_CONFIG grants read-only configuration access, but the inventory
// backend emits it only for an explicit collaborator on a supported Bot. Treat it
// as collaboration standing (not edit capability). Approved collaborators
// may also be identified by lifecycle/management actions such as EDIT,
// RESTART_PUBLISH or OFFLINE. Ordinary Space members are reduced to VIEW/CHAT.
// Do not infer standing from disabledActions: denied operations are returned
// there for ordinary members as well.
const NON_STANDING_ACTIONS = new Set(['view', 'chat']);

/** inventory `actions` 含 view/chat 之外的操作即为显式协作者（standing）。 */
export function hasBotCollaborationStanding(bot: BotDomain): boolean {
  return bot.actions.some((action) => !NON_STANDING_ACTIONS.has(action));
}

/**
 * 当前用户是否具备该 Bot 的编辑 standing：Owner 直判，或 inventory actions 表明是
 * 显式协作者。空间可见 ≠ 协作身份——普通空间成员（仅 view/chat）对编辑锁应为禁用态，
 * 锁写请求也会被后端以权限拒绝（防枚举 404）。
 */
export function hasBotEditStanding(
  bot: BotDomain,
  currentUserId: string | undefined,
): boolean {
  if (currentUserId && bot.ownerId === currentUserId) return true;
  return hasBotCollaborationStanding(bot);
}

export function getBotCollaborationMode(
  bot: BotDomain,
  isOwner: boolean,
): BotCollaborationMode | undefined {
  // 团队空间的协作入口不按服务化区分：Owner 可授权编辑者、空间成员可申请，
  // 服务 Bot、AI Coding Bot 与团队空间内的非服务 Bot（如迁入团队的个人 Bot）
  // 统一由空间协作契约治理。个人空间 Bot 仍不开放协作入口。
  if (bot.spaceKind !== 'team') return undefined;
  if (isOwner) return 'authorize';

  return hasBotCollaborationStanding(bot) ? undefined : 'request';
}

/**
 * 公开设置菜单项可用性（collab-permission-entry-migration AC-02/AC-03）：
 * 仅 Bot Owner 可变更公开设置；他人持编辑锁时同样禁用。
 * 服务 Bot 在发布到线上（lifecycle==='running'）之前不可变更公开设置：未发布的服务 Bot
 * 尚不可被其他对象使用，开放公开设置会暴露一个不可用的 Bot。个人 Bot / 桌面 Bot 不受此约束。
 * TODO：团队空间下「Owner 非当前用户但已获操作权限」的 Bot 是否放开，待对应模块决策后修订（Spec 2026-09-24 AC-02 登记）。
 */
export function getGeneralConfigAvailability(
  bot: BotDomain,
  isOwner: boolean,
  lockedByOther: boolean,
): { enabled: boolean; disabledReason?: string } {
  if (!isOwner) return { enabled: false, disabledReason: '仅 Bot Owner 可变更公开设置' };
  if (bot.serviceMode === 'service' && bot.lifecycle !== 'running') {
    return { enabled: false, disabledReason: '服务 Bot 未发布前暂不可变更公开设置' };
  }
  if (lockedByOther) return { enabled: false, disabledReason: '该 Bot 正被他人编辑，请先抢锁' };
  return { enabled: true };
}
