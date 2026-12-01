import type { BotEditorModel, BotModelTarget } from '@/domain/botEditor';
import { botEditorController } from '@/services/backendApi/bots/botEditorController';

export async function listRoutineModelCatalog(
  botId: string,
  ownerId?: string,
  target?: BotModelTarget,
): Promise<BotEditorModel[]> {
  const models: BotEditorModel[] = [];
  const seen = new Set<string>();
  for (let page = 1; ; page += 1) {
    const response =
      target || page > 1
        ? await botEditorController.listModels(botId, ownerId, { ...target, page })
        : await botEditorController.listModels(botId, ownerId);
    const items = response.data?.items || [];
    let added = 0;
    for (const item of items) {
      const key = `${item.runtime || ''}:${item.model_id}`;
      if (!item.model_id || seen.has(key)) continue;
      seen.add(key);
      added += 1;
      models.push({
        id: item.model_id,
        name: item.display_name || item.name || item.model_id,
        provider: item.provider,
        runtime: item.runtime,
        upstream_provider_id: item.upstream_provider_id,
        upstream_provider_name: item.upstream_provider_name,
        model_provider: item.model_provider,
      });
    }
    if (!added || items.length < 100 || page * 100 >= (response.data?.total || 0)) return models;
  }
}
