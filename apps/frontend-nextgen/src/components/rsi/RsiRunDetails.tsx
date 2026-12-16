/** Selected Run evidence and immutable candidate reports. */
import { RsiCandidateReview } from '@/components/rsi/RsiCandidateReview';
import { RevisionDiff } from '@/components/rsi/GenomeDiff';
import { RsiEventTimeline } from '@/components/rsi/RsiEventTimeline';
import { RsiStrategyOutputPanel } from '@/components/rsi/RsiStrategyOutputPanel';
import { Button } from '@/components/ui/Button';
import {
  cancelRsiRun,
  getRsiStrategyOutput,
  isRsiTerminal,
  type RsiCandidate,
  type RsiEvidence,
  type RsiRun,
  type RsiStrategyOutput,
} from '@/services/rsi/service';
import type { RsiScope } from '@/types/rsi';
import { useEffect, useState } from 'react';

const pretty = (value: unknown) => JSON.stringify(value, null, 2);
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
  const [strategyOutput, setStrategyOutput] = useState<RsiStrategyOutput | null>(null);
  useEffect(() => {
    let active = true;
    void getRsiStrategyOutput(scope, selected.id).then((out) => {
      if (active) setStrategyOutput(out);
    });
    return () => {
      active = false;
    };
  }, [scope, selected.id, selected.status]);

  return (
    <>
      <p className="break-all text-xs text-muted-foreground">
        parent：{selected.parent_revision}
        <br />
        结束原因：{selected.end_reason ?? '—'}
      </p>
      {selected.scores && <p className="text-sm">父版本评分：{selected.scores.parent ?? '待评测'}；候选评分：{selected.scores.candidate ?? '待评测'}。评测只生成候选，不修改 active。</p>}
      <RsiStrategyOutputPanel output={strategyOutput} />
      {selected.summary ? (
        <details open={selected.strategy.startsWith('clawevolve/bot-evolution@')}>
          <summary className="cursor-pointer text-xs text-muted-foreground">{selected.strategy.startsWith('clawevolve/bot-evolution@') ? 'ClawEvolve 原生任务' : '评测判定'}</summary>
          <pre className="overflow-auto whitespace-pre-wrap break-words rounded bg-muted p-2 text-xs">
            {pretty(selected.summary)}
          </pre>
        </details>
      ) : null}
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
        candidates.map((candidate) => (
          <section key={`${selected.id}:${candidate.candidate_id}`} aria-label="离线候选与父版本差异">
            <p className="break-all text-sm">候选 {candidate.revision} · {candidate.verdict ?? '待评测'}</p>
            <RevisionDiff scope={scope} revision={candidate.revision} against={selected.parent_revision}>
              {(ready) => selected.status === 'completed' && (
                <RsiCandidateReview scope={scope} run={selected} candidate={candidate} ready={ready} busy={busy} act={act} />
              )}
            </RevisionDiff>
          </section>
        ))
      ) : (
        <p className="text-xs text-muted-foreground">该运行暂无候选。</p>
      )}
    </>
  );
}
