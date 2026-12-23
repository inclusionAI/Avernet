import { PageHeader } from '@/components/Common/PageHeader';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Empty } from '@/components/ui/Empty';
import { Popconfirm } from '@/components/ui/Popconfirm';
import { Segmented } from '@/components/ui/Segmented';
import { notifyError, notifySuccess } from '@/components/ui/notify';
import { formatRunTimeOrDash } from '@/components/agentswarm/formatRunTime';
import { RunLog } from '@/components/agentswarm/runLogView';
import {
  AgentDetailPane,
  AgentListItem,
  ProgressColumn,
  groupByRound,
} from '@/components/agentswarm/runDetailPanes';
import { ValueBlock } from '@/components/agentswarm/ValueBlock';
import { useRunDetail } from '@/hooks/useRunDetail';
import { useRunPolling } from '@/hooks/useRunPolling';
import { AgentswarmRequestError } from '@/services/agentswarm/http';
import { cancelRun } from '@/services/agentswarm/service';
import { resolveAgentswarmTenant } from '@/services/agentswarm/tenant';
import {
  isTerminalStatus,
  runStatusLabel,
  runStatusTone,
  type RunSummaryDTO,
} from '@/services/agentswarm/types';
import { useExternalAuthStore } from '@/stores/externalAuthStore';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { history, useParams } from '@umijs/max';
import { RotateCw } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';

const BASE = '/agent-compute';

type Tab = 'execution' | 'log';

/**
 * Agent Compute 运行详情（PRD v1.7 §7）。
 *
 * 顶部状态条（状态/目标/执行数/完成数/起止时间）→ 执行详情 / 运行记录 两个 Tab。
 * 执行详情：最终结果优先展示，左侧 Agent 列表切换查看状态/职责/尝试/阶段产出，
 * 右侧常驻提交时的 Agent 配置与任务进展。
 *
 * 这是一个整页布局，不再复用对话里的 440px 副屏——副屏的宽度、拖拽把手与
 * 「收起」语义都属于会话场景，塞进页面只会挤成一列。
 */
