import type { BotDomain } from '@/domain/botWorkshop';
import type { TodoOwner } from '@/domain/todos/models';
import { loadTodoBots, loadTodoOwners } from '@/services/todos/todoService';
import { safeReportError } from '@/utils/errorToast';
import { useEffect, useMemo, useState } from 'react';

/**
 * 加载待办详情使用的空间成员与 Bot 目录。
 *
 * hooks 负责把异步数据整理成页面可直接使用的数据结构；加载失败由全局错误通道提示。
 */
export function useTodoDetailParticipants(spaceId: number | undefined) {
  const [owners, setOwners] = useState<TodoOwner[]>([]);
  const [bots, setBots] = useState<BotDomain[]>([]);

  useEffect(() => {
    if (!spaceId) {
      setOwners([]);
      return;
    }
    let aborted = false;
    void loadTodoOwners(spaceId)
      .then((members) => {
        if (!aborted) setOwners(members);
      })
      .catch((cause) => {
        if (!aborted) {
          setOwners([]);
          safeReportError(cause, { title: '空间成员加载失败' });
        }
      });
    return () => {
      aborted = true;
    };
  }, [spaceId]);

  useEffect(() => {
    if (!spaceId) {
      setBots([]);
      return;
    }
    let aborted = false;
    void loadTodoBots(spaceId)
      .then((inventory) => {
        if (!aborted) setBots(inventory);
      })
      .catch((cause) => {
        if (!aborted) {
          setBots([]);
          safeReportError(cause, { title: 'Bot 目录加载失败' });
        }
      });
    return () => {
      aborted = true;
    };
  }, [spaceId]);

  const ownerBotUserIdMap = useMemo(() => {
    const map: Record<string, string> = {};
    bots.forEach((bot) => {
      const ownerId = bot.ownerId?.trim();
      if (!ownerId) return;
      [bot.id, bot.entityId?.trim()].forEach((botId) => {
        if (botId) map[botId.toLowerCase()] = ownerId;
      });
    });
    return map;
  }, [bots]);

  const botNameMap = useMemo(() => {
    const map: Record<string, string> = {};
    bots.forEach((bot) => {
      const botName = bot.name.trim();
      if (!botName) return;
      [bot.id, bot.entityId?.trim()].forEach((botId) => {
        if (botId) map[botId.toLowerCase()] = botName;
      });
    });
    return map;
  }, [bots]);

  return { owners, ownerBotUserIdMap, botNameMap };
}
