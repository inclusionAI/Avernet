import { useId, useMemo, useRef, useState, type ReactNode } from "react";
import {
  useCompressionBenchCases,
  useCompressionBenchMetrics,
  type CompressionBenchCase as Case,
  type CompressionBenchDetail,
  type CompressionBenchMetric as Metric,
  type CompressionBenchPage,
} from "../../../api/hooks";
import { exportPage, type ExportRows } from "./exportPage";
import { CompressionExperimentBenefit } from "../../CompressionEvidenceViews";

type Props = {
  data: Extract<CompressionBenchDetail, { available: true }>;
  selectedCaseId?: string;
  onSelectCase: (caseId: string) => void;
  caseOffset: number;
  metricOffset: number;
  onCasePageChange: (offset: number) => void;
  onMetricPageChange: (offset: number) => void;
};

const MAX_OFFSET = 100_000;
const tabs = ["算法对比", "Case 明细", "指标记录"] as const;
const panel = "min-w-0 rounded-xl border border-border bg-card p-4";
const field =
  "h-8 min-w-0 max-w-full rounded-md border border-input bg-background px-2 text-xs text-foreground focus-visible:outline-ring";
const action =
  "rounded-md px-2 py-1 font-medium text-primary hover:bg-primary/10 disabled:opacity-50";
const note = "text-xs leading-5 text-muted-foreground";
const formatNumber = (value: number | null | undefined) =>
  value == null
    ? "—"
    : value.toLocaleString("zh-CN", { maximumFractionDigits: 6 });
const formatPercent = (value: number | null) =>
  value == null ? "—" : `${(value * 100).toFixed(1)}%`;
const formatMs = (value: number) => `${formatNumber(value)} ms`;
const tokenRetention = (item: Case) =>
  item.inputTokens != null && item.inputTokens > 0 && item.outputTokens != null
    ? item.outputTokens / item.inputTokens
    : null;
const groupKey = (item: Case) =>
  JSON.stringify([
    item.arm ?? null,
    item.algorithmId,
    item.algorithmVersion ?? null,
    item.splitName ?? null,
  ]);
const groupName = (item: Case) =>
  `${item.arm ? `${item.arm} · ` : ""}${item.algorithmId ?? "—"} ${item.algorithmVersion ?? "—"} · Split: ${item.splitName ?? "—"}`;

function statusLabel(status: string | null | undefined) {
  const labels: Record<string, string> = {
    succeeded: "已完成",
    success: "已完成",
    completed: "已完成",
    running: "运行中",
    pending: "待运行",
    failed: "失败",
    cancelled: "已取消",
  };
  return status ? (labels[status] ?? status) : "未标注";
}

const columns = {
  reduction: {
    label: "Token 缩减率",
    read: (item) => {
      const ratio = tokenRetention(item);
      return ratio == null ? null : 1 - ratio;
    },
    format: formatPercent,
  },
  success: { label: "任务成功", read: (item) => item.taskSuccess },
  duration: {
    label: "耗时",
    read: (item) => item.durationMs,
    format: formatMs,
  },
  input: { label: "输入 token", read: (item) => item.inputTokens },
  output: { label: "输出 token", read: (item) => item.outputTokens },
  saved: {
    label: "节省 token",
    read: (item) =>
      item.savedTokens ??
      (item.inputTokens != null && item.outputTokens != null
        ? item.inputTokens - item.outputTokens
        : null),
  },
  retention: {
    label: "Token 保留率",
    read: tokenRetention,
    format: formatPercent,
  },
  rawSaved: {
    label: "raw saved",
    read: (item: Case) => item.rawSavedTokens ?? item.savedTokens,
  },
  netSaved: { label: "net saved", read: (item: Case) => item.netSavedTokens },
  egressCollision: {
    label: "出口碰撞",
    read: (item: Case) =>
      item.egressCollision == null ? null : item.egressCollision ? 1 : 0,
  },
  protectedReceipt: {
    label: "凭据保留",
    read: (item: Case) =>
      item.protectedReceipt == null ? null : item.protectedReceipt ? 1 : 0,
  },
  fidelity: {
    label: "下一步动作保真度",
    read: (item) => item.nextActionFidelity,
  },
  accuracy: {
    label: "工具参数准确度",
    read: (item) => item.toolArgumentAccuracy,
  },
  schema: { label: "Schema 有效性", read: (item) => item.schemaValidity },
  recovery: { label: "恢复成功", read: (item) => item.recoverySuccess },
  unsafe: { label: "不安全重放", read: (item) => item.unsafeReplay },
  restore: {
    label: "恢复耗时",
    read: (item) => item.restoreLatencyMs,
    format: formatMs,
  },
} satisfies Record<
  string,
  {
    label: string;
    read: (item: Case) => number | null | undefined;
    format?: (value: number) => string;
  }
