import { useMemo, useState, type ReactNode } from "react";
import type { CompressionBenchCase as Case } from "../../../api/hooks";
import type { ExportRows } from "./exportPage";
import {
  action,
  columns,
  display,
  fields,
  field,
  formatNumber,
  formatPercent,
  groupName,
  metricGroups,
  note,
  panel,
  summarize,
} from "./ExperimentResultsSupport";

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

export function Table({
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

export function AlgorithmComparison({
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
                  <th
                    scope="row"
                    aria-label={item.algorithmId ?? "—"}
                    className="font-medium"
                  >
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
