import {
  Button,
  Drawer,
  DrawerContent,
  DrawerDescription,
  DrawerFooter,
  DrawerHeader,
  DrawerTitle,
  Empty,
  Spin,
  Textarea,
} from '@/components/ui';
import {
  buildApprovalDetailPayload,
  getApprovalDisplay,
  parseApprovalSections,
  validateApprovalSections,
  type ApprovalAction,
  type ApprovalSelection,
} from '@/domain/approvalWorkbench';
import { useApprovalDetail, type ApprovalOnResolved, type ApprovalScope } from '@/hooks/approvalWorkbench';
import { extractErrorMessage, getErrorStatus } from '@/utils/requestErrorHandler';
import { Check, RefreshCw, X } from 'lucide-react';
import { useMemo, useState } from 'react';
import { ApprovalWorkbenchDetailBody } from './ApprovalWorkbenchDetailBody';
import { ApprovalWorkbenchSections } from './ApprovalWorkbenchSections';

export function ApprovalWorkbenchDetail({
  scope,
  id,
  onClose,
  onResolved,
}: {
  scope: ApprovalScope;
  id: number;
  onClose: () => void;
  onResolved: ApprovalOnResolved;
}) {
  const state = useApprovalDetail(scope, id, onResolved);
  const [comment, setComment] = useState('');
  const [selection, setSelection] = useState<ApprovalSelection>({});
  const [validationError, setValidationError] = useState<string | null>(null);
  const [submittedAction, setSubmittedAction] = useState<ApprovalAction | null>(null);
  const detail = state.detail;
  // Rendering never trusts unknown nested fields, even if an older controller bypassed validation.
  const parsed = useMemo(() => {
    try {
      return { sections: parseApprovalSections(detail?.sections ?? []), error: null };
    } catch (error) {
      return { sections: [], error: extractErrorMessage(error, '审批字段格式无效，请刷新后重试。') };
    }
  }, [detail?.sections]);
  const canAct = scope.ready && detail?.canAct === true && !parsed.error;
  const editable =
    canAct && state.canAct && !state.isSubmitting && !state.requiresReload && !state.isLoading && !state.error;
  const copy = detail ? getApprovalDisplay(detail.approvalType, detail.display) : null;
  const error = !scope.ready ? scope.error : state.error;
  const status = getErrorStatus(error);
  const submit = async (action: ApprovalAction) => {
    if (!editable || !state.canAct) return;
    setValidationError(null);
    const invalid = validateApprovalSections(parsed.sections, selection);
    if (invalid) {
      setValidationError(invalid);
      return;
    }
    try {
      const payload = buildApprovalDetailPayload(parsed.sections, selection);
      const outcome = await state.submit({
        action,
        comment,
        ...(Object.keys(payload).length ? { detail: payload } : {}),
      });
      if (outcome.status === 'submitted' || outcome.status === 'submitted-refresh-failed') setSubmittedAction(action);
    } catch (failure) {
      setValidationError(extractErrorMessage(failure, '审批提交失败，请保留意见并刷新确认状态。'));
    }
  };
  const message =
    state.submitMessage === '已提交' && detail?.status === 'pending' && submittedAction === 'approve'
      ? '已提交，等待其他审批人'
      : state.submitMessage;
  return (
    <Drawer
      open
      onOpenChange={(open) => {
        if (!open && !state.isSubmitting) onClose();
      }}
    >
      <DrawerContent
        size="lg"
        className="approval-workbench-detail"
        bodyClassName="flex flex-col p-0 pt-14"
        showClose={!state.isSubmitting}
        onEscapeKeyDown={(event) => {
          if (state.isSubmitting) event.preventDefault();
        }}
        onPointerDownOutside={(event) => {
          if (state.isSubmitting) event.preventDefault();
        }}
      >
        <DrawerHeader className="mb-0 border-b border-border px-5 pb-4">
          <DrawerTitle className="pr-6 text-lg font-semibold">
            {copy?.title || '审批详情'} <span className="font-mono text-sm text-muted-foreground">#{id}</span>
          </DrawerTitle>
          <DrawerDescription className="text-xs text-muted-foreground">
            以当前登录会话核验权限；查看详情不会执行审批。
          </DrawerDescription>
        </DrawerHeader>
        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-5">
          {error ? (
            <div role="alert">
              <Empty
                title={
                  status === 401
                    ? '请先登录'
                    : status === 403
                    ? '无权查看此审批'
                    : status === 404
                    ? '审批记录不存在'
                    : '审批详情读取失败'
                }
                description={extractErrorMessage(error, '审批详情暂不可用。')}
                action={
                  <Button
                    variant="outline"
                    onClick={() => {
                      if (!scope.ready) scope.retry?.();
                      else void state.reload();
                    }}
                  >
                    重新读取详情
                  </Button>
                }
              />
            </div>
          ) : state.isLoading || (!scope.ready && scope.loading) ? (
            <div role="status">
              <Spin tip="正在读取审批详情" />
            </div>
          ) : detail && scope.ready ? (
            <ApprovalWorkbenchDetailBody detail={detail} subtitle={copy?.subtitle} canAct={canAct}>
              {parsed.error ? (
                <p role="alert" className="text-sm text-destructive">
                  {parsed.error}
                </p>
              ) : (
                <ApprovalWorkbenchSections
                  sections={parsed.sections}
                  selection={selection}
                  setSelection={setSelection}
                  canAct={canAct}
                  disabled={!editable}
                />
              )}
            </ApprovalWorkbenchDetailBody>
          ) : (
            <Empty
              title="审批详情尚未就绪"
              description="请先核验当前登录身份，然后重新读取详情。"
              action={
                <Button variant="outline" onClick={() => void state.reload()}>
                  重新读取详情
                </Button>
              }
            />
          )}
          {validationError && (
            <p role="alert" className="text-sm text-destructive">
              {validationError}
            </p>
          )}
          {!!state.submitError && (
            <p role="alert" className="text-sm text-destructive">
              {extractErrorMessage(state.submitError, '审批结果未确认，请重新读取状态后再操作。')}
            </p>
          )}
          {state.requiresReload && (
            <p role="alert" className="text-sm text-warning">
              审批结果需重新确认，请读取最新状态；不会自动重复提交。
            </p>
          )}
          {message && (
            <p
              role="status"
              className={`rounded-lg p-3 text-sm ${
                message === '已提交，刷新失败' ? 'bg-warning/10 text-warning' : 'bg-success/10 text-success'
              }`}
            >
              {message}
            </p>
          )}
        </div>
        <div className="approval-workbench-detail-footer shrink-0 space-y-3 border-t border-border bg-background px-5 py-4">
          {canAct && (
            <label className="block space-y-2 text-xs font-medium">
              本次审批意见（可选）
              <Textarea
                value={comment}
                onChange={(event) => setComment(event.target.value)}
                disabled={!editable}
                placeholder={copy?.notePlaceholder}
                rows={3}
              />
            </label>
          )}
          <DrawerFooter className="m-0 flex-wrap">
            <Button variant="ghost" disabled={state.isSubmitting} onClick={onClose}>
              关闭
            </Button>
            <Button
              variant="outline"
              disabled={state.isSubmitting || state.isLoading}
              onClick={() => void state.reload()}
            >
              <RefreshCw className="size-3.5" aria-hidden />
              重新读取状态
            </Button>
            {canAct && (
              <>
                <Button
                  variant="destructive"
                  disabled={!editable || !state.canAct}
                  loading={state.isSubmitting}
                  onClick={() => void submit('reject')}
                >
                  <X className="size-3.5" aria-hidden />
                  驳回
                </Button>
                <Button
                  disabled={!editable || !state.canAct}
                  loading={state.isSubmitting}
                  onClick={() => void submit('approve')}
                >
                  <Check className="size-3.5" aria-hidden />
                  {copy?.confirmLabel || '同意'}
                </Button>
              </>
            )}
          </DrawerFooter>
        </div>
      </DrawerContent>
    </Drawer>
  );
}
