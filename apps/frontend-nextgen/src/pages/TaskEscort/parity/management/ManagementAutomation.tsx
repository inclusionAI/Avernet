import { Button } from '@/components/ui/Button';
import { managementReasons, managementTime } from '@/domain/taskEscortParity/management';
import type { ManagementJob, ManagementPolicy, ManagementRecordKind } from '@/domain/taskEscortParity/managementTypes';
import type { ManagementPolicyWrite } from '@/domain/taskEscortParity/managementWriteTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { useManagementMutation } from '@/hooks/taskEscortParity/useManagementMutation';
import { useTaskEscortManagementResource } from '@/hooks/taskEscortParity/useTaskEscortManagement';
import { managementService } from '@/services/taskEscortParity/managementService';
import { ManagementWriteError, managementWrites } from '@/services/taskEscortParity/managementWrites';
import { useCallback, useEffect, useId, useState } from 'react';
import { ManagementAutomationHistory } from './ManagementAutomationHistory';
import {
  ManagementAutomationPolicy,
  type AutomationPolicyChanges,
  type AutomationPolicySection,
} from './ManagementAutomationPolicy';
import { ManagementJobRecord, automationRetryLabel } from './ManagementJobRecord';
import { Fields, ReadState } from './ManagementPrimitives';

function AutomationContent({ context }: { context: TaskEscortParityContext }) {
  const [historyRevision, setHistoryRevision] = useState(0);
  const [lastPolicy, setLastPolicy] = useState<ManagementPolicy | null>(null);
  const [feedbackTarget, setFeedbackTarget] = useState<{ section: AutomationPolicySection; retry?: true }>();
  const [history, setHistory] = useState<ManagementRecordKind | null>(null);
  const policyRead = useCallback(
    (signal: AbortSignal) => managementService.policy(context.workflowId, context.userId!, signal),
    [context.workflowId, context.userId],
  );
  const statusRead = useCallback(
    (signal: AbortSignal) => managementService.status(context.workflowId, context.userId!, signal),
    [context.workflowId, context.userId],
  );
  const policy = useTaskEscortManagementResource(context, 'automation:policy', policyRead);
  const status = useTaskEscortManagementResource(context, 'automation:status', statusRead, history !== null);
  const mutation = useManagementMutation(context);
  const historyId = useId();
  const { data: p } = policy;
  useEffect(() => {
    // Keep already-open history mounted during policy reconciliation; only a fresh read enables writes.
    if (p) setLastPolicy(p);
  }, [p]);
  const { success, clear } = mutation;
  useEffect(() => {
    if (!success) return;
    const timer = setTimeout(clear, 2500);
    return () => clearTimeout(timer);
  }, [success, clear]);
  const displayedPolicy = p ?? lastPolicy;
  const { workflowId, userId } = context;
  const unavailable = !context.ready || !userId?.trim() || !workflowId || mutation.pending || !p;
  const eligibleJobs = new Map(status.data?.retryableJobs?.map((job) => [job.id, automationRetryLabel(job)]));
  const canRetry = (job: ManagementJob) => {
    const label = automationRetryLabel(job);
    return label !== null && eligibleJobs.get(job.id) === label;
  };
  const refreshRecords = () => {
    status.refresh();
    setHistoryRevision((revision) => revision + 1);
  };
  const refreshPolicy = () => {
    policy.refresh();
    refreshRecords();
  };
  const save = (
    changes: AutomationPolicyChanges,
    section: AutomationPolicySection,
    success: string,
    clearSavedDraft?: () => void,
  ) => {
    if (unavailable || !userId || !p) return;
    const input: ManagementPolicyWrite = {
      enabled: p.enabled,
      autoDraft: p.autoDraft,
      dailyTime: p.dailyTime,
      dailyConfigured: p.dailyConfigured,
      expectedVersion: p.version,
      ...changes,
    };
    void mutation.run(
      async (signal) => {
        setFeedbackTarget({ section });
        try {
          await managementWrites.savePolicy(workflowId, userId, input, signal);
        } catch (error) {
          // Even a lost receipt can follow a committed write; do not submit again against the old versions.
          if (!signal.aborted) refreshPolicy();
          throw error;
        }
      },
      success,
      () => {
        clearSavedDraft?.();
        refreshPolicy();
      },
    );
  };
  const retry = (job: ManagementJob, section: ManagementRecordKind) => {
    if (unavailable || !userId || history !== section || !canRetry(job)) return;
    void mutation.run(async (signal) => {
      setFeedbackTarget({ section, retry: true });
      try {
        await managementWrites.retryAutomation(workflowId, userId, { jobId: job.id }, signal);
      } catch (error) {
        if (error instanceof ManagementWriteError && error.status === 409) {
          throw new ManagementWriteError('该任务当前不可重试，请查看更新后的记录', 409);
        }
        throw error;
      } finally {
        // A rejected/unknown outcome may also have changed the server's retry range.
        if (!signal.aborted) refreshRecords();
      }
    }, '本条任务已加入重试队列，请在对应记录查看进度');
  };
  const feedback = (section: AutomationPolicySection) => {
    if (feedbackTarget?.section !== section) return null;
    if (mutation.pending) return <p role="status">{feedbackTarget.retry ? '正在提交本条重试…' : '正在保存设置…'}</p>;
    if (mutation.error)
      return (
        <p role="alert" className="text-destructive">
          {mutation.error}
        </p>
      );
    if (mutation.success)
      return (
        <p role="status" className="text-muted-foreground">
          {mutation.success}
        </p>
      );
    return null;
  };
  const historyButton = (kind: ManagementRecordKind, label: string) => (
    <Button
      variant="link"
      size="sm"
      aria-expanded={history === kind}
      aria-controls={`${historyId}-${kind}`}
      onClick={() => setHistory((current) => (current === kind ? null : kind))}
    >
      {history === kind ? '收起记录' : label}
    </Button>
  );
  const historyPanel = (kind: ManagementRecordKind) =>
    history === kind && (
      <div id={`${historyId}-${kind}`}>
        <ManagementAutomationHistory
          key={kind}
          context={context}
          kind={kind}
          revision={historyRevision}
          canRetry={canRetry}
          retryDisabled={unavailable}
          onRetry={(job) => retry(job, kind)}
          onRefresh={refreshRecords}
        />
      </div>
    );
  return (
    <div className="space-y-4">
      <ReadState resource={policy} />
      {!p && lastPolicy && <p className="text-muted-foreground">以下设置为上次读取的值，刷新完成后才能修改。</p>}
      {displayedPolicy && (
        <ManagementAutomationPolicy
          policy={displayedPolicy}
          disabled={unavailable}
          save={save}
          historyButton={historyButton}
          historyPanel={historyPanel}
          feedback={feedback}
        />
      )}
      {history !== null && (
        <section aria-label="自动化状态快照" className="space-y-3 rounded-xl border border-border bg-muted p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-sm font-medium">自动化状态快照</h3>
            <Button variant="outline" size="sm" disabled={status.loading} onClick={status.refresh}>
              刷新状态
            </Button>
          </div>
          <ReadState resource={status} />
          {status.data && (
            <>
              <Fields
                fields={[
                  ['最近扫描', managementTime(status.data.lastScannedAtMs)],
                  [
                    '暂停原因',
                    status.data.pauseReason
                      ? managementReasons[status.data.pauseReason] ?? status.data.pauseReason
                      : '未记录暂停原因',
                  ],
                  ['覆盖运行总数', status.data.coverage.total],
                  ['待分析', status.data.coverage.pending],
                  ['失败', status.data.coverage.failed],
                  ['部分覆盖', status.data.coverage.partial],
                  ['未知', status.data.coverage.unknown],
                  ['近期任务数', status.data.jobs.length],
                  ['可重试任务数', status.data.retryableJobs?.length ?? '未记录'],
                ]}
              />
              <details>
                <summary className="cursor-pointer text-primary">近期任务与可重试任务详情</summary>
                <div className="mt-3 space-y-3">
                  <h4 className="font-medium">近期任务</h4>
                  {status.data.jobs.length ? (
                    <ul className="space-y-3">
                      {status.data.jobs.map((job) => (
                        <li key={job.id} className="space-y-2 rounded-lg border border-border p-3">
                          <ManagementJobRecord workflowId={workflowId} job={job} />
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p>暂无近期任务</p>
                  )}
                  <h4 className="font-medium">可重试任务</h4>
                  {status.data.retryableJobs === null ? (
                    <p>服务端未提供可重试任务范围</p>
                  ) : status.data.retryableJobs.length ? (
                    <ul className="space-y-3">
                      {status.data.retryableJobs.map((job) => (
                        <li key={job.id} className="space-y-2 rounded-lg border border-border p-3">
                          <ManagementJobRecord workflowId={workflowId} job={job} />
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p>暂无可重试任务</p>
                  )}
                </div>
              </details>
              {status.data.round && (
                <details>
                  <summary className="cursor-pointer text-primary">扫描轮次详情</summary>
                  <Fields
                    fields={[
                      ['轮次 ID', status.data.round.id],
                      ['条目总数', status.data.round.total],
                      ['批次数', status.data.round.batches],
                      ['完成批次', status.data.round.completedBatches],
                      ['范围开始', managementTime(status.data.round.fromMs)],
                      ['范围结束', managementTime(status.data.round.untilMs)],
                      ['证据截止', managementTime(status.data.round.evidenceCutoffMs)],
                      [
                        '延后原因',
                        Object.entries(status.data.round.deferred)
                          .map(([reason, count]) => `${managementReasons[reason] ?? reason}：${count}`)
                          .join('；') || '无',
                      ],
                    ]}
                  />
                </details>
              )}
            </>
          )}
        </section>
      )}
    </div>
  );
}

export function ManagementAutomation({ context }: { context: TaskEscortParityContext }) {
  // Also reset local inputs if this panel is mounted without the keyed ManagementPage.
  return (
    <AutomationContent
      key={JSON.stringify([context.scopeKey, context.workflowId, context.userId, context.ready])}
      context={context}
    />
  );
}
