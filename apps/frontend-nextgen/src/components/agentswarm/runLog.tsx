/**
 * The run log: assembled, ordered and rendered.
 *
 * Kept out of the page for the same reason the page is a page and not a drawer:
 * this file is about one subject — turning the run's three time-stamped sources
 * into a readable sequence — and mixing it with layout made both harder to
 * follow. The page imports `RunLog` and hands it a detail.
 */
import { formatRunTimeOrDash } from '@/components/agentswarm/formatRunTime';
import type { RunDetailDTO } from '@/services/agentswarm/types';

/**
 * One line of the run log.
 *
 * The gateway exposes no event stream, so the log is assembled from the three
 * time-stamped sources it does give: stage boundaries (rounds), safety trips
 * (guards) and per-agent attempts. Merging them by time is the honest
 * approximation of "what happened, in order" — anything finer does not exist
 * to show.
 */
export interface RunLogEvent {
  key: string;
  at: number | null;
  kind: 'round' | 'guard' | 'attempt';
  label: string;
  detail?: string;
  /** The round this event belongs to, or null for run-level events (guards). */
  round: number | null;
  /**
   * What the agent produced, for an attempt. A log that said only
   * "COMPLETED" could not explain its own run: the empty result that forced a
   * second dispatch looked identical to the one that worked.
   */
  output?: unknown;
  /** The instruction the agent was dispatched with, when the log has one. */
  objective?: string | null;
  /**
   * The agent an attempt belongs to, used to order siblings that share a
   * millisecond. A round's row is written just after its first attempts, and
   * those share timestamps, so time alone cannot order them.
   */
  agentName?: string;
}

