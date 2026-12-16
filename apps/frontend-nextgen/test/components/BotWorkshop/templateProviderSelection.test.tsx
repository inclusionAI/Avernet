/** @jest-environment jsdom */
import { ModelTemplateFieldControl } from '@/components/BotWorkshop/CreateBotModal/agentCoding/fields/ModelTemplateFieldControl';
import { CodingModelConfigField } from '@/components/BotWorkshop/CreateBotModal/agentCoding/legacy/appcoding/CodingModelConfigField';
import { fireEvent, render, screen } from '@testing-library/react';

const template = {
  support_engines: ['codex'],
  bot_template_config: {
    ext_config: {
      model_providers: [
        { id: 'alpha', name: 'Alpha', models: [{ id: 'vendor/model', display_name: 'Provider Model' }] },
      ],
    },
  },
};
const liveModel = {
  id: 'codex/provider/alpha/vendor/model',
  provider: 'codex',
  runtime: 'codex',
  name: 'vendor/model',
  display_name: 'Provider Model',
  upstream_provider_id: 'alpha',
  upstream_provider_name: 'Alpha',
};
jest.mock('@/hooks/useHumanIdentity', () => ({ useHumanIdentity: () => ({ identity: undefined }) }));
jest.mock('@/components/BotWorkshop/CreateBotModal/agentCoding/legacy/appcoding/compat/CodefuseAuthModal', () => ({
  __esModule: true,
  default: () => null,
}));
beforeAll(() => {
  window.requestAnimationFrame = (callback) => {
    callback(0);
    return 1;
  };
  window.cancelAnimationFrame = jest.fn();
  Element.prototype.scrollIntoView = jest.fn();
});

it('shows the selected template supplier beside built-in models in the creation field', () => {
  const onChange = jest.fn();
  render(<ModelTemplateFieldControl label="默认模型" required={false} initialConfig={template} onChange={onChange} />);
  fireEvent.click(screen.getByText('请选择默认模型'));
  expect(screen.getByRole('group', { name: 'Alpha' })).toBeTruthy();
  expect(screen.getByText('GLM-5.2')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Provider Model Alpha' }));
  expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ model: liveModel.id, runtime: 'codex' }));
  expect(screen.getByRole('button', { name: /Provider Model Alpha/ })).toBeTruthy();
});

it('keeps same-name models from different template suppliers distinct', () => {
  const onChange = jest.fn();
  const config = {
    ...template,
    bot_template_config: {
      ext_config: {
        model_providers: [
          ...template.bot_template_config.ext_config.model_providers,
          { id: 'beta', name: 'Beta', models: [{ id: 'vendor/model', display_name: 'Provider Model' }] },
        ],
      },
    },
  };
  render(<CodingModelConfigField initialConfig={config} onChange={onChange} />);
  fireEvent.click(screen.getByText('请选择默认模型'));
  expect(screen.getByRole('group', { name: 'Beta' })).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Provider Model Beta' }));
  expect(onChange).toHaveBeenLastCalledWith(
    expect.objectContaining({
      model: 'codex/provider/beta/vendor/model',
      runtime: 'codex',
    }),
  );
});

it('retains engine filtering and the original built-in selection payload', () => {
  const onChange = jest.fn();
  render(
    <CodingModelConfigField initialConfig={{ ...template, support_engines: ['claude-code'] }} onChange={onChange} />,
  );
  fireEvent.click(screen.getByText('请选择默认模型'));
  expect(screen.queryByText('Alpha')).toBeNull();
  expect(screen.queryByText('Codex')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'GLM-5.2 Theta' }));
  expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ model: 'GLM-5.2', runtime: 'claude-code' }));
});

