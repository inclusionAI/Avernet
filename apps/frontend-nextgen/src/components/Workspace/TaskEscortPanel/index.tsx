import { Drawer, DrawerContent, DrawerDescription, DrawerTitle, IconButton, Spin } from '@/components/ui';
import { TaskEscortNavigationProvider } from '@/contexts/TaskEscortNavigationContext';
import { useWorkspaceOverlayBounds } from '@/hooks/useWorkspaceOverlayBounds';
import type { History } from 'history';
import { Maximize2, Minimize2, ShieldCheck, X } from 'lucide-react';
import { lazy, Suspense, useEffect, useRef, useState, type CSSProperties, type RefObject } from 'react';
import './styles.css';

const TaskEscortPage = lazy(() => import('@/pages/TaskEscort'));

interface TaskEscortPanelProps {
  open: boolean;
  history: History;
  onClose: () => void;
  botName?: string;
  returnFocusRef?: RefObject<HTMLElement | null>;
  /** Card entry only: reserve a desktop detail column instead of covering the chat. */
  reserveChatSpace?: boolean;
}

/** Non-modal host for the real page. Every close is guarded before Radix may unmount it. */
export function TaskEscortPanel({
  open,
  history,
  onClose,
  botName,
  returnFocusRef,
  reserveChatSpace = false,
}: TaskEscortPanelProps) {
  const [expanded, setExpanded] = useState(false);
  const closeRef = useRef<HTMLButtonElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const { anchorRef, bounds } = useWorkspaceOverlayBounds();
  // Use the actual stage, not viewport width (the shell has two persistent left columns).
  const cardLayout = reserveChatSpace && (bounds?.width ?? 0) >= 760;
  const cardWidth = Math.round(Math.min(640, (bounds?.width ?? 0) * 0.56) * 100) / 100;
  useEffect(() => {
    if (!open) return;
    const escapeOutside = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing || !(event.target instanceof Element)) return;
      if (contentRef.current?.contains(event.target)) return;
      // Interactive popups own Escape; passive tooltips must not swallow a chat-focused close.
      if (
        event.target.closest(
          '[role="dialog"], [role="alertdialog"], [role="listbox"], [role="menu"], [role="combobox"][aria-expanded="true"]',
        )
      )
        return;
      event.preventDefault();
      event.stopPropagation();
      onClose();
    };
    document.addEventListener('keydown', escapeOutside, true);
    return () => document.removeEventListener('keydown', escapeOutside, true);
  }, [open, onClose]);
  return (
    <>
      <span ref={anchorRef} hidden aria-hidden="true" />
      {open && cardLayout && !expanded && (
        <div
          data-task-escort-reservation
          aria-hidden="true"
          className="task-escort-reservation"
          style={{ width: cardWidth }}
        />
      )}
      <Drawer
        open={open}
        onOpenChange={(next) => {
          if (!next) onClose();
        }}
        modal={false}
      >
        <DrawerContent
          id="task-escort-panel"
          ref={contentRef}
          side="right"
          showOverlay={false}
          showClose={false}
          className="task-escort-panel workspace-overlay-panel max-w-none"
          data-expanded={expanded}
          data-card-layout={cardLayout}
          style={{ '--task-escort-card-width': `${cardWidth}px` } as CSSProperties}
          bodyClassName="flex min-w-0 flex-col overflow-hidden p-0"
          onInteractOutside={(event) => event.preventDefault()}
          onEscapeKeyDown={(event) => {
            // Delegate in-drawer Escape to bubbling, after any nested layer has handled it.
            if (event.target instanceof Node && contentRef.current?.contains(event.target)) event.preventDefault();
          }}
          onKeyDown={(event) => {
            if (event.key !== 'Escape' || !(event.target instanceof Element)) return;
            // React portals bubble here too. Subdialogs/Select own their Escape, even when prevented.
            if (!event.currentTarget.contains(event.target)) return;
            if (event.target.closest('[role="dialog"], [role="alertdialog"], [role="listbox"]') !== event.currentTarget)
              return;
            if (event.target.closest('[role="combobox"][aria-expanded="true"]')) return;
            event.preventDefault();
            event.stopPropagation();
            onClose();
          }}
          onOpenAutoFocus={(event) => {
            event.preventDefault();
            previousFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
            closeRef.current?.focus();
          }}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            const previous = previousFocusRef.current;
            const cardTrigger = returnFocusRef?.current;
            const trigger = cardTrigger?.isConnected
              ? cardTrigger
              : previous?.matches('[data-task-escort-trigger], [data-workflow-run-trigger]') && previous.isConnected
              ? previous
              : document.querySelector<HTMLElement>('[data-task-escort-trigger]');
            if (trigger) trigger.focus({ preventScroll: true });
            else if (previous?.isConnected) previous.focus({ preventScroll: true });
          }}
        >
          <header className="flex shrink-0 items-center justify-between gap-3 border-b border-border px-5 py-3">
            <div className="flex min-w-0 items-center gap-3">
              <ShieldCheck className="size-5 shrink-0 text-primary" aria-hidden />
              <div className="min-w-0">
                <DrawerTitle className="text-base font-semibold">任务护航</DrawerTitle>
                <DrawerDescription className="text-xs text-muted-foreground">
                  工作流工作区 · 聊天区仍可交互
                </DrawerDescription>
              </div>
            </div>
            <div className="flex shrink-0 items-center gap-1">
              {botName && <span className="max-w-40 truncate text-xs text-muted-foreground">当前 Bot · {botName}</span>}
              <IconButton
                label={expanded ? '还原抽屉' : '展开抽屉'}
                aria-pressed={expanded}
                onClick={() => setExpanded((current) => !current)}
                icon={expanded ? <Minimize2 className="size-4" /> : <Maximize2 className="size-4" />}
              />
              <IconButton ref={closeRef} label="关闭任务护航" onClick={onClose} icon={<X className="size-4" />} />
            </div>
          </header>
          <div className="min-h-0 min-w-0 flex-1">
            <TaskEscortNavigationProvider history={history}>
              <Suspense
                fallback={
                  <div className="flex h-full items-center justify-center">
                    <Spin />
                  </div>
                }
              >
                <TaskEscortPage />
              </Suspense>
            </TaskEscortNavigationProvider>
          </div>
        </DrawerContent>
      </Drawer>
    </>
  );
}
