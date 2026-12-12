import type { BotDomain } from '@/services/botWorkshop';

/** 部署中且正走发布流——publish_status 属于构建/发布期(BUILDING/BUILT/草稿→试运行
 *  VALIDATE_PUB/试运行→正式运行 ONLINE_PUB),与 botLifecycleResolver 的
 *  DEPLOYING_PUBLISH_STATUSES 对齐。这类部署有 BaaS 发布单可查,加载完露出
 *  「查看发布单」,且 loading 时不拦推进文案。
 *  升级草稿的部署不在此列——它的 publish_status 仍是 DRAFT,只是草稿实例在
 *  PENDING/PROVISIONING 启动,没有发布单,按原行为展示「Bot 部署中,暂不能推进发布阶段」。 */
const PUBLISH_DEPLOY_STATUSES = new Set(['BUILDING', 'BUILT', 'VALIDATE_PUB', 'ONLINE_PUB']);
export function isPublishDeploying(bot: BotDomain): boolean {
  return (
    bot.lifecycle === 'deploying' &&
    PUBLISH_DEPLOY_STATUSES.has((bot.rawPublishStatus ?? '').toUpperCase())
  );
}

export function publicationManagementAvailability(bot: BotDomain) {
  if (bot.lifecycle === 'deploying') {
    return { visible: true, enabled: false, disabledReason: 'Bot 部署中，暂不能推进发布阶段' };
  }
  // 失败行不隐藏菜单：失败详情 Drawer 与退回草稿入口依赖该菜单，
  // 即使库存未声明任何发布动作（add-servicebot-failed-reset-draft）。
  return { visible: true, enabled: true };
}

/** 创建失败尚未进入发布生命周期时，可由通用容器重启接口重新拉起。 */
export function canRestartFailedServiceBot(bot: BotDomain) {
  return bot.serviceMode === 'service' && bot.rawStatus?.toUpperCase() === 'FAILED';
}

export function failedServiceDeleteReason(bot: BotDomain) {
  return bot.serviceMode === 'service' && bot.lifecycle === 'failed' && !bot.actions.includes('delete')
    ? '该 Bot 发布失败，当前暂不支持删除，请先重试恢复。'
    : undefined;
}

/**
 * 试运行发布文件数预检的引擎白名单（需求拍板 2026-12-10 调整：仅 openclaw
 * 引擎做预检）：其余引擎（teclaw / aicoding / claude_code / deepseek_harness
 * 等）直接走既有提交通道；引擎信息缺失按白名单外处理（跳过预检，不挡发布）。
 */
export function shouldSkipTrialPublishFileCheck(bot: BotDomain): boolean {
  const engine = bot.runtime.engine?.trim().toLowerCase();
  return engine !== 'openclaw';
}

export function botDeleteDisabledReason(bot: BotDomain, lockedByOther: boolean) {
  if (lockedByOther) return '该 Bot 正被他人编辑，暂时无法删除。';
  if (bot.actions.includes('delete')) return undefined;
  if (bot.lifecycle === 'deploying') return 'Bot 正在部署，暂时无法删除，请等待部署结束。';
  const reason = bot.disabledActions.delete;
  if (reason) return reason;
  return failedServiceDeleteReason(bot) ?? '当前状态暂不支持删除该 Bot。';
}
