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
    mode: { type: 'string', enum: ['fast', 'slow', 'default', '0', 42, ''] },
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
