import { botEditorController } from '@/services/backendApi/bots/botEditorController';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
jest.mock('@/services/backendApi/bots/botEditorController', () => ({ botEditorController: { listModels: jest.fn() } }));
const controller = botEditorController as jest.Mocked<typeof botEditorController>;

it('keeps optional public supplier metadata for routine display without copying arbitrary model fields', async () => {
  controller.listModels.mockResolvedValue({
    data: {
      items: [
        {
          model_id: 'codex/provider/alpha/shared',
          name: 'Shared',
          provider: 'codex',
          runtime: 'codex',
          upstream_provider_id: 'alpha',
          upstream_provider_name: 'Alpha',
          model_provider: 'aix_template_alpha',
          api_key: 'dummy',
        },
      ],
    },
  });
  await expect(botEditorService.listRoutineModels('bot', 'owner')).resolves.toEqual([
    {
      id: 'codex/provider/alpha/shared',
      name: 'Shared',
      provider: 'codex',
      runtime: 'codex',
      upstream_provider_id: 'alpha',
      upstream_provider_name: 'Alpha',
      model_provider: 'aix_template_alpha',
    },
  ]);
});
