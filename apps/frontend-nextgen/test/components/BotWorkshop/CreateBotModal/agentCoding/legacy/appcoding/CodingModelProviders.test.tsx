/** @jest-environment jsdom */
import { CodingModelConfigField } from '@/components/BotWorkshop/CreateBotModal/agentCoding/legacy/appcoding/CodingModelConfigField';
import { getTemplateProviderModels } from '@/components/BotWorkshop/CreateBotModal/agentCoding/legacy/appcoding/templateProviderModels';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const templateModels = getTemplateProviderModels({
  ext_config: {
    model_providers: [{ id: 'zhifu', name: 'zhifu', models: [{ id: 'same', display_name: 'Shared model' }] }],
  },
});

it.each(['claude-code', 'codex', 'pi', 'deepseek-harness'])(
  'offers the supported %s creation catalog with Theta labels without rewriting its selection',
  async (runtime) => {
    const onChange = jest.fn();
    render(<CodingModelConfigField initialConfig={{ support_engines: [runtime] }} onChange={onChange} />);
    fireEvent.click(screen.getByRole('button', { name: '请选择默认模型' }));
    const option = await screen.findByRole('button', {
      name: runtime === 'deepseek-harness' ? 'DeepSeek V4 Flash Theta' : 'GLM-5.2 Theta',
    });
    expect(screen.getAllByText('Theta').length).toBeGreaterThan(1);
    fireEvent.click(option);
    await waitFor(() =>
      expect(onChange).toHaveBeenLastCalledWith(
        expect.objectContaining({
          model:
            runtime === 'codex' ? 'codex/GLM-5.2' : runtime === 'deepseek-harness' ? 'DeepSeek-V4-Flash' : 'GLM-5.2',
          runtime,
        }),
      ),
    );
  },
);

it('groups native, Codefuse and template suppliers with consistent labels and preserves raw model/runtime', async () => {
  const onChange = jest.fn();
  render(
    <CodingModelConfigField
      onChange={onChange}
      modelOptions={[
        { id: 'codex/GLM-5.2', name: 'GLM-5.2', display_name: 'GLM-5.2', provider: 'codex', runtime: 'codex' },
        {
          id: 'codefuse-codex/source/builtin/same',
          name: 'Shared model',
          display_name: 'Shared model',
          provider: 'codefuse',
          runtime: 'codefuse-codex',
        },
        ...templateModels,
      ]}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: '请选择默认模型' }));
  const option = await screen.findByRole('button', { name: 'Shared model Zhifu' });
  expect(screen.getAllByText('Theta').length).toBeGreaterThan(1);
  expect(screen.getAllByText('Codefuse').length).toBeGreaterThan(1);
  expect(screen.getAllByText('Zhifu').length).toBeGreaterThan(1);
  fireEvent.click(option);
  await waitFor(() =>
    expect(onChange).toHaveBeenLastCalledWith({ model: 'codex/provider/zhifu/same', runtime: 'codex' }),
  );
  expect(screen.getByRole('button', { name: /Shared model Zhifu/ })).toBeInTheDocument();
});

it('does not expose unsupported engines or change model defaults while opening the catalog', () => {
  const onChange = jest.fn();
  render(<CodingModelConfigField initialConfig={{ support_engines: ['pi'] }} onChange={onChange} />);
  fireEvent.click(screen.getByRole('button', { name: '请选择默认模型' }));
  expect(screen.queryByText('Claude Code')).not.toBeInTheDocument();
  expect(screen.queryByText('Codex')).not.toBeInTheDocument();
  expect(screen.queryByText('DeepSeek Harness')).not.toBeInTheDocument();
  expect(onChange).toHaveBeenLastCalledWith({ support_engines: ['pi'] });
});
