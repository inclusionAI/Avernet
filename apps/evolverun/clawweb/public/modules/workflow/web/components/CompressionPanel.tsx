import { CompressionFieldParityList } from "./CompressionFieldParityList";
import { CompressionSteps } from "./CompressionSteps";
import { useMemo } from "react";
import { useNavigate } from "react-router-dom";
import {
  useCompressionDashboard,
  useRunCompression,
  type CompressionAlgorithmSummary,
  type CompressionDashboardSummary,
  type CompressionInstanceSummary,
  type CompressionObservation,
} from "../api/hooks";
import {
  CompressionArmComparison,
  CompressionBenefitStrip,
  CompressionEvidenceChain,
  CompressionEvidenceIntegrity,
  CompressionEvidenceRates,
  CompressionStepDistribution,
  CompressionStepTimeline,
} from "./CompressionEvidenceViews";

function formatNumber(value: number | null | undefined): string {
  return value == null ? "—" : Math.round(value).toLocaleString("zh-CN");
}

function formatRatio(value: number | null | undefined): string {
  return value == null ? "—" : `${(value * 100).toFixed(1)}%`;
}

function formatRate(
  count: number | null | undefined,
  total: number | null | undefined,
): string {
  if (count == null || total == null || total <= 0) return "—";
  return formatRatio(count / total);
}

function sumKnownMetric(
  events: CompressionObservation[],
  field: keyof CompressionObservation,
): number | null {
  if (events.length === 0) return null;
  const values = events.map((event) => event[field]);
  if (values.some((value) => typeof value !== "number" || !Number.isFinite(value))) return null;
  const numericValues = values as number[];
  return numericValues.reduce((sum, value) => sum + value, 0);
}

function formatTimestamp(value: string | number | null | undefined): string {
  if (value == null) return "时间未知";
  const numeric = typeof value === "number" ? value : Number(value);
  const date = Number.isFinite(numeric)
    ? new Date(numeric < 10_000_000_000 ? numeric * 1000 : numeric)
    : new Date(value);
  return Number.isNaN(date.getTime())
    ? "时间未知"
    : date.toLocaleString("zh-CN", { hour12: false });
}

function stateLabel(event: CompressionObservation): {
  label: string;
  className: string;
} {
  if (event.status === "error")
    return {
      label: "error",
      className: "bg-rose-50 text-rose-700 ring-rose-200",
    };
  if (event.status === "skipped")
    return {
      label: "skipped",
      className: "bg-slate-100 text-slate-600 ring-slate-200",
    };
  if (event.fallbackReason)
    return {
      label: "fallback",
      className: "bg-amber-50 text-amber-700 ring-amber-200",
    };
  if (event.effectiveInPrompt === true)
    return {
      label: "effective",
      className: "bg-emerald-50 text-emerald-700 ring-emerald-200",
    };
  if (event.wasCompressed === true || event.status === "compressed")
    return {
      label: "observed",
      className: "bg-blue-50 text-blue-700 ring-blue-200",
    };
  return {
    label: "记录",
    className: "bg-slate-100 text-slate-600 ring-slate-200",
  };
}

function Metric({
  label,
  value,
  note,
}: {
  label: string;
  value: string;
  note?: string;
}) {
  return (
    <div className="rounded-xl border border-slate-200 bg-white px-3 py-3">
      <p className="text-[11px] font-medium text-slate-500">{label}</p>
      <p className="mt-1 text-xl font-semibold tabular-nums text-slate-950">
        {value}
      </p>
      {note && <p className="mt-1 text-[10px] text-slate-400">{note}</p>}
    </div>
  );
}

function Unavailable({ message }: { message: string }) {
  return (
    <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50 px-4 py-8 text-center">
      <p className="text-sm font-medium text-slate-600">
        上下文压缩观测暂不可用
      </p>
      <p className="mt-1 text-xs text-slate-400">{message}</p>
    </div>
  );
}

function Empty({
  detail = "当前运行没有已记录的压缩事件。",
}: {
  detail?: string;
}) {
  return (
    <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50 px-4 py-8 text-center">
      <p className="text-sm font-medium text-slate-600">暂无上下文压缩事件</p>
      <p className="mt-1 text-xs text-slate-400">{detail}</p>
    </div>
  );
}

