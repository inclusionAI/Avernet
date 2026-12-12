/**
 * The blocks of 执行详情 that are not the page itself: the agent master list,
 * one agent's pane, and the right-hand progress column.
 *
 * Each is a self-contained view of the detail payload, which is why they live
 * together and away from the page's own layout.
 */
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { formatRunTimeOrDash } from '@/components/agentswarm/formatRunTime';
import { QuoteDisclosure } from '@/components/agentswarm/QuoteDisclosure';
import { isEmptyOutput } from '@/domain/agentswarm/output';
import { history } from '@umijs/max';
import {
  agentStatusLabel,
  agentStatusTone,
  type AgentDetailDTO,
  type RunDetailDTO,
} from '@/services/agentswarm/types';
import { ChevronRight } from 'lucide-react';
import { firstContentLine, outputAsText, payloadPreview } from '@/components/agentswarm/runLog';

/** The library page a catalog entry links to; the page owns its own route. */
const BASE = '/agent-compute';

/** One agent's line in the master list: status, role and attempt count. */
export function AgentListItem({
  agent,
  selected,
  onSelect,
}: {
  agent: AgentDetailDTO;
  selected: boolean;
  onSelect: () => void;
}) {
  // An agent's states are its own (`QUEUED`/`KILLED` do not exist for a run), so
  // reading them through the run map left QUEUED untranslated and untoned.
  const tone = agentStatusTone(agent.status);
  return (
    <Button
      type="button"
      variant="ghost"
      onClick={onSelect}
      aria-current={selected ? 'true' : undefined}
      className={[
        'h-auto w-full flex-col items-stretch gap-1 rounded-lg border px-3 py-2 text-left',
        selected ? 'border-primary bg-primary/5' : 'border-divider hover:bg-accent',
      ].join(' ')}
    >
      <span className="flex items-center gap-2">
        <span className="min-w-0 flex-1 truncate text-sm font-medium">{agent.name}</span>
        <Badge tone={tone}>{agentStatusLabel(agent.status)}</Badge>
      </span>
      {agent.role ? (
        <span className="truncate text-xs text-muted-foreground">{agent.role}</span>
      ) : null}
      <span className="flex items-center gap-2 text-xs text-muted-foreground">
        {/* The catalog entry is what was submitted; the agent is what ran. */}
        {agent.catalog_name ? <span className="truncate">来自 {agent.catalog_name}</span> : null}
        <span className="shrink-0">尝试 {agent.attempts} 次</span>
      </span>
      {/* A completed agent that produced nothing must not read as a clean
          success: that is what hid an empty stage behind an all-green list. */}
      {agent.status === 'COMPLETED' && isEmptyOutput(agent.output) ? (
        <span className="text-[11px] font-medium text-warning">结果为空，未满足要求</span>
      ) : null}
    </Button>
  );
}

/**
 * Spawned agents grouped by the round that dispatched them.
 *
 * A catalog entry can be dispatched once per round, so two rows can carry the
 * same name; the round is what tells them apart. Ordered by round, and stable
 * inside a round so a list does not reshuffle between polls.
 */
export function groupByRound(
  agents: readonly AgentDetailDTO[],
): Array<{ round: number; items: AgentDetailDTO[] }> {
  const byRound = new Map<number, AgentDetailDTO[]>();
  for (const agent of agents) {
    const round = agent.spawn_round ?? 0;
    const bucket = byRound.get(round);
    if (bucket) bucket.push(agent);
    else byRound.set(round, [agent]);
  }
  return [...byRound.entries()]
    .sort(([a], [b]) => a - b)
    .map(([round, items]) => ({ round, items }));
}

