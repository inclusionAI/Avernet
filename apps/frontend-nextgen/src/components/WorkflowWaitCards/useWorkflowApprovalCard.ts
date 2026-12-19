import type { WorkflowApprovalAction, WorkflowApprovalDetail } from '@/domain/workflowApproval';
import type { ApprovalWaitCard } from '@/domain/workflowWaitCards';
import { readWorkflowApproval, voteWorkflowApproval } from '@/services/workspace/workflowApprovalService';
import { extractErrorMessage } from '@/utils/requestErrorHandler';
import { useEffect, useRef, useState } from 'react';

const POLL_MS = 5000;

export function useWorkflowApprovalCard(card: ApprovalWaitCard) {
  const [data, setData] = useState<WorkflowApprovalDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [submitError, setSubmitError] = useState('');
  const [notice, setNotice] = useState('');
  const [voted, setVoted] = useState(false);
  const lifecycle = useRef<{
    refresh: () => void;
    submit: (action: WorkflowApprovalAction, comment: string) => Promise<void>;
  } | null>(null);

  useEffect(() => {
    let disposed = false;
    let inFlight = false;
    let revision = 0;
    let current: WorkflowApprovalDetail | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const controller = new AbortController();
    setData(null);
    setLoading(true);
    setLoadError('');
    setSubmitError('');
    setNotice('');
    setVoted(false);
    function stopTimer() {
      if (timer !== undefined) {
        clearTimeout(timer);
        timer = undefined;
      }
    }
    function schedule(loadNext: () => Promise<void>) {
      stopTimer();
      if (!disposed && current?.status === 'pending' && !inFlight) timer = setTimeout(() => void loadNext(), POLL_MS);
    }
    async function load() {
      if (disposed || inFlight) return;
      const requestRevision = ++revision;
      setLoading(true);
      stopTimer();
      try {
        const detail = await readWorkflowApproval(card, controller.signal);
        if (disposed || requestRevision !== revision) return;
        current = detail;
        setData(detail);
        setLoadError('');
        if (detail.status !== 'pending') setNotice('');
        schedule(load);
      } catch (cause) {
        if (disposed || requestRevision !== revision) return;
        // Never leave an earlier record actionable after a failed identity/contract/read check.
        current = null;
        setData(null);
        setLoadError(extractErrorMessage(cause, '审批读取失败，请重试'));
      } finally {
        if (!disposed && requestRevision === revision) setLoading(false);
      }
    }
    async function submit(action: WorkflowApprovalAction, comment: string) {
      if (disposed || inFlight || !current || current.status !== 'pending') return;
      inFlight = true;
      ++revision; // A late poll must not overwrite a newer vote or terminal response.
      setLoading(false);
      stopTimer();
      setSubmitting(true);
      setSubmitError('');
      setNotice('');
      try {
        // Authentication belongs to the cookie-backed API client. Never send payload identity.
        const result = await voteWorkflowApproval(card, current, { action, ...(comment ? { comment } : {}) });
        if (disposed) return;
        current = {
          ...current,
          status: result.status,
          approvedBy: result.approvedBy,
          rejectedBy: result.rejectedBy,
          comment: result.comment,
        };
        setData(current);
        setVoted(true);
        setNotice(result.status === 'pending' ? '投票已提交，仍待审批（会签尚未完成）' : '审批状态已由后端更新');
      } catch (cause) {
        if (!disposed) setSubmitError(extractErrorMessage(cause, '审批提交失败，请重试'));
      } finally {
        inFlight = false;
        if (!disposed) {
          setSubmitting(false);
          schedule(load);
        }
      }
    }
    const instance = {
      refresh: () => {
        void load();
      },
      submit,
    };
    lifecycle.current = instance;
    void load();
    return () => {
      disposed = true;
      ++revision;
      stopTimer();
      controller.abort();
      if (lifecycle.current === instance) lifecycle.current = null;
    };
  }, [card.approvalCardId, card.flowId, card.nodeId]);

  return {
    data,
    loading,
    submitting,
    error: loadError || submitError,
    notice,
    voted,
    refresh: () => lifecycle.current?.refresh(),
    submit: (action: WorkflowApprovalAction, comment: string) => lifecycle.current?.submit(action, comment),
  };
}
