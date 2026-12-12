import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogTitle,
  AlertDialogTrigger,
} from '@/components/ui/AlertDialog';
import { Button } from '@/components/ui/Button';
import { repairService } from '@/services/taskEscortParity/repairService';
import { useLayoutEffect, useRef, useState } from 'react';

export function RetryRepairDispatch({
  taskId,
  userId,
  target,
  refresh,
}: {
  taskId: string;
  userId?: string;
  target: { revision: number; status: 'created' | 'dispatch_failed' } | null;
  refresh: () => void;
}) {
  const [outcome, setOutcome] = useState<'sending' | 'acknowledged' | 'unconfirmed' | null>(null);
  const pending = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => pending.current?.abort(), []);

  const submit = async () => {
    if (!userId?.trim() || !target || pending.current) return;
    const request = new AbortController();
    pending.current = request;
    setOutcome('sending');
    let nextOutcome: 'acknowledged' | 'unconfirmed';
    try {
      await repairService.retryDispatch(taskId, target.revision, userId, request.signal);
      nextOutcome = 'acknowledged';
    } catch {
      nextOutcome = 'unconfirmed';
    }
    if (request.signal.aborted) return;
    // Invalidate eligibility before clearing busy. An absent receipt is not proof of a failed dispatch.
    refresh();
    pending.current = null;
    setOutcome(nextOutcome);
  };

  return (
    <>
      {target && !!userId?.trim() && (
        <AlertDialog key={`${target.revision}:${target.status}`}>
          <AlertDialogTrigger asChild>
            <Button variant="outline" size="sm" disabled={outcome === 'sending'}>
              重试派发
            </Button>
          </AlertDialogTrigger>
          <AlertDialogContent>
            <AlertDialogTitle>重试派发修复任务 v{target.revision}？</AlertDialogTitle>
            <AlertDialogDescription>
              当前状态：{target.status === 'created' ? '等待派发' : '派发失败'}
              。将使用此版本已冻结的输入重新派发，不创建新版本，也不发布工作流。
            </AlertDialogDescription>
            <AlertDialogFooter>
              <AlertDialogCancel>取消</AlertDialogCancel>
              <AlertDialogAction onClick={() => void submit()}>确认重试派发</AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      )}
      {outcome === 'sending' && (
        <p role="status" className="text-sm text-muted-foreground">
          正在请求重试派发…
        </p>
      )}
      {outcome === 'acknowledged' && (
        <p role="status" className="text-sm text-muted-foreground">
          已收到重试派发回执，执行结果以刷新后的任务状态为准。
        </p>
      )}
      {outcome === 'unconfirmed' && (
        <p role="alert" className="text-sm text-destructive">
          未能确认重试派发请求，请核对刷新后的任务状态。
        </p>
      )}
    </>
  );
}
