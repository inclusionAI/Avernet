/** @jest-environment jsdom */
import { RsiParamsForm } from '@/components/rsi/RsiParamsForm';
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

Element.prototype.hasPointerCapture ??= () => false;
Element.prototype.setPointerCapture ??= () => undefined;
Element.prototype.releasePointerCapture ??= () => undefined;
Element.prototype.scrollIntoView ??= () => undefined;

const schema = {
  properties: {
    mode: { type: 'string', enum: ['fast', 'slow', 'default', 'enum:default', '0', 42, '42', ''] },
  },
};
const field = () => screen.getByRole('combobox', { name: 'mode' });

async function choose(user: ReturnType<typeof userEvent.setup>, option: string) {
  await user.click(field());
  await user.click(await screen.findByRole('option', { name: option }));
}

test('selects a value and clears only that field when choosing the default', async () => {
  const user = userEvent.setup();
  const onChange = jest.fn();
  const otherParams = { retries: 2 };
  const view = render(<RsiParamsForm schema={schema} value={otherParams} onChange={onChange} />);

  expect(field()).toHaveTextContent('（默认）');
  await choose(user, 'fast');
  expect(onChange).toHaveBeenLastCalledWith({ ...otherParams, mode: 'fast' });

  view.rerender(<RsiParamsForm schema={schema} value={{ ...otherParams, mode: 'fast' }} onChange={onChange} />);
  expect(field()).toHaveTextContent('fast');
  await choose(user, '（默认）');
  expect(onChange).toHaveBeenLastCalledWith(otherParams);
  view.rerender(<RsiParamsForm schema={schema} value={otherParams} onChange={onChange} />);
  expect(field()).toHaveTextContent('（默认）');
});

test('keeps schema values controlled and distinct from the default selection', async () => {
  const user = userEvent.setup();
  const onChange = jest.fn();
  const view = render(<RsiParamsForm schema={schema} value={{ mode: 'slow' }} onChange={onChange} />);
  expect(field()).toHaveTextContent('slow');

  await choose(user, 'default');
  expect(onChange).toHaveBeenLastCalledWith({ mode: 'default' });
  expect(field()).toHaveTextContent('slow');
  view.rerender(<RsiParamsForm schema={schema} value={{ mode: 'default' }} onChange={onChange} />);
  expect(field()).toHaveTextContent('default');

  await choose(user, 'enum:default');
  expect(onChange).toHaveBeenLastCalledWith({ mode: 'enum:default' });
  await choose(user, '0');
  expect(onChange).toHaveBeenLastCalledWith({ mode: '0' });
  await choose(user, '42');
  expect(onChange).toHaveBeenLastCalledWith({ mode: '42' });
  view.rerender(<RsiParamsForm schema={schema} value={{ mode: '42' }} onChange={onChange} />);
  expect(field()).toHaveTextContent('42');

  await choose(user, '');
  expect(onChange).toHaveBeenLastCalledWith({});
});

test.each(['', 42, 'unknown'])('shows the default for an unmatched controlled value (%s)', (mode) => {
  const onChange = jest.fn();
  render(<RsiParamsForm schema={schema} value={{ mode }} onChange={onChange} />);
  expect(field()).toHaveTextContent('（默认）');
  expect(onChange).not.toHaveBeenCalled();
});

test('disables the picker and prevents opening its options', async () => {
  const user = userEvent.setup();
  const onChange = jest.fn();
  render(<RsiParamsForm schema={schema} value={{ mode: 'slow' }} onChange={onChange} disabled />);
  expect(field()).toBeDisabled();
  expect(field()).toHaveAttribute('data-disabled');
  expect(field()).toHaveTextContent('slow');
  await user.click(field());
  expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  expect(onChange).not.toHaveBeenCalled();
});

test('typeahead selects the matching string after the enum is reordered', async () => {
  const user = userEvent.setup();
  const onChange = jest.fn();
  const view = render(
    <RsiParamsForm schema={{ properties: { mode: { enum: ['fast', 'slow'] } } }} value={{}} onChange={onChange} />,
  );
  view.rerender(
    <RsiParamsForm schema={{ properties: { mode: { enum: ['slow', 'fast'] } } }} value={{}} onChange={onChange} />,
  );
  await user.tab();
  expect(field()).toHaveFocus();
  await user.keyboard('f');
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange).toHaveBeenCalledWith({ mode: 'fast' });
});

test('closes an open picker when disabled and cannot change until re-enabled', async () => {
  const user = userEvent.setup();
  const onChange = jest.fn();
  const value = { mode: 'slow' };
  const view = render(<RsiParamsForm schema={schema} value={value} onChange={onChange} />);
  await user.click(field());
  const fastOption = await screen.findByRole('option', { name: 'fast' });
  expect(fastOption).toBeVisible();

  view.rerender(<RsiParamsForm schema={schema} value={value} onChange={onChange} disabled />);
  expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  expect(fastOption).not.toBeInTheDocument();
  expect(field()).toBeDisabled();
  await user.click(field());
  expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  expect(onChange).not.toHaveBeenCalled();

  view.rerender(<RsiParamsForm schema={schema} value={value} onChange={onChange} />);
  expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  await choose(user, 'fast');
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange).toHaveBeenCalledWith({ mode: 'fast' });
});