function CompressionTimeline({ events }: { events: CompressionObservation[] }) {
  return (
    <div className="relative space-y-4 pl-5 before:absolute before:bottom-1 before:left-[7px] before:top-1 before:w-px before:bg-slate-200">
      {events.map((event, index) => {
        const state = stateLabel(event);
        const input = formatNumber(event.inputTokens);
        const output = formatNumber(event.outputTokens);
        const tokenText =
          event.inputTokens != null || event.outputTokens != null
            ? `${input} → ${output} tokens`
            : "token 数未上报";
        return (
          <article
            key={event.eventId ?? `${event.nodeId ?? "event"}-${index}`}
            className="relative"
          >
            <span className="absolute -left-[21px] top-1.5 h-3 w-3 rounded-full border-2 border-white bg-blue-500 ring-1 ring-blue-200" />
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h4 className="text-xs font-semibold text-slate-800">
                    {event.phase ?? "未标注阶段"}
                  </h4>
                  <span
                    className={`rounded-full px-1.5 py-0.5 text-[10px] font-medium ring-1 ring-inset ${state.className}`}
                  >
                    {state.label}
                  </span>
                  {event.arm && (
                    <span className="rounded-full border border-input bg-secondary px-1.5 py-0.5 text-[10px] font-medium text-secondary-foreground">
                      压缩实验分组：
                      {event.arm === "baseline" ? "基线组" : "实验组"}（
                      {event.arm}）
                    </span>
                  )}
                </div>
                <p className="mt-1 text-[11px] text-slate-500">
                  {event.algorithmId ?? "未标注算法"}
                  {event.algorithmVersion ? ` · ${event.algorithmVersion}` : ""}
                  {event.nodeId ? ` · 节点 ${event.nodeId}` : ""}
                </p>
              </div>
              <span className="shrink-0 text-[10px] text-slate-400">
                {formatTimestamp(event.timestamp ?? event.createdAt)}
              </span>
            </div>
            <p className="mt-2 text-xs text-slate-600">
              {tokenText}
              {event.savedTokens != null
                ? ` · 节省 ${formatNumber(event.savedTokens)}`
                : ""}
              {event.durationMs != null
                ? ` · ${formatNumber(event.durationMs)} ms`
                : ""}
            </p>
            <div className="mt-2 flex flex-wrap gap-1.5 text-[10px] text-slate-500">
              {event.stepsApplied?.map((step) => (
                <span key={step} className="rounded bg-slate-100 px-1.5 py-0.5">
                  {step}
                </span>
              ))}
              {event.steps?.map((step, stepIndex) => (
                <span
                  key={`${step.stepId ?? stepIndex}-${step.technique ?? "step"}`}
                  className="rounded bg-primary/10 px-1.5 py-0.5 text-primary"
                >
                  {step.technique ?? step.stepId ?? `步骤 ${stepIndex + 1}`}
                </span>
              ))}
              {event.sidecarWritten === true && (
                <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-700">
                  sidecar 已写入
                </span>
              )}
              {event.effectiveInPrompt === true && (
                <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-700">
                  已进入 prompt
                </span>
              )}
              {event.fallbackReason && (
                <span className="rounded bg-amber-50 px-1.5 py-0.5 text-amber-700">
                  {event.fallbackReason}
                </span>
              )}
              {event.skipReason && (
                <span className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-600">
                  跳过：{event.skipReason}
                </span>
              )}
            </div>
            {event.steps?.length ? <CompressionSteps steps={event.steps} /> : null}
            {event.evidenceFields?.length ? (
              <CompressionFieldParityList fields={event.evidenceFields} />
            ) : null}
          </article>
        );
      })}
    </div>
  );
}

