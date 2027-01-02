import { backendRequest, type BackendRequestOptions } from '@/services/backendApi/httpClient';
import type { BackendApiEnvelope } from '@/services/backendApi/types';

export interface Config {
  config_version: 1;
  name?: string;
  target: { type: 'bot' | 'aicoding'; bot_id?: string; version?: string; scope: string[] | Record<string, string[]> };
  strategy: { ref: string; goal?: string; params?: Record<string, unknown> };
  inputs: {
    dataset?: string | { dataset_id: string; version_id?: string };
    include_sessions?: boolean;
    include_feedback?: boolean;
    include_candidates?: boolean;
    evaluation_id?: string;
  };
  evaluation: { enabled: boolean; profile_ref?: string; mode?: string };
  budget: { max_rounds: number };
  early_stop?: { consecutive_no_change?: number; stop_on_all_passed?: boolean };
  delivery?: {
    auto_apply_best_to_draft?: boolean;
    create_pr_after_approval?: boolean;
    min_passed_gain?: number;
    min_judge_gain?: number;
    max_regressions?: number;
  };
}
export type Preset = {
  preset_id: string;
  version: number;
  name: string;
  config: Config;
  etag: string;
  created_at: string;
};
export type Score = {
  passed: number;
  total: number;
  round: number;
  judge_mean?: number;
  gate?: string;
  run_id: string;
  candidate_id: string;
  evaluation_id: string;
};
export type Row = {
  run_id: string;
  round: number;
  status: string;
  stage: string;
  candidate_id?: string;
  score?: Score;
  outcome?: string;
  error?: { code?: string } | null;
};
export interface Task extends Row {
  task_id: string;
  name?: string;
  kind: 'repo' | 'bot';
  bot_id?: string;
  version?: string;
  strategy_ref: string;
  max_rounds: number;
  started_at: string;
  selection_final?: boolean;
  best_candidate?: Score;
  loop_status?: string;
  delivery_decision?: {
    eligible: boolean;
    explanation: string;
    baseline?: { passed: number; judge_mean?: number };
    paired_baseline?: { passed: number; judge_mean?: number };
    auto_apply?: boolean;
  };
  draft_only?: boolean;
  create_pr_after_approval?: boolean;
  review_status: string;
  delivery_status: string;
  auto_draft?: { status: string; reason?: string };
  delivery?: {
    url?: string;
    status: string;
    code?: string;
    error_code?: string;
    version?: number;
    draft_version?: number;
    editor_verified?: boolean;
    at?: string;
    repositories?: Record<string, { url: string }>;
  };
  review?: { reason: string; decision: string };
  config?: Config;
  rounds?: Row[];
  trend?: (Score | null)[];
  passed_delta?: number;
}
export type Capabilities = { experiments?: string[]; publisher: boolean; operator: boolean; pr_delivery: boolean };
export interface Page<T> {
  items: T[];
  next_cursor?: string;
  total: number;
  capabilities?: Capabilities;
  incomplete_chains?: number;
}
export const esc = encodeURIComponent;
export async function request<T>(path: string, options: BackendRequestOptions = {}): Promise<T> {
  const response = await backendRequest<BackendApiEnvelope<T>>('/openapi/v1/rsi/' + path, {
    injectUserId: false,
    retryOnTransient: false,
    suppressErrorNotification: true,
    ...options,
  });
  if (![200000, 201000, 202000].includes(Number(response.code)) || response.data === undefined)
    throw new Error(response.message || '未收到有效的 RSI 响应');
  return response.data;
}
export async function list<T>(path: string, signal?: AbortSignal): Promise<Page<T>> {
  const result = await request<Page<T>>(path, { params: { limit: 100 }, signal });
  if (!Array.isArray(result.items)) throw new Error('列表响应缺少数据项');
  let cursor = result.next_cursor;
  const items = [...result.items];
  while (cursor && items.length < 1000) {
    const more = await request<Page<T>>(path, { params: { limit: 100, cursor }, signal });
    if (!Array.isArray(more.items)) throw new Error('分页响应缺少数据项');
    items.push(...more.items);
    cursor = more.next_cursor;
  }
  return { ...result, items, next_cursor: cursor };
}
