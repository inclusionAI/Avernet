/** @jest-environment jsdom */
/**
 * The 添加 Agent picker.
 *
 * All three sources are now wired: 我的 Agent 库, 我的 Bot and 专家市场. The
 * market tab was a disabled placeholder ("本期暂未开放") until the expert export
 * landed; these cases pin that it is a real, selectable source and that the
 * body follows the tab rather than showing the library underneath.
 */
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';
import { DefinitionPicker } from '@/components/agentswarm/DefinitionPicker';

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
  test('every source is selectable', () => {
    renderPicker();

    // The market stopped being a placeholder when the expert export landed: an
    // expert is a legitimate roster source exactly as a Bot is.
    expect(tab('我的 Agent 库')).toBeEnabled();
    expect(tab('我的 Bot')).toBeEnabled();
    expect(tab('专家市场')).toBeEnabled();
  });

  test('the library is the source that is actually on', () => {
    renderPicker();

    expect(tab('我的 Agent 库')).toBeEnabled();
    expect(screen.getByLabelText('搜索定义')).toBeInTheDocument();
  });

  test('switching to the market replaces the library list', () => {
    // Guard against the tab and the body disagreeing: the body follows the tab,
    // and the library's controls leave with it.
    renderPicker();
    fireEvent.click(tab('专家市场'));

    expect(tab('专家市场')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByLabelText('搜索定义')).not.toBeInTheDocument();
  });

  test('the market tab renders the expert catalogue, not the old placeholder', () => {
    renderPicker();
    fireEvent.click(tab('专家市场'));

    expect(screen.getByRole('heading', { name: '专家市场' })).toBeInTheDocument();
    // The placeholder text is the specific thing this change removed.
    expect(screen.queryByText(/专家市场保留入口/)).not.toBeInTheDocument();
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

    fireEvent.click(tab('专家市场'));
    expect(screen.getByRole('heading', { name: '专家市场' })).toBeInTheDocument();
  });

  test('switching to space Bots replaces the library list', () => {
    renderPicker();
    fireEvent.click(tab('我的 Bot'));

    // The library's search box belongs to the library, so it must go.
    expect(screen.queryByLabelText('搜索定义')).not.toBeInTheDocument();
    expect(tab('我的 Bot')).toHaveAttribute('aria-pressed', 'true');
  });
});