function AlgorithmComparison({
  algorithms,
}: {
  algorithms: CompressionAlgorithmSummary[];
}) {
  if (algorithms.length === 0) return null;

  return (
    <div className="mt-5 border-t border-slate-100 pt-4">
      <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-slate-900">算法对比</h3>
          <p className="mt-0.5 text-[11px] text-slate-400">
            按结构化观测聚合；不展示 prompt、工具输出或压缩正文
          </p>
        </div>
        <span className="text-[11px] text-slate-400">
          {algorithms.length} 个算法
        </span>
      </div>
      <div className="overflow-x-auto rounded-xl border border-slate-200">
        <table className="min-w-[760px] w-full divide-y divide-slate-100 text-left text-[11px]">
          <thead className="bg-slate-50 text-slate-500">
            <tr>
              <th className="px-3 py-2 font-medium">算法</th>
              <th className="px-3 py-2 font-medium">运行实例</th>
              <th className="px-3 py-2 font-medium">输入 / 输出 token</th>
              <th className="px-3 py-2 font-medium">节省 token</th>
              <th className="px-3 py-2 font-medium">平均压缩比</th>
              <th className="px-3 py-2 font-medium">平均耗时</th>
              <th className="px-3 py-2 font-medium">生效率</th>
              <th className="px-3 py-2 font-medium">fallback率</th>
              <th className="px-3 py-2 font-medium">压缩 / 生效 / fallback</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100 bg-white text-slate-600">
            {algorithms.map((algorithm) => (
              <tr key={algorithm.algorithmId}>
                <td className="px-3 py-2 font-medium text-slate-800">
                  <span>
                    {algorithm.algorithmId} · {formatNumber(algorithm.count)}
                  </span>
                </td>
                <td className="px-3 py-2 tabular-nums">
                  {formatNumber(algorithm.flowCount)}
                </td>
                <td className="px-3 py-2 tabular-nums">
                  {formatNumber(algorithm.inputTokens)} /{" "}
                  {formatNumber(algorithm.outputTokens)}
                </td>
                <td className="px-3 py-2 tabular-nums">
                  {formatNumber(algorithm.savedTokens)}
                </td>
                <td className="px-3 py-2 tabular-nums">
                  {formatRatio(algorithm.averageRatio)}
                </td>
                <td className="px-3 py-2 tabular-nums">
                  {formatNumber(algorithm.averageDurationMs)} ms
                </td>
                <td className="px-3 py-2 tabular-nums">
                  {formatRate(algorithm.effectiveCount, algorithm.count)}
                </td>
                <td className="px-3 py-2 tabular-nums">
                  {formatRate(algorithm.fallbackCount, algorithm.count)}
                </td>
                <td className="px-3 py-2 tabular-nums">
                  {formatNumber(algorithm.compressedCount)} /{" "}
                  {formatNumber(algorithm.effectiveCount)} /{" "}
                  {formatNumber(algorithm.fallbackCount)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function DashboardMetrics({
  summary,
}: {
  summary: CompressionDashboardSummary;
}) {
  const totalRuns = summary.totalRunCount ?? summary.flowCount;
  const observedRuns = summary.observedFlowCount ?? summary.flowCount;
  const unobservedRuns =
    summary.unobservedRunCount ??
    (totalRuns != null && observedRuns != null
      ? Math.max(totalRuns - observedRuns, 0)
      : null);
  const coverage =
    totalRuns != null && totalRuns > 0 && observedRuns != null
      ? observedRuns / totalRuns
      : null;
  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5 xl:grid-cols-8">
      <Metric
        label="指标事件"
        value={formatNumber(summary.metricEventCount ?? summary.eventCount)}
        note={`主事件 ${formatNumber(summary.metricEventCount ?? summary.eventCount)} · 源事件 ${formatNumber(summary.sourceEventCount ?? summary.eventCount)} · 压缩 ${formatNumber(summary.compressedEventCount)} · 生效 ${formatNumber(summary.effectiveEventCount)}`}
      />
      <Metric
        label="运行实例"
        value={formatNumber(totalRuns)}
        note={`有观测 ${formatNumber(observedRuns)} · 未观测 ${formatNumber(unobservedRuns)}`}
      />
      <Metric
        label="观测覆盖率"
        value={formatRatio(coverage)}
        note="以 flow_runs 为分母"
      />
      <Metric
        label="节省 token"
        value={formatNumber(summary.savedTokens)}
        note={`输入 ${formatNumber(summary.inputTokens)} · 输出 ${formatNumber(summary.outputTokens)}`}
      />
      <Metric
        label="平均压缩比"
        value={formatRatio(summary.averageRatio)}
        note={`平均耗时 ${formatNumber(summary.averageDurationMs)} ms`}
      />
      <Metric
        label="P50 耗时"
        value={`${formatNumber(summary.p50DurationMs)} ms`}
        note="压缩耗时中位数"
      />
      <Metric
        label="P95 耗时"
        value={`${formatNumber(summary.p95DurationMs)} ms`}
        note="压缩耗时尾部"
      />
      <Metric
        label="fallback"
        value={formatNumber(summary.fallbackCount)}
        note="未采用或回退的观测事件"
      />
      <Metric
        label="sidecar 写入率"
        value={formatRatio(summary.sidecarWriteRate)}
        note="仅统计 producer 明确上报"
      />
      <Metric
        label="宿主恢复率"
        value={formatRatio(summary.hostRestoreRate)}
        note="session history 恢复证据"
      />
      <Metric
        label="prompt 生效率"
        value={formatRatio(summary.effectivePromptRate)}
        note="写入不等于生效"
      />
      <Metric
        label="受保护回执率"
        value={formatRatio(summary.protectedReceiptRate)}
        note="credential receipt 保留"
      />
      <Metric
        label="出口碰撞率"
        value={formatRatio(summary.egressCollisionRate)}
        note="egress fingerprint"
      />
    </div>
  );
}

function InstanceTable({
  instances,
  truncated,
}: {
  instances: CompressionInstanceSummary[];
  truncated?: boolean;
}) {
  const navigate = useNavigate();
  if (instances.length === 0) return null;

  return (
    <div className="mt-5 border-t border-slate-100 pt-4">
      <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-slate-900">全部运行实例</h3>
          <p className="mt-0.5 text-[11px] text-slate-400">
            按 flow 聚合；点击实例进入 RunDetail 的上下文压缩页签
          </p>
        </div>
        <span className="text-[11px] text-slate-400">
          {instances.length} 个实例{truncated ? " · 已达到聚合上限" : ""}
        </span>
      </div>
      <div className="overflow-x-auto rounded-xl border border-slate-200">
        <table className="min-w-[980px] w-full divide-y divide-slate-100 text-left text-[11px]">
          <caption className="sr-only">当前工作流的上下文压缩运行实例</caption>
          <thead className="bg-slate-50 text-slate-500">
            <tr>
              <th className="px-3 py-2 font-medium">Run ID</th>
              <th className="px-3 py-2 font-medium">算法</th>
              <th className="px-3 py-2 font-medium">输入 → 输出</th>
              <th className="px-3 py-2 font-medium">节省</th>
              <th className="px-3 py-2 font-medium">压缩比</th>
              <th className="px-3 py-2 font-medium">耗时</th>
              <th className="px-3 py-2 font-medium">状态</th>
              <th className="px-3 py-2 font-medium" />
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100 bg-white text-slate-600">
            {instances.map((instance) => {
              const isObserved =
                instance.observed ?? (instance.eventCount ?? 0) > 0;
              const isFallback =
                isObserved && (instance.fallbackCount ?? 0) > 0;
              const isEffective =
                isObserved && (instance.effectiveCount ?? 0) > 0;
              return (
                <tr
                  key={instance.flowId}
                  className="transition-colors hover:bg-blue-50/60"
                >
                  <td className="px-3 py-2 font-mono font-medium text-slate-800">
                    {instance.flowId}
                  </td>
                  <td className="px-3 py-2">
                    {!isObserved
                      ? "—"
                      : instance.algorithmIds.length > 0
                        ? instance.algorithmIds.join(" · ")
                        : "未标注算法"}
                  </td>
                  <td className="px-3 py-2 tabular-nums">
                    {instance.inputTokens == null && instance.outputTokens == null
                      ? "—"
                      : `${formatNumber(instance.inputTokens)} → ${formatNumber(instance.outputTokens)}`}
                  </td>
                  <td className="px-3 py-2 tabular-nums">
                    {formatNumber(instance.savedTokens)}
                  </td>
                  <td className="px-3 py-2 tabular-nums">
                    {formatRatio(instance.averageRatio)}
                  </td>
                  <td className="px-3 py-2 tabular-nums">
                    {formatNumber(instance.averageDurationMs)} ms
                  </td>
                  <td className="px-3 py-2">
                    <span
                      className={`rounded-full px-1.5 py-0.5 font-medium ring-1 ring-inset ${!isObserved ? "bg-slate-100 text-slate-500 ring-slate-200" : isFallback ? "bg-amber-50 text-amber-700 ring-amber-200" : isEffective ? "bg-emerald-50 text-emerald-700 ring-emerald-200" : "bg-blue-50 text-blue-700 ring-blue-200"}`}
                    >
                      {!isObserved
                        ? "未观测"
                        : isFallback
                          ? "fallback"
                          : isEffective
                            ? "effective"
                            : "已观测"}
                    </span>
                    {instance.status && (
                      <span className="ml-1.5 text-[10px] text-slate-400">
                        {instance.status}
                      </span>
                    )}
                  </td>
                  <td className="px-3 py-2 text-right">
                    <button
                      type="button"
                      onClick={() =>
                        navigate(
                          `/runs/${encodeURIComponent(instance.flowId)}?from=workflow-compression`,
                        )
                      }
                      className="rounded-md border border-slate-200 px-2 py-1 font-medium text-blue-600 hover:border-blue-200 hover:bg-blue-50"
                    >
                      查看实例
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function CompressionPanel({ flowId }: { flowId: string }) {
  const query = useRunCompression(flowId);
  const events = query.data?.events ?? [];
  const totals = useMemo(() => {
    // The server marks the aggregate source with primary=true. Detail and phase
    // rows remain visible in the timeline, but must not enter Run-level totals.
    const primary = events.filter((event) => event.primary === true);
    // Legacy ClawMind payloads predate the primary marker. Preserve untyped
    // legacy rows, but never promote explicitly marked detail/phase rows into
    // Run-level totals when the marker is absent.
    const legacy = events.filter(
      (event) => event.source !== "session.summary" && event.source !== "session.phase",
    );
    const source = primary.length > 0 ? primary : legacy;
    const input = sumKnownMetric(source, "inputTokens");
    const output = sumKnownMetric(source, "outputTokens");
    const savedValues = source.map((event) =>
      event.savedTokens ?? (event.inputTokens != null && event.outputTokens != null
        ? Math.max(0, event.inputTokens - event.outputTokens)
        : null));
    const saved = savedValues.length > 0 && savedValues.every((value) => value != null)
      ? savedValues.reduce((sum, value) => sum + (value ?? 0), 0)
      : null;
    const compressed = source.filter(
      (event) => event.wasCompressed === true,
    ).length;
    const effective = source.filter(
      (event) => event.effectiveInPrompt === true,
    ).length;
    return {
      input,
      output,
      saved,
      compressed,
      effective,
      rawSaved: sumKnownMetric(source, "rawSavedTokens"),
      netSaved: sumKnownMetric(source, "netSavedTokens"),
      prefixCacheDestructionLoss: sumKnownMetric(source, "prefixCacheDestructionLoss"),
      contextAssemblyRetryCost: sumKnownMetric(source, "contextAssemblyRetryCost"),
      replayCallCost: sumKnownMetric(source, "replayCallCost"),
      humanWaitCost: sumKnownMetric(source, "humanWaitCost"),
    };
  }, [events]);

  return (
    <section
      className="rounded-2xl border border-slate-200 bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
      aria-label="上下文压缩"
    >
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-sm font-semibold text-slate-950">
              上下文压缩 · 单个运行实例
            </h2>
            <span className="rounded-full bg-blue-50 px-2 py-0.5 text-[10px] font-medium text-blue-700 ring-1 ring-inset ring-blue-100">
              当前 RunDetail
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-500">
            <span>结构化观测事件 · 不展示原始 prompt 或工具输出</span>
            <span className="ml-1">
              · 仅当前运行实例（{flowId || "Run ID 未知"}）
            </span>
          </p>
        </div>
        {query.isFetching && (
          <span className="text-[11px] text-slate-400">刷新中…</span>
        )}
      </div>

      {query.data?.truncated && !query.isError && (
        <p role="status" className="mb-4 text-xs text-muted-foreground">
          仅展示并统计已读取的压缩观测，不代表整个运行。
        </p>
      )}
      {query.isLoading ? (
        <div className="grid gap-3 sm:grid-cols-3">
          <div className="h-20 animate-pulse rounded-xl bg-slate-50" />
          <div className="h-20 animate-pulse rounded-xl bg-slate-50" />
          <div className="h-20 animate-pulse rounded-xl bg-slate-50" />
        </div>
      ) : query.isError ? (
        <div className="rounded-xl border border-rose-100 bg-rose-50 px-4 py-5 text-sm text-rose-700">
          压缩观测加载失败：
          {query.error instanceof Error ? query.error.message : "未知错误"}
        </div>
      ) : query.data?.available === false ? (
        <Unavailable
          message={query.data.reason ?? "当前部署尚未接入该读 API。"}
        />
      ) : events.length === 0 ? (
        query.data?.truncated ? null : <Empty />
      ) : (
        <>
          <div className="mb-5 grid gap-3 sm:grid-cols-4">
            <Metric
              label="观测事件"
              value={formatNumber(events.length)}
              note="当前运行实例 · 按事件记录，不等于压缩次数"
            />
            <Metric
              label="压缩 / 生效"
              value={`${formatNumber(totals.compressed)} / ${formatNumber(totals.effective)}`}
              note="当前运行实例的状态计数"
            />
            <Metric
              label="输入 token"
              value={formatNumber(totals.input)}
              note="当前运行实例已上报事件之和"
            />
            <Metric
              label="节省 token"
              value={formatNumber(totals.saved)}
              note={
                totals.output != null
                  ? `当前实例输出 ${formatNumber(totals.output)}`
                  : "输出 token 未完整上报"
              }
            />
          </div>
          <CompressionBenefitStrip
            inputTokens={totals.input}
            outputTokens={totals.output}
            savedTokens={totals.saved}
            rawSavedTokens={totals.rawSaved}
            netSavedTokens={totals.netSaved}
            prefixCacheDestructionLoss={totals.prefixCacheDestructionLoss}
            contextAssemblyRetryCost={totals.contextAssemblyRetryCost}
            replayCallCost={totals.replayCallCost}
            humanWaitCost={totals.humanWaitCost}
          />
          <CompressionEvidenceChain events={events} />
          <CompressionStepTimeline events={events} />
          <CompressionEvidenceIntegrity events={events} />
          <CompressionTimeline events={events} />
        </>
      )}
    </section>
  );
}

type CompressionDashboardCardProps = {
  from: number;
  to: number;
  workflowId?: string;
  showInstances?: boolean;
  title: string;
  badge: string;
  description: string;
  ariaLabel: string;
};

function CompressionDashboardCard({
  from,
  to,
  workflowId,
  showInstances = false,
  title,
  badge,
  description,
  ariaLabel,
}: CompressionDashboardCardProps) {
  const query = useCompressionDashboard({ workflowId, from, to });
  const summary = query.data?.summary;

  return (
    <section
      className="rounded-2xl border border-slate-200 bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
      aria-label={ariaLabel}
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-sm font-semibold text-slate-950">{title}</h2>
            <span className="rounded-full bg-blue-50 px-2 py-0.5 text-[10px] font-medium text-blue-700 ring-1 ring-inset ring-blue-100">
              {badge}
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-500">
            {description} · 只统计结构化安全指标
          </p>
        </div>
        <button
          type="button"
          onClick={() => void query.refetch()}
          disabled={query.isFetching}
          className="rounded-md border border-slate-200 px-2.5 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {query.isFetching ? "刷新中…" : "刷新"}
        </button>
      </div>

      {query.isLoading ? (
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <div className="h-20 animate-pulse rounded-xl bg-slate-50" />
          <div className="h-20 animate-pulse rounded-xl bg-slate-50" />
          <div className="h-20 animate-pulse rounded-xl bg-slate-50" />
          <div className="h-20 animate-pulse rounded-xl bg-slate-50" />
          <div className="h-20 animate-pulse rounded-xl bg-slate-50" />
        </div>
      ) : query.isError ? (
        <div className="mt-4 rounded-xl border border-rose-100 bg-rose-50 px-4 py-5 text-sm text-rose-700">
          压缩观测加载失败：
          {query.error instanceof Error ? query.error.message : "未知错误"}
        </div>
      ) : query.data?.available === false ? (
        <div className="mt-4">
          <Unavailable
            message={
              query.data.reason ?? "当前部署尚未接入聚合 API；不展示推测指标。"
            }
          />
        </div>
      ) : summary &&
        (summary.metricEventCount ?? summary.eventCount ?? 0) === 0 &&
        (summary.totalRunCount ?? 0) === 0 ? (
        <div className="mt-4">
          <Empty detail="当前筛选范围没有运行实例或压缩观测事件。" />
        </div>
      ) : summary ? (
        <>
          <div className="mt-4">
            <DashboardMetrics summary={summary} />
          </div>
          <div className="mt-4">
            <CompressionBenefitStrip
              inputTokens={summary.inputTokens}
              outputTokens={summary.outputTokens}
              savedTokens={summary.savedTokens}
              rawSavedTokens={summary.rawSavedTokens}
              netSavedTokens={summary.netSavedTokens}
              prefixCacheDestructionLoss={summary.prefixCacheDestructionLoss}
              contextAssemblyRetryCost={summary.contextAssemblyRetryCost}
              replayCallCost={summary.replayCallCost}
              humanWaitCost={summary.humanWaitCost}
            />
          </div>
          <CompressionEvidenceRates
            sidecarWriteRate={summary.sidecarWriteRate}
            hostRestoreRate={summary.hostRestoreRate}
            effectivePromptRate={summary.effectivePromptRate}
            protectedReceiptRate={summary.protectedReceiptRate}
            egressCollisionRate={summary.egressCollisionRate}
          />
          <div
            className="mt-4 rounded-xl border border-border bg-card p-4"
            aria-label="baseline与experiment对照"
          >
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold">改动收益对照</h3>
              <span className="text-[11px] text-muted-foreground">
                按 producer arm 聚合
              </span>
            </div>
            <CompressionArmComparison arms={summary.armSummaries} />
          </div>
          {summary.summaryTruncated && (
            <p className="mt-3 rounded-lg border border-amber-100 bg-amber-50 px-3 py-2 text-[11px] text-amber-700">
              聚合结果达到安全上限，当前指标可能未覆盖全部历史事件；请缩短时间范围后重试。
            </p>
          )}
          {(summary.metricEventCount ?? summary.eventCount ?? 0) === 0 &&
            (summary.totalRunCount ?? 0) > 0 && (
              <p className="mt-3 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-[11px] text-slate-600">
                当前筛选范围内暂无可汇总的压缩指标；缺失指标不代表零压缩，也不代表实例未观测。
              </p>
            )}
          <AlgorithmComparison algorithms={summary.algorithms} />
          <div className="mt-5">
            <CompressionStepDistribution steps={summary.stepSummaries} />
          </div>
          {summary.evidenceIntegrity && (
            <p className="mt-3 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-[11px] text-slate-600">
              evidenceCritical：一致{" "}
              {formatNumber(summary.evidenceIntegrity.match)} · 不一致{" "}
              {formatNumber(summary.evidenceIntegrity.mismatch)} · 未完成{" "}
              {formatNumber(summary.evidenceIntegrity.unavailable)}。
            </p>
          )}
          {showInstances && (
            <InstanceTable
              instances={summary.instances}
              truncated={summary.summaryTruncated}
            />
          )}
        </>
      ) : null}
    </section>
  );
}

export function CompressionObservabilityCard({
  from,
  to,
}: {
  from: number;
  to: number;
}) {
  return (
    <CompressionDashboardCard
      from={from}
      to={to}
      title="上下文压缩观测 · 全局"
      badge="TraceComp"
      description="当前大盘周期 · 跨工作流聚合"
      ariaLabel="上下文压缩观测"
    />
  );
}

export function CompressionAlgorithmComparison({
  from,
  to,
}: {
  from: number;
  to: number;
}) {
  return (
    <CompressionDashboardCard
      from={from}
      to={to}
      title="上下文压缩算法压测效果对比"
      badge="全局算法对比"
      description="跨工作流聚合不同算法的 token 节省、压缩比、延迟与可靠性"
      ariaLabel="上下文压缩算法压测对比"
    />
  );
}

export function WorkflowCompressionDashboard({
  workflowId,
  from,
  to,
}: {
  workflowId: string;
  from: number;
  to: number;
}) {
  return (
    <CompressionDashboardCard
      workflowId={workflowId}
      showInstances
      from={from}
      to={to}
      title="上下文压缩 · 全部运行实例"
      badge="当前工作流"
      description="当前工作流在所选周期内的全部运行实例"
      ariaLabel="上下文压缩（全部运行实例）"
    />
  );
}
