import { readTargetModels } from '@/services/botWorkshop/routineModelTargets';
import { readModelPages } from '@/services/botWorkshop/providerCatalogPages';

it('reads every page in API order, including models with the same name', async () => {
  const rows = Array.from({ length: 201 }, (_, i) => ({ id: `model-${i}`, name: 'Shared' }));
  const fetch = jest.fn(async (page: number, size: number) => ({
    items: rows.slice((page - 1) * size, page * size),
    total: rows.length,
  }));
  expect(await readModelPages(fetch)).toEqual(rows);
  expect(fetch.mock.calls).toEqual([
    [1, 100],
    [2, 100],
    [3, 100],
  ]);
});
it('never reports a partial catalog as complete on request failure', async () => {
  const fetch = jest
    .fn()
    .mockResolvedValueOnce({ items: Array(100).fill('m'), total: 200 })
    .mockRejectedValue(new Error('offline'));
  await expect(readModelPages(fetch)).rejects.toThrow('offline');
});

it('does not silently return half of a known catalog if it changes between pages', async () => {
  await expect(readModelPages(async () => ({ items: ['foo'], total: 100 }))).rejects.toThrow('重新加载');
});

it('preserves the stage and intersects selected instances by full ID and runtime', async () => {
  const models = ['a', 'b'].map((p) => ({
    id: `codex/provider/${p}/same`,
    runtime: 'codex',
    provider: 'codex',
    name: 'Shared',
  }));
  const load = jest
    .fn()
    .mockResolvedValueOnce(models)
    .mockResolvedValueOnce([models[1], { ...models[0], runtime: 'another' }]);
  expect(await readTargetModels(load, 'online', ['device-a', 'device-b'])).toEqual([models[1]]);
  expect(load.mock.calls).toEqual([
    [{ stage: 'online', device_uuid: 'device-a' }],
    [{ stage: 'online', device_uuid: 'device-b' }],
  ]);
});