/** The middle pane for one agent: its stage output and attempt ledger. */
export function AgentDetailPane({ agent }: { agent: AgentDetailDTO }) {
  const attempts = agent.attempt_ledger ?? [];
  return (
    <div className="flex flex-col gap-4">
      <section className="flex flex-col gap-2">
        <h3 className="m-0 text-sm font-semibold">阶段产出</h3>
        {agent.error ? (
          <p className="m-0 rounded-lg bg-destructive/10 p-3 text-sm text-destructive">
            {agent.error}
          </p>
        ) : null}
        {agent.status === 'COMPLETED' && isEmptyOutput(agent.output) ? (
          <p
            role="alert"
            className="m-0 rounded-lg bg-warning/10 px-3 py-2 text-sm font-medium text-warning"
          >
            该 Agent 已判定完成，但产出为空：这次执行没有给出可用的结果，通常需要重新派发。
          </p>
        ) : null}
        {agent.objective ? (
          <QuoteDisclosure
            label="指令"
            value={agent.objective}
            preview={firstContentLine(agent.objective)}
            tone="muted"
          />
        ) : null}
        {agent.output === undefined || agent.output === null ? (
          <p className="m-0 text-sm text-muted-foreground">（该 Agent 还没有产出）</p>
        ) : (
          <QuoteDisclosure
            label="输出"
            value={outputAsText(agent.output)}
            preview={payloadPreview(agent.output)}
          />
        )}
      </section>

      <section className="flex flex-col gap-2">
        <h3 className="m-0 text-sm font-semibold">执行尝试</h3>
        {attempts.length ? (
          <ul className="m-0 flex list-none flex-col gap-1 p-0 text-xs">
            {attempts.map((attempt, index) => (
              <li
                key={`${attempt.executor_id}-${index}`}
                className="rounded-lg bg-muted/60 px-3 py-2"
              >
                #{attempt.slice_retry_index} · {attempt.executor_name || attempt.executor_id}
                {attempt.result_status ? ` · ${attempt.result_status}` : ''}
              </li>
            ))}
          </ul>
        ) : (
          <p className="m-0 text-xs text-muted-foreground">没有尝试记录。</p>
        )}
      </section>
    </div>
  );
}

