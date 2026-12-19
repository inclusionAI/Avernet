import { isDark } from '@/styles/theme';
import { useEffect, useState } from 'react';

/**
 * Subscribe to the dark flag on the document root so consumers re-render when the theme is toggled.
 * `isDark()` reads the class list once; without this hook a mounted component would keep the theme
 * it had at mount time.
 */
export function useIsDark(): boolean {
  const [dark, setDark] = useState(isDark);

  useEffect(() => {
    if (typeof MutationObserver === 'undefined') return;
    setDark(isDark());
    const observer = new MutationObserver(() => setDark(isDark()));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
    return () => observer.disconnect();
  }, []);

  return dark;
}