>;

type Field = keyof typeof columns;
const fields = Object.keys(columns) as Field[];
const metricGroups: Record<string, Field[]> = {
  核心指标: ["reduction", "success", "fidelity", "duration"],
  "Token 用量": [
    "input",
    "output",
    "saved",
    "rawSaved",
    "netSaved",
    "retention",
    "reduction",
  ],
  质量与恢复: ["accuracy", "schema", "recovery", "unsafe", "restore"],
  全部指标: fields,
};

function display(key: Field, value: number | null | undefined) {
  const column = columns[key];
  return value == null
    ? "—"
    : "format" in column
      ? column.format(value)
      : formatNumber(value);
}

function summarize(cases: Case[]) {
  const groups = new Map<string, Case[]>();
  for (const item of cases) {
    if (!item.algorithmId) continue;
    const key = groupKey(item);
    const rows = groups.get(key) ?? [];
    rows.push(item);
    groups.set(key, rows);
  }
  return [...groups]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([key, rows]) => {
      const stats = {} as Record<Field, { mean: number | null; n: number }>;
      for (const field of fields) {
        const values = rows
          .map(columns[field].read)
          .filter((v): v is number => v != null);
        const n = values.length;
        stats[field] = {
          mean: n ? values.reduce((sum, v) => sum + v, 0) / n : null,
          n,
        };
      }
      return {
        key,
        item: rows[0],
        name: groupName(rows[0]),
        count: rows.length,
        stats,
      };
    });
}

type Group = ReturnType<typeof summarize>[number];
type ComparisonProps = {
  groups: Group[];
  selected: Group;
  onSelect: (key: string) => void;
};
const series = ["reduction", "success"] as const;
const legend = { reduction: "Token 缩减率", success: "任务成功率" };
const barColor = { reduction: "bg-primary", success: "bg-success" };

