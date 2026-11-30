import { useEffect, useRef } from 'react';
import { callbackCompensationBatchResolved } from '../../models/callbackCompensation';
import { Badge } from './primitives';
import { Button } from './primitives';
import { Modal, ModalContent, ModalDescription, ModalHeader, ModalTitle } from './primitives';
import { callbackCompensationReason } from '../../models/callbackCompensationErrors';
import type { CallbackCompensationCapabilities } from '../../models/callbackCompensationTypes';
import type { CallbackCompensationContext } from '../../models/callbackCompensationTypes';
import type { CallbackCompensationState } from '../../hooks/callback-compensation/useCallbackCompensation';
import { BellRing } from './primitives';
import { CallbackCompensationBatch } from './CallbackCompensationBatch';
import { CallbackCompensationResult } from './CallbackCompensationResult';
import { CallbackCompensationConfirm } from './CallbackCompensationConfirm';
import { CallbackCompensationPreview } from './CallbackCompensationPreview';
import { CallbackCompensationScope } from './CallbackCompensationScope';

export function CallbackCompensationDialog({
  state,
  context,
  capabilities,
}: {
  state: CallbackCompensationState;
  context: CallbackCompensationContext;
  capabilities: CallbackCompensationCapabilities;
}) {
  const resolved = callbackCompensationBatchResolved(state.batch.batch);
  const stage = state.batch.batch ? (resolved ? 3 : 2) : state.preview ? 1 : 0;
  const content = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // Move keyboard/screen-reader focus to the new view, not back to the page behind the dialog.
    if (state.open && content.current) {
      content.current.scrollTop = 0;
      content.current.focus({ preventScroll: true });
    }
  }, [stage, state.confirming]);
  return (
    <Modal open={state.open} onOpenChange={state.setOpen}>
      <ModalContent
        size="full"
        closeLabel="关闭补偿窗口"
        className="flex max-h-[calc(100dvh-2rem)] max-w-[1180px] flex-col gap-0 overflow-hidden rounded-2xl p-0"
      >
        <ModalHeader className="shrink-0 border-b border-border px-5 pb-5 pt-6 sm:px-7">
          <div className="flex flex-wrap items-center gap-2">
            <BellRing aria-hidden className="size-5 text-primary" />
            <ModalTitle className="text-lg">终态回调补偿</ModalTitle>
            <Badge tone="primary">{capabilities.environment}</Badge>
          </div>
          <ModalDescription className="break-all leading-6">
            {context.title ?? context.workflowId} · {context.workflowId} ·
            真实服务端只读预览，通知补偿不重跑任务
          </ModalDescription>
          <ol className="!mt-5 grid grid-cols-2 gap-3 sm:grid-cols-4" aria-label="补偿步骤">
            {['选择范围', '数据预览', '补偿进度', '最终结果'].map((label, index) => (
              <li
                key={label}
                aria-current={stage === index ? 'step' : undefined}
                className={`flex flex-1 items-center gap-2 border-t-2 pt-3 text-xs ${
                  stage >= index ? 'border-primary text-primary' : 'border-border text-muted-foreground'
                }`}
              >
                <span
                  className={`grid size-6 shrink-0 place-items-center rounded-full ${
                    stage === index ? 'bg-primary text-primary-foreground' : 'bg-muted'
                  }`}
                >
                  {index + 1}
                </span>
                {label}
              </li>
            ))}
          </ol>
          <p className="mt-3 text-xs leading-6 text-muted-foreground">
            缺少回调日志不代表接收方未收到，补偿可能重复通知。
          </p>
        </ModalHeader>
        <div ref={content} tabIndex={-1} className="min-h-0 flex-1 space-y-4 overflow-y-auto bg-muted/20 p-4 outline-none sm:p-6">
          {!state.executionReady && (
            <div
              role="status"
              className="space-y-1 rounded-lg border border-warning/20 bg-warning/10 p-3 text-xs leading-6 text-warning"
            >
              <p>{capabilities.canPreview ? '当前仅可预览，执行前提尚未满足。' : '预览和执行均已暂停'}</p>
              {capabilities.blockedReasons.map((reason, index) => (
                <p key={index}>{callbackCompensationReason(reason)}</p>
              ))}
            </div>
          )}
          {state.error && (
            <p
              role="alert"
              className="rounded-lg border border-destructive/20 bg-destructive/5 p-3 text-xs leading-6 text-destructive"
            >
              {state.error}
            </p>
          )}
          {state.batch.batch ? (
            resolved ? <CallbackCompensationResult state={state} /> : <CallbackCompensationBatch state={state} />
          ) : state.confirming ? (
            <CallbackCompensationConfirm state={state} />
          ) : state.preview ? (
            <CallbackCompensationPreview state={state} />
          ) : (
            <CallbackCompensationScope state={state} capabilities={capabilities} />
          )}
        </div>
        <footer className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-t border-border bg-card px-5 py-4 sm:px-7">
          <p className="text-[11px] text-muted-foreground">进度仅在当前页面会话内存中保留；刷新或离开页面后须重新预览，不会自动恢复或重发。</p>
          <Button variant={resolved ? 'default' : 'outline'} size="sm" onClick={() => state.setOpen(false)}>
            {resolved ? '完成，返回运行概览' : '关闭窗口，本页保留进度'}
          </Button>
        </footer>
      </ModalContent>
    </Modal>
  );
}
