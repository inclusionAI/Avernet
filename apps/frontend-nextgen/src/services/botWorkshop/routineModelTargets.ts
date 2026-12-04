import type { BotEditorModel, BotModelTarget } from '@/domain/botEditor';

/** Multi-instance tasks can select only models offered by all their target instances. */
export async function readTargetModels(
  load: (target?: BotModelTarget) => Promise<BotEditorModel[]>,
  stage: BotModelTarget['stage'],
  deviceIds: string[],
): Promise<BotEditorModel[]> {
  if (!stage) return load();
  if (!deviceIds.length) return load({ stage });
  const key = (model: BotEditorModel) => JSON.stringify([model.id, model.runtime]);
  let common = await load({ stage, device_uuid: deviceIds[0] });
  for (const device_uuid of deviceIds.slice(1)) {
    if (!common.length) break;
    const available = new Set((await load({ stage, device_uuid })).map(key));
    common = common.filter((model) => available.has(key(model)));
  }
  return common;
}
