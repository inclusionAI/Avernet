import {
  normalizeApprovalResolvePayload,
  type ApprovalResolvePayload,
  type ApprovalResolveResult,
} from '@/domain/approvalWorkbench';
import { approvalWorkbenchService } from '@/services/approvalWorkbenchService';
import { useCallback, useMemo, useRef, useState } from 'react';
import type { ApprovalOnResolved, ApprovalScope, ApprovalSubmitOutcome } from './types';
import { useApprovalPrincipal } from './useApprovalPrincipal';
import { useApprovalRead, useApprovalReadScope } from './useApprovalRead';

function needsReconciliation(error: unknown): boolean {
  const failure = error as { status?: number; response?: { status?: number } } | null;
  const status = failure?.status ?? failure?.response?.status;
  return status === undefined || status === 409 || status >= 500 || status === 408;
}

export function useApprovalDetail(
  scope: ApprovalScope,
  id: number | null | undefined,
  onResolved?: ApprovalOnResolved,
) {
  const auth = useApprovalPrincipal(scope);
  const latestAuth = useRef(auth);
  latestAuth.current = auth;
  // Re-reading host identity rotates auth.base; only the original UI identity may finish its retry.
  const recoveryScope = useApprovalReadScope(
    JSON.stringify([
      scope.key,
      scope.userId,
      scope.workflowId,
      scope.flowId,
      scope.ready,
      Boolean(scope.loading),
      Boolean(scope.error),
      id,
    ]),
  );
  const enabled = auth.allowed && typeof id === 'number' && Number.isSafeInteger(id) && id > 0;
  const read = useCallback(
    async (signal: AbortSignal) => {
      const detail = await approvalWorkbenchService.detail(id!, signal);
      // The endpoint is keyed by card ID. Bind returned permissions to the selected workflow and optional Run.
      if (detail.workflowId !== scope.workflowId) throw new Error('该审批不属于当前工作流。');
      if (scope.flowId !== undefined && detail.flowId !== scope.flowId) throw new Error('该审批不属于当前运行。');
      return detail;
    },
    [id, scope.flowId, scope.workflowId],
  );
  const detailRead = useApprovalRead(auth.base, enabled, JSON.stringify([id, scope.flowId]), read);
  const token = useMemo(() => ({}), [auth.base.token, id, scope.flowId]);
  const latest = useRef(token);
  latest.current = token;
  const callback = useRef(onResolved);
  callback.current = onResolved;
  const operation = useMemo(
    () => ({ flight: null as Promise<ApprovalSubmitOutcome> | null, requiresReload: false }),
    [token],
  );
  const [submission, setSubmission] = useState<{
    token: object;
    isSubmitting: boolean;
    submitError: unknown;
    submitMessage: string | null;
    requiresReload: boolean;
  }>({ token, isSubmitting: false, submitError: null, submitMessage: null, requiresReload: false });
  const current = useCallback(
    () => latest.current === token && auth.isAllowed() && detailRead.isCurrent(),
    [auth.isAllowed, detailRead.isCurrent, token],
  );
  const update = useCallback(
    (patch: Partial<typeof submission>) => {
      if (current())
        setSubmission((previous) => ({
          token,
          isSubmitting: false,
          submitError: null,
          submitMessage: null,
          requiresReload: operation.requiresReload,
          ...(previous.token === token ? previous : {}),
          ...patch,
        }));
    },
    [current, operation, token],
  );
  const reload = useCallback(async () => {
    if (latest.current !== token || !auth.base.isCurrent() || !recoveryScope.isCurrent()) return false;
    if (!auth.principal || auth.principalError) {
      if (auth.isPrincipalLoading) return false;
      const verified = await auth.retryPrincipal();
      // A matching identity enables the existing detail read; only its server canAct may allow action.
      return verified && recoveryScope.isCurrent() && latestAuth.current.isAllowed();
    }
    const success = await detailRead.reload();
    if (success && current()) {
      operation.requiresReload = false;
      update({ requiresReload: false });
    }
    return success;
  }, [
    auth.base.isCurrent,
    auth.isPrincipalLoading,
    auth.principal,
    auth.principalError,
    auth.retryPrincipal,
    current,
    detailRead.reload,
    operation,
    recoveryScope.isCurrent,
    token,
    update,
  ]);

  const submit = useCallback(
    (input: ApprovalResolvePayload): Promise<ApprovalSubmitOutcome> => {
      if (latest.current !== token || !auth.base.isCurrent()) return Promise.resolve({ status: 'stale' });
      if (!current()) return Promise.resolve({ status: 'blocked' });
      if (operation.flight) return operation.flight;
      if (operation.requiresReload || detailRead.peek()?.canAct !== true) return Promise.resolve({ status: 'blocked' });
      let payload: ApprovalResolvePayload;
      try {
        payload = normalizeApprovalResolvePayload(input);
      } catch (error) {
        update({ submitError: error });
        return Promise.resolve({ status: 'failed', error });
      }
      update({ isSubmitting: true, submitError: null, submitMessage: null });
      const run = async (): Promise<ApprovalSubmitOutcome> => {
        let resolution: ApprovalResolveResult;
        try {
          // Never abort/retry a dispatched write: aborting a response cannot undo its side effect.
          resolution = await approvalWorkbenchService.resolve(id!, payload, new AbortController().signal);
        } catch (error) {
          if (!current()) return { status: 'stale' };
          update({ submitError: error });
          if (needsReconciliation(error)) {
            operation.requiresReload = true;
            update({ requiresReload: true });
            await reload();
          }
          if (!current()) return { status: 'stale' };
          return { status: 'failed', error };
        }
        if (!current()) return { status: 'stale' };
        operation.requiresReload = true;
        update({ requiresReload: true });
        const results = await Promise.allSettled([
          reload(),
          Promise.resolve().then(() => (current() ? callback.current?.() : false)),
        ]);
        if (!current()) return { status: 'stale' };
        const failed = results.find((result) => result.status === 'rejected' || result.value === false);
        if (failed) {
          const error =
            failed.status === 'rejected'
              ? failed.reason
              : detailRead.readError() ?? new Error('审批已提交，但刷新失败');
          update({ submitMessage: '已提交，刷新失败' });
          return { status: 'submitted-refresh-failed', error };
        }
        update({
          submitMessage:
            resolution.action === 'approve' && resolution.status === 'pending' ? '已提交，等待其他审批人' : '已提交',
        });
        return { status: 'submitted' };
      };
      // Install the latch before dispatch, without deferring the request into a different login render.
      let settle!: (outcome: ApprovalSubmitOutcome) => void;
      const promise = new Promise<ApprovalSubmitOutcome>((resolve) => {
        settle = resolve;
      });
      operation.flight = promise;
      const finish = (outcome: ApprovalSubmitOutcome) => {
        operation.flight = null;
        update({ isSubmitting: false });
        settle(outcome);
      };
      void run().then(finish, (error) => finish({ status: 'failed', error }));
      return promise;
    },
    [auth.base.isCurrent, current, detailRead.peek, detailRead.readError, id, operation, reload, token, update],
  );

  const visible = submission.token === token;
  const isSubmitting = visible && submission.isSubmitting;
  const requiresReload = operation.requiresReload;
  return {
    detail: detailRead.data,
    isLoading: auth.isPrincipalLoading || detailRead.isLoading,
    error: auth.principalError ?? detailRead.error,
    reload,
    canAct: enabled && detailRead.data?.canAct === true && !detailRead.isLoading && !isSubmitting && !requiresReload,
    isSubmitting,
    submitError: visible ? submission.submitError : null,
    submitMessage: visible ? submission.submitMessage : null,
    requiresReload,
    submit,
  };
}
