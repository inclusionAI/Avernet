/** @jest-environment jsdom */
/**
 * The 添加 Agent picker.
 *
 * Its tabs are four sources, but only one is wired in this milestone. The other
 * two were listed without being disabled, so they took the click and left the
 * library on screen — the tab said 我的 Bot while the body showed definitions.
 */
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';
import { DefinitionPicker } from '@/components/agentswarm/DefinitionPicker';

jest.mock('@/services/agentswarm/service', () => ({
  listDefinitions: jest.fn().mockResolvedValue({ items: [], total: 0, page: 1, page_size: 10 }),
  createDefinition: jest.fn(),
  updateDefinition: jest.fn(),
  deleteDefinition: jest.fn(),
}));

/** A source tab: Segmented renders toggle buttons, not radios. */
function tab(name: string): HTMLElement {
  return screen.getByRole('button', { name });
}

function renderPicker() {
  return render(
    <DefinitionPicker
      tenant="t"
      open
      onOpenChange={() => {}}
      onAdd={() => {}}
    />,
  );
}

describe('DefinitionPicker sources', () => {
  test('space Bots are selectable and only the market stays unimplemented', () => {
    renderPicker();

    // 我的 Bot is wired: every Bot the caller owns is a legitimate roster
    // source, so the tab must actually switch.
    expect(tab('我的 Bot')).toBeEnabled();
    // 专家市场 has no catalogue behind it yet; disabled, not merely annotated.
    expect(tab('专家市场')).toBeDisabled();
  });

  test('the library is the source that is actually on', () => {
    renderPicker();

    expect(tab('我的 Agent 库')).toBeEnabled();
    expect(screen.getByLabelText('搜索定义')).toBeInTheDocument();
  });

  test('an unselected catalogue does not render the library underneath', () => {
    // Guard against the tab and the body disagreeing: whatever the source says,
    // the body must only show a list it actually loaded. The market is still
    // unimplemented, so it is the source that cannot switch.
    renderPicker();
    const library = tab('我的 Agent 库');
    fireEvent.click(tab('专家市场'));

    // A disabled tab takes no click, so the library stays the selected source
    // and its search box stays on screen.
    expect(library).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByLabelText('搜索定义')).toBeInTheDocument();
  });

  test('opening on the space source selects that tab', () => {
    // useState reads its seed once, so a second open with a different
    // `initialSource` was ignored and the library came back.
    const { rerender } = render(
      <DefinitionPicker tenant="t" open={false} onOpenChange={() => {}} onAdd={() => {}} />,
    );
    rerender(
      <DefinitionPicker
        tenant="t"
        open
        initialSource="space"
        onOpenChange={() => {}}
        onAdd={() => {}}
      />,
    );
    expect(tab('我的 Bot')).toHaveAttribute('aria-pressed', 'true');
  });

  test('the title names the source that is on', () => {
    // The modal is one surface over three catalogues; a fixed "我的 Agent 库"
    // heading sat above the space Bot list and said the wrong thing.
    renderPicker();
    // The tab label repeats the title text, so assert the heading, not the text.
    expect(screen.getByRole('heading', { name: '我的 Agent 库' })).toBeInTheDocument();

    fireEvent.click(tab('我的 Bot'));
    expect(screen.getByRole('heading', { name: '我的 Bot' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '我的 Agent 库' })).not.toBeInTheDocument();
  });

  test('switching to space Bots replaces the library list', () => {
    renderPicker();
    fireEvent.click(tab('我的 Bot'));

    // The library's search box belongs to the library, so it must go.
    expect(screen.queryByLabelText('搜索定义')).not.toBeInTheDocument();
    expect(tab('我的 Bot')).toHaveAttribute('aria-pressed', 'true');
  });
});
