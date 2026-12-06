import { Drawer, DrawerContent, DrawerDescription, DrawerTitle, IconButton, Spin } from '@/components/ui';
import { TaskEscortNavigationProvider } from '@/contexts/TaskEscortNavigationContext';
import type { History } from 'history';
import { Maximize2, Minimize2, ShieldCheck, X } from 'lucide-react';
import { lazy, Suspense, useRef, useState } from 'react';
import './styles.css';

const TaskEscortPage = lazy(() => import('@/pages/TaskEscort'));

interface TaskEscortPanelProps {
  open: boolean;
  history: History;
  onClose: () => void;
  botName?: string;
}

/** Non-modal host for the real page. Every close is guarded before Radix may unmount it. */
export function TaskEscortPanel({ open, history, onClose, botName }: TaskEscortPanelProps) {
  const [expanded, setExpanded] = useState(false);
  const closeRef = useRef<HTMLButtonElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const returnFocusRef = useRef<HTMLElement | null>(null);
  return (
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
          returnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
          closeRef.current?.focus();
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          const previous = returnFocusRef.current;
          const trigger =
            previous?.matches('[data-task-escort-trigger]') && previous.isConnected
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
  );
}
