import { useEffect } from 'react';

/** 与会话管理一致：点击外部收起，入口 toggle 和 Portal 浮层继续自行处理交互。 */
export function useWorkspacePanelDismiss(
  enabled: boolean,
  contains: (target: Node) => boolean,
  onClose: (() => void) | undefined,
) {
  useEffect(() => {
    if (!enabled || !onClose) return;
    const handlePointerDown = (event: PointerEvent) => {
      // Radix DismissableLayer(disableOutsidePointerEvents,Select/Menu 等模态浮层打开期间)会把
      // body 置 pointer-events:none——此时落在浮层外的点击命中目标退化为 <html>,豁免列表全部
      // 匹配不上,一次点击会被误判成「点在面板外部」:下拉收起的同时侧边栏(群管理等)跟着被关。
      // 这种点击语义归浮层(其自身负责收起),面板侧跳过本次,等浮层关闭后的下一次交互再判外部。
      if (document.body.style.pointerEvents === 'none') return;
      if (!(event.target instanceof Node)) return;
      const target = event.target instanceof Element ? event.target : event.target.parentElement;
      if (
        contains(event.target) ||
        target?.closest(
          '[data-workspace-panel-trigger], [data-manage-panel-trigger], [role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], [data-radix-popper-content-wrapper]',
        )
      )
        return;
      onClose();
    };
    document.addEventListener('pointerdown', handlePointerDown);
    return () => document.removeEventListener('pointerdown', handlePointerDown);
  }, [enabled, contains, onClose]);
}
