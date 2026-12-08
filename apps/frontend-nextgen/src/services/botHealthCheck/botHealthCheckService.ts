import { getCapabilities } from '@/capabilities';
import type {
  BotHealthCapability,
  BotHealthCheckSummary,
  BotHealthCheckTarget,
  BotHealthPatchPreview,
} from '@/domain/botHealthCheck';
import {
  applyHarnessPatch,
  getHarnessDimHistory,
  getHarnessDimReport,
  previewHarnessPatch,
  startHarnessDiagnose,
  type HarnessDimHistoryResponseDto,
  type HarnessDimReportResponseDto,
} from '@/services/backendApi';
import { botEditorController } from '@/services/backendApi/bots/botEditorController';
import type { BotActionAvailability, BotDomain } from '@/services/botWorkshop';
import { mapBotHealthSummary as mapBotHealthSummaryTransform } from './botHealthCheckSummary';

function getHealthCapability(): BotHealthCapability {
  return getCapabilities().getBotHealthCapability().value;
}

export function resolveBotHealthActionAvailability(bot: BotDomain, userId?: string): BotActionAvailability {
  if (bot.deployment === 'local')
    return { action: 'health-check', visible: false, enabled: false, disabledReason: '桌面 Bot 不支持健康检查' };
  if (bot.runtime.engine !== 'openclaw') {
    return { action: 'health-check', visible: false, enabled: false, disabledReason: '当前引擎不支持健康检查' };
  }
  if (!bot.runtime.visibleInOpenCore) {
    return { action: 'health-check', visible: false, enabled: false, disabledReason: '当前运行时不可见' };
  }
  if (!bot.harnessContext?.entityId) {
    return { action: 'health-check', visible: true, enabled: false, disabledReason: '缺少健康检查所需的实体信息' };
  }
  if (bot.lifecycle === 'offline') {
    return { action: 'health-check', visible: true, enabled: false, disabledReason: 'Bot 已下线或回收' };
  }
  if (!userId?.trim()) {
    return { action: 'health-check', visible: true, enabled: false, disabledReason: '缺少当前用户身份' };
  }
  return { action: 'health-check', visible: true, enabled: true };
}

export function toHealthCheckTarget(bot: BotDomain, userId?: string): BotHealthCheckTarget | undefined {
  const availability = resolveBotHealthActionAvailability(bot, userId);
  if (!availability.visible || !availability.enabled || !bot.harnessContext || !userId?.trim()) return undefined;
  return {
    botId: bot.id,
    ownerId: bot.ownerId,
    isPublishedService: bot.serviceMode === 'service' && bot.lifecycle === 'running',
    userId: userId.trim(),
    botName: bot.name,
    engine: bot.runtime.engine,
    context: bot.harnessContext,
  };
}

export function mapBotHealthSummary(
  report: HarnessDimReportResponseDto,
  history: HarnessDimHistoryResponseDto,
  capability: BotHealthCapability = getHealthCapability(),
): BotHealthCheckSummary {
  return mapBotHealthSummaryTransform(report, history, capability);
}

export const botHealthCheckService = {
  getCapability: getHealthCapability,
  resolveAvailability: resolveBotHealthActionAvailability,
  toTarget: toHealthCheckTarget,
  mapSummary: mapBotHealthSummary,
  async load(target: BotHealthCheckTarget): Promise<BotHealthCheckSummary> {
    const [report, history] = await Promise.all([
      getHarnessDimReport({
        botId: target.botId,
        userId: target.userId,
        entityId: target.context.entityId,
        botPublishId: target.context.botPublishId,
      }),
      getHarnessDimHistory({
        botId: target.botId,
        userId: target.userId,
        entityId: target.context.entityId,
        botPublishId: target.context.botPublishId,
        page: 1,
        size: 20,
      }),
    ]);
    return mapBotHealthSummary(report, history);
  },
  async runDiagnose(target: BotHealthCheckTarget) {
    return startHarnessDiagnose(target.botId, target.userId, {
      entity_type: target.context.entityType,
      entity_id: target.context.entityId,
      scan_type: 'full',
      layer: 'L1',
      bot_publish_id: target.context.botPublishId,
    });
  },
  /** 目标文件由补丁操作决定。 */
  async previewPatch(target: BotHealthCheckTarget, patchId: string | number): Promise<BotHealthPatchPreview> {
    const response = await previewHarnessPatch({
      botId: target.botId,
      userId: target.userId,
      data: {
        entity_type: target.context.entityType,
        entity_id: target.context.entityId,
        patch_id_list: [Number(patchId)],
      },
    });
    if (response.success === false || !response.operations?.length) throw new Error('未能生成补丁预览');
    // DTO → Domain：Hook/组件只消费 Domain 类型，避免后端协议变化扩散到 UI
    return {
      risk_level: response.risk_level,
      operations: (response.operations ?? []).map((operation) => ({
        op: operation.op ?? 'patch',
        target: operation.target ?? '',
        diff: operation.diff || operation.content || undefined,
        op_summary: operation.op_summary ?? undefined,
      })),
    };
  },
  async createRepairDraft(target: BotHealthCheckTarget) {
    const sourceId = Number(target.context.botPublishId);
    if (!Number.isSafeInteger(sourceId) || sourceId <= 0) throw new Error('缺少已发布版本 ID，无法创建修复草稿');
    const result = await botEditorController.upgradeLifecycle(target.botId, sourceId, target.ownerId, target.userId);
    const draft = result.data;
    if (!draft || draft.status !== 'draft' || !Number.isSafeInteger(draft.publication_id) || draft.publication_id <= 0) {
      throw new Error('未能获取升级后的草稿版本');
    }
    return String(draft.publication_id);
  },
  async applyPatch(target: BotHealthCheckTarget, patchId: string | number, publishId = target.context.botPublishId) {
    return applyHarnessPatch({
      botId: target.botId,
      userId: target.userId,
      data: {
        entity_type: target.context.entityType,
        entity_id: target.context.entityId,
        patch_id_list: [Number(patchId)],
        bot_publish_id: publishId,
      },
    });
  },
};
