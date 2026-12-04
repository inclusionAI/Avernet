/** Selected Run evidence and immutable candidate reports. */
import { RevisionDiff } from '@/components/rsi/GenomeDiff';
import { RsiEventTimeline } from '@/components/rsi/RsiEventTimeline';
import { RsiCandidateCard } from '@/components/rsi/RsiReview';
import { RsiStrategyOutputPanel } from '@/components/rsi/RsiStrategyOutput';
import { Button } from '@/components/ui/Button';
import { cancelRsiRun, isRsiTerminal, type RsiCandidate, type RsiEvidence, type RsiRun } from '@/services/rsi/service';
import { rsiScopeKey } from '@/stores/rsiPanelStore';
import type { RsiScope } from '@/types/rsi';

const pretty = (value: unknown) => JSON.stringify(value, null, 2);
function progressFor(events: RsiEvidence['events'], candidateId: string) {
  for (let i = events.length - 1; i >= 0; i--) {
    const { kind, authority, details } = events[i];
    if (kind !== 'verdict.progress' || authority !== 'platform' || !details || typeof details !== 'object') continue;
    if ('candidate_id' in details && details.candidate_id === candidateId && 'completed' in details &&
      typeof details.completed === 'number' && 'total' in details && typeof details.total === 'number') {
      return `${details.completed}/${details.total}`;
    }
  }
  return undefined;
}
export function RsiRunDetails({
  scope,
  selected,
  evidence,
  candidates,
  act,
  busy,
}: {
  scope: RsiScope;
  selected: RsiRun;
  evidence: RsiEvidence | null;
  candidates: RsiCandidate[] | null;
  act: (action: () => Promise<void>) => Promise<void>;
  busy: boolean;
}) {
  return (
    <>
      <p className="break-all text-xs text-muted-foreground">
        parent：{selected.parent_revision}
        <br />
        结束原因：{selected.end_reason ?? '—'}
      </p>
      {selected.scores && <p className="text-sm">父版本评分：{selected.scores.parent ?? '待评测'}；候选评分：{selected.scores.candidate ?? '待评测'}。只生成候选，不修改 active。</p>}
      {selected.summary ? (
        <details>
          <summary className="cursor-pointer text-xs text-muted-foreground">{selected.evaluator ? '评测判定' : '策略执行摘要'}</summary>
          <pre className="overflow-auto whitespace-pre-wrap break-words rounded bg-muted p-2 text-xs">
            {pretty(selected.summary)}
          </pre>
        </details>
      ) : null}
      {!selected.evaluator && (
        <RsiStrategyOutputPanel key={`${rsiScopeKey(scope)}:${selected.id}`} scope={scope} run={selected} />
      )}
      {!isRsiTerminal(selected.status) ? (
        <Button
          variant="outline"
          disabled={busy}
          onClick={() =>
            void act(async () => {
              await cancelRsiRun(scope, selected.id);
            })
          }
        >
          取消运行
        </Button>
      ) : null}
      <h4 className="text-sm font-medium">执行证据（最多 500 条，保留 authority 来源）</h4>
      {evidence ? <RsiEventTimeline events={evidence.events} /> : <p className="text-xs text-muted-foreground">执行证据尚未读取成功。</p>}
      <details>
        <summary className="cursor-pointer text-xs text-muted-foreground">Job / Worker / Lease</summary>
        <pre className="max-h-80 overflow-auto rounded bg-muted p-2 text-xs">{pretty(evidence?.jobs ?? [])}</pre>
      </details>
      <h4 className="text-sm font-medium">候选版本（pending 不等于通过）</h4>
      {candidates === null ? (
        <p className="text-xs text-muted-foreground">候选尚未读取成功。</p>
      ) : candidates.length ? (
        candidates.map((candidate) => selected.evaluator ? (
          <section key={candidate.candidate_id} aria-label="离线候选与父版本差异">
            <p className="break-all text-sm">候选 {candidate.revision} · {candidate.verdict ?? '待评测'}</p>
            <RevisionDiff scope={scope} revision={candidate.revision} against={selected.parent_revision} />
          </section>
        ) : (
          <RsiCandidateCard key={`${rsiScopeKey(scope)}:${selected.id}:${candidate.candidate_id}`} scope={scope} progress={progressFor(evidence?.events ?? [], candidate.candidate_id)} candidate={candidate} act={act} busy={busy} />
        ))
      ) : (
        <p className="text-xs text-muted-foreground">该运行暂无候选。</p>
      )}
    </>
  );
}
