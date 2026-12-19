/** @jest-environment jsdom */
import { ThemeToggle } from '@/shell/ThemeToggle';
import { setDark } from '@/styles/theme';
import { beforeEach, expect, it } from '@jest/globals';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen } from '@testing-library/react';

describe('ThemeToggle', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.className = '';
  });

  it('renders the moon entry in light mode and switches to dark on click', () => {
    render(<ThemeToggle />);
    const button = screen.getByRole('button', { name: '切换到暗色模式' });
    expect(button).toHaveAttribute('aria-pressed', 'false');

    fireEvent.click(button);

    expect(document.documentElement.classList.contains('dark')).toBe(true);
    expect(localStorage.getItem('theme')).toBe('dark');
    expect(screen.getByRole('button', { name: '切换到亮色模式' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
  });

  it('synchronises mounted toggles through the shared theme store', () => {
    render(
      <>
        <ThemeToggle />
        <ThemeToggle collapsed />
      </>,
    );
    const buttons = screen.getAllByRole('button', { name: '切换到暗色模式' });
    expect(buttons).toHaveLength(2);

    fireEvent.click(buttons[0]);

    expect(screen.getAllByRole('button', { name: '切换到亮色模式' })).toHaveLength(2);
  });

  it('reflects an externally stored dark preference', () => {
    setDark(true);
    render(<ThemeToggle collapsed />);
    expect(screen.getByRole('button', { name: '切换到亮色模式' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
  });
});