/** An agent's output as the text to show: prose stays prose. */
export function outputAsText(value: unknown): string {
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

/**
 * An agent's output as one line of compact JSON.
 *
 * Only structured payloads are compacted: a string is prose and stays exactly as
 * written. Pretty-printing an object and then taking its first line yielded the
 * literal `{`, which is why a folded row read as "输出 {" — the preview has to be
 * a compact rendering, not the first line of a layout.
 */
export function outputAsCompact(value: unknown): string {
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

/**
 * The first line of a payload that carries content, as the collapsed preview.
 *
 * Taking line 0 blindly showed an empty preview for any payload that opened with
 * a blank line — the row then looked broken rather than hidden. A payload with no
 * content at all yields `undefined`, so the caller renders the label alone.
 */
export function firstContentLine(text: string | null | undefined): string | undefined {
  if (!text) return undefined;
  for (const line of text.split('\n')) {
    const trimmed = line.trim();
    if (trimmed) return trimmed;
  }
  return undefined;
}

/** How much of a compact preview is kept before it is cut. */
export const PREVIEW_MAX_CHARS = 200;

/**
 * The collapsed preview for any payload.
 *
 * Structured payloads are compacted first, so the preview starts at the first
 * key rather than at `{`. The result is then bounded: a folded row is a glance,
 * and an unbounded preview on a large object is the wall of text the fold exists
 * to avoid. Cut text ends in an ellipsis so it never reads as a complete value.
 */
export function payloadPreview(value: unknown): string | undefined {
  const line = firstContentLine(outputAsCompact(value));
  if (!line) return undefined;
  if (line.length <= PREVIEW_MAX_CHARS) return line;
  return `${line.slice(0, PREVIEW_MAX_CHARS).trimEnd()}…`;
}

/** The prose an output carries, if it carries any. */
export function outputPreview(value: unknown): string | undefined {
  return payloadPreview(value);
}

export function buildRunLog(detail: RunDetailDTO, runFinished: boolean): RunLogEvent[] {
  const events: RunLogEvent[] = [];

  for (const round of detail.rounds ?? []) {
    events.push({
      key: `round-${round.round_id}`,
      at: round.started_at ?? null,
      kind: 'round',
      round: round.stage_index,
      label: `第 ${round.stage_index + 1} 轮编排开始`,
      detail: [
        `${round.cohort_agent_ids.length} 个 Agent`,
        round.ended_at
          ? `结束 ${formatRunTimeOrDash(round.ended_at)}`
          : runFinished
            ? ''
            : '进行中',
      ]
        .filter(Boolean)
        .join(' · '),
    });
  }

  for (const agent of detail.agents ?? []) {
    for (const [index, attempt] of (agent.attempt_ledger ?? []).entries()) {
      events.push({
        key: `attempt-${agent.agent_id}-${index}`,
        at: attempt.started_at ?? null,
        kind: 'attempt',
        round: agent.spawn_round ?? 0,
        label: `${agent.name} 第 ${attempt.slice_retry_index} 次尝试`,
        detail: [attempt.executor_name || attempt.executor_id, attempt.result_status]
          .filter(Boolean)
          .join(' · '),
        // One agent can be dispatched more than once; a later dispatch is a
        // different agent and has its own output.
        output: agent.output,
        objective: agent.objective,
        agentName: agent.name,
      });
    }
  }

  for (const guard of detail.guards ?? []) {
    events.push({
      key: `guard-${guard.event_id}`,
      at: guard.created_at ?? null,
      kind: 'guard',
      round: null,
      label: `运行保护触发：${guard.kind}`,
      detail: '',
    });
  }

  // Ordered by round, then time, then agent name, then key.
  //
  // Timestamps alone cannot order this log: a round's row and its first
  // attempts are written within a few milliseconds of each other, in an order
  // decided by transaction timing — observed as round …903859 with attempts at
  // …903855/…903857/…903862. Sorting by round makes that read as the sequence
  // it was.
  //
  // Every comparison below ends in a total order (`key` is unique per event), so
  // the result is identical on every render. That matters because the log is
  // rebuilt from a polled payload: a comparator that returns 0 for two distinct
  // events lets their order follow the input, and the list visibly reshuffles
  // between refreshes.
  const kindRank: Record<RunLogEvent['kind'], number> = {
    round: 0,
    attempt: 1,
    guard: 2,
  };
  return events.sort((a, b) => {
    const roundA = a.round ?? Number.MAX_SAFE_INTEGER;
    const roundB = b.round ?? Number.MAX_SAFE_INTEGER;
    if (roundA !== roundB) return roundA - roundB;
    // A round opens the work it contains, whatever the millisecond says.
    if (a.kind === 'round' && b.kind !== 'round') return -1;
    if (b.kind === 'round' && a.kind !== 'round') return 1;
    if (a.at !== b.at) {
      // Events with no timestamp sink to the bottom of their round rather than
      // pretending to be epoch zero.
      if (a.at === null) return 1;
      if (b.at === null) return -1;
      return a.at - b.at;
    }
    const byAgent = (a.agentName ?? '').localeCompare(b.agentName ?? '');
    if (byAgent !== 0) return byAgent;
    if (a.kind !== b.kind) return kindRank[a.kind] - kindRank[b.kind];
    return a.key.localeCompare(b.key);
  });
}

export interface RunLogGroup {
  key: string;
  /** Present for a collapsible round; null for a loose trailing event. */
  round: RunLogEvent | null;
  items: RunLogEvent[];
  loose: RunLogEvent[];
}

export function groupRunLog(events: readonly RunLogEvent[]): RunLogGroup[] {
  const groups: RunLogGroup[] = [];
  let byRound: Map<number, RunLogGroup> | null = null;
  for (const event of events) {
    if (event.kind === 'round' && event.round !== null) {
      const group: RunLogGroup = { key: event.key, round: event, items: [], loose: [] };
      groups.push(group);
      byRound ??= new Map();
      byRound.set(event.round, group);
      continue;
    }
    const owner = event.round !== null ? byRound?.get(event.round) : undefined;
    if (owner) owner.items.push(event);
    else groups.push({ key: event.key, round: null, items: [], loose: [event] });
  }
  return groups;
}
