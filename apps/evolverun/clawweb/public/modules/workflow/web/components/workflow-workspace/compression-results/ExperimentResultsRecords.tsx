import { useRef, useState, type ReactNode } from "react";
import type {
  CompressionBenchCase as Case,
  CompressionBenchMetric as Metric,
  CompressionBenchPage,
} from "../../../api/hooks";
import type { ExportRows } from "./exportPage";
import { Table } from "./ExperimentResultsAnalysis";
import {
  action,
  field,
  formatNumber,
  groupKey,
  groupName,
  note,
  panel,
  statusLabel,
  MAX_OFFSET,
  columns,
  display,
  fields,
  type Props,
} from "./ExperimentResultsSupport";

export const emptyFilter = { query: "", algorithm: "", kind: "" };
type Filters = typeof emptyFilter;
type RecordProps = {
  filter: Filters;
  onFilter: (filter: Filters) => void;
  partial: boolean;
  onExport: ExportRows;
};

export function Tools({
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

export function CaseDetails({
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

export function MetricRecords({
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

export function Page<T>({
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
