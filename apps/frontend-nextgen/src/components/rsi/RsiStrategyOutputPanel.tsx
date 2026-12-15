/** Structured viewer for mount_v1 strategy-output (analysis report, RepoPatch diffs, conservative gate verdict). */
import type { RsiStrategyOutput } from '@/services/rsi/service';

function verdictBadgeClass(verdict: string): string {
  const upper = verdict.toUpperCase();
  if (upper === 'PASS') return 'bg-success/10 text-success';
  if (upper === 'FAIL' || upper === 'BLOCKED') return 'bg-destructive/10 text-destructive';
  return 'bg-muted text-muted-foreground';
}

export function RsiStrategyOutputPanel({ output }: { output: RsiStrategyOutput | null }) {
  if (!output) return null;
  const hasContent = Boolean(
    output.summary ||
      output.report_markdown ||
      (output.repo_patches && output.repo_patches.length > 0) ||
      output.gate,
  );
  if (!hasContent) return null;

  return (
    <section
      aria-label="策略产物与保守门禁详情"
      className="space-y-3 rounded-md border border-input bg-card p-3"
    >
      <div className="flex items-center justify-between gap-2">
        <h4 className="text-sm font-medium">策略分析与产物（mount_v1）</h4>
        {output.gate ? (
          <span
            className={`rounded px-2 py-0.5 text-xs font-medium ${verdictBadgeClass(output.gate.verdict)}`}
          >
            门禁：{output.gate.verdict}
            {output.gate.used_stage2 ? '（双阶段复核）' : ''}
          </span>
        ) : null}
      </div>

      {output.summary?.summary ? (
        <p className="text-xs text-muted-foreground">{output.summary.summary}</p>
      ) : null}

      {output.gate?.reasons?.length ? (
        <ul className="list-disc space-y-1 pl-4 text-xs text-muted-foreground">
          {output.gate.reasons.map((reason, idx) => (
            <li key={`${idx}:${reason}`}>{reason}</li>
          ))}
        </ul>
      ) : null}

      {output.report_markdown ? (
        <details open>
          <summary className="cursor-pointer text-xs font-medium text-muted-foreground">
            根因分析与主题聚类（report.md）
          </summary>
          <pre className="mt-1 max-h-72 overflow-auto whitespace-pre-wrap break-words rounded bg-muted p-2 text-xs">
            {output.report_markdown}
          </pre>
        </details>
      ) : null}

      {output.repo_patches?.length ? (
        <div className="space-y-2">
          <p className="text-xs font-medium text-muted-foreground">
            候选仓库补丁（RepoPatch，共 {output.repo_patches.length} 项）
          </p>
          {output.repo_patches.map((patch) => (
            <details
              key={`${patch.repo}:${patch.diff_sha256}`}
              className="rounded border border-input bg-background p-2"
            >
              <summary className="cursor-pointer text-xs font-medium">
                {patch.repo} @ {patch.base_sha.slice(0, 10)} · {patch.files_changed.length} 个文件
              </summary>
              <p className="mt-1 break-all text-xs text-muted-foreground">
                文件：{patch.files_changed.join(', ')}
                <br />
                SHA-256：{patch.diff_sha256}
              </p>
              {patch.unified_diff ? (
                <pre className="mt-1 max-h-64 overflow-auto whitespace-pre rounded bg-muted p-2 text-xs">
                  {patch.unified_diff}
                </pre>
              ) : null}
            </details>
          ))}
        </div>
      ) : null}
    </section>
  );
}
