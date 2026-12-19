/** @jest-environment jsdom */
import { getTheme, initTheme, isDark, setDark, subscribeTheme, toggleDark } from '@/styles/theme';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';

describe('theme', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.className = '';
  });

  it('defaults to light when no preference is stored', () => {
    document.documentElement.classList.add('dark');
    initTheme();
    expect(isDark()).toBe(false);
    expect(getTheme()).toBe('light');
  });

  it('restores a stored dark preference on init', () => {
    localStorage.setItem('theme', 'dark');
    initTheme();
    expect(isDark()).toBe(true);
    expect(getTheme()).toBe('dark');
  });

  it('persists the explicit choice and toggles the html class', () => {
    setDark(true);
    expect(isDark()).toBe(true);
    expect(localStorage.getItem('theme')).toBe('dark');

    setDark(false);
    expect(isDark()).toBe(false);
    expect(localStorage.getItem('theme')).toBe('light');

    expect(toggleDark()).toBe(true);
    expect(isDark()).toBe(true);
  });

  it('notifies subscribers on every theme change and stops after unsubscribe', () => {
    const listener = jest.fn();
    const unsubscribe = subscribeTheme(listener);

    setDark(true);
    expect(listener).toHaveBeenCalledTimes(1);

    toggleDark();
    expect(listener).toHaveBeenCalledTimes(2);

    unsubscribe();
    setDark(true);
    expect(listener).toHaveBeenCalledTimes(2);
  });
});
