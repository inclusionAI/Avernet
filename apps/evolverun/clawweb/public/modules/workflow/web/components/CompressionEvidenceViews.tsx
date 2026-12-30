import type {
  CompressionArmSummary,
  CompressionBenchCase,
  CompressionEvidenceDigest,
  CompressionObservation,
  CompressionStepObservation,
  CompressionStepSummary,
} from "../api/hooks";

const TECHNIQUE_LABELS: Record<string, string> = {
  verbatim: "原文保留",
  dedup: "结构去重",
  "fuzzy-dedup": "语义去重",
  "error-purge": "错误回执清理",
  truncate: "预算截断",
  "priority-evict": "优先级淘汰",
  "key-value-extract": "键值抽取",
  "sentence-score": "句子评分",
  "llm-summarize": "LLM 摘要",
  unknown: "受控压缩步骤",
};

const formatNumber = (value: number | null | undefined) =>
  value == null ? "—" : Math.round(value).toLocaleString("zh-CN");
const formatPercent = (value: number | null | undefined) =>
  value == null ? "—" : `${(value * 100).toFixed(1)}%`;
const formatTokenCount = (value: number | null | undefined) =>
  value == null ? "—" : `${formatNumber(value)} tokens`;
const labelForTechnique = (technique?: string) =>
  technique ? (TECHNIQUE_LABELS[technique] ?? technique) : "步骤未上报";

function StepCard({
  step,
  index,
}: {
  step: CompressionStepObservation;
  index: number;
}) {
  const reduction =
    step.inputTokens != null &&
    step.outputTokens != null &&
    step.inputTokens > 0
      ? 1 - step.outputTokens / step.inputTokens
      : null;
  return (
    <article className="relative min-w-[10rem] flex-1 rounded-xl border border-border bg-card p-3 shadow-sm">
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="flex size-6 items-center justify-center rounded-full bg-primary/10 text-xs font-semibold text-primary">
          {index + 1}
        </span>
        <span className="text-[10px] text-muted-foreground">
          {step.stepId ?? `step-${index + 1}`}
        </span>
      </div>
      <p className="text-xs font-semibold text-foreground">
        {labelForTechnique(step.technique)}
      </p>
      <p className="mt-1 text-[11px] text-muted-foreground">
        技术：{step.technique ?? "未标注"}
      </p>
      <dl className="mt-3 grid grid-cols-2 gap-2 text-[11px] tabular-nums">
        <div>
          <dt className="text-muted-foreground">输入</dt>
          <dd>{formatNumber(step.inputTokens)}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">输出</dt>
          <dd>{formatNumber(step.outputTokens)}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">耗时</dt>
          <dd>{formatNumber(step.durationMs)} ms</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">本步缩减</dt>
          <dd>{formatPercent(reduction)}</dd>
        </div>
      </dl>
      {step.triggeredRules && step.triggeredRules.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1">
          {step.triggeredRules.map((rule) => (
            <span
              key={rule}
              className="rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground"
            >
              {rule}
            </span>
          ))}
        </div>
      )}
    </article>
  );
}

