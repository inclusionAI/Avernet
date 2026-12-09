/** @jest-environment jsdom */
/**
 * The 添加 Agent dropdown is the entry point operators actually use.
 *
 * Enabling 专家市场 in the picker modal was not enough: the dropdown above it
 * still carried `disabled title="专家市场本期暂未开放"`, so the tab was live with
 * no way to reach it from the roster. Both surfaces have to offer the source,
 * and this pins the dropdown — the control a user clicks first.
 *
 * The primitive is a Radix Popover (see `components/ui/DropdownMenu.tsx`), so
 * the trigger announces itself with `aria-expanded` and its items are plain
 * buttons rather than `menuitem`s.
 */
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';

import { RosterSection } from '@/components/agentswarm/RosterSection';

jest.mock('@/services/agentswarm/service', () => ({
  listDefinitions: jest.fn().mockResolvedValue({ items: [], total: 0, page: 1, page_size: 10 }),
  createDefinition: jest.fn(),
  updateDefinition: jest.fn(),
  deleteDefinition: jest.fn(),
  exportBotManifest: jest.fn(),
}));

jest.mock('@/services/expertMarketService', () => ({
  listExperts: jest.fn().mockResolvedValue({ items: [], total: 0 }),
}));

jest.mock('@/services/backendApi/expertController', () => ({
  requestExpertManifestExport: jest.fn().mockResolvedValue({
    data: { expert_id: 'x', document: 'manifest: x', warnings: [] },
  }),
}));

function renderRoster() {
  return render(
    <RosterSection
      draft={{ goal: 'g', refs: [], identityBotId: undefined }}
      onChange={() => {}}
      showFieldErrors={false}
      duplicateNames={new Set()}
      issueFor={() => undefined}
      definitions={[]}
    />,
  );
}

/** Open the roster's add menu. It is the trigger that reports `aria-expanded`. */
async function openAddMenu() {
  const triggers = screen
    .getAllByRole('button', { name: '添加 Agent' })
    .filter((el) => el.hasAttribute('aria-expanded'));
  if (!triggers.length) throw new Error('add menu trigger not found');
  fireEvent.click(triggers[0]);
  return triggers[0];
}

test('the add menu offers 专家市场 and it is not disabled', async () => {
  renderRoster();
  await openAddMenu();

  const item = await screen.findByText('专家市场');

  // A disabled item is the bar to clear: that is exactly what shipped before.
  expect(item).not.toHaveAttribute('aria-disabled', 'true');
  expect(item).not.toHaveAttribute('disabled');
  expect(item.closest('[disabled]')).toBeNull();
  expect(item.closest('[aria-disabled="true"]')).toBeNull();
});

test('choosing 专家市场 opens the picker on that source', async () => {
  renderRoster();
  await openAddMenu();

  fireEvent.click(await screen.findByText('专家市场'));

  // The modal titles itself after the source it is on, so the heading is the
  // observable proof that the market tab — not the library — came up.
  expect(await screen.findByRole('heading', { name: '专家市场' })).toBeInTheDocument();
  expect(screen.queryByLabelText('搜索定义')).not.toBeInTheDocument();
});