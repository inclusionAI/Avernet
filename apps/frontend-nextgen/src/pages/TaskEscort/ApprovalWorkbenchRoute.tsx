import { Spin } from '@/components/ui';
import { useTaskEscortHistory, useTaskEscortLocation } from '@/contexts/TaskEscortNavigationContext';
import type { TaskEscortWorkflowSummary } from '@/domain/taskEscortParity/types';
import type { ApprovalScope } from '@/hooks/approvalWorkbench';
import { useLegacyApprovalTarget } from '@/hooks/approvalWorkbench/useLegacyApprovalTarget';
import { readApprovalLinkId, workspaceApprovalSearch } from '@/services/taskEscortParity/workspaceNavigation';
import type { Location } from 'history';
import { useEffect, useState } from 'react';
import { ApprovalWorkbench, InvalidApprovalLink } from './ApprovalWorkbench';
import { ApprovalWorkbenchReadError } from './ApprovalWorkbenchReadError';

interface RouteProps {
  scope: ApprovalScope;
  workflows: TaskEscortWorkflowSummary[];
}

function LegacyApprovalLink({
  scope,
  workflows,
  id,
  entry,
  onRetry,
}: RouteProps & { id: number; entry: Location; onRetry: () => void }) {
  const history = useTaskEscortHistory();
  const [expired, setExpired] = useState(false);
  const target = useLegacyApprovalTarget({ ...scope, ready: scope.ready && !expired }, id, workflows);
  const error = expired ? '审批链接读取超时，请重试。' : target.error;
  const waiting = !error;
  useEffect(() => {
    if (!waiting) return;
    // Bound the waiting UI (including a blocked replacement); never retry a request automatically.
    const timer = window.setTimeout(() => setExpired(true), 15_000);
    return () => window.clearTimeout(timer);
  }, [waiting]);
  useEffect(() => {
    if (error || !target.workflowId || history.location !== entry) return;
    history.replace(
      `${entry.pathname}${workspaceApprovalSearch(entry.search, target.workflowId, id)}${entry.hash}`,
      entry.state,
    );
  }, [entry, error, history, id, target.workflowId]);

  if (error) return <ApprovalWorkbenchReadError view="detail" error={error} onRetry={onRetry} />;
  return (
    <div role="status">
      <Spin tip="正在确认审批所属工作流" />
    </div>
  );
}

/** Mounted only after the workspace identity and accessible directory are ready. */
export function ApprovalWorkbenchRoute({ scope, workflows }: RouteProps) {
  const entry = useTaskEscortLocation();
  const [attempt, setAttempt] = useState(0);
  const query = new URLSearchParams(entry.search);
  const rawId = query.get('approvalId');
  if (!query.has('workflowId') && rawId !== null) {
    const id = readApprovalLinkId(rawId);
    if (id === null) return <InvalidApprovalLink workflowId={scope.workflowId} />;
    return (
      <LegacyApprovalLink
        key={JSON.stringify([scope.key, scope.userId, entry.key, id, attempt])}
        scope={scope}
        workflows={workflows}
        entry={entry}
        id={id}
        onRetry={() => setAttempt((n) => n + 1)}
      />
    );
  }
  return <ApprovalWorkbench scope={scope} />;
}