export function CompressionStepTimeline({
  events,
}: {
  events: CompressionObservation[];
}) {
  const steps = events.flatMap((event) =>
    (event.steps ?? []).map((step) => ({
      ...step,
      phase: event.phase,
      eventId: event.eventId,
    })),
  );
  const legacySteps =
    steps.length === 0
      ? events.flatMap((event) =>
          (event.stepsApplied ?? []).map((technique, index) => ({
            stepId: `${event.eventId ?? event.phase ?? "event"}-${index + 1}`,
            technique,
            phase: event.phase,
            eventId: event.eventId,
          })),
        )
      : [];
  const visible = steps.length > 0 ? steps : legacySteps;
  return (
    <section
      aria-label="压缩步骤流水线"
      className="mb-5 rounded-xl border border-border bg-muted/30 p-4"
    >
      <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-foreground">
            压缩步骤流水线
          </h3>
          <p className="mt-1 text-[11px] text-muted-foreground">
            按实际执行顺序展示每一步技术、token
            变化、耗时和触发规则；不展示原文。
          </p>
        </div>
        <span className="text-[11px] text-muted-foreground">
          {visible.length > 0
            ? `${visible.length} 个已记录步骤`
            : "暂无结构化步骤"}
        </span>
      </div>
      {visible.length > 0 ? (
        <div className="flex gap-2 overflow-x-auto pb-1">
          {visible.map((step, index) => (
            <StepCard
              key={`${step.eventId ?? "step"}-${step.stepId ?? index}`}
              step={step}
              index={index}
            />
          ))}
        </div>
      ) : (
        <div className="rounded-lg border border-dashed border-border bg-background px-3 py-4 text-xs text-muted-foreground">
          当前 producer 只上报了事件级 metrics，尚未上报 `stats.steps[]`；不会把
          `stepsApplied` 推断成有 token 变化的步骤。
        </div>
      )}
    </section>
  );
}

function DigestStatus({ row }: { row: CompressionEvidenceDigest }) {
  const status = row.status ?? "unavailable";
  const tone =
    status === "match"
      ? "bg-success/10 text-success"
      : status === "mismatch"
        ? "bg-destructive/10 text-destructive"
        : "bg-muted text-muted-foreground";
  return (
    <span
      className={`rounded-full px-1.5 py-0.5 text-[10px] font-medium ${tone}`}
    >
      {status === "match"
        ? "一致"
        : status === "mismatch"
          ? "不一致"
          : "未完成"}
    </span>
  );
}

