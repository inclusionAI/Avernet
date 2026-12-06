import { normalizeHumanUserId } from '@/domain/userIdentity';
import { approvalWorkbenchService } from '@/services/approvalWorkbenchService';
import { normalizeEmployeeNumber } from '@/utils/employeeNumber';
import { useCallback, useMemo } from 'react';
import type { ApprovalScope } from './types';
import { useApprovalRead, useApprovalReadScope } from './useApprovalRead';

const normalizeIdentity = (id: string) => normalizeEmployeeNumber(normalizeHumanUserId(id));

export function useApprovalPrincipal(scope: ApprovalScope) {
  const scopeToken = useApprovalReadScope(
    JSON.stringify([
      scope.key,
      scope.userId,
      scope.workflowId,
      scope.ready,
      Boolean(scope.loading),
      Boolean(scope.error),
    ]),
  );
  const enabled = !!scope.workflowId?.trim() && scope.ready && !scope.loading && !scope.error;
  const read = useCallback((signal: AbortSignal) => approvalWorkbenchService.principal(signal), []);
  const principalRead = useApprovalRead(scopeToken, enabled, 'principal', read);
  const verifiedKey = useMemo(() => ({}), [scopeToken.token, principalRead.generation]);
  const base = useApprovalReadScope(verifiedKey);
  const matches = useCallback(
    (principal: { userId: string }) => {
      const authenticated = normalizeIdentity(principal.userId);
      return Boolean(
        authenticated && (scope.userId === undefined || authenticated === normalizeIdentity(scope.userId)),
      );
    },
    [scope.userId],
  );
  const isAllowed = useCallback(() => {
    const principal = principalRead.peek();
    return base.isCurrent() && Boolean(principal && matches(principal));
  }, [base.isCurrent, matches, principalRead.peek]);
  const mismatch = principalRead.data && !matches(principalRead.data);
  const identityError = mismatch ? new Error('登录身份不一致，请重新登录') : null;
  const error = scope.error ?? principalRead.error ?? identityError;
  const allowed = enabled && Boolean(principalRead.data) && !error;
  return {
    base,
    allowed,
    isAllowed,
    principal: principalRead.data,
    isPrincipalLoading: Boolean(scope.loading) || principalRead.isLoading,
    principalError: error,
    retryPrincipal: principalRead.reload,
  };
}
