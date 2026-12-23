import { draftRuntimeState } from './draftRuntimeState';
import type { BotDomain } from '@/domain/botWorkshop';
import type { BotRestartStatusDto } from '@/services/backendApi/bots/botController';
import { useBotWorkshopStore } from '@/stores/botWorkshopStore';
import { restoreCodingRestart, saveRestartObservation, supportsCodingRestartProgress } from './restartProgressStorage';

/** Restart mutation and status endpoints share this optional extension. */
export interface BotRestartResponse {
  status?: string;
  ext?: BotRestartStatusDto['ext'];
}
export interface CodingRestartRecord {
  operationId: string;
  status: string;
  phase?: string;
  message?: string;
  warning?: string;
}
export function readCodingRestartRecord(dto: unknown): CodingRestartRecord | undefined {
  const record = (dto as BotRestartResponse | undefined)?.ext?.aicoding?.restart;
  if (!record) return undefined;
  const operationId = typeof record.operation_id === 'string' ? record.operation_id.trim() : '';
  const status = typeof record.status === 'string' ? record.status.trim().toUpperCase() : '';
  if (!operationId || !status) return undefined;
  const warning =
    record.warning && typeof record.warning === 'object'
      ? (record.warning as { message?: unknown }).message
      : record.warning;
  return {
    operationId,
    status,
    phase: typeof record.phase === 'string' ? record.phase.trim().toUpperCase() : undefined,
    message: typeof record.message === 'string' ? record.message : undefined,
    warning: typeof warning === 'string' ? warning : undefined,
  };
}
export function withRestartResponse(
  item: BotDomain,
  response: BotRestartResponse | undefined,
  now = Date.now(),
): BotDomain {
  const record = readCodingRestartRecord(response);
  if (record && ['RUNNING', 'SUCCEEDED', 'FAILED'].includes(record.status) && supportsCodingRestartProgress(item)) {
    return {
      ...item,
      rawStatus: record.status === 'FAILED' ? 'FAILED' : 'PENDING',
      rawDisplayState: undefined,
      lifecycle:
        record.status === 'FAILED'
          ? 'failed'
          : item.serviceMode === 'service' && item.lifecycle === 'draft'
          ? 'draft'
          : 'deploying',
      pendingRestart: {
        operationId: record.operationId,
        startedAt: now,
        status: record.status === 'FAILED' ? 'FAILED' : record.status === 'SUCCEEDED' ? 'UNKNOWN' : 'RUNNING',
        phase: record.status === 'SUCCEEDED' ? undefined : record.phase,
        phaseStartedAt: record.phase && record.status !== 'SUCCEEDED' ? now : undefined,
        message: record.message,
        warning: record.warning,
      },
    };
  }
  const status = response?.status?.trim();
  if (!status) return item;
  return {
    ...item,
    rawStatus: status,
    rawDisplayState: undefined,
    lifecycle: status.toUpperCase() === 'ACTIVE' ? 'running' : 'deploying',
  };
}
export function applyRestartOutcome(bot: BotDomain, response: BotRestartResponse | undefined, now = Date.now()): void {
  // Persistence precedes navigation/reload, including when the Bot is not in this store.
  const updated = withRestartResponse(bot, response, now);
  if (updated.pendingRestart) saveRestartObservation(bot, updated.pendingRestart);
  useBotWorkshopStore.setState((state) => ({
    items: state.items.map((item) =>
      item.id === bot.id && item.ownerId === bot.ownerId ? withRestartResponse(item, response, now) : item,
    ),
  }));
}

/** Inventory ACTIVE and timeouts never complete an operation. Only status+detail can. */
export function reconcileRestartPins(previous: BotDomain[], fresh: BotDomain[]): BotDomain[] {
  return fresh.map((item) => {
    const previousItem = previous.find((entry) => entry.id === item.id && entry.ownerId === item.ownerId);
    const pin = previousItem?.pendingRestart ?? restoreCodingRestart(item) ?? item.pendingRestart;
    if (!pin || !(supportsCodingRestartProgress(item) || supportsCodingRestartProgress(previousItem ?? item)))
      return item;
    if (pin.status === 'FAILED') return { ...item, lifecycle: 'failed', rawStatus: 'FAILED', pendingRestart: pin };
    if (item.rawStatus?.toUpperCase() === 'ACTIVE')
      return {
        ...item,
        rawStatus: 'PENDING',
        rawDisplayState: undefined,
        lifecycle: item.serviceMode === 'service' && item.lifecycle === 'draft' ? 'draft' : 'deploying',
        pendingRestart: pin,
      };
    return { ...item, pendingRestart: pin };
  });
}
export function needsFastInventorySync(bot: BotDomain): boolean {
  return (
    Boolean(bot.pendingRestart && bot.pendingRestart.status !== 'FAILED') ||
    bot.rawStatus?.toUpperCase() === 'REACTIVATING' || draftRuntimeState(bot) === 'deploying'
  );
}
