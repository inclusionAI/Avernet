import { MonitoringError, type MonitoringTarget } from './contracts.js';
import type { DirectoryScope, MonitoringPrincipal, MonitoringSpaceSettings } from './directory-contracts.js';
import { parseSpaceId, parseWindow, queryKeys } from './browser-validation.js';

export type MonitoringRecordStatus = 'not_created' | 'not_needed' | 'running' | 'waiting_owner' | 'waiting_effect' | 'completed' | 'failed' | 'canceled';
export type MonitoringRecordEffect = 'recovered' | 'not_recovered' | 'unknown' | 'not_intervened';
export type MonitoringRecord = {
  recordId: string; diagnosisId: string | null; taskId: string | null;
  botId: string; entityId: string; env: string; botName?: string; sessionKey: string | null;
  conclusion: string; diagnosedAtMs: number | null; createdAtMs: number | null;
  status: MonitoringRecordStatus; phase: string | null; effect: MonitoringRecordEffect | null;
  completionReason: string | null; overview: string;
};
export type MonitoringRecordDetail = MonitoringRecord & { businessDiagnosis: string | null; systemDiagnosis: string | null };
export type MonitoringRecordQuery = {
  spaceId: string; botId: string; env: string; status: string; conclusion: string; effect: string;
  needsOwner?: boolean;
  succeeded?: boolean;
  startMs: number | null; endMs: number | null; page: number; pageSize: number;
};
export type MonitoringRecordPage = { items: MonitoringRecord[]; total: number; page: number; pageSize: number; conclusions: string[] };
/** Read-only projection. Recovery effects are the latest reported result, never inferred from task status. */
export interface MonitoringRecordsStore {
  list(targets: readonly MonitoringTarget[], ownerId: string, query: MonitoringRecordQuery): Promise<MonitoringRecordPage>;
  detail(targets: readonly MonitoringTarget[], ownerId: string, recordId: string): Promise<MonitoringRecordDetail | null>;
}
export interface MonitoringRecordsApi {
  list(principal: MonitoringPrincipal, query: Record<string, unknown>): Promise<MonitoringRecordPage>;
  detail(principal: MonitoringPrincipal, recordId: string, query: Record<string, unknown>): Promise<MonitoringRecordDetail>;
}
export function parseMonitoringRecordsQuery(input: Record<string, unknown>, now: number): MonitoringRecordQuery {
  queryKeys(input, ['spaceId', 'botId', 'env', 'status', 'conclusion', 'effect', 'needsOwner', 'succeeded', 'start', 'end', 'page', 'pageSize']);
  const spaceId = parseSpaceId(input.spaceId);
  const page = Number(input.page ?? 1), pageSize = Number(input.pageSize ?? 20);
  const botId = String(input.botId ?? ''), env = String(input.env ?? ''), status = String(input.status ?? '');
  const conclusion = String(input.conclusion ?? ''), effect = String(input.effect ?? '');
  if (!spaceId || !Number.isSafeInteger(page) || page < 1 || page > 100000 || ![10, 20, 50].includes(pageSize)
    || botId.length > 255 || conclusion.length > 300 || !['', 'dev', 'pre', 'prod', 'gray'].includes(env)
    || !['', 'not_created', 'not_needed', 'running', 'waiting_owner', 'waiting_effect', 'completed', 'failed', 'canceled'].includes(status)
    || ['needsOwner', 'succeeded'].some(key => input[key] !== undefined && input[key] !== 'true' && input[key] !== 'false')
    || !['', 'recovered', 'not_recovered', 'unknown', 'not_intervened'].includes(effect)) {
    throw new MonitoringError('INVALID_EVENT', '诊断自愈查询条件无效。');
  }
  const window = input.start === undefined && input.end === undefined ? { startMs: null, endMs: null } : parseWindow(input, now);
  return { spaceId, page, pageSize, botId, env, status, conclusion, effect, ...window,
    ...(input.needsOwner === 'true' ? { needsOwner: true } : {}),
    ...(input.succeeded === 'true' ? { succeeded: true } : {}) };
}
export function createMonitoringRecordsService(store: MonitoringRecordsStore, spaces: MonitoringSpaceSettings | undefined,
  scope: DirectoryScope, now: () => number = Date.now): MonitoringRecordsApi {
  async function targets(p: MonitoringPrincipal, spaceId: string) {
    if (!p.isAuthenticated || !p.staffId?.trim()) throw new MonitoringError('UNAUTHENTICATED', '请先登录。');
    if (p.tenant !== scope.tenant || !p.allowedTargetEnvs.length || p.allowedTargetEnvs.some(env => !scope.allowedTargetEnvs.includes(env))) {
      throw new MonitoringError('FORBIDDEN', '无权访问此监控范围。');
    }
    if (!spaces) throw new MonitoringError('NOT_READY', '空间诊断自愈查询尚未就绪。');
    // Match the current task-list ownership policy; space membership alone does not grant another Owner's records.
    return (await spaces.listBots(p, spaceId)).filter(bot => bot.ownerId === p.staffId && p.allowedTargetEnvs.includes(bot.env));
  }
  return {
    async list(p, input) {
      const query = parseMonitoringRecordsQuery(input, now());
      const bots = await targets(p, query.spaceId);
      const page = await store.list(bots, p.staffId, query);
      const names = new Map(bots.map(bot => [JSON.stringify([bot.botId, bot.ownerId, bot.env]), bot.botName]));
      return { ...page, items: page.items.map(item => ({ ...item, botName: names.get(JSON.stringify([item.botId, item.entityId, item.env])) })) };
    },
    async detail(p, recordId, input) {
      queryKeys(input, ['spaceId']);
      const spaceId = parseSpaceId(input.spaceId);
      if (!spaceId || !recordId || recordId.length > 300) throw new MonitoringError('INVALID_EVENT', '记录或空间标识无效。');
      const bots = await targets(p, spaceId);
      const record = await store.detail(bots, p.staffId, recordId);
      if (!record) throw new MonitoringError('BOT_NOT_FOUND', '记录不存在或无权访问。');
      const botName = bots.find(bot => bot.botId === record.botId && bot.ownerId === record.entityId && bot.env === record.env)?.botName;
      return { ...record, ...(botName ? { botName } : {}) };
    },
  };
}
