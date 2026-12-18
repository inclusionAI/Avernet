/** @jest-environment jsdom */
import { RsiParamsForm } from '@/components/rsi/RsiParamsForm';
import { fireEvent, render, screen } from '@testing-library/react';

Element.prototype.scrollIntoView ??= () => undefined;

const schema = { properties: { mode: { type: 'string', enum: ['paired', '__default__', 'default'] } } };

test.each(['__default__', 'default'])(
  'selecting %s and restoring the default only changes that parameter',
  async (mode) => {
    const onChange = jest.fn();
    const props = { schema, onChange };
    const { rerender } = render(<RsiParamsForm {...props} value={{ rounds: 2 }} />);
    const trigger = screen.getByRole('combobox', { name: 'mode' });
    expect(trigger.textContent).toBe('（默认）');

    fireEvent.keyDown(trigger, { key: 'Enter' });
    fireEvent.click(await screen.findByRole('option', { name: mode }));
    expect(onChange).toHaveBeenCalledWith({ rounds: 2, mode });

    rerender(<RsiParamsForm {...props} value={{ rounds: 2, mode }} />);
    expect(trigger.textContent).toBe(mode);
    fireEvent.keyDown(trigger, { key: 'Enter' });
    fireEvent.click(await screen.findByRole('option', { name: '（默认）' }));
    expect(onChange).toHaveBeenLastCalledWith({ rounds: 2 });
  },
);

test('a disabled form shows the current enum value and disables the trigger', () => {
  render(<RsiParamsForm schema={schema} value={{ mode: 'paired' }} onChange={jest.fn()} disabled />);
  const trigger = screen.getByRole('combobox', { name: 'mode' });
  expect(trigger.textContent).toBe('paired');
  expect(trigger.hasAttribute('disabled')).toBe(true);
});
