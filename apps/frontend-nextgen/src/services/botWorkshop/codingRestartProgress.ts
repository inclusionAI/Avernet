import type { BotDomain } from '@/domain/botWorkshop';
import { getBot, getBotRestartStatus } from '@/services/backendApi/bots/botController';
import { mapBotDto } from '@/services/bots/botMapper';
import { readCodingRestartRecord } from './botRestartTracking';
import { readRestartObservation } from './restartProgressStorage';

/** Read-only observation: callers fence the operation and AbortSignal before committing. */
export async function refreshCodingRestartProgress(
  bot: BotDomain,
  userId: string,
  signal: AbortSignal,
  now = Date.now(),
): Promise<BotDomain> {
  const pin = bot.pendingRestart;
  if (!pin || !bot.ownerId) return bot;
  const unknown = (message: string): BotDomain => ({
    ...bot,
    pendingRestart: {
      ...pin,
      status: 'UNKNOWN',
      phase: undefined,
      message,
    },
  });
  try {
    const response = await getBotRestartStatus(bot.id, { userId, ownerId: bot.ownerId, signal });
    if (signal.aborted) return bot;
    const record = readCodingRestartRecord(response.data);
    if (!record || record.operationId !== pin.operationId) return unknown('重启状态暂未确认，正在重新查询。');
    if (!['RUNNING', 'SUCCEEDED', 'FAILED'].includes(record.status)) return unknown('正在确认重启进度，请稍候。');
    if (record.status === 'SUCCEEDED' && response.data?.is_ready) {
      // Read the new runtime/binding before enabling entry; status ACTIVE alone is insufficient.
      const detail = await getBot(bot.id, bot.ownerId, { signal, userId });
      if (signal.aborted) return bot;
      const confirmed = readCodingRestartRecord(detail.data);
      if (
        detail.data &&
        confirmed?.operationId === pin.operationId &&
        confirmed.status === 'SUCCEEDED' &&
        detail.data.status === 'ACTIVE'
      ) {
        const fresh = mapBotDto(detail.data, undefined, userId).item;
        if (fresh.id === bot.id && fresh.ownerId === bot.ownerId) return fresh;
      }
      return unknown('正在确认新的运行实例，请稍候。');
    }
    if (record.status === 'SUCCEEDED') return unknown('重启已完成，正在等待 Bot 就绪。');
    const saved = readRestartObservation(bot);
    const priorStart =
      pin.phase === record.phase
        ? pin.phaseStartedAt
        : saved?.operationId === pin.operationId && saved.phase === record.phase
        ? saved.phaseStartedAt
        : undefined;
    return {
      ...bot,
      ...(record.status === 'FAILED' ? { lifecycle: 'failed' as const, rawStatus: 'FAILED' } : {}),
      pendingRestart: {
        ...pin,
        status: record.status === 'FAILED' ? 'FAILED' : 'RUNNING',
        phase: record.phase,
        phaseStartedAt: Math.min(priorStart ?? now, now),
        message: record.message,
        warning: record.warning,
      },
    };
  } catch {
    return signal.aborted ? bot : unknown('暂时无法获取重启进度，正在重试。');
  }
}
