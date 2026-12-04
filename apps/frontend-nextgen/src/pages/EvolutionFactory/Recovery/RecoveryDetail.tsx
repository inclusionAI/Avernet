import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { isOwnerHandoff, recoveryListStatus, recoveryStatus, recoveryTime } from '@/domain/recovery/presentation';
import type { RecoveryRecordDetail } from '@/domain/recovery/records';
import { userContinuationEvent } from '@/domain/recovery/report';
import type { RecoveryTask } from '@/domain/recovery/types';
import { recoveryService } from '@/services/recovery/recoveryService';
import { ArrowLeft, RefreshCw } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { ErrorBox, Section } from '../shared';
import { OriginalSessionLink } from './RecoveryBot';
import { RecoveryDiagnosis, RecoveryOutcome } from './RecoveryDetailSections';
import { RecoveryHistory, RecoveryPlans } from './RecoveryHistory';
import { RecoveryOwnerAction, RecoveryPlanView } from './RecoveryPlan';

type RecoveryDetailProps = { onBack(): void } & (
  | { taskId: string; recordId?: never; spaceId?: never }
  | { taskId?: never; recordId: string; spaceId: string }
);

function StopRecovery({ busy, onConfirm, error }: { busy: boolean; onConfirm(): Promise<void>; error: string }) {
  return (
    <ConfirmDialog
      title="停止本次自愈？"
      description={error || '后续自愈处理将取消，已经完成的操作不会撤销。'}
      disabled={busy}
      confirmText="停止自愈"
      confirmVariant="destructive"
      onConfirm={onConfirm}
    >
      <Button type="button" variant="outline" size="sm">
        停止自愈
      </Button>
    </ConfirmDialog>
  );
}

