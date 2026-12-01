import { botEditorController } from '@/services/backendApi/bots/botEditorController';
import { listRoutineModelCatalog } from '@/services/botWorkshop/routineModelCatalog';
jest.mock('@/services/backendApi/bots/botEditorController', () => ({ botEditorController: { listModels: jest.fn() } }));
const controller = botEditorController as jest.Mocked<typeof botEditorController>;
beforeEach(() => jest.resetAllMocks());
it('retains template provider catalog metadata without returning credentials', async () => {
  controller.listModels.mockResolvedValue({
    data: {
      total: 1,
      items: [
        {
          model_id: 'codex/provider/alpha/vendor/model',
          name: 'vendor/model',
          provider: 'codex',
          runtime: 'codex',
          display_name: 'Provider Model',
          upstream_provider_id: 'alpha',
          upstream_provider_name: 'Alpha',
          model_provider: 'aix_template_alpha',
          api_key_ciphertext: 'not-public',
        },
      ],
    },
  });
  const models = await listRoutineModelCatalog('bot-1', 'owner-1');
  expect(models[0]).toMatchObject({
    id: 'codex/provider/alpha/vendor/model',
    name: 'Provider Model',
    runtime: 'codex',
    upstream_provider_id: 'alpha',
    upstream_provider_name: 'Alpha',
  });
  expect(JSON.stringify(models)).not.toContain('not-public');
});

it('loads template models beyond the first catalog page and keeps the selected target', async () => {
  const first = Array.from({ length: 100 }, (_, i) => ({ model_id: `codex/m${i}`, name: `M${i}`, provider: 'codex' }));
  controller.listModels
    .mockResolvedValueOnce({ data: { total: 101, items: first } })
    .mockResolvedValueOnce({
      data: {
        total: 101,
        items: [{ model_id: 'codex/provider/alpha/last', name: 'Last', provider: 'codex', runtime: 'codex' }],
      },
    });
  const models = await listRoutineModelCatalog('bot-1', 'owner-1', {
    stage: 'online',
    device_uuid: 'instance',
  });
  expect(models).toHaveLength(101);
  expect(controller.listModels).toHaveBeenLastCalledWith('bot-1', 'owner-1', {
    stage: 'online',
    device_uuid: 'instance',
    page: 2,
  });
});