export function CompressionEvidenceIntegrity({
  events,
}: {
  events: CompressionObservation[];
}) {
  const rows = events.flatMap((event) => event.evidence ?? []);
  if (rows.length === 0) return null;
  return (
    <section
      aria-label="evidenceCritical完整性"
      className="mb-5 rounded-xl border border-border bg-card p-4"
    >
      <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold">evidenceCritical 三层证据链</h3>
          <p className="mt-1 text-[11px] text-muted-foreground">
            只展示字段名、consumer 和 digest 状态；原始字段值不会进入 ClawWeb。
          </p>
        </div>
        <span className="text-[11px] text-muted-foreground">
          {rows.length} 条关键字段
        </span>
      </div>
      <div className="overflow-x-auto rounded-lg border border-border">
        <table className="w-full min-w-[640px] text-left text-[11px]">
          <caption className="sr-only">
            evidenceCritical 三层 digest 完整性
          </caption>
          <thead className="bg-muted text-muted-foreground">
            <tr>
              <th className="px-3 py-2">字段</th>
              <th className="px-3 py-2">consumer</th>
              <th className="px-3 py-2">状态</th>
              <th className="px-3 py-2">structured digest</th>
              <th className="px-3 py-2">prompt digest</th>
              <th className="px-3 py-2">final request digest</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((row, index) => (
              <tr key={`${row.field}-${index}`}>
                <th scope="row" className="px-3 py-2 font-medium">
                  {row.field}
                </th>
                <td className="px-3 py-2 text-muted-foreground">
                  {row.consumer ?? "—"}
                </td>
                <td className="px-3 py-2">
                  <DigestStatus row={row} />
                </td>
                <td className="max-w-[12rem] truncate px-3 py-2 font-mono text-muted-foreground">
                  {row.layerDigests?.structured ?? "—"}
                </td>
                <td className="max-w-[12rem] truncate px-3 py-2 font-mono text-muted-foreground">
                  {row.layerDigests?.prompt ?? "—"}
                </td>
                <td className="max-w-[12rem] truncate px-3 py-2 font-mono text-muted-foreground">
                  {row.layerDigests?.finalRequest ?? "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function CompressionEvidenceChain({
  events,
}: {
  events: CompressionObservation[];
}) {
  const sidecar = events.some((event) => event.sidecarWritten === true);
  const hostRestored = events.some(
    (event) =>
      event.hostRestoredAsHistory === true ||
      event.restoredAsSessionHistory === true,
  );
  const effective = events.some((event) => event.effectiveInPrompt === true);
  const collision = events.some((event) => event.collisionDetected === true);
  const items = [
    ["sidecar 写入", sidecar, "原子写入成功后才标记"],
    ["宿主恢复", hostRestored, "session history/header 兼容检查通过"],
    ["进入 prompt", effective, "producer 明确上报 effectiveInPrompt"],
  ] as const;
  return (
    <section
      aria-label="压缩证据链状态"
      className="mb-5 rounded-xl border border-border bg-card p-4"
    >
      <div className="mb-3 flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">压缩结果证据链</h3>
        <span className="text-[11px] text-muted-foreground">写入 ≠ 生效</span>
      </div>
      <div className="grid gap-2 sm:grid-cols-3">
        {items.map(([label, ok, note]) => (
          <div
            key={label}
            className="rounded-lg border border-border bg-muted/30 p-3"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium">{label}</span>
              <span
                className={`rounded-full px-1.5 py-0.5 text-[10px] ${ok ? "bg-success/10 text-success" : "bg-muted text-muted-foreground"}`}
              >
                {ok ? "已确认" : "未确认"}
              </span>
            </div>
            <p className="mt-1 text-[10px] text-muted-foreground">{note}</p>
          </div>
        ))}
      </div>
      {collision && (
        <p className="mt-3 rounded-lg border border-destructive/20 bg-destructive/10 px-3 py-2 text-[11px] text-destructive">
          检测到出口 fingerprint 碰撞：应优先关闭 semantic dedup，保留可验证的
          key-value 结果。
        </p>
      )}
    </section>
  );
}

export function CompressionBenefitStrip({
  inputTokens,
  outputTokens,
  savedTokens,
  rawSavedTokens,
  netSavedTokens,
  prefixCacheDestructionLoss,
  contextAssemblyRetryCost,
  replayCallCost,
  humanWaitCost,
}: {
  inputTokens?: number | null;
  outputTokens?: number | null;
  savedTokens?: number | null;
  rawSavedTokens?: number | null;
  netSavedTokens?: number | null;
  prefixCacheDestructionLoss?: number | null;
  contextAssemblyRetryCost?: number | null;
  replayCallCost?: number | null;
  humanWaitCost?: number | null;
}) {
  const costValues = [
    prefixCacheDestructionLoss,
    contextAssemblyRetryCost,
    replayCallCost,
  ];
  const cost = costValues.some((value) => value != null);
  const costComplete = costValues.every((value) => value != null);
  return (
    <section
      aria-label="压缩收益"
      className="mb-5 rounded-xl border border-primary/20 bg-primary/5 p-4"
    >
      <div className="mb-3 flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">改动带来的收益</h3>
        <span className="text-[11px] text-muted-foreground">
          全口径 token 账本
        </span>
      </div>
      <div className="grid gap-2 sm:grid-cols-3 lg:grid-cols-6">
        {[
          ["原始输入", formatTokenCount(inputTokens)],
          ["压缩后", formatTokenCount(outputTokens)],
          ["raw saved", formatTokenCount(rawSavedTokens ?? savedTokens)],
          ["net saved", formatTokenCount(netSavedTokens)],
          [
            "cache/retry/replay",
            costComplete
              ? formatTokenCount(
                  prefixCacheDestructionLoss! +
                    contextAssemblyRetryCost! +
                    replayCallCost!,
                )
              : cost
                ? "部分成本不可用"
                : "—",
          ],
          ["human wait", formatTokenCount(humanWaitCost)],
        ].map(([label, value]) => (
          <div
            key={label}
            className="rounded-lg border border-border bg-background px-3 py-2"
          >
            <p className="text-[10px] text-muted-foreground">{label}</p>
            <p className="mt-1 text-sm font-semibold tabular-nums">{value}</p>
          </div>
        ))}
      </div>
      {!cost && netSavedTokens == null && (
        <p className="mt-3 text-[11px] text-muted-foreground">
          当前部署尚未上报 prefix cache、重试、重放或等待成本；net saved
          保持未计算。
        </p>
      )}
    </section>
  );
}

export function CompressionEvidenceRates({
  sidecarWriteRate,
  hostRestoreRate,
  effectivePromptRate,
  protectedReceiptRate,
  egressCollisionRate,
}: {
  sidecarWriteRate?: number | null;
  hostRestoreRate?: number | null;
  effectivePromptRate?: number | null;
  protectedReceiptRate?: number | null;
  egressCollisionRate?: number | null;
}) {
  const rows = [
    ["sidecar 写入率", sidecarWriteRate, "producer 明确上报"],
    ["宿主恢复率", hostRestoreRate, "history/session 恢复证据"],
    ["prompt 生效率", effectivePromptRate, "写入不等于生效"],
    ["受保护回执率", protectedReceiptRate, "credential receipt 保留"],
    ["出口碰撞率", egressCollisionRate, "egress fingerprint"],
  ] as const;
  if (rows.every(([, value]) => value == null)) return null;
  return (
    <section
      aria-label="压缩证据率"
      className="mt-4 rounded-xl border border-border bg-card p-4"
    >
      <div className="mb-3 flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">证据链与安全率</h3>
        <span className="text-[11px] text-muted-foreground">只统计明确上报值</span>
      </div>
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
        {rows.map(([label, value, note]) => (
          <div key={label} className="rounded-lg border border-border bg-muted/30 px-3 py-2">
            <p className="text-[10px] text-muted-foreground">{label}</p>
            <p className="mt-1 text-sm font-semibold tabular-nums">{formatPercent(value)}</p>
            <p className="mt-1 text-[10px] text-muted-foreground">{note}</p>
          </div>
        ))}
      </div>
    </section>
  );
}

export function CompressionArmComparison({
  arms,
}: {
  arms?: CompressionArmSummary[];
}) {
  if (!arms || arms.length === 0) {
    return (
      <div className="rounded-lg border border-dashed border-border bg-muted/30 px-3 py-4 text-xs text-muted-foreground">
        暂无 baseline / experiment 对照数据；未标注 arm 的记录不会被伪造归入
        baseline。
      </div>
    );
  }
  return (
    <div className="overflow-x-auto rounded-lg border border-border">
      <table className="w-full min-w-[640px] text-left text-xs">
        <caption className="sr-only">
          上下文压缩 baseline 与 experiment 对照
        </caption>
        <thead className="bg-muted text-muted-foreground">
          <tr>
            <th className="px-3 py-2">分组</th>
            <th className="px-3 py-2">事件数</th>
            <th className="px-3 py-2">输入</th>
            <th className="px-3 py-2">输出</th>
            <th className="px-3 py-2">节省</th>
            <th className="px-3 py-2">net saved</th>
            <th className="px-3 py-2">生效</th>
            <th className="px-3 py-2">fallback</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border tabular-nums">
          {arms.map((arm) => (
            <tr key={arm.arm}>
              <th scope="row" className="px-3 py-2 font-medium">
                {arm.arm === "baseline" ? "基线组" : "实验组"}{" "}
                <span className="ml-1 text-[10px] text-muted-foreground">
                  ({arm.arm})
                </span>
              </th>
              <td className="px-3 py-2">{formatNumber(arm.eventCount)}</td>
              <td className="px-3 py-2">{formatNumber(arm.inputTokens)}</td>
              <td className="px-3 py-2">{formatNumber(arm.outputTokens)}</td>
              <td className="px-3 py-2">{formatNumber(arm.savedTokens)}</td>
              <td className="px-3 py-2">{formatNumber(arm.netSavedTokens)}</td>
              <td className="px-3 py-2">{formatNumber(arm.effectiveCount)}</td>
              <td className="px-3 py-2">{formatNumber(arm.fallbackCount)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function CompressionStepDistribution({
  steps,
}: {
  steps?: CompressionStepSummary[];
}) {
  if (!steps || steps.length === 0) return null;
  const max = Math.max(...steps.map((step) => step.count ?? 0), 1);
  return (
    <section
      aria-label="步骤技术分布"
      className="rounded-xl border border-border bg-card p-4"
    >
      <div className="mb-3 flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">步骤-技术分布</h3>
        <span className="text-[11px] text-muted-foreground">
          按已上报 steps 聚合
        </span>
      </div>
      <div className="space-y-2">
        {steps.map((step, index) => (
          <div
            key={`${step.stepId ?? step.technique ?? index}-${index}`}
            className="grid grid-cols-[8rem_minmax(0,1fr)_4rem] items-center gap-2 text-[11px]"
          >
            <span className="truncate text-muted-foreground">
              {labelForTechnique(step.technique)} · {step.technique ?? "—"}
            </span>
            <div className="h-2 overflow-hidden rounded-full bg-muted">
              <div
                className="h-full rounded-full bg-primary"
                style={{
                  width: `${Math.max(4, (100 * (step.count ?? 0)) / max)}%`,
                }}
              />
            </div>
            <span className="text-right tabular-nums">
              {formatNumber(step.count)}
            </span>
          </div>
        ))}
      </div>
    </section>
  );
}

export function CompressionExperimentBenefit({
  cases,
  partial,
}: {
  cases: CompressionBenchCase[];
  partial?: boolean;
}) {
  if (cases.length === 0) return null;
  const completeSum = (read: (item: CompressionBenchCase) => number | null | undefined): number | null => {
    const values = cases.map(read);
    return values.length > 0 && values.every((value) => value != null)
      ? values.reduce((sum, value) => sum + (value ?? 0), 0)
      : null;
  };
  const rows = [
    {
      label: "raw saved",
      value: completeSum((item) => item.rawSavedTokens ?? item.savedTokens),
      tone: "bg-primary",
    },
    {
      label: "net saved",
      value: completeSum((item) => item.netSavedTokens),
      tone: "bg-success",
    },
    {
      label: "出口碰撞",
      value: cases.filter((item) => item.egressCollision === true).length,
      tone: "bg-destructive",
    },
    {
      label: "凭据保留",
      value: cases.filter((item) => item.protectedReceipt === true).length,
      tone: "bg-primary/70",
    },
  ];
  const max = Math.max(...rows.map((row) => Math.abs(row.value ?? 0)), 1);
  return (
    <section
      aria-label="实验净收益瀑布"
      className="mb-3 rounded-xl border border-border bg-card p-4"
    >
      <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold">净收益瀑布</h3>
          <p className="mt-1 text-[11px] text-muted-foreground">
            raw saved 只表示压缩节省；net saved 只有 producer
            上报成本扣除后才计算。
          </p>
        </div>
        <span className="text-[11px] text-muted-foreground">
          {partial ? "当前页样本" : `${cases.length} 个 case`}
        </span>
      </div>
      <div className="grid gap-2 sm:grid-cols-4">
        {rows.map((row) => (
          <div
            key={row.label}
            className="rounded-lg border border-border bg-muted/30 p-3"
          >
            <div className="flex items-center justify-between gap-2 text-xs">
              <span>{row.label}</span>
              <strong className="tabular-nums">
                {formatNumber(row.value)}
              </strong>
            </div>
            <div className="mt-2 h-2 overflow-hidden rounded-full bg-muted">
              <div
                className={`h-full rounded-full ${row.tone}`}
                style={{
                  width: `${Math.max(4, (100 * Math.abs(row.value)) / max)}%`,
                }}
              />
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