export function RecoveryDetail({ taskId, recordId, spaceId, onBack }: RecoveryDetailProps) {
  const [task, setTask] = useState<RecoveryTask>();
  const [record, setRecord] = useState<RecoveryRecordDetail>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [actionError, setActionError] = useState('');
  const [busy, setBusy] = useState(false);
  const actionBusy = useRef(false);
  const [revision, setRevision] = useState(0);
  const live = useRef(false);
  const active = Boolean(task && ['running', 'waiting_owner', 'waiting_effect'].includes(task.status));
  const reload = () => setRevision((value) => value + 1);

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const nextRecord =
          recordId && spaceId ? await recoveryService.record(recordId, spaceId, controller.signal) : undefined;
        if (recordId && (!nextRecord || nextRecord.recordId !== recordId)) {
          setError('诊断记录详情响应不完整，请刷新重试。');
          return;
        }
        const id = nextRecord?.taskId || taskId;
        const value = id ? await recoveryService.detail(id, controller.signal) : undefined;
        if (controller.signal.aborted) return;
        if (id && (!value || value.taskId !== id || !Array.isArray(value.timeline) || !value.request?.target)) {
          setError('自愈任务详情响应不完整，请刷新重试。');
          return;
        }
        setTask(value);
        setRecord(nextRecord);
        setError('');
      } catch (failure) {
        if (controller.signal.aborted) return;
        if ([401, 403, 404].includes((failure as { status?: number }).status ?? 0)) {
          setTask(undefined);
          setRecord(undefined);
        }
        setError(failure instanceof Error ? failure.message : '未能读取诊断与自愈详情');
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void load();
    return () => controller.abort();
  }, [taskId, recordId, spaceId, revision]);

  useEffect(() => {
    if (!active || busy) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) setRevision((value) => value + 1);
    }, 20000);
    return () => window.clearInterval(timer);
  }, [active, busy]);

  async function mutate(operation: () => Promise<unknown>, rethrow = false) {
    if (actionBusy.current || !task?.canOperate || task.simulation) return;
    actionBusy.current = true;
    setBusy(true);
    setActionError('');
    try {
      await operation();
    } catch (failure) {
      if (live.current) setActionError(failure instanceof Error ? failure.message : '操作未成功，请刷新后确认。');
      if (rethrow) throw failure;
    } finally {
      actionBusy.current = false;
      if (live.current) {
        setBusy(false);
        reload();
      }
    }
  }

  const target =
    task?.request.target || (record && { bot_id: record.botId, entity_id: record.entityId, env: record.env });
  const sessionKey = task?.request.session_key || record?.sessionKey || '';
  const botName = task?.botName?.trim() || record?.botName?.trim();
  const state = task ? recoveryStatus(task) : record ? recoveryListStatus(record) : undefined;
  const created = task?.timeline.find((event) => event.kind === 'created');
  const latest = task?.timeline.reduce<RecoveryTask['timeline'][number] | undefined>(
    (current, event) => (!current || current.at_ms < event.at_ms ? event : current),
    undefined,
  );
  const yielded = task ? userContinuationEvent(task) : undefined;

  const handoff = task && !task.simulation && isOwnerHandoff(task);
  const ownerAction = task && (
    <RecoveryOwnerAction
      key={task.ownerRequest?.requestId}
      task={task}
      busy={busy}
      onConfirm={(requestId, feedback) => mutate(() => recoveryService.confirmOwner(task.taskId, requestId, feedback))}
    />
  );

  return (
    <div className="tc-recovery-detail mx-auto w-full max-w-[1040px] min-w-0" aria-label="诊断与自愈详情">
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className="mb-3 px-0"
        leftIcon={<ArrowLeft size={14} />}
        onClick={onBack}
      >
        返回记录列表
      </Button>
      <header className="mb-5 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="m-0 text-xl font-semibold">诊断与自愈详情</h2>
            {state && <Badge tone={state.tone}>{state.label}</Badge>}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {task?.canOperate && !task.simulation && active && (
            <StopRecovery
              busy={busy}
              error={actionError}
              onConfirm={() => mutate(() => recoveryService.terminate(task.taskId, '用户手动停止任务'), true)}
            />
          )}
          <Button
            type="button"
            size="sm"
            variant="outline"
            leftIcon={<RefreshCw size={14} />}
            disabled={loading || busy}
            onClick={reload}
          >
            刷新
          </Button>
        </div>
      </header>
      <ErrorBox message={error} retry={reload} />
      <ErrorBox message={actionError} retry={reload} />
      {loading && (
        <p role="status" className="text-sm text-muted-foreground">
          正在读取诊断与自愈详情…
        </p>
      )}
      {(task || record) && target && (
        <div className="space-y-7">
          <Section title="任务信息">
            <div className="space-y-3">
              <dl className="m-0 grid grid-cols-2 gap-3 lg:grid-cols-4">
                {[
                  ['Bot 名称', botName || '—'],
                  ['Bot ID', target.bot_id],
                  ['Owner ID', target.entity_id],
                ].map(([label, value]) => (
                  <div key={label} className="min-w-0">
                    <dt className="text-xs text-muted-foreground">{label}</dt>
                    <dd className="m-0 mt-1 break-all text-sm">{value}</dd>
                  </div>
                ))}
                <div className="min-w-0">
                  <dt className="text-xs text-muted-foreground">会话 Key</dt>
                  <dd className="m-0 mt-1 space-y-1">
                    <div className="break-all text-sm">{sessionKey || '—'}</div>
                    <OriginalSessionLink
                      botId={target.bot_id}
                      ownerId={target.entity_id}
                      sessionKey={sessionKey}
                      env={target.env}
                    />
                  </dd>
                </div>
              </dl>
              {task && (
                <dl className="m-0 grid grid-cols-2 gap-3 lg:grid-cols-4">
                  {[
                    ['创建时间', recoveryTime(created?.at_ms)],
                    ['最近更新', recoveryTime(yielded?.at_ms ?? latest?.at_ms)],
                  ].map(([label, value]) => (
                    <div key={label} className="min-w-0">
                      <dt className="text-xs text-muted-foreground">{label}</dt>
                      <dd className="m-0 mt-1 break-all text-sm">{value}</dd>
                    </div>
                  ))}
                </dl>
              )}
            </div>
          </Section>
          {task ? (
            <>
              <RecoveryHistory task={task}>
                <RecoveryDiagnosis task={task} />
                {!handoff && ownerAction}
              </RecoveryHistory>
              <RecoveryPlans
                task={task}
                renderPlan={(plan, historical) => (
                  <RecoveryPlanView
                    key={plan.digest}
                    task={task}
                    plan={plan}
                    historical={historical}
                    busy={busy}
                    onDecide={(approved, cooperationDone, feedback) =>
                      mutate(() =>
                        recoveryService.decide(task.taskId, {
                          plan_digest: plan.digest,
                          approved,
                          cooperation_done: cooperationDone,
                          feedback,
                        }),
                      )
                    }
                  />
                )}
              />
              {handoff && ownerAction}
              <RecoveryOutcome task={task} />
            </>
          ) : (
            <RecoveryDiagnosis record={record} />
          )}
        </div>
      )}
    </div>
  );
}
