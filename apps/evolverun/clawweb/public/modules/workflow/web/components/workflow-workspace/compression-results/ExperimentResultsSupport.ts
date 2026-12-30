import type {
  CompressionBenchCase as Case,
  CompressionBenchDetail,
} from "../../../api/hooks";
export type Props = {
  data: Extract<CompressionBenchDetail, { available: true }>;
  selectedCaseId?: string;
  onSelectCase: (caseId: string) => void;
  caseOffset: number;
  metricOffset: number;
  onCasePageChange: (offset: number) => void;
  onMetricPageChange: (offset: number) => void;
};

export const MAX_OFFSET = 100_000;
export const tabs = ["算法对比", "Case 明细", "指标记录"] as const;
export const panel = "min-w-0 rounded-xl border border-border bg-card p-4";
export const field =
  "h-8 min-w-0 max-w-full rounded-md border border-input bg-background px-2 text-xs text-foreground focus-visible:outline-ring";
export const action =
  "rounded-md px-2 py-1 font-medium text-primary hover:bg-primary/10 disabled:opacity-50";
export const note = "text-xs leading-5 text-muted-foreground";
export const formatNumber = (value: number | null | undefined) =>
  value == null
    ? "—"
    : value.toLocaleString("zh-CN", { maximumFractionDigits: 6 });
export const formatPercent = (value: number | null) =>
  value == null ? "—" : `${(value * 100).toFixed(1)}%`;
export const formatMs = (value: number) => `${formatNumber(value)} ms`;
export const tokenRetention = (item: Case) =>
  item.inputTokens != null && item.inputTokens > 0 && item.outputTokens != null
    ? item.outputTokens / item.inputTokens
    : null;
export const groupKey = (item: Case) =>
  JSON.stringify([
    item.arm ?? null,
    item.algorithmId,
    item.algorithmVersion ?? null,
    item.splitName ?? null,
  ]);
export const groupName = (item: Case) =>
  `${item.arm ? `${item.arm} · ` : ""}${item.algorithmId ?? "—"} ${item.algorithmVersion ?? "—"} · Split: ${item.splitName ?? "—"}`;

export function statusLabel(status: string | null | undefined) {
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

export const columns = {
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
export const fields = Object.keys(columns) as Field[];
export const metricGroups: Record<string, Field[]> = {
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

export function display(key: Field, value: number | null | undefined) {
  const column = columns[key];
  return value == null
    ? "—"
    : "format" in column
      ? column.format(value)
      : formatNumber(value);
}

export function summarize(cases: Case[]) {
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
