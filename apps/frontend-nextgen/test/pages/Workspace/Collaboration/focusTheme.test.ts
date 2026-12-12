import { readFileSync } from 'node:fs';
import path from 'node:path';

const css = readFileSync(path.join(process.cwd(), 'src/pages/Workspace/Collaboration/focus.css'), 'utf8');
const scope = 'body:has([data-collaboration-workspace])';

it('uses the brand focus token on the collaboration route including body-level portals', () => {
  const rule = css.split(scope)[1]?.trim();
  expect(rule).toMatch(/^\{\s*--ring: var\(--brand\);/);
  const globalCss = readFileSync(path.join(process.cwd(), 'src/global.css'), 'utf8');
  const defaultTheme = globalCss.match(/:root\s*\{([^}]+)\}/)?.[1];
  expect(defaultTheme).toContain('--ring: 240 5.9% 10%;');
});

it('provides a brand focus-visible outline fallback in the base layer for native controls', () => {
  const base = [...css.matchAll(/@layer base\s*\{([\s\S]*?)\n\}/g)].map(([, rules]) => rules).join('\n');
  const rule = base.split(scope).find((part) => part.startsWith(' :where('));
  expect(rule).toMatch(/:where\([^)]*button[^)]*input[^)]*textarea[^)]*\):focus-visible\s*\{/);
  expect(rule).toContain('outline: 2px solid hsl(var(--ring));');
});
