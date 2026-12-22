/** @jest-environment jsdom */
import { useWorkspacePanelDismiss } from '@/hooks/useWorkspacePanelDismiss';
import { afterEach, describe, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render } from '@testing-library/react';
import { useRef } from 'react';

// 与 ResizableWorkspaceSidebar 同款派发口径：jsdom 无 PointerEvent 构造函数,
// 用 MouseEvent 承载 pointerdown(保留 bubbles/cancelable 即可命中 document 级监听)。
function dispatchPointerDown(target: Element) {
  fireEvent(target, new MouseEvent('pointerdown', { bubbles: true, cancelable: true, button: 0 }));
}

/** 探针宿主:面板节点 + 面板外节点 + popper 浮层豁免节点,contains 只认面板自身。 */
function Probe({ onClose }: { onClose: () => void }) {
  const panelRef = useRef<HTMLDivElement | null>(null);
  useWorkspacePanelDismiss(true, (target) => panelRef.current?.contains(target) ?? false, onClose);
  return (
    <div>
      <div data-testid="panel" ref={panelRef}>
        <button type="button" data-testid="panel-inner" />
      </div>
      <div data-testid="outside" />
      <div data-radix-popper-content-wrapper>
        <div data-testid="popper-option" />
      </div>
    </div>
  );
}

afterEach(() => {
  // body 内联 pointer-events 是本文件多用例共享的宿主状态,用后必须复位。
  document.body.style.pointerEvents = '';
});

describe('useWorkspacePanelDismiss', () => {
  it('点击面板内部不关闭;点击面板外部调用 onClose', () => {
    const onClose = jest.fn();
    const { getByTestId } = render(<Probe onClose={onClose} />);

    dispatchPointerDown(getByTestId('panel-inner'));
    dispatchPointerDown(getByTestId('panel'));
    expect(onClose).not.toHaveBeenCalled();

    dispatchPointerDown(getByTestId('outside'));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('点击 Radix popper 浮层(如 Select 下拉选项)不关闭', () => {
    const onClose = jest.fn();
    const { getByTestId } = render(<Probe onClose={onClose} />);

    dispatchPointerDown(getByTestId('popper-option'));

    expect(onClose).not.toHaveBeenCalled();
  });

  it('浮层打开期间(body pointer-events:none,命中目标退化为 html)点击不关闭面板;恢复后判定回归', () => {
    const onClose = jest.fn();
    const { getByTestId } = render(<Probe onClose={onClose} />);

    // Radix DismissableLayer(disableOutsidePointerEvents)打开期间的宿主态:body 置 none,
    // 落在浮层外的点击命中目标为 <html>——本次点击语义归浮层收起,不当作面板外点击。
    document.body.style.pointerEvents = 'none';
    dispatchPointerDown(document.documentElement);
    dispatchPointerDown(getByTestId('outside'));
    expect(onClose).not.toHaveBeenCalled();

    // 浮层关闭后 body 恢复,外部点击判定回归(第二次点击才收面板)。
    document.body.style.pointerEvents = '';
    dispatchPointerDown(getByTestId('outside'));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
