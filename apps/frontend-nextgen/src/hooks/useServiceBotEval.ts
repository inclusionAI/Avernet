import {
  serviceBotEvalService,
  type ServiceBotEvalHistoryDto,
  type ServiceBotEvalSubmissionDto,
  type ServiceBotEvalTriggerSource,
} from '@/services/botWorkshop/serviceBotEvalService';
import { useCallback, useEffect, useState } from 'react';

const ACTIVE_TASK_STATUSES = new Set(['INIT', 'RUNNING', 'PENDING']);
const TERMINAL_TASK_STATUSES = new Set(['SUCCESS', 'FAILED', 'TIMEOUT']);

export function useServiceBotEval(
  botId?: string,
  botVersion?: string,
  ownerId?: string,
  enabled = true,
) {
  const [detail, setDetail] = useState<Record<string, unknown>>({});
  const [history, setHistory] = useState<ServiceBotEvalHistoryDto | undefined>();
  const [submission, setSubmission] = useState<ServiceBotEvalSubmissionDto | undefined>();
  const [loading, setLoading] = useState(Boolean(botId && botVersion && enabled));
  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState<string>();
  const submissionTaskStatus = String(submission?.task_status ?? '').toUpperCase();
  const isSubmissionProcessing = ACTIVE_TASK_STATUSES.has(submissionTaskStatus);

  const load = useCallback(async () => {
    if (!botId || !botVersion || !enabled) {
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const [detailResult, historyResult] = await Promise.all([
        serviceBotEvalService.detail(botId, botVersion, ownerId),
        serviceBotEvalService.history(botId, botVersion, ownerId),
      ]);
      setDetail(detailResult as unknown as Record<string, unknown>);
      setHistory(historyResult);
      setActionError(undefined);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : '评测详情加载失败');
    } finally {
      setLoading(false);
    }
  }, [botId, botVersion, ownerId, enabled]);

  useEffect(() => {
    void load();
  }, [load]);

  const refreshDetail = useCallback(async () => {
    if (!botId || !botVersion || !enabled) return;
    try {
      const detailResult = await serviceBotEvalService.detail(botId, botVersion, ownerId);
      setDetail(detailResult as unknown as Record<string, unknown>);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : '认证结果自动刷新失败');
    }
  }, [botId, botVersion, ownerId, enabled]);

  const submit = useCallback(
    async (sampleFiles: File[], reportFiles: File[], triggerSource: ServiceBotEvalTriggerSource) => {
      if (!botId || !botVersion || !enabled) return;
      setSubmitting(true);
      try {
        const result = await serviceBotEvalService.submit(
          botId,
          botVersion,
          ownerId,
          sampleFiles,
          reportFiles,
          triggerSource,
        );
        setSubmission(result);
        setActionError(undefined);
        return result;
      } catch (error) {
        setActionError(error instanceof Error ? error.message : '提交评测数据失败');
        throw error;
      } finally {
        setSubmitting(false);
      }
    },
    [botId, botVersion, ownerId, enabled],
  );

  const refreshSubmission = useCallback(async (submissionId: string) => {
    if (!botId || !enabled) return;
    try {
      const result = await serviceBotEvalService.submission(botId, submissionId, ownerId);
      setSubmission(result);

      const taskStatus = String(result.task_status ?? '').toUpperCase();
      if (TERMINAL_TASK_STATUSES.has(taskStatus)) {
        await refreshDetail();
      }
    } catch (error) {
      setActionError(error instanceof Error ? error.message : '评测状态刷新失败');
    }
  }, [botId, ownerId, enabled, refreshDetail]);

  useEffect(() => {
    if (!submission?.submission_id || !ACTIVE_TASK_STATUSES.has(submission.task_status)) return;
    const timer = window.setTimeout(
      () => void refreshSubmission(submission.submission_id),
      3000,
    );
    return () => window.clearTimeout(timer);
  }, [refreshSubmission, submission]);

  const sync = useCallback(async () => {
    if (!botId || !botVersion || !enabled) return;
    try {
      await serviceBotEvalService.sync(botId, botVersion, ownerId);
      await load();
    } catch (error) {
      setActionError(error instanceof Error ? error.message : '认证状态同步失败');
    }
  }, [botId, botVersion, ownerId, enabled, load]);

  return {
    detail,
    history,
    submission,
    loading,
    submitting,
    isSubmissionProcessing,
    actionError,
    reload: load,
    submit,
    sync,
  };
}
