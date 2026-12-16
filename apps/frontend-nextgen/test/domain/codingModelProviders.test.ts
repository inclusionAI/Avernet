import { getModelProviderLabel, groupModelsByProvider } from '@/domain/codingModelProviders';

it.each([
  [{ provider: 'antchat', runtime: 'claude-code' }, 'Theta'],
  [{ provider: 'theta', runtime: 'claude-code' }, 'Theta'],
  [{ provider: 'codex', runtime: 'codex', id: 'codex/GLM-5.2' }, 'Theta'],
  [{ provider: 'codex', runtime: 'codex', model_provider: 'zhifu' }, 'Zhifu'],
  [{ provider: 'codefuse', runtime: 'codefuse-antcc', upstream_provider_id: 'antchat' }, 'Codefuse'],
  [{ provider: 'codex', runtime: 'codex', id: 'codex/provider/zhifu/a/b' }, 'Zhifu'],
  [{ provider: 'pi', runtime: 'pi', id: 'GLM-5.2' }, 'Theta'],
  [{ provider: 'deepseek-harness', runtime: 'deepseek-harness', id: 'DeepSeek-V4-Flash' }, 'Theta'],
  [{ provider: 'pi', runtime: 'pi', id: 'custom' }, '未标注供应商'],
  [
    { provider: 'deepseek-harness', runtime: 'deepseek-harness', id: 'custom', upstream_provider_name: 'vendor' },
    'Vendor',
  ],
  [{ provider: 'custom-provider' }, 'Custom-provider'],
])('formats supplier metadata without changing routing: %j', (model, expected) => {
  const before = { ...model };
  expect(getModelProviderLabel(model)).toBe(expected);
  expect(model).toEqual(before);
});

it('keeps distinct suppliers separate even when their display names match', () => {
  const models = [
    { id: 'codex/provider/alpha/m', provider: 'codex', upstream_provider_name: 'Same' },
    { id: 'codex/provider/beta/m', provider: 'codex', upstream_provider_name: 'Same' },
  ];
  const groups = groupModelsByProvider(models);
  expect(groups).toHaveLength(2);
  expect(groups.map((g) => g.label)).toEqual(['Same', 'Same']);
  expect(groups.flatMap((g) => g.models)).toEqual(models);
});

it('does not merge Codefuse into Theta when both report the same underlying upstream', () => {
  const models = [
    { id: 'GLM-5.2', provider: 'antchat', runtime: 'claude-code', upstream_provider_id: 'theta' },
    { id: 'antchat/GLM-5.2', provider: 'codefuse', runtime: 'codefuse-antcc', upstream_provider_id: 'theta' },
  ];
  expect(groupModelsByProvider(models).map((group) => [group.label, group.models.length])).toEqual([
    ['Theta', 1], ['Codefuse', 1],
  ]);
});
