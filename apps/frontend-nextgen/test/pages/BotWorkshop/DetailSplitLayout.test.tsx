/** @jest-environment jsdom */
// Bot 详情页左右分栏接线:「左列 flexBasis | DetailSplitHandle | 右列 flexBasis」的结构与拖拽联动。
import Page from '@/pages/BotWorkshop/Detail';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';

// jsdom 无 PointerEvent,借用 MouseEvent 让 React 的 onPointerDown 链路可走通。
beforeAll(() => {
  window.PointerEvent = window.MouseEvent as unknown as typeof PointerEvent;
});
beforeEach(() => {
  window.localStorage.clear();
  jest.clearAllMocks();
});

jest.mock('@umijs/max', () => ({ useLocation: () => ({ search: '?id=bot&type=edit' }) }));
jest.mock('@/hooks/useBotWorkshopEditorIdentity', () => ({
  useBotWorkshopEditorIdentity: () => ({ ready: true, userId: 'viewer' }),
}));
jest.mock('@/hooks/useBotWorkshopDetail', () => ({ useBotWorkshopDetail: () => ({ bot: {
  id: 'bot', name: 'Bot', ownerId: 'owner', serviceMode: 'personal', lifecycle: 'draft',
  deployment: 'cloud', runtime: { engine: 'openclaw' },
} }) }));
jest.mock('@/hooks/useBotEditor', () => ({ useBotEditor: jest.fn(() => ({})) }));
jest.mock('@/hooks/useBotAdvancedConfig', () => ({ useBotAdvancedConfig: jest.fn(() => ({})) }));
jest.mock('@/hooks/useDesktopFolder', () => ({ useDesktopFolder: () => jest.fn() }));
jest.mock('@/hooks/useSpaceContext', () => ({ useSpaceContext: () => undefined }));
jest.mock('@/pages/BotWorkshop/Detail/useBotEditorPanels', () => ({
  useBotEditorPanels: () => ({ panels: [], additionalTabs: [] }),
}));
jest.mock('@/pages/BotWorkshop/Detail/useHostingTabs', () => ({ useHostingTabs: () => ({
  tab: 'capability', more: undefined, visibleMainTabs: [],
}) }));
jest.mock('@/pages/BotWorkshop/Detail/DetailHeader', () => ({ DetailHeader: () => null }));
jest.mock('@/pages/BotWorkshop/Detail/DetailNavigation', () => ({ DetailNavigation: () => null }));
jest.mock('@/pages/BotWorkshop/Detail/DetailPanelContent', () => ({ DetailPanelContent: () => null }));
jest.mock('@/components/BotWorkshop/Editor/DebugChatPanel', () => ({
  DebugChatPanel: () => <aside data-testid="debug-panel" />,
}));

function collectSplitNodes() {
  const main = document.querySelector('main.bot-editor-shell');
  expect(main).not.toBeNull();
  const [left, handle, right] = (main as HTMLElement).children;
  return { main: main as HTMLElement, left: left as HTMLElement, handle: handle as HTMLElement, right: right as HTMLElement };
}

it('默认对半:左列与右列各占 50%,分割线以 separator 角色暴露占比', async () => {
  render(<Page />);
  await screen.findByTestId('debug-panel');
  const { left, handle, right } = collectSplitNodes();
  expect(left.style.flexBasis).toBe('50%');
  expect(right.style.flexBasis).toBe('50%');
  expect(handle.getAttribute('role')).toBe('separator');
  expect(handle.getAttribute('aria-valuenow')).toBe('50');
});

it('拖拽分割线:两侧 flexBasis 联动并夹取,松手后持久化占比', async () => {
  render(<Page />);
  await screen.findByTestId('debug-panel');
  const { main, handle } = collectSplitNodes();
  // 容器被夹取数学依赖实测宽度,jsdom 里替换为固定值:left=100,width=1000 → share 上限 0.58
  main.getBoundingClientRect = () => ({
    left: 100, top: 0, right: 1100, bottom: 900, width: 1000, height: 900, x: 100, y: 0, toJSON: () => ({}),
  } as DOMRect);
  handle.setPointerCapture = jest.fn();
  fireEvent.pointerDown(handle, { button: 0, pointerId: 7, clientX: 450 });
  fireEvent.pointerMove(handle, { pointerId: 7, clientX: 200 });
  // share = 0.58 → 左列 42%
  await waitFor(() => {
    const { left } = collectSplitNodes();
    expect(left.style.flexBasis).toBe('42%');
    const { handle: current } = collectSplitNodes();
    expect(current.getAttribute('aria-valuenow')).toBe('58');
  });
  expect(document.body.style.cursor).toBe('col-resize');
  fireEvent.pointerUp(handle, { pointerId: 7 });
  expect(document.body.style.cursor).toBe('');
  expect(Number(window.localStorage.getItem('botWorkshop.detailChatShare'))).toBeCloseTo(0.58);
});

it('右列可收到对半以内,但止于像素下限(360px),越界持久化值读档时夹回', async () => {
  window.localStorage.setItem('botWorkshop.detailChatShare', '0.2');
  render(<Page />);
  await screen.findByTestId('debug-panel');
  const { right, handle } = collectSplitNodes();
  // 低于持久化保守下限(0.25)的值被夹回 0.25
  expect(right.style.flexBasis).toBe('25%');
  expect(handle.getAttribute('aria-valuenow')).toBe('25');
  const { main } = collectSplitNodes();
  main.getBoundingClientRect = () => ({
    left: 100, top: 0, right: 1100, bottom: 900, width: 1000, height: 900, x: 100, y: 0, toJSON: () => ({}),
  } as DOMRect);
  handle.setPointerCapture = jest.fn();
  // 指针拖到容器右缘附近:右列收到 360px 下限(36%),不再强制对半
  fireEvent.pointerDown(handle, { button: 0, pointerId: 9, clientX: 1080 });
  await waitFor(() => {
    const { right: after } = collectSplitNodes();
    expect(after.style.flexBasis).toBe('36%');
  });
});

it('有效持久化占比跨挂载复用,双击复位对半', async () => {
  window.localStorage.setItem('botWorkshop.detailChatShare', '0.58');
  render(<Page />);
  await screen.findByTestId('debug-panel');
  const { left, right, handle } = collectSplitNodes();
  expect(right.style.flexBasis).toBe('58%');
  expect(left.style.flexBasis).toBe('42%');
  fireEvent.dblClick(handle);
  await waitFor(() => {
    const { right: reset } = collectSplitNodes();
    expect(reset.style.flexBasis).toBe('50%');
  });
  expect(Number(window.localStorage.getItem('botWorkshop.detailChatShare'))).toBe(0.5);
});
