import { adminService } from '@/services/admin';
import type { ChatBotView } from './botSessionService';

type Result = { spaceId: number; message?: never } | { message: string; spaceId?: never };

/** Check current accessible spaces, including later pages; never infer access from collaboration. */
export async function preflightBotManagement(bot: ChatBotView): Promise<Result> {
  const ownerId = bot.engineOwnerId;
  const owner = bot.ownerName && ownerId && bot.ownerName !== ownerId
    ? `${bot.ownerName}（${ownerId}）`
    : bot.ownerName || ownerId;
  const ownerLabel = owner ? `该 Bot 的负责人 ${owner}` : '该 Bot 的负责人';
  const spaceId = Number(bot.spaceId);
  if (!Number.isSafeInteger(spaceId) || spaceId <= 0) {
    return { message: `Bot「${bot.displayName}」尚未分配可进入的公共空间。请联系${ownerLabel}确认空间归属，并协助配置公共空间及访问权限。` };
  }
  let page = 1;
  let seen = 0;
  while (true) {
    const result = await adminService.listSpaces({ page, pageSize: 100, scope: 'accessible' });
    if (result.error || !result.data) {
      return { message: `暂时无法确认空间访问权限，请稍后重试。若问题持续，请联系${ownerLabel}。` };
    }
    const { items, total, hasMore, pageSize } = result.data;
    if (items.some((space) => space.spaceId === spaceId)) return { spaceId };
    seen += items.length;
    const more = hasMore ?? (total !== undefined ? seen < total : items.length >= pageSize);
    if (!more) break;
    if (!items.length) {
      return { message: '暂时无法确认空间访问权限，请稍后重试。' };
    }
    page += 1;
  }
  const space = bot.spaceName ? `「${bot.spaceName}」` : '';
  return {
    message: `你尚未加入 Bot「${bot.displayName}」所属的空间${space}，协作授权不会自动授予空间访问权限。\n请联系${ownerLabel}或所属空间负责人，将您和该 Bot 移动至同一团队空间，即可拥有管理入口。`,
  };
}