/** Right column of 执行详情: progress plus the configuration that was submitted. */
export function ProgressColumn({ detail }: { detail: RunDetailDTO | null }) {
  const rounds = detail?.rounds ?? [];
  const guards = detail?.guards ?? [];
  return (
    <div className="flex flex-col gap-4">
      {/* Submitted first: it is what the reader is checking the progress
          against — "was this what I asked for?" before "how far did it get?". */}
      {/* 提交时的 Agent 配置。The catalog is captured at submit, so it says what
          was asked for — the spawned agents below say what ran. Keeping both is
          what makes a run auditable after the definition changes. */}
      <section className="flex flex-col gap-2" aria-label="提交时的 Agent 配置">
        <h3 className="m-0 text-sm font-semibold">
          Agent 配置{detail?.agent_catalog?.length ? `（${detail.agent_catalog.length}）` : ''}
        </h3>
        {detail?.agent_catalog?.length ? (
          <ul className="m-0 flex list-none flex-col gap-2 p-0">
            {detail.agent_catalog.map((spec) => {
              // Where each source can be opened, if anywhere:
              //   definition -> the Agent library, filtered to its own name
              //   Bot        -> its workshop detail page, view mode
              //   expert     -> the collaboration-square catalogue entry
              // An inline entry has no stored origin, so it stays plain text
              // rather than rendering a link that leads nowhere.
              //
              // For a definition, `name` is the definition's own name, not
              // `spec.name`: the latter is the run-local alias, and the library
              // would filter on a name it does not contain. The read-time
              // resolution supplies the real one; when it is absent (deleted
              // definition) the id alone still lands on the highlighted card, so
              // `name` is omitted rather than wrong.
              const storedName = spec.definition_name;
              const href = spec.definition_id
                ? `${BASE}/definitions?definition=${encodeURIComponent(spec.definition_id)}` +
                  (storedName ? `&name=${encodeURIComponent(storedName)}` : '')
                : spec.source_bot_id
                  ? `/bot-workshop/detail?type=view&id=${encodeURIComponent(spec.source_bot_id)}`
                  : spec.source_expert_id
                    ? `/collaboration-square/experts?expert_id=${encodeURIComponent(spec.source_expert_id)}`
                    : null;
              const stored = href;
              // Set when this entry came from somewhere other than the form, so
              // the badge can say which. The id is the honest label: a Bot's or
              // an expert's display name is not captured on the snapshot.
              const source = spec.definition_id
                ? spec.definition_id
                : spec.source_bot_id || spec.source_expert_id || null;
              // The label names what the operator recognises; the id stays in the tooltip
              // as the address. A Bot and a definition are named by a read-time
              // lookup, so the name can be absent (deleted source) — then the id
              // is the only honest label and the badge falls back to the source
              // word alone rather than printing a UUID.
              const sourceTitle = spec.source_bot_id
                ? `来源 Bot ${spec.source_bot_name ?? spec.source_bot_id}（${spec.source_bot_id}）`
                : spec.source_expert_id
                  ? `来源专家 ${spec.source_expert_name ?? spec.source_expert_id}`
                  : spec.definition_id
                    ? `来源 Agent 库 ${spec.definition_name ?? spec.definition_id}（${spec.definition_id}）`
                    : null;
              // What the badge itself shows. The source word stays: it answers "where did
              // this come from", which a bare name does not. The name follows it so
              // two entries from the same source stay distinguishable; when the
              // read resolved none (deleted source) the word stands alone rather
              // than printing a UUID into a narrow card.
              const sourceLabel = spec.source_bot_id
                ? (spec.source_bot_name ? `来源 Bot · ${spec.source_bot_name}` : '来源 Bot')
                : spec.source_expert_id
                  ? (spec.source_expert_name ? `来源专家 · ${spec.source_expert_name}` : '来源专家')
                  : stored
                    ? (spec.definition_name ? `来源 Agent 库 · ${spec.definition_name}` : '来源 Agent 库')
                    : '空白创建';
              // Every spawn of this entry, so the card can say how many ran and
              // how many of those came back empty — the two facts that explain a
              // re-dispatch.
              const spawns = (detail.agents ?? []).filter(
                (agent) => agent.catalog_name === spec.name,
              );
              const emptySpawns = spawns.filter(
                (agent) => agent.status === 'COMPLETED' && isEmptyOutput(agent.output),
              ).length;
              return (
              <li key={spec.name}>
                <div
                  role={stored ? 'link' : undefined}
                  tabIndex={stored ? 0 : undefined}
                  onClick={stored ? () => history.push(stored) : undefined}
                  onKeyDown={
                    stored
                      ? (event) => {
                          if (event.key === 'Enter' || event.key === ' ') {
                            event.preventDefault();
                            history.push(stored);
                          }
                        }
                      : undefined
                  }
                  aria-label={stored ? `打开来源 ${spec.name}` : undefined}
                  className={[
                    'flex flex-col gap-1 rounded-lg border border-divider bg-card px-3 py-2',
                    stored ? 'cursor-pointer hover:border-primary hover:bg-accent' : '',
                  ].join(' ')}
                >
                <span className="truncate text-xs font-medium text-foreground">{spec.name}</span>
                {spec.role ? (
                  <span className="truncate text-[11px] text-muted-foreground">{spec.role}</span>
                ) : null}
                <span className="flex flex-wrap items-center gap-1 pt-0.5">
                  {/* Kind is the execution kind, not the source: an expert
                      entry really is a bot-kind agent, so this badge and the
                      source badge beside it answer different questions. */}
                  <Badge tone="neutral">{spec.kind === 'bot' ? 'Bot' : spec.kind}</Badge>
                  <Badge tone={spec.model ? 'primary' : 'outline'}>
                    {spec.model || '跟随默认'}
                  </Badge>
                  {/* Three roster sources, and the old two-way ternary
                      collapsed the expert one into 空白创建 — a source it does
                      not come from. Ordered most-specific first: a definition
                      is openable, a Bot and an expert are named by their id. */}
                  <Badge
                    tone={source ? 'primary' : 'outline'}
                    title={sourceTitle ?? undefined}
                  >
                    {sourceLabel}
                  </Badge>
                  {stored ? <ChevronRight className="size-3 text-muted-foreground" aria-hidden /> : null}
                </span>
                {spawns.length ? (
                  <span className="text-[11px] text-muted-foreground">
                    已派发 {spawns.length} 次
                    {emptySpawns ? (
                      <span className="text-warning">，其中 {emptySpawns} 次结果为空</span>
                    ) : null}
                  </span>
                ) : null}
                </div>
              </li>
              );
            })}
          </ul>
        ) : (
          <p className="m-0 text-xs text-muted-foreground">这次运行没有记录 Agent 配置。</p>
        )}
      </section>

      <section className="flex flex-col gap-2">
        <h3 className="m-0 text-sm font-semibold">任务进展</h3>
        {rounds.length ? (
          <ol className="m-0 flex list-none flex-col gap-2 p-0">
            {rounds.map((round) => (
              <li key={round.round_id} className="rounded-lg bg-muted/60 px-3 py-2 text-xs">
                <span className="font-medium">第 {round.stage_index + 1} 轮</span>
                <span className="ml-2 text-muted-foreground">
                  {formatRunTimeOrDash(round.started_at)} 起 · {round.cohort_agent_ids.length} 个 Agent
                </span>
              </li>
            ))}
          </ol>
        ) : (
          <p className="m-0 text-xs text-muted-foreground">还没有编排记录。</p>
        )}
        {guards.length ? (
          <ul className="m-0 flex list-none flex-col gap-1 p-0 text-xs text-muted-foreground">
            {guards.map((guard) => (
              <li key={guard.event_id}>
                保护事件 {guard.kind} · {formatRunTimeOrDash(guard.created_at)}
              </li>
            ))}
          </ul>
        ) : null}
      </section>

    </div>
  );
}