it.each([undefined, 'existing-bot'])('preserves external editor selections while labeling their supplier (botId: %s)', (botId) => {
  const onChange = jest.fn();
  render(
    <CodingModelConfigField botId={botId} initialConfig={template} modelOptions={[liveModel]} onChange={onChange} />,
  );
  fireEvent.click(screen.getByText('请选择默认模型'));
  expect(screen.getByRole('button', { name: 'Provider Model Alpha' })).toBeTruthy();
  expect(screen.getByRole('group', { name: 'Alpha' })).toBeTruthy();
  expect(screen.queryByRole('searchbox')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Provider Model Alpha' }));
  expect(screen.getByRole('button', { name: /Provider Model Alpha/ })).toBeTruthy();
  expect(onChange).toHaveBeenLastCalledWith({ model: liveModel.id, runtime: 'codex', support_engines: ['codex'] });
  expect(screen.queryByText('Alpha / Provider Model')).toBeNull();
});

it('does not change the legacy editor fallback when no live catalog was supplied', () => {
  render(<CodingModelConfigField botId="existing-bot" initialConfig={template} onChange={jest.fn()} />);
  fireEvent.click(screen.getByText('请选择默认模型'));
  expect(screen.getByText('GLM-5.2')).toBeTruthy();
  expect(screen.queryByText('Alpha')).toBeNull();
  expect(screen.queryByText('Provider Model')).toBeNull();
});

it('does not erase a template default model on the creation field first render', () => {
  const onChange = jest.fn();
  render(
    <ModelTemplateFieldControl
      label="默认模型"
      required={false}
      initialConfig={{ ...template, model: liveModel.id, runtime: 'codex' }}
      onChange={onChange}
    />,
  );
  expect(screen.getByRole('button', { name: /Provider Model Alpha/ })).toBeTruthy();
  expect(onChange.mock.calls.length).toBeGreaterThan(0);
  expect(onChange.mock.calls.every(([value]) => value.model === liveModel.id && value.runtime === 'codex')).toBe(true);
});

it('replaces supplier models when the selected creation template changes', () => {
  const { rerender } = render(<CodingModelConfigField initialConfig={template} onChange={jest.fn()} />);
  fireEvent.click(screen.getByText('请选择默认模型'));
  expect(screen.getByRole('group', { name: 'Alpha' })).toBeTruthy();
  rerender(
    <CodingModelConfigField
      initialConfig={{
        ...template,
        bot_template_config: {
          ext_config: {
            model_providers: [{ id: 'beta', name: 'Beta', models: [{ id: 'other', display_name: 'Other Model' }] }],
          },
        },
      }}
      onChange={jest.fn()}
    />,
  );
  expect(screen.queryByText('Alpha')).toBeNull();
  expect(screen.queryByText('Provider Model')).toBeNull();
  expect(screen.getByRole('group', { name: 'Beta' })).toBeTruthy();
  expect(screen.getByText('Other Model')).toBeTruthy();
});

it('keeps the CodeFuse source badge and runtime unchanged in existing editors', () => {
  const onChange = jest.fn();
  render(
    <CodingModelConfigField
      botId="existing-bot"
      modelOptions={[
        {
          id: 'codefuse-codex/source/builtin/ling',
          provider: 'codefuse',
          runtime: 'codefuse-codex',
          name: 'Ling',
          display_name: 'Ling',
        },
      ]}
      onChange={onChange}
    />,
  );
  fireEvent.click(screen.getByText('请选择默认模型'));
  expect(screen.getByRole('group', { name: 'Codefuse' })).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Ling Codefuse' }));
  expect(onChange).toHaveBeenLastCalledWith({ model: 'codefuse-codex/source/builtin/ling', runtime: 'codefuse-codex' });
});

it('reveals the complete template model ID on keyboard focus', async () => {
  render(<CodingModelConfigField initialConfig={template} onChange={jest.fn()} />);
  fireEvent.click(screen.getByText('请选择默认模型'));
  fireEvent.focus(screen.getByRole('button', { name: 'Provider Model Alpha' }));
  expect((await screen.findByRole('tooltip')).textContent).toContain(`Alpha / Provider Model · ${liveModel.id}`);
});

it('clears a template default without restoring it from template metadata', () => {
  const onChange = jest.fn();
  render(
    <ModelTemplateFieldControl
      label="默认模型"
      required={false}
      initialConfig={{ ...template, model: liveModel.id, runtime: 'codex' }}
      onChange={onChange}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: '清空选择' }));
  expect(screen.getByText('请选择默认模型')).toBeTruthy();
  expect(onChange).toHaveBeenLastCalledWith({ support_engines: ['codex'] });
  fireEvent.click(screen.getByText('请选择默认模型'));
  expect(screen.getByRole('group', { name: 'Alpha' })).toBeTruthy();
});

it('does not emit a template default whose runtime the template does not support', () => {
  const onChange = jest.fn();
  render(
    <CodingModelConfigField
      initialConfig={{ ...template, model: liveModel.id, runtime: 'codex', support_engines: ['claude-code'] }}
      onChange={onChange}
    />,
  );
  expect(screen.getByText('请选择默认模型')).toBeTruthy();
  expect(onChange.mock.calls.every(([value]) => value.model !== liveModel.id)).toBe(true);
});
