/** @jest-environment jsdom */
import {
  clampChatShare,
  computeChatShareFromPointer,
  DEFAULT_CHAT_SHARE,
  KEYBOARD_SHARE_STEP,
} from '@/pages/BotWorkshop/Detail/useDetailChatShare';
import { DetailSplitHandle } from '@/pages/BotWorkshop/Detail/DetailSplitHandle';
import { fireEvent, render } from '@testing-library/react';
import '@testing-library/jest-dom';

const CONTAINER = { left: 100, width: 1000 };

// jsdom 无 PointerEvent,借用 MouseEvent 让 React 的 onPointerDown 链路可走通。
beforeAll(() => {
  window.PointerEvent = window.MouseEvent as unknown as typeof PointerEvent;
});

describe('clampChatShare', () => {
  it('右列按像素下限(360px)夹取,允许收到对半以内', () => {
    // 容器 1000px → 下限 = 360/1000 = 0.36,低于对半
    expect(clampChatShare(0.2, 1000)).toBeCloseTo(0.36);
    expect(clampChatShare(DEFAULT_CHAT_SHARE, 1000)).toBe(0.5);
  });
  it('上限按左列最小像素宽动态计算', () => {
    // 容器 1000px、左列最小 420px → 右列最大 0.58
    expect(clampChatShare(0.95, 1000)).toBeCloseTo(0.58);
    expect(clampChatShare(0.5, 1000)).toBe(0.5);
  });
  it('容器小到放不下两侧下限时退回对半', () => {
    // 容器 600px:下限 360/600=0.6 > 上限 1-420/600≈0.3 → 区间倒挂,回退 DEFAULT
    expect(clampChatShare(0.9, 600)).toBe(0.5);
    expect(clampChatShare(0.2, 600)).toBe(0.5);
  });
  it('无容器宽度时按持久化保守区间夹取', () => {
    expect(clampChatShare(0.95)).toBe(0.9);
    expect(clampChatShare(0.2)).toBeCloseTo(0.25);
  });
});

describe('computeChatShareFromPointer', () => {
  it('指针越界回退到合法区间', () => {
    // 容器 1000px(左缘 x=100):指针指向容器最左 → 右列吃满,但仍受左列最小宽限制
    expect(computeChatShareFromPointer(CONTAINER.left, CONTAINER)).toBeCloseTo(0.58);
    // 指针越过中线继续向右拖 → 右列收到像素下限(360/1000=0.36)
    expect(computeChatShareFromPointer(CONTAINER.left + 900, CONTAINER)).toBeCloseTo(0.36);
  });
});

function setupHandle(share = DEFAULT_CHAT_SHARE) {
  const onShareChange = jest.fn();
  const onShareReset = jest.fn();
  const onDraggingChange = jest.fn();
  const containerRef = {
    current: {
      getBoundingClientRect: () => ({ ...CONTAINER, top: 0, right: 1100, bottom: 0 }),
    } as HTMLElement,
  };
  const view = render(
    <DetailSplitHandle
      containerRef={containerRef}
      share={share}
      dragging={false}
      onShareChange={onShareChange}
      onShareReset={onShareReset}
      onDraggingChange={onDraggingChange}
    />,
  );
  return { ...view, onShareChange, onShareReset, onDraggingChange };
}

describe('DetailSplitHandle', () => {
  it('以 separator 角色暴露当前占比', () => {
    const { getByRole } = setupHandle(0.58);
    const handle = getByRole('separator');
    expect(handle).toHaveAttribute('aria-valuenow', '58');
    // fake 容器宽 1000px:valuemin=360/1000→36, valuemax=1-420/1000→58
    expect(handle).toHaveAttribute('aria-valuemin', '36');
    expect(handle).toHaveAttribute('aria-valuemax', '58');
  });

  it('常驻抓握手柄图标作为可拖拽提示', () => {
    const { getByRole } = setupHandle();
    const handle = getByRole('separator');
    // lucide 图标类名携带图标名,以此断言手柄提示渲染
    expect(handle.querySelector('.lucide-grip-vertical')).not.toBeNull();
  });

  it('指针拖拽:按下即开始并按指针位置定宽,抬指结束', () => {
    const { getByRole, onShareChange, onDraggingChange } = setupHandle();
    const handle = getByRole('separator');
    // jsdom 无指针捕获实现,补最小桩让 React 合成事件链路可走通
    handle.setPointerCapture = jest.fn();
    handle.releasePointerCapture = jest.fn();
    fireEvent.pointerDown(handle, { button: 0, pointerId: 7, clientX: 450 });
    // 容器右缘 x=1100,降至 450 → share = 650/1000,再按左列最小宽夹取
    expect(onDraggingChange).toHaveBeenLastCalledWith(true);
    expect(onShareChange.mock.calls.at(-1)?.[0]).toBeCloseTo(0.58);
    fireEvent.pointerMove(handle, { pointerId: 7, clientX: 200 });
    expect(onShareChange.mock.calls.at(-1)?.[0]).toBeCloseTo(0.58);
    fireEvent.pointerMove(handle, { pointerId: 7, clientX: 950 });
    expect(onShareChange).toHaveBeenLastCalledWith(0.36);
    fireEvent.pointerUp(handle, { pointerId: 7 });
    expect(onDraggingChange).toHaveBeenLastCalledWith(false);
  });

  it('忽略非主键按压', () => {
    const { getByRole, onShareChange, onDraggingChange } = setupHandle();
    const handle = getByRole('separator');
    handle.setPointerCapture = jest.fn();
    fireEvent.pointerDown(handle, { button: 2, pointerId: 3, clientX: 450 });
    expect(onDraggingChange).not.toHaveBeenCalled();
    expect(onShareChange).not.toHaveBeenCalled();
  });

  it('方向键微调受同一夹取区间约束,Enter 复位对半', () => {
    const { getByRole, onShareChange, onShareReset } = setupHandle(0.5);
    const handle = getByRole('separator');
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    expect(onShareChange).toHaveBeenLastCalledWith(DEFAULT_CHAT_SHARE + KEYBOARD_SHARE_STEP);
    fireEvent.keyDown(handle, { key: 'ArrowLeft' });
    expect(onShareChange).toHaveBeenLastCalledWith(DEFAULT_CHAT_SHARE - KEYBOARD_SHARE_STEP);
    fireEvent.keyDown(handle, { key: 'Enter' });
    expect(onShareReset).toHaveBeenCalled();
  });

  it('双击复位默认对半', () => {
    const { getByRole, onShareReset } = setupHandle(0.58);
    fireEvent.dblClick(getByRole('separator'));
    expect(onShareReset).toHaveBeenCalled();
  });
});