export default function AgentComputeRunPage() {
  const { runId = '' } = useParams<{ runId: string }>();
  const tenant = useMemo(() => resolveAgentswarmTenant(), []);

  // Identity is read synchronously from the stores, so a direct visit must
  // subscribe to them or the first render's empty snapshot sticks.
  useExternalAuthStore((state) => state.user);
  useWorkspaceStore((state) => state.identities);
  // (The subscriptions above are what matter here; this page reads its data
  // from the run API, not from the identity.)

  // The detail response carries the summary fields, so it seeds the header —
  // including on a cold visit where the list never ran.
  const [summary, setSummary] = useState<RunSummaryDTO | null>(null);

  // A run that is still moving is polled every few seconds so the status bar and
  // counts stay live; the hook stops itself once the run is terminal, so a
  // finished run costs nothing.
  const polling = useRunPolling({ tenant, runId, enabled: Boolean(runId) });
  useEffect(() => {
    if (polling.run) setSummary(polling.run);
  }, [polling.run]);

  const terminal = summary ? isTerminalStatus(summary.status) : false;
  const detail = useRunDetail({ tenant, runId, opened: Boolean(runId), terminal });

  // The detail response also carries the summary fields, so it seeds the header
  // on a cold visit before the first poll lands.
  useEffect(() => {
    if (detail.detail) setSummary(detail.detail);
  }, [detail.detail]);

  const [tab, setTab] = useState<Tab>('execution');
  const [selectedAgentId, setSelectedAgentId] = useState<string | null>(null);

  // Switching tabs re-reads the detail: each tab shows a different projection of
  // the same growing payload (agents/results vs rounds/attempts/guards), and a
  // user who moves tabs is asking to see the current state, not the snapshot
  // taken when the page opened. The first tab needs no read — the hook's own
  // open trigger already fetched it.
  const switchedTabs = useRef(false);
  useEffect(() => {
    if (!switchedTabs.current) {
      switchedTabs.current = true;
      return;
    }
    detail.reload();
    // reload is stable (useCallback with no deps); depending on `tab` alone keeps
    // this to one read per switch.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab]);

  const agents = detail.detail?.agents ?? [];
  const groups = groupByRound(agents);
  const selectedAgent =
    agents.find((agent) => agent.agent_id === selectedAgentId) ?? agents[0] ?? null;

  const counts = useMemo(() => {
    const total = agents.length;
    const done = agents.filter((agent) => agent.status === 'COMPLETED').length;
    const running = agents.filter((agent) => agent.status === 'RUNNING').length;
    return { total, done, running };
  }, [agents]);

  const status = summary?.status;
  // Built from rounds + attempts + guards, ordered by round then time; see
  // components/agentswarm/runLog.
  const runFinished = isTerminalStatus(status ?? '');
  const goal = detail.detail?.goal ?? summary?.goal_excerpt ?? '';

  const [cancelling, setCancelling] = useState(false);

  // The gateway cancels cooperatively: the call returns the run's CURRENT
  // status, which may still be RUNNING. So the button reports the request as
  // accepted rather than as done, and both reads are refreshed — the poller
  // flips the page to 「已取消」 once the run actually stops.
  const handleCancel = async () => {
    if (!tenant) return;
    setCancelling(true);
    try {
      const result = await cancelRun(tenant, runId);
      notifySuccess(`取消请求已受理，网关状态：${result.status}`);
      polling.refresh();
      detail.reload();
    } catch (reason) {
      if (reason instanceof AgentswarmRequestError && reason.kind === 'not_found') {
        notifyError('该运行已不存在，可能已被清理');
      } else {
        notifyError(reason instanceof Error ? reason.message : '取消请求失败');
      }
    } finally {
      setCancelling(false);
    }
  };

  return (
    <div className="flex h-full flex-col bg-background">
      <div className="shrink-0 px-5 pt-6">
        <PageHeader
          title="运行详情"
          onBack={() => history.push(BASE)}
          actions={
            <>
              <Button variant="outline" size="sm" onClick={detail.reload} disabled={detail.phase === 'loading'}>
                <RotateCw className="mr-1 size-3.5" aria-hidden />
                刷新
              </Button>
              {/* Only a moving run can be stopped: a terminal one has nothing
                  left to cancel, and showing the action would offer a button
                  that is guaranteed to fail. */}
              {status && !runFinished ? (
                <Popconfirm
                  title="取消这次运行？"
                  description="已完成的 Agent 结果会保留；等待中和执行中的 Agent 会被终止，取消后无法恢复。"
                  confirmText="确认取消"
                  onConfirm={handleCancel}
                >
                  <Button variant="outline" size="sm" disabled={cancelling}>
                    {cancelling ? '正在取消…' : '取消运行'}
                  </Button>
                </Popconfirm>
              ) : null}
            </>
          }
        />

        {/* 状态条：状态、目标、执行/完成数、起止时间——一屏内交代这次运行的全部要点。 */}
        <section
          aria-label="运行状态"
          className="mt-4 flex min-w-0 flex-col gap-2 rounded-xl border border-divider bg-card p-4"
        >
          <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2 text-sm">
            <Badge tone={runStatusTone(status)}>
              {status ? runStatusLabel(status) : '读取中'}
            </Badge>
            <span className="text-muted-foreground">
              {`执行 ${counts.total} · 完成 ${counts.done} · 进行中 ${counts.running}`}
            </span>
            <span className="text-muted-foreground">
              开始 {formatRunTimeOrDash(summary?.started_at)}
            </span>
            <span className="text-muted-foreground">结束 {formatRunTimeOrDash(summary?.ended_at)}</span>
            <span className="font-mono text-xs text-muted-foreground">{runId}</span>
          </div>
          {goal ? (
            // `wrap-anywhere` is what actually splits an unbroken run (a URL or
            // base64 token); `break-words` alone leaves it as one wide line and
            // the status card grows past the viewport.
            <p className="m-0 max-h-24 min-w-0 overflow-auto whitespace-pre-wrap break-words wrap-anywhere text-sm">
              {goal}
            </p>
          ) : null}
        </section>

        <div className="mt-4">
          <Segmented
            aria-label="运行详情分区"
            value={tab}
            onChange={(next) => setTab(next as Tab)}
            options={[
              { label: '执行详情', value: 'execution' },
              { label: '运行记录', value: 'log' },
            ]}
          />
        </div>
      </div>

      <main className="app-scrollbar mt-4 min-h-0 flex-1 overflow-y-auto px-5 pb-6">
        {detail.error ? (
          <p role="alert" className="m-0 text-sm text-destructive">
            {detail.error}
          </p>
        ) : !detail.detail && detail.phase === 'loading' ? (
          <p role="status" className="m-0 text-sm text-muted-foreground">
            正在读取运行详情…
          </p>
        ) : !detail.detail ? (
          <Empty title="没有找到这次运行" description="它可能已被清理，或不属于当前用户。" />
        ) : tab === 'execution' ? (
          <div className="flex flex-col gap-5">
            {/* 最终结果优先：它是大多数人次打开详情想先看到的东西。 */}
            <section className="flex flex-col gap-2">
              <h3 className="m-0 text-sm font-semibold">最终结果</h3>
              {/* The block is its own frame; the old card added a border and p-4
                  around it, which read as a wide empty gutter. */}
              <ValueBlock
                value={detail.detail.final_answer}
                label="结果"
                empty="（还没有最终结果）"
              />
            </section>

            {/* 主从布局：左选 Agent，右看它的产出；xl 以下折成单列。 */}
            <div className="grid grid-cols-1 gap-5 xl:grid-cols-[300px_minmax(0,1fr)_320px]">
              <section className="flex flex-col gap-2" aria-label="执行 Agent 列表">
                <h3 className="m-0 text-sm font-semibold">执行 Agent</h3>
                {agents.length ? (
                  <div className="flex flex-col gap-3">
                    {/* Grouped by round: one entry can be dispatched again in a
                        later round, and two rows with the same catalog name read
                        as a duplicate until the round says otherwise. */}
                    {groups.map(({ round, items }) => (
                      <div key={round} className="flex flex-col gap-2">
                        {/* The label only earns its space when there is more than
                            one round to tell apart. */}
                        {groups.length > 1 ? (
                          <h4 className="m-0 text-[11px] font-medium text-muted-foreground">
                            第 {round + 1} 轮
                          </h4>
                        ) : null}
                        {items.map((agent) => (
                          <AgentListItem
                            key={agent.agent_id}
                            agent={agent}
                            selected={agent.agent_id === selectedAgent?.agent_id}
                            onSelect={() => setSelectedAgentId(agent.agent_id)}
                          />
                        ))}
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="m-0 text-xs text-muted-foreground">这次运行还没有分配 Agent。</p>
                )}
              </section>

              <section aria-label="Agent 详情">
                {selectedAgent ? (
                  <AgentDetailPane agent={selectedAgent} />
                ) : (
                  <p className="m-0 text-xs text-muted-foreground">选择一个 Agent 查看其产出。</p>
                )}
              </section>

              <ProgressColumn detail={detail.detail} />
            </div>
          </div>
        ) : (
          <section className="flex flex-col gap-4" aria-label="运行记录">
            <h3 className="m-0 text-sm font-semibold">运行记录</h3>
            {<RunLog detail={detail.detail} runFinished={runFinished} />}
          </section>
        )}
      </main>
    </div>
  );
}