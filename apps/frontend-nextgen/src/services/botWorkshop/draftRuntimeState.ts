import type { BotDomain } from '@/domain/botWorkshop';

/** Publication phase and draft-container readiness are separate facts. */
export function draftRuntimeState(bot: BotDomain): 'deploying' | 'failed' | undefined {
  if (bot.serviceMode !== 'service' || !(bot.rawPublishStatus?.toUpperCase() === 'DRAFT' || (!bot.rawPublishStatus && bot.rawDisplayState === 'service_draft'))) return undefined;
  const status = bot.rawStatus?.toUpperCase();
  if (status && ['PENDING', 'PROVISIONING', 'REACTIVATING'].includes(status)) return 'deploying';
  if (status && ['FAILED', 'ERROR'].includes(status)) return 'failed';
  return undefined;
}