function ComparisonChart({ groups, selected, onSelect }: ComparisonProps) {
  // Expanding cases have negative reductions. Keep their labels and draw below zero.
  const values = groups.flatMap((group) =>
    series.map((key) => group.stats[key].mean ?? 0),
  );
  const max = Math.ceil(Math.max(1, ...values.map(Math.abs)) * 4) / 4;
  const min = values.some((v) => v < 0) ? -max : 0;
  const position = (value: number) => `${(100 * (value - min)) / (max - min)}%`;
  const ticks = [0, 1, 2, 3, 4].map((i) => min + ((max - min) * i) / 4);
  return (
    <section aria-label="压缩效果对比" className={panel}>
      <div className="flex min-h-8 flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">压缩效果对比</h3>
        <div className="flex gap-3 text-xs text-muted-foreground">
          {series.map((key) => (
            <span key={key} className="flex items-center gap-1.5">
              <i className={`size-2 rounded-sm ${barColor[key]}`} />
              {legend[key]}
            </span>
          ))}
        </div>
      </div>
      <div className="overflow-x-auto pt-7 text-xs tabular-nums">
        <div className="flex w-max min-w-full">
          <div className="sticky left-0 z-10 h-36 w-12 bg-card text-right text-muted-foreground">
            {ticks.map((tick) => (
              <span
                key={tick}
                className="absolute right-2 translate-y-1/2"
                style={{ bottom: position(tick) }}
              >
                {+(tick * 100).toFixed(1)}%
              </span>
            ))}
          </div>
          <div className="relative flex flex-1">
            <div className="absolute inset-x-0 top-0 h-36">
              {ticks.map((tick) => (
                <div
                  key={tick}
                  style={{ bottom: position(tick) }}
                  className={`absolute inset-x-0 border-t border-border ${tick ? "border-dashed" : ""}`}
                />
              ))}
            </div>
            {groups.map(({ key, name, item, stats, count }) => {
              const summary = series
                .map(
                  (k) =>
                    `${legend[k]} ${formatPercent(stats[k].mean)} (n=${stats[k].n})`,
                )
                .join(" · ");
              return (
                <button
                  key={key}
                  type="button"
                  title={`${name} · ${count} 条 Case\n${summary}`}
                  aria-label={`查看 ${name} · ${summary}`}
                  aria-pressed={selected.key === key}
                  onClick={() => onSelect(key)}
                  className="relative w-40 min-w-40 flex-1 rounded-md hover:bg-muted/50 focus-visible:-outline-offset-2 aria-pressed:bg-primary/5"
                >
                  <span className="flex h-36 justify-center gap-3">
                    {series.map((k) => {
                      const value = stats[k].mean;
                      return (
                        <span key={k} className="relative w-10">
                          <span
                            className={`absolute inset-x-0 ${barColor[k]} ${(value ?? 0) < 0 ? "rounded-b" : "rounded-t"}`}
                            style={{
                              height: `${(100 * Math.abs(value ?? 0)) / (max - min)}%`,
                              bottom: position(Math.min(0, value ?? 0)),
                            }}
                          >
                            <span
                              className={`absolute left-1/2 -translate-x-1/2 py-1 text-[11px] font-medium ${(value ?? 0) < 0 ? "top-full" : "bottom-full"}`}
                            >
                              {formatPercent(value)}
                            </span>
                          </span>
                        </span>
                      );
                    })}
                  </span>
                  <span className="mt-5 block truncate px-1 font-semibold">
                    {item.algorithmId}
                  </span>
                  <span className="block truncate px-1 pb-1 text-muted-foreground">
                    {item.algorithmVersion ?? "—"} · {item.splitName ?? "—"}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      </div>
    </section>
  );
}

function TokenGauge({ groups, selected, onSelect }: ComparisonProps) {
  const { stats } = selected;
  const { mean, n } = stats.reduction;
  return (
    <section aria-label="Token 分析" className={panel}>
      <div className="flex items-center justify-between gap-2">
        <h3 className="shrink-0 text-sm font-semibold">Token 分析</h3>
        <label
          className={`${field} relative flex items-center gap-3 focus-within:ring-2 focus-within:ring-ring`}
        >
          <span className="truncate">{selected.item.algorithmId}</span>
          <span aria-hidden="true">⌄</span>
          <select
            aria-label="选择分析算法"
            title={selected.name}
            value={selected.key}
            onChange={(e) => onSelect(e.target.value)}
            className="absolute inset-0 size-full cursor-pointer opacity-0"
          >
            {groups.map((group) => (
              <option key={group.key} value={group.key}>
                {group.name}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div aria-live="polite" className="tabular-nums">
        <p className={`${note} mt-1 break-all text-center`}>
          {selected.item.algorithmVersion ?? "—"} · Split:{" "}
          {selected.item.splitName ?? "—"}
        </p>
        <div className="relative mx-auto my-1 h-36 max-w-56 text-center">
          <svg viewBox="0 0 224 160" className="size-full" aria-hidden="true">
            {Array.from({ length: 61 }, (_, i) => (
              <path
                key={i}
                transform={`rotate(${4 * i - 120} 112 108)`}
                d="M110 6h4v21h-4Z"
                className={
                  i < Math.round((mean ?? 0) * 61)
                    ? "fill-primary"
                    : "fill-border"
                }
              />
            ))}
          </svg>
          <div className="absolute inset-x-0 top-1/2">
            <strong className="text-3xl font-semibold tracking-tight">
              {formatPercent(mean)}
            </strong>
            <p className={note}>平均缩减率 (n={n})</p>
          </div>
        </div>
        <dl className="grid grid-cols-3 divide-x divide-border text-center">
          {(["input", "output", "saved"] as const).map((key, i) => (
            <div key={key} className="px-1">
              <dt className="text-xs text-muted-foreground">
                {["平均输入", "平均输出", "平均节省"][i]}
              </dt>
              <dd className="mt-1 break-all text-base font-semibold">
                {formatNumber(stats[key].mean)}
              </dd>
              <dd className="text-xs text-muted-foreground">
                n={stats[key].n}
              </dd>
            </div>
          ))}
        </dl>
      </div>
    </section>
  );
}

function Table({
  caption,
  headers,
  children,
}: {
  caption: string;
  headers: string[];
  children: ReactNode;
}) {
  return (
    <div className="overflow-x-auto rounded-lg border border-border">
      <table className="w-full whitespace-nowrap text-left text-xs [&_td]:px-2 [&_td]:py-2.5 [&_th]:px-2 [&_th]:py-2.5">
        <caption className="sr-only">{caption}</caption>
        <thead className="bg-muted text-muted-foreground">
          <tr>
            {headers.map((label) => (
              <th key={label} scope="col">
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-border tabular-nums">
          {children}
        </tbody>
      </table>
    </div>
  );
}

function AlgorithmComparison({
  cases,
  partial,
  chosen,
  onSelect,
  onCases,
  onExport,
}: {
  cases: Case[];
  partial: boolean;
  chosen: string;
  onSelect: (key: string) => void;
  onCases: (key: string) => void;
  onExport: ExportRows;
}) {
  const [section, setSection] = useState("核心指标");
  const visible = metricGroups[section];
  const all = section === "全部指标";
  const groups = useMemo(() => summarize(cases), [cases]);
  const selected = groups.find((group) => group.key === chosen) ?? groups[0];
  const chart = { groups, selected, onSelect };
  const download = () =>
    onExport(
      [
        "分组",
        "算法",
        "版本",
        "Split",
        "本页 case 数",
        ...fields.flatMap((k) => [columns[k].label, `${columns[k].label}_n`]),
      ],
      groups.map(({ item, count, stats }) => [
        item.arm,
        item.algorithmId,
        item.algorithmVersion,
        item.splitName,
        count,
        ...fields.flatMap((k) => [stats[k].mean, stats[k].n]),
      ]),
    );
  return (
    <section aria-label="算法对比" className="space-y-3">
      {partial && <p className={note}>对比仅基于部分 case，不代表整次实验。</p>}
      {selected ? (
        <>
          <div className="grid gap-3 @2xl:grid-cols-[minmax(0,1fr)_minmax(18rem,38%)]">
            <ComparisonChart {...chart} />
            <TokenGauge {...chart} />
          </div>
          <div className={`${panel} space-y-3`}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold">算法明细</h3>
              <div
                role="group"
                aria-label="指标组"
                className="flex flex-wrap rounded-lg bg-muted p-1 text-xs"
              >
                {Object.keys(metricGroups).map((name) => (
                  <button
                    key={name}
                    type="button"
                    className="rounded-md px-2 py-1.5 font-medium text-muted-foreground hover:text-foreground aria-pressed:bg-card aria-pressed:text-primary aria-pressed:shadow-sm"
                    aria-pressed={name === section}
                    onClick={() => setSection(name)}
                  >
                    {name}
                  </button>
                ))}
              </div>
              <button
                type="button"
                className={`${action} text-xs`}
                title="导出当前页的全部指标均值和样本数"
                onClick={download}
              >
                导出当前页 CSV
              </button>
            </div>
            <Table
              caption="按算法、版本和 split 汇总的 case 均值"
              headers={[
                ...(all ? ["算法", "版本"] : ["算法 / 版本"]),
                "Split",
                "本页 case 数",
                ...visible.map((k) => columns[k].label),
                "操作",
              ]}
            >
              {groups.map(({ key, item, name, count, stats }) => (
                <tr
                  key={key}
                  className={key === selected.key ? "bg-primary/5" : undefined}
                >
                  <th scope="row" className="font-medium">
                    <span className="mr-1 text-[10px] text-muted-foreground">
                      {item.arm ?? "未标注"}
                    </span>
                    <button
                      type="button"
                      title={`分析 ${name}`}
                      className="text-primary hover:underline"
                      aria-pressed={key === selected.key}
                      onClick={() => onSelect(key)}
                    >
                      {item.algorithmId}
                    </button>
                    {!all && (
                      <span className="block text-[11px] font-normal text-muted-foreground">
                        {item.algorithmVersion ?? "—"}
                      </span>
                    )}
                  </th>
                  {all && <td>{item.algorithmVersion ?? "—"}</td>}
                  <td>{item.splitName ?? "—"}</td>
                  <td>{count}</td>
                  {visible.map((k) => (
                    <td key={k}>
                      {stats[k].n ? (
                        <>
                          {display(k, stats[k].mean)}{" "}
                          <small className="block text-muted-foreground">
                            (n={stats[k].n})
                          </small>
                        </>
                      ) : (
                        "—"
                      )}
                    </td>
                  ))}
                  <td className="sticky right-0 bg-card">
                    <button
                      type="button"
                      className={action}
                      aria-label={`查看 Case：${name}`}
                      onClick={() => onCases(key)}
                    >
                      查看 Case →
                    </button>
                  </td>
                </tr>
              ))}
            </Table>
            <p className={note}>
              当前页 {cases.length} 条 Case · {groups.length}{" "}
              个算法分组。按算法、版本和 split 汇总当前页的 case。各列为有值
              case 的均值，n 为该列样本数，— 表示无数据。保留率 = 输出 /
              输入，缩减率 = 1 − 保留率，仅使用输入大于 0 且输出有值的 case。
            </p>
          </div>
        </>
      ) : (
        <div className={panel}>暂无可对比的 case</div>
      )}
    </section>
  );
}

const emptyFilter = { query: "", algorithm: "", kind: "" };
type Filters = typeof emptyFilter;
type RecordProps = {
  filter: Filters;
  onFilter: (filter: Filters) => void;
  partial: boolean;
  onExport: ExportRows;
};

function Tools({
  filter,
  onFilter,
  algorithms,
  kinds,
  metrics,
  count,
  download,
}: Pick<RecordProps, "filter" | "onFilter"> & {
  algorithms: Map<string, string>;
  kinds: Set<string>;
  metrics?: boolean;
  count: number;
  download: () => void;
}) {
  const search = metrics ? "搜索指标名称或 Case ID" : "搜索 Case ID";
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <input
        type="search"
        aria-label={search}
        placeholder={search}
        value={filter.query}
        className={`${field} flex-1 basis-40`}
        onChange={(e) => onFilter({ ...filter, query: e.target.value })}
      />
      <select
        aria-label="筛选算法"
        className={field}
        value={filter.algorithm}
        onChange={(e) => onFilter({ ...filter, algorithm: e.target.value })}
      >
        <option value="">全部算法</option>
        {[...algorithms].map(([key, name]) => (
          <option key={key} value={key}>
            {name}
          </option>
        ))}
      </select>
      <select
        aria-label={metrics ? "指标层级" : "Case 状态"}
        className={field}
        value={filter.kind}
        onChange={(e) => onFilter({ ...filter, kind: e.target.value })}
      >
        <option value="">{metrics ? "全部层级" : "全部状态"}</option>
        {[...kinds].map((kind) => (
          <option key={kind}>{kind}</option>
        ))}
      </select>
      <button
        type="button"
        className={action}
        onClick={() => onFilter(emptyFilter)}
      >
        清除筛选
      </button>
      <button
        type="button"
        className={action}
        disabled={!count}
        onClick={download}
      >
        导出当前页 CSV
      </button>
    </div>
  );
}

function CaseDetails({
  cases,
  partial,
  selectedCaseId,
  onSelectCase,
  filter,
  onFilter,
  onExport,
}: RecordProps &
  Pick<Props, "selectedCaseId" | "onSelectCase"> & { cases: Case[] }) {
  const detail = useRef<HTMLDivElement>(null);
  const query = filter.query.trim().toLowerCase();
  const rows = cases.filter(
    (item) =>
      (!filter.algorithm || filter.algorithm === groupKey(item)) &&
      (!filter.kind || filter.kind === statusLabel(item.status)) &&
      `${item.caseId} ${item.name ?? ""}`.toLowerCase().includes(query),
  );
  const missing =
    selectedCaseId && !cases.some((item) => item.caseId === selectedCaseId);
  const selected =
    rows.find((item) => item.caseId === selectedCaseId) ?? rows[0];
  const download = () =>
    onExport(
      [
        "Case ID",
        "名称",
        "分组",
        "算法",
        "版本",
        "Split",
        "状态",
        ...fields.map((k) => columns[k].label),
      ],
      rows.map((item) => [
        item.caseId,
        item.name,
        item.arm,
        item.algorithmId,
        item.algorithmVersion,
        item.splitName,
        item.status,
        ...fields.map((k) => columns[k].read(item)),
      ]),
    );
  return (
    <section className={`${panel} space-y-3`} aria-label="实验 case 明细">
      <h3 className="text-sm font-semibold">Case 明细</h3>
      <Tools
        filter={filter}
        onFilter={onFilter}
        algorithms={
          new Map(cases.map((item) => [groupKey(item), groupName(item)]))
        }
        kinds={new Set(cases.map((item) => statusLabel(item.status)))}
        count={rows.length}
        download={download}
      />
      <p className={note}>
        本页 {cases.length} 条 case。{partial && "Case 明细仅显示当前页。"}
        筛选结果 {rows.length} 条。— 表示无数据。
      </p>
      {missing && (
        <p className={note}>已加载的 case 中未找到 {selectedCaseId}。</p>
      )}
      <div
        ref={detail}
        tabIndex={-1}
        aria-live="polite"
        className="outline-none"
      >
        {selected && !missing && (
          <section
            className="rounded-lg bg-muted p-3"
            aria-label="选中 case 详情"
          >
            <h4 className="break-all text-sm font-semibold">
              {selected.name || selected.caseId}
            </h4>
            <p className={`${note} break-all`}>
              {groupName(selected)} · {statusLabel(selected.status)}
            </p>
            <dl className="mt-2 grid grid-cols-2 gap-3 text-xs tabular-nums @lg:grid-cols-4 @3xl:grid-cols-5">
              {fields.map((k) => (
                <div key={k}>
                  <dt className="text-muted-foreground">{columns[k].label}</dt>
                  <dd className="break-all">
                    {display(k, columns[k].read(selected))}
                  </dd>
                </div>
              ))}
            </dl>
          </section>
        )}
      </div>
      {!rows.length ? (
        <p>{cases.length ? "没有匹配的记录" : "暂无 case 明细"}</p>
      ) : (
        <Table
          caption="实验 case 明细列表"
          headers={[
            "Case",
            "分组",
            "算法",
            "版本",
            "Split",
            "状态",
            "输入 → 输出 token",
            "raw saved",
            "net saved",
            "出口碰撞",
            "操作",
          ]}
        >
          {rows.map((item) => (
            <tr
              key={item.caseId}
              className={
                !missing && item === selected ? "bg-primary/5" : undefined
              }
            >
              <td>
                <p className="font-medium">{item.name || item.caseId}</p>
                {item.name && (
                  <p className="font-mono text-muted-foreground">
                    {item.caseId}
                  </p>
                )}
              </td>
              <td>{item.arm ?? "未标注"}</td>
              <td>{item.algorithmId ?? "—"}</td>
              <td>{item.algorithmVersion ?? "—"}</td>
              <td>{item.splitName ?? "—"}</td>
              <td>{statusLabel(item.status)}</td>
              <td>
                {formatNumber(item.inputTokens)} →{" "}
                {formatNumber(item.outputTokens)}
              </td>
              <td>{formatNumber(item.rawSavedTokens ?? item.savedTokens)}</td>
              <td>{formatNumber(item.netSavedTokens)}</td>
              <td>
                {item.egressCollision == null
                  ? "—"
                  : item.egressCollision
                    ? "是"
                    : "否"}
              </td>
              <td className="sticky right-0 bg-card">
                <button
                  type="button"
                  className={action}
                  aria-pressed={!missing && selected === item}
                  onClick={() => {
                    onSelectCase(item.caseId);
                    detail.current?.focus();
                  }}
                >
                  查看 case
                </button>
              </td>
            </tr>
          ))}
        </Table>
      )}
    </section>
  );
}

const metricHeaders = [
  "层级",
  "值",
  "单位",
  "聚合方式",
  "算法",
  "基线算法",
  "Case",
  "Split",
  "维度",
  "样本数",
  "置信区间",
];
function metricCells(m: Metric) {
  return [
    m.metricLevel,
    m.value,
    m.unit,
    m.aggregation,
    m.algorithmId,
    m.baselineAlgorithmId,
    m.caseId,
    m.splitName,
    m.dimensionKey,
    m.sampleCount,
    m.ciLower == null && m.ciUpper == null
      ? null
      : `[${m.ciLower ?? "—"}, ${m.ciUpper ?? "—"}]`,
  ];
}

function MetricRecords({
  metrics,
  partial,
  filter,
  onFilter,
  onExport,
}: RecordProps & { metrics: Metric[] }) {
  const [selected, setSelected] = useState<Metric>();
  const detail = useRef<HTMLDivElement>(null);
  const query = filter.query.trim().toLowerCase();
  const rows = metrics.filter(
    (item) =>
      (!filter.algorithm || filter.algorithm === item.algorithmId) &&
      (!filter.kind || filter.kind === (item.metricLevel ?? "—")) &&
      `${item.metricName ?? ""} ${item.caseId ?? ""}`
        .toLowerCase()
        .includes(query),
  );
  const algorithms = metrics.flatMap((item) =>
    item.algorithmId ? [item.algorithmId] : [],
  );
  const download = () =>
    onExport(
      ["指标 ID", "指标名称", ...metricHeaders],
      rows.map((m) => [m.metricId, m.metricName, ...metricCells(m)]),
    );
  return (
    <section className={`${panel} space-y-3`} aria-label="实验指标记录">
      <h3 className="text-sm font-semibold">指标记录</h3>
      <Tools
        metrics
        filter={filter}
        onFilter={onFilter}
        algorithms={new Map(algorithms.map((key) => [key, key]))}
        kinds={new Set(metrics.map((item) => item.metricLevel ?? "—"))}
        count={rows.length}
        download={download}
      />
      <p className={note}>
        本页 {metrics.length}{" "}
        条指标。每条记录按原层级和聚合方式展示，不跨层级汇总。
        {partial && "指标记录仅显示当前页。"}筛选结果 {rows.length} 条。—
        表示无数据。
      </p>
      <div
        ref={detail}
        tabIndex={-1}
        aria-live="polite"
        className="outline-none"
      >
        {selected && rows.includes(selected) && (
          <section
            className="rounded-lg bg-muted p-3"
            aria-label="选中指标详情"
          >
            <h4 className="break-all text-sm font-semibold">
              {selected.metricName}
            </h4>
            <dl className="mt-2 grid grid-cols-2 gap-3 text-xs tabular-nums @lg:grid-cols-4">
              {metricCells(selected).map((cell, i) => (
                <div key={metricHeaders[i]}>
                  <dt className="text-muted-foreground">{metricHeaders[i]}</dt>
                  <dd className="break-all">{cell ?? "—"}</dd>
                </div>
              ))}
            </dl>
          </section>
        )}
      </div>
      {!rows.length ? (
        <p>{metrics.length ? "没有匹配的记录" : "暂无指标记录"}</p>
      ) : (
        <Table
          caption="实验具名指标记录"
          headers={["指标名称", ...metricHeaders, "操作"]}
        >
          {rows.map((metric, index) => (
            <tr
              key={metric.metricId ?? index}
              className={selected === metric ? "bg-primary/5" : undefined}
            >
              <th scope="row" className="font-medium">
                {metric.metricName}
              </th>
              {metricCells(metric).map((cell, i) => (
                <td key={metricHeaders[i]}>{cell ?? "—"}</td>
              ))}
              <td className="sticky right-0 bg-card">
                <button
                  type="button"
                  className={action}
                  aria-pressed={selected === metric}
                  onClick={() => {
                    setSelected(metric);
                    detail.current?.focus();
                  }}
                >
                  查看指标
                </button>
              </td>
            </tr>
          ))}
        </Table>
      )}
    </section>
  );
}

function Page<T>({
  label,
  offset,
  limit,
  page,
  error,
  onChange,
  children,
}: {
  label: "Case" | "指标";
  offset: number;
  limit: number;
  page?: CompressionBenchPage<T>;
  error?: Error | null;
  onChange: (offset: number) => void;
  children: (rows: T[], partial: boolean) => ReactNode;
}) {
  const failed = offset > 0 && error;
  const hasMore = !failed && page?.available && page.hasMore;
  const atLimit = offset + limit > MAX_OFFSET;
  return (
    <>
      {failed ? (
        <div role="alert" className={`${panel} text-destructive`}>
          {label} 分页加载失败<p>{error.message}</p>
        </div>
      ) : page?.available === false ? (
        <div className={panel}>
          {label} 分页暂不可用<p>{page.reason}</p>
        </div>
      ) : page?.available ? (
        children(page.rows, offset > 0 || page.hasMore)
      ) : (
        <div role="status" className={panel}>
          正在加载{label === "Case" ? " case " : "指标"}分页…
        </div>
      )}
      {(hasMore || offset > 0) && (
        <nav
          aria-label={`${label}分页`}
          className="mt-3 flex flex-wrap items-center justify-end gap-2 text-xs"
        >
          <button
            type="button"
            className={action}
            disabled={offset === 0}
            onClick={() => onChange(Math.max(0, offset - limit))}
          >
            上一页
          </button>
          <span>第 {Math.floor(offset / limit) + 1} 页</span>
          <button
            type="button"
            className={action}
            disabled={!hasMore || atLimit}
            onClick={() => onChange(offset + limit)}
          >
            下一页
          </button>
          {hasMore && atLimit && <span className={note}>已达到可翻页范围</span>}
        </nav>
      )}
    </>
  );
}

function Results({
  data,
  selectedCaseId,
  onSelectCase,
  caseOffset,
  metricOffset,
  onCasePageChange,
  onMetricPageChange,
}: Props) {
  const { run, casePageSize, metricPageSize } = data;
  const caseQuery = useCompressionBenchCases(
    run.runId,
    caseOffset,
    casePageSize,
  );
  const metricQuery = useCompressionBenchMetrics(
    run.runId,
    metricOffset,
    metricPageSize,
  );
  const casePage = caseOffset === 0 ? data.casePage : caseQuery.data;
  const metricPage = metricOffset === 0 ? data.metricPage : metricQuery.data;
  const id = useId();
  const tabRefs = useRef<HTMLButtonElement[]>([]);
  const [tab, setTab] = useState(selectedCaseId ? 1 : 0);
  const [chosen, setChosen] = useState("");
  const [caseFilter, setCaseFilter] = useState(emptyFilter);
  const [metricFilter, setMetricFilter] = useState(emptyFilter);
  const counts = [
    null,
    casePage?.available ? casePage.rows.length : null,
    metricPage?.available ? metricPage.rows.length : null,
  ];
  const onExport: ExportRows = (headers, rows) =>
    exportPage(run.runId, tabs[tab], headers, rows);
  function activate(index: number) {
    setTab(index);
    tabRefs.current[index]?.focus();
  }
  function drillDown(key: string) {
    setChosen(key);
    setCaseFilter({ ...emptyFilter, algorithm: key });
    activate(1);
  }
  return (
    <div className="@container min-w-0 space-y-4 text-sm text-foreground">
      <div
        role="tablist"
        aria-label="运行详情视图"
        className="flex gap-4 border-b border-border @md:gap-7"
      >
        {tabs.map((name, i) => (
          <button
            key={name}
            ref={(el) => {
              tabRefs.current[i] = el;
            }}
            type="button"
            id={`${id}-tab-${i}`}
            role="tab"
            aria-selected={tab === i}
            aria-controls={`${id}-panel-${i}`}
            tabIndex={tab === i ? 0 : -1}
            onClick={() => setTab(i)}
            onKeyDown={(e) => {
              const next = {
                Home: 0,
                End: 2,
                ArrowRight: (i + 1) % 3,
                ArrowLeft: (i + 2) % 3,
              }[e.key];
              if (next != null) {
                e.preventDefault();
                activate(next);
              }
            }}
            className="flex items-center gap-2 whitespace-nowrap border-b-2 border-transparent py-3 font-medium text-muted-foreground hover:text-foreground aria-selected:border-primary aria-selected:text-primary"
          >
            {name}
            {counts[i] != null && (
              <span
                aria-hidden="true"
                className="hidden rounded-full bg-muted px-2 py-0.5 text-xs @md:inline"
              >
                {counts[i]}
              </span>
            )}
          </button>
        ))}
      </div>
      {tabs.map((name, i) => (
        <div
          key={name}
          role="tabpanel"
          id={`${id}-panel-${i}`}
          aria-labelledby={`${id}-tab-${i}`}
          hidden={i !== tab}
        >
          {i === tab &&
            (tab === 2 ? (
              <Page
                label="指标"
                page={metricPage}
                offset={metricOffset}
                limit={metricPageSize}
                error={metricQuery.error}
                onChange={(offset) => {
                  setMetricFilter(emptyFilter);
                  onMetricPageChange(offset);
                }}
              >
                {(metrics, partial) => (
                  <MetricRecords
                    metrics={metrics}
                    partial={partial}
                    filter={metricFilter}
                    onFilter={setMetricFilter}
                    onExport={onExport}
                  />
                )}
              </Page>
            ) : (
              <Page
                label="Case"
                page={casePage}
                offset={caseOffset}
                limit={casePageSize}
                error={caseQuery.error}
                onChange={(offset) => {
                  setCaseFilter(emptyFilter);
                  onCasePageChange(offset);
                }}
              >
                {(cases, partial) =>
                  tab === 0 ? (
                    <>
                      <CompressionExperimentBenefit
                        cases={cases}
                        partial={partial}
                      />
                      <AlgorithmComparison
                        cases={cases}
                        partial={partial}
                        chosen={chosen}
                        onSelect={setChosen}
                        onCases={drillDown}
                        onExport={onExport}
                      />
                    </>
                  ) : (
                    <CaseDetails
                      cases={cases}
                      partial={partial}
                      filter={caseFilter}
                      onFilter={setCaseFilter}
                      selectedCaseId={selectedCaseId}
                      onSelectCase={onSelectCase}
                      onExport={onExport}
                    />
                  )
                }
              </Page>
            ))}
        </div>
      ))}
    </div>
  );
}

export default function ExperimentResults(props: Props) {
  return <Results key={props.data.run.runId} {...props} />;
}
