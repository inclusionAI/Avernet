/** @jest-environment jsdom */
import { CodingModelConfigField } from '@/components/BotWorkshop/CreateBotModal/agentCoding/legacy/appcoding/CodingModelConfigField';
import { RoutineModelSelect } from '@/components/BotWorkshop/Editor/RoutineModelSelect';
import { getTemplateProviderModels } from '@/utils/templateModelProviders';
import { fireEvent, render, screen } from '@testing-library/react';

const providers = getTemplateProviderModels({
  ext_config: {
    model_providers: [{ id: 'alpha', name: 'Alpha', models: [{ id: 'vendor/model', display_name: 'Provider Model' }] }],
  },
});
jest.mock('@/hooks/useHumanIdentity', () => ({ useHumanIdentity: () => ({ identity: undefined }) }));
jest.mock('@/components/BotWorkshop/CreateBotModal/agentCoding/legacy/appcoding/compat/CodefuseAuthModal', () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock('@/components/ui/Select', () => {
  const React = require('react');
  const Change = React.createContext(null);
  return {
    Select: ({ onValueChange, children }: any) => <Change.Provider value={onValueChange}>{children}</Change.Provider>,
    SelectContent: ({ children }: any) => <>{children}</>,
    SelectTrigger: () => null,
    SelectValue: () => null,
    SelectGroup: ({ children }: any) => <>{children}</>,
    SelectItem: ({ value, children }: any) => {
      const change = React.useContext(Change);
      return (
        <button type="button" role="option" onClick={() => change(value)}>
          {children}
        </button>
      );
    },
  };
});
beforeAll(() => {
  window.requestAnimationFrame = (callback) => {
    callback(0);
    return 1;
  };
  window.cancelAnimationFrame = jest.fn();
  Element.prototype.scrollIntoView = jest.fn();
});
it('creates from the full public template catalog beside the built-ins', () => {
  const onChange = jest.fn();
  render(
    <CodingModelConfigField
      initialConfig={{
        support_engines: ['codex'],
        bot_template_config: {
          ext_config: {
            model_providers: [
              { id: 'alpha', name: 'Alpha', models: [{ id: 'vendor/model', display_name: 'Provider Model' }] },
            ],
          },
        },
      }}
      onChange={onChange}
    />,
  );
  fireEvent.click(screen.getByText('请选择默认模型'));
  expect(screen.getByText('Alpha')).toBeTruthy();
  expect(screen.getByText('GLM-5.2')).toBeTruthy();
  fireEvent.click(screen.getByText('Provider Model'));
  expect(onChange).toHaveBeenLastCalledWith(
    expect.objectContaining({
      model: 'codex/provider/alpha/vendor/model',
      runtime: 'codex',
    }),
  );
  expect(screen.getByText('Alpha / Provider Model')).toBeTruthy();
});
it('task selection preserves full ID and runtime, and default clears both', () => {
  const onChange = jest.fn();
  render(<RoutineModelSelect models={providers} onChange={onChange} allowDefaultModel loading={false} />);
  fireEvent.click(screen.getByRole('option', { name: 'Alpha / Provider Model' }));
  expect(onChange).toHaveBeenLastCalledWith(providers[0].id, 'codex');
  fireEvent.click(screen.getByRole('option', { name: '跟随 Bot 默认模型' }));
  expect(onChange).toHaveBeenLastCalledWith(undefined, undefined);
});

it('does not erase an already configured provider model during the first render', () => {
  const onChange = jest.fn();
  render(
    <CodingModelConfigField
      initialConfig={{ model: providers[0].id, runtime: 'codex' }}
      modelOptions={providers}
      onChange={onChange}
    />,
  );
  expect(onChange.mock.calls.length).toBeGreaterThan(0);
  expect(onChange.mock.calls.every(([value]) => value.model === providers[0].id)).toBe(true);
});

it('uses the live directory instead of the template snapshot for a running bot, including the last long name', () => {
  const onChange = jest.fn();
  const options = Array.from({ length: 251 }, (_, i) => ({
    ...providers[0],
    id: `codex/provider/b/model-${i}`,
    display_name: `Shared ${i} ${'long'.repeat(32)}`,
    upstream_provider_name: 'B',
  }));
  render(
    <CodingModelConfigField
      initialConfig={{ support_engines: ['codex'] }}
      additionalModelOptions={providers}
      modelOptions={options}
      onChange={onChange}
    />,
  );
  fireEvent.click(screen.getByText('请选择默认模型'));
  expect(screen.queryByText('Alpha')).toBeNull();
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'B/MODEL-250' } });
  const option = screen.getByRole('button', { name: options[250].display_name });
  fireEvent.click(option);
  expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ model: options[250].id, runtime: 'codex' }));
});

it('does not use the template catalog while a running bot has no live directory', () => {
  render(<CodingModelConfigField botId="running-bot" additionalModelOptions={providers} onChange={jest.fn()} />);
  fireEvent.click(screen.getByText('请选择默认模型'));
  expect(screen.queryByText('Alpha')).toBeNull();
  expect(screen.queryByText('GLM-5.2')).toBeNull();
});

it('reveals full provider model details on focus without relying on native title', async () => {
  render(
    <CodingModelConfigField
      initialConfig={{ support_engines: ['codex'] }}
      modelOptions={providers}
      onChange={jest.fn()}
    />,
  );
  fireEvent.click(screen.getByText('请选择默认模型'));
  const option = screen.getByRole('button', { name: /Provider Model/ });
  expect(option.getAttribute('title')).toBeNull();
  fireEvent.focus(option);
  expect((await screen.findByRole('tooltip')).textContent).toContain(`Alpha / Provider Model · ${providers[0].id}`);
});
