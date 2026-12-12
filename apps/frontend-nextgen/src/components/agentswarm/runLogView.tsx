/**
 * Rendering for the run log: round headers, entry rows and the list that holds
 * them. Split from the assembly logic so each file has one subject.
 */
import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { formatRunTimeOrDash } from '@/components/agentswarm/formatRunTime';
import { QuoteDisclosure } from '@/components/agentswarm/QuoteDisclosure';
import { TruncatedText } from '@/components/agentswarm/TruncatedText';
import { isEmptyOutput } from '@/domain/agentswarm/output';
import type { RunDetailDTO } from '@/services/agentswarm/types';
import {
  buildRunLog,
  firstContentLine,
  groupRunLog,
  outputAsText,
  payloadPreview,
  type RunLogEvent,
} from './runLog';

export function RoundDisclosure({
  round,
  count,
  defaultOpen,
  children,
}: {
  round: RunLogEvent;
  count: number;
  defaultOpen?: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(Boolean(defaultOpen));
  return (
    <>
      <Button
        type="button"
        variant="ghost"
        aria-expanded={open}
        onClick={() => setOpen((current) => !current)}
        className="h-auto w-full flex-wrap items-baseline justify-start gap-x-3 gap-y-1 rounded-xl px-4 py-3 text-left hover:bg-muted/60"
      >
        {open ? (
          <ChevronDown className="size-3.5 shrink-0 self-center text-muted-foreground" aria-hidden />
        ) : (
          <ChevronRight className="size-3.5 shrink-0 self-center text-muted-foreground" aria-hidden />
        )}
        <span className="shrink-0 font-mono text-xs tabular-nums text-muted-foreground">
          {formatRunTimeOrDash(round.at)}
        </span>
        <span className="min-w-0 flex-1 text-sm font-semibold text-foreground">{round.label}</span>
        <span className="shrink-0 text-xs text-muted-foreground">
          {round.detail ? `${round.detail} · ` : ''}
          {count} 条记录
        </span>
      </Button>
      {open && count ? (
        <ol className="m-0 flex list-none flex-col gap-2 px-3 pb-3 p-0">{children}</ol>
      ) : null}
    </>
  );
}

/**
 * One log event's body: time, label, verdict and the collapsible payloads.
 *
 * Shared by a round's attempts and by loose events, so a guard and an attempt
 * cannot drift into two different-looking rows.
 */
function RunLogEntry({ event }: { event: RunLogEvent }) {
  return (
    <>
      {/* Timestamp and verdict form one fixed row; the label never wraps away
          from them. Letting the whole line wrap put the verdict on its own row
          and pushed the agent name down, so rows stopped lining up. */}
      <div className="flex items-baseline gap-x-3 gap-y-1">
        <span className="shrink-0 font-mono text-xs tabular-nums text-muted-foreground">
          {formatRunTimeOrDash(event.at)}
        </span>
        {/* The name takes the slack, pushing its verdict and executor line to
            the right edge so those columns line up down the list. */}
        <TruncatedText text={event.label} className="min-w-0 flex-1 truncate text-sm" />
        {/* The verdict sits between the agent and its executor line, so a row
            with an empty result reads "brave_writer 结果为空 · COMPLETED". */}
        {event.output !== undefined && isEmptyOutput(event.output) ? (
          <span className="shrink-0 rounded-full bg-warning/15 px-2 py-0.5 text-[11px] font-medium text-warning">
            结果为空
          </span>
        ) : null}
        {event.detail ? (
          <span className="min-w-0 truncate text-xs text-muted-foreground">{event.detail}</span>
        ) : null}
      </div>
      {event.objective || (event.output !== undefined && event.output !== null) ? (
        <div className="mt-2 flex flex-col gap-1.5">
          {event.objective ? (
            <QuoteDisclosure
              label="指令"
              value={event.objective}
              preview={firstContentLine(event.objective)}
              tone="muted"
            />
          ) : null}
          {event.output !== undefined && event.output !== null ? (
            <QuoteDisclosure
              label="输出"
              value={outputAsText(event.output)}
              preview={payloadPreview(event.output)}
            />
          ) : null}
        </div>
      ) : null}
    </>
  );
}

/**
 * The log as collapsible rounds.
 *
 * Rounds are the log's own structure, so they are its headers: collapsing one
 * leaves the sequence of rounds visible and hides the dispatch detail inside,
 * which is what a reader scanning a long run wants. Events belonging to no
 * round (guards) stay loose at the end, always visible — they are the run's
 * outcome, not one round's work.
 */
/**
 * The log as the page shows it: rounds as collapsible groups, loose events at
 * the end.
 */
export function RunLog({ detail, runFinished }: { detail: RunDetailDTO; runFinished: boolean }) {
  const runLog = buildRunLog(detail, runFinished);
  if (!runLog.length) {
    return <p className="m-0 text-sm text-muted-foreground">还没有运行记录。</p>;
  }
  return (
    <ol className="m-0 flex list-none flex-col gap-3 p-0">
      {groupRunLog(runLog).map((group) =>
        group.round ? (
          <li key={group.key} className="rounded-xl border border-border bg-muted/40">
            <RoundDisclosure round={group.round} count={group.items.length} defaultOpen>
              {group.items.map((event) => (
                <li key={event.key} className="rounded-lg border border-divider bg-card px-4 py-3">
                  <RunLogEntry event={event} />
                </li>
              ))}
            </RoundDisclosure>
          </li>
        ) : (
          group.loose.map((event) => (
            <li
              key={event.key}
              className="rounded-xl border border-warning/40 bg-warning/5 px-4 py-3"
            >
              <RunLogEntry event={event} />
            </li>
          ))
        ),
      )}
    </ol>
  );
}
