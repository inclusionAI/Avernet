import type { BotDomain, BotRestartTracking } from '@/domain/botWorkshop';

type Target = Pick<BotDomain, 'id' | 'ownerId'>;
interface Observation {
  operationId: string;
  startedAt: number;
  phase?: string;
  phaseStartedAt?: number;
}
const prefix = 'coding-restart-observation:v1:';
const key = (bot: Target) => `${prefix}${encodeURIComponent(bot.ownerId || '')}:${encodeURIComponent(bot.id)}`;

/** Origin/tab-scoped metadata, never credentials or trusted server lifecycle. */
export function readRestartObservation(bot: Target): Observation | undefined {
  try {
    if (!bot.ownerId) return undefined;
    const text = sessionStorage.getItem(key(bot));
    if (!text || text.length > 2048) return undefined;
    const value: unknown = JSON.parse(text);
    if (!value || typeof value !== 'object') return undefined;
    const entry = value as Partial<Observation>;
    if (
      typeof entry.operationId !== 'string' ||
      !entry.operationId.trim() ||
      typeof entry.startedAt !== 'number' ||
      !Number.isFinite(entry.startedAt) ||
      entry.startedAt < 0
    )
      return undefined;
    return {
      operationId: entry.operationId,
      startedAt: entry.startedAt,
      phase: typeof entry.phase === 'string' ? entry.phase : undefined,
      phaseStartedAt:
        typeof entry.phaseStartedAt === 'number' && Number.isFinite(entry.phaseStartedAt)
          ? entry.phaseStartedAt
          : undefined,
    };
  } catch {
    return undefined;
  } // Storage may be denied; in-memory tracking still works.
}

export function saveRestartObservation(bot: Target, pin: BotRestartTracking | undefined): void {
  if (!bot.ownerId) return;
  try {
    if (!pin) {
      sessionStorage.removeItem(key(bot));
      return;
    }
    const saved = readRestartObservation(bot);
    // Keep a prior phase clock during UNKNOWN/reload; never expose it as a live phase.
    const phase = pin.phase ?? (saved?.operationId === pin.operationId ? saved.phase : undefined);
    const phaseStartedAt =
      pin.phaseStartedAt ?? (saved?.operationId === pin.operationId ? saved.phaseStartedAt : undefined);
    sessionStorage.setItem(
      key(bot),
      JSON.stringify({ operationId: pin.operationId, startedAt: pin.startedAt, phase, phaseStartedAt }),
    );
  } catch {
    /* Browser storage is optional; never break a successful restart. */
  }
}

export function rememberAcceptedCodingRestart(bot: Target, operationId: string, now = Date.now()): void {
  if (!operationId.trim()) return;
  const saved = readRestartObservation(bot);
  saveRestartObservation(bot, {
    operationId: operationId.trim(),
    startedAt: saved?.operationId === operationId.trim() ? saved.startedAt : now,
    status: 'UNKNOWN',
  });
}

export function supportsCodingRestartProgress(bot: BotDomain): boolean {
  return Boolean(
    bot.runtime.isAgentCodingBot &&
      bot.deployment !== 'local' &&
      (bot.serviceMode !== 'service' || bot.lifecycle === 'draft' || bot.pendingRestart),
  );
}

export function restoreCodingRestart(bot: BotDomain): BotRestartTracking | undefined {
  if (!supportsCodingRestartProgress(bot)) return undefined;
  const saved = readRestartObservation(bot);
  return saved ? { operationId: saved.operationId, startedAt: saved.startedAt, status: 'UNKNOWN' } : undefined;
}

/** Query hints identify a candidate; the authorized inventory still decides applicability. */
export function consumeCodingRestartHint(items: BotDomain[], search: string): boolean {
  const params = new URLSearchParams(search);
  const id = params.get('restart_bot_id');
  const ownerId = params.get('restart_owner_id');
  const operationId = params.get('restart_operation_id');
  if (!id || !ownerId || !operationId?.trim() || operationId.length > 256) return false;
  const bot = items.find((item) => item.id === id && item.ownerId === ownerId && supportsCodingRestartProgress(item));
  if (!bot) return false;
  rememberAcceptedCodingRestart(bot, operationId);
  return readRestartObservation(bot)?.operationId === operationId.trim();
}
