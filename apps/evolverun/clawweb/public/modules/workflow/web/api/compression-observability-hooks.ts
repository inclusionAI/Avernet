import { useQuery } from "@tanstack/react-query";
import {
  asRecord,
  buildSummary,
  extractObservations,
  readCompressionEndpoint,
  type CompressionDashboardParams,
  type CompressionDashboardResult,
  type CompressionReadResult,
} from "./compression-observability-model";

const RUN_COMPRESSION_EVENT_LIMIT = 500;

export function useRunCompression(flowId: string) {
  return useQuery<CompressionReadResult>({
    queryKey: ["run-compression", flowId],
    queryFn: async () => {
      // Live events can shift offsets between reads. Use a single bounded page.
      const payload = await readCompressionEndpoint(
        `/api/runs/${encodeURIComponent(flowId)}/compression?limit=${RUN_COMPRESSION_EVENT_LIMIT}`,
      );
      const page = asRecord(payload);
      if (page?.available === false) {
        return {
          available: false,
          events: [],
          reason: String(page.reason ?? "当前 ClawWeb 未提供上下文压缩观测 API"),
        };
      }
      return {
        available: true,
        events: extractObservations(payload),
        truncated: page?.hasMore === true,
      };
    },
    enabled: Boolean(flowId),
    staleTime: 15_000,
  });
}

export function useCompressionDashboard(
  params: CompressionDashboardParams,
): ReturnType<typeof useQuery<CompressionDashboardResult>>;
export function useCompressionDashboard(
  from: number,
  to: number,
): ReturnType<typeof useQuery<CompressionDashboardResult>>;
export function useCompressionDashboard(
  paramsOrFrom: CompressionDashboardParams | number,
  legacyTo?: number,
) {
  const params: CompressionDashboardParams =
    typeof paramsOrFrom === "number"
      ? { from: paramsOrFrom, to: legacyTo ?? paramsOrFrom }
      : paramsOrFrom;
  const { workflowId, from, to } = params;

  return useQuery<CompressionDashboardResult>({
    queryKey: ["compression-dashboard", workflowId ?? null, from, to],
    queryFn: async () => {
      const query = new URLSearchParams({ from: String(from), to: String(to) });
      if (workflowId) query.set("workflowId", workflowId);
      const payload = await readCompressionEndpoint(
        `/api/compression/overview?${query.toString()}`,
      );
      if (
        payload &&
        typeof payload === "object" &&
        (payload as Record<string, unknown>).available === false
      ) {
        return {
          available: false,
          summary: buildSummary([], payload),
          reason: String(
            (payload as Record<string, unknown>).reason ??
              "当前 ClawWeb 未提供上下文压缩聚合 API",
          ),
        };
      }
      const events = extractObservations(payload);
      return { available: true, summary: buildSummary(events, payload) };
    },
    enabled: Number.isFinite(from) && Number.isFinite(to),
    staleTime: 30_000,
  });
}
