// 左管理区与右调试对话之间的可拖拽分割线:指针拖拽 / 方向键微调 / 双击或 Enter 复位对半。
// 竖线由本组件统一绘制(左右列不再各自 border-r),拖拽中经 onDraggingChange 通知外层关过渡动画。
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import { cn } from '@/utils/cn';
import { GripVertical } from 'lucide-react';
import React, { useCallback, useRef } from 'react';
import {
  clampChatShare,
  computeChatShareFromPointer,
  KEYBOARD_SHARE_STEP,
  LEFT_MIN_PX,
  RIGHT_MIN_PX,
} from './useDetailChatShare';

/** 无障碍数值上下限随容器实测宽度换算;未挂载/不可测时先给宽松值,夹取仍由拖拽数学保证。 */
function resolveAriaBounds(containerRef: { current: HTMLElement | null }) {
  const width = containerRef.current?.getBoundingClientRect().width;
  if (!width || width <= 0) return { min: 0, max: 100 };
  const lo = RIGHT_MIN_PX / width;
  const hi = 1 - LEFT_MIN_PX / width;
  if (lo > hi) return { min: 50, max: 50 };
  return { min: Math.round(lo * 100), max: Math.round(hi * 100) };
}

export function DetailSplitHandle({
  containerRef,
  share,
  dragging,
  onShareChange,
  onShareReset,
  onDraggingChange,
}: {
  /** 承载左右两列的主容器,拖拽/键盘均以其实测宽度做夹取。 */
  containerRef: { current: HTMLElement | null };
  /** 当前右列占比,仅用于无障碍数值与拖拽高亮。 */
  share: number;
  dragging: boolean;
  onShareChange: (next: number) => void;
  onShareReset: () => void;
  onDraggingChange: (dragging: boolean) => void;
}) {
  const activePointerId = useRef<number | null>(null);
  const applyPointer = useCallback(
    (clientX: number) => {
      const rect = containerRef.current?.getBoundingClientRect();
      if (!rect || rect.width <= 0) return;
      onShareChange(computeChatShareFromPointer(clientX, rect));
    },
    [containerRef, onShareChange],
  );
  const nudge = useCallback(
    (direction: 1 | -1) => {
      const width = containerRef.current?.getBoundingClientRect().width;
      onShareChange(clampChatShare(share + direction * KEYBOARD_SHARE_STEP, width));
    },
    [containerRef, onShareChange, share],
  );
  const stopDrag = useCallback(
    (event: React.PointerEvent<HTMLDivElement>) => {
      if (activePointerId.current !== event.pointerId) return;
      activePointerId.current = null;
      onDraggingChange(false);
    },
    [onDraggingChange],
  );
  const ariaBounds = resolveAriaBounds(containerRef);
  return (
    <TooltipProvider delayDuration={200}>
      <Tooltip>
        <TooltipTrigger asChild>
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="调整管理区与调试对话宽度"
            aria-valuemin={ariaBounds.min}
            aria-valuemax={ariaBounds.max}
            aria-valuenow={Math.round(share * 100)}
            tabIndex={0}
            className={cn(
              'group relative hidden w-[5px] shrink-0 cursor-col-resize touch-none select-none items-center justify-center outline-none lg:flex',
              dragging && 'bg-brand/10',
            )}
            onPointerDown={(event) => {
              if (event.button !== 0) return;
              // 捕获后指针移出元素仍持续派发 move/up;preventDefault 抑制原生拖拽与文本选中。
              event.preventDefault();
              event.currentTarget.setPointerCapture(event.pointerId);
              activePointerId.current = event.pointerId;
              onDraggingChange(true);
              applyPointer(event.clientX);
            }}
            onPointerMove={(event) => {
              if (activePointerId.current !== event.pointerId) return;
              applyPointer(event.clientX);
            }}
            onPointerUp={stopDrag}
            onPointerCancel={stopDrag}
            onDoubleClick={onShareReset}
            onKeyDown={(event) => {
              if (event.key === 'ArrowRight' || event.key === 'ArrowUp') {
                event.preventDefault();
                nudge(1);
              } else if (event.key === 'ArrowDown' || event.key === 'ArrowLeft') {
                event.preventDefault();
                nudge(-1);
              } else if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                onShareReset();
              }
            }}
          >
            {/* 线形与旧 border-r 同色;悬停/聚焦/拖拽提亮为品牌色,两侧各 8px 的空击发区降低对准成本。 */}
            <span
              aria-hidden
              className={cn(
                'h-full w-px bg-divider transition-colors group-hover:bg-brand/60 group-focus-visible:bg-brand',
                dragging && 'bg-brand',
              )}
            />
            {/* 中央抓握手柄:常驻的"可拖拽"视觉提示,拖拽中随悬停态提亮。
                手柄本体可点(pointer 冒泡到分割线),外侧 8px 空击发区兜住贴线操作。 */}
            <span
              aria-hidden
              className={cn(
                'absolute left-1/2 top-1/2 z-10 flex h-12 w-4 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border border-divider bg-card text-muted-foreground shadow-[0_1px_2px_0_rgba(0,0,0,0.04)] transition-colors group-hover:border-brand/50 group-hover:text-brand group-focus-visible:border-brand/50 group-focus-visible:text-brand',
                dragging && 'border-brand/60 text-brand',
              )}
            >
              <GripVertical className="size-3" />
            </span>
            <span aria-hidden className="absolute inset-y-0 -left-2 -right-2" />
          </div>
        </TooltipTrigger>
        {/* 拖拽中不展示,避免气泡悬浮在移动的列宽上方。 */}
        {!dragging ? <TooltipContent side="top">拖拽或用 ← → 调整宽度，双击复位</TooltipContent> : null}
      </Tooltip>
    </TooltipProvider>
  );
}
