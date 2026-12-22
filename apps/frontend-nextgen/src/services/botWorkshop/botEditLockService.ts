import { isSameHumanIdentity } from '@/domain/userIdentity';
import type { BotDomain } from '@/domain/botWorkshop';
import { botEditorController } from '@/services/backendApi/bots/botEditorController';
import { BackendRequestError } from '@/services/backendApi/httpClient';
import { isEnvelopeFailure } from '@/services/backendApi/types';
import { extractFriendlyErrorMessage } from '@/utils/requestErrorHandler';

/**
 * 编辑锁请求的权限拒绝分类（fix-edit-lock-steal-permission-ux）：
 * 后端把「无协作 standing / 无 grant」刻意回应为防枚举 404（业务 code 落在
 * floor(code/1000) === 404 段，与「Bot 不存在」字节级一致），文案只能前端翻译。
 * 仅为锁操作调用点映射，别处的 404 仍可能是真「不存在」。
 */
/** 业务信封 code 落在 python not-found 段（404000–404999）。 */
function isEnvelopeNotFound(response: unknown): boolean {
  const env = response as { code?: unknown } | null | undefined;
  return (
    typeof env === 'object' && env !== null &&
    typeof env.code === 'number' && Math.floor(env.code / 1000) === 404
  );
}

function isLockPermissionRefusal(error: unknown): boolean {
  if (error instanceof BackendRequestError) {
    if (error.status === 404) return true;
    if (isEnvelopeNotFound(error.data)) return true;
  }
  return isEnvelopeNotFound(error);
}

/** 权限拒绝文案模板（claim/steal 与 release 共用，由 fallback 区分场景）。 */
function lockPermissionRefusalMessage(fallback: string): string {
  return `${fallback}：你尚无该 Bot 的编辑权限，可向 Owner 申请协作权限；若刚变更过 Bot，请刷新后重试`;
}

/** 锁操作分类翻译：404 段 → 权限指引文案；其余错误维持既有 message / 兜底。 */
function lockFailureMessage(
  error: unknown,
  fallback: string,
): string {
  if (isLockPermissionRefusal(error)) return lockPermissionRefusalMessage(fallback);
  if (error instanceof Error && error.message) return error.message;
  return extractFriendlyErrorMessage(error, fallback);
}

export const botEditLockService = {
  async read(bot: BotDomain, currentUserId: string) {
    const response = await botEditorController.getEditLock(bot.id, bot.ownerId, { suppressErrorNotification: true });
    if (isEnvelopeFailure(response) || !response.data) throw new Error(response.message || '编辑锁状态加载失败');
    const lock = response.data;
    return {
      canEdit: lock.can_edit === true,
      needLock: lock.need_lock,
      hasCollaborators: lock.has_collaborators,
      lock: lock.locked ? {
        status: isSameHumanIdentity(lock.holder_user_id, currentUserId, 'human') ? 'mine' as const : 'other' as const,
        holderUserId: lock.holder_user_id ?? undefined,
        holderName: lock.holder_name ?? undefined,
      } : undefined,
    };
  },
  async claim(bot: BotDomain) {
    const requestOptions = { suppressErrorNotification: true } as const;
    try {
      const response = await (bot.lock?.status === 'other'
        ? botEditorController.stealEditLock(bot.id, bot.ownerId, requestOptions)
        : botEditorController.acquireEditLock(bot.id, bot.ownerId, requestOptions));
      if (isEnvelopeFailure(response)) {
        if (isEnvelopeNotFound(response)) throw new Error(lockPermissionRefusalMessage('未获取编辑锁'));
        throw new Error(response.message || '获取编辑锁失败');
      }
      const lock = response.data;
      if (lock?.need_lock === false && lock.locked === false) return;
      if (lock?.acquired !== true) {
        const holder = lock?.holder_name || lock?.holder_user_id;
        throw new Error(holder ? `未获取到编辑锁，当前由 ${holder} 持有，请刷新后重试` : '未获取到编辑锁，请刷新后重试');
      }
    } catch (error) {
      throw new Error(lockFailureMessage(error, '未获取编辑锁'));
    }
  },
  async release(bot: BotDomain) {
    const requestOptions = { suppressErrorNotification: true } as const;
    try {
      const response = await botEditorController.releaseEditLock(bot.id, bot.ownerId, requestOptions);
      if (isEnvelopeFailure(response) || response.data?.released !== true) {
        throw new Error(
          response.message && isEnvelopeFailure(response) ? response.message : '释放编辑锁失败，请刷新后重试',
        );
      }
    } catch (error) {
      throw new Error(lockFailureMessage(error, '释放编辑锁失败'));
    }
  },
};
