import type { BotEditorCli, BotEditorCliState } from '@/domain/botEditor';
import {
  botWorkshopCliController as controller,
  type SetCliDto,
} from '@/services/backendApi/bots/botWorkshopCliController';
import { BackendRequestError } from '@/services/backendApi/httpClient';
import { isEnvelopeFailure, type BackendApiEnvelope } from '@/services/backendApi/types';

function mapCli(item: SetCliDto): BotEditorCli {
  return {
    code: item.cli_code,
    name: item.name || item.cli_code,
    command: item.command || undefined,
    description: item.description || undefined,
    version: item.version || undefined,
  };
}

function membershipError(error: unknown): unknown {
  const payload = error instanceof BackendRequestError ? error.data : error;
  if (typeof payload !== 'object' || payload === null) return error;
  const envelope = payload as BackendApiEnvelope<{ error_code?: string }>;
  const codes = [String(envelope.code), envelope.data?.error_code];
  if (codes.includes('409203') || codes.includes('RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET')) {
    return new Error('该 CLI 已属于其他能力集，请先从原能力集移除。');
  }
  if (codes.includes('409201') || codes.includes('RESOURCE_DIRECT_ACTIVE')) {
    return new Error('该 CLI 已单独安装并占用（Direct），请先解除单独安装后再加入能力集。');
  }
  if (codes.includes('409210') || codes.includes('RESOURCE_MANAGED_BY_PLATFORM_POLICY')) {
    return new Error('该 CLI 由默认能力集策略管理，无法添加到所选能力集。');
  }
  return error;
}

export class CliEngineOutdatedError extends Error {
  constructor(message = '当前 Bot 引擎版本过旧，暂不支持 CLI 管理，请重启或升级引擎后重试。') {
    super(message);
    this.name = 'CliEngineOutdatedError';
  }
}

export class CliEngineUnsupportedError extends Error {
  constructor(message = '当前 Bot 引擎不支持 CLI 管理。') {
    super(message);
    this.name = 'CliEngineUnsupportedError';
  }
}

// 501001 is the bot's engine type answer: this bot will never run acli, so the
// CLI affordances belong hidden, not retried. The status alone cannot say it —
// an unconfigured market also answers 501 (code 501000) and that one the page
// must keep showing as a reloadable load failure.
export function isCliEngineUnsupportedError(error: unknown): boolean {
  if (error instanceof CliEngineUnsupportedError) return true;
  const payload = error instanceof BackendRequestError ? error.data : error;
  if (typeof payload !== 'object' || payload === null) return false;
  const envelope = payload as BackendApiEnvelope<unknown>;
  return Number(envelope.code) === 501001;
}

export function isCliEngineOutdatedError(error: unknown): boolean {
  if (error instanceof CliEngineOutdatedError) return true;
  const payload = error instanceof BackendRequestError ? error.data : error;
  if (typeof payload !== 'object' || payload === null) return false;
  const envelope = payload as BackendApiEnvelope<{ code?: unknown }>;
  return Number(envelope.code) === 409000 && envelope.data?.code === 'engine_outdated';
}

function read<T>(response: BackendApiEnvelope<T>): T {
  if (isEnvelopeFailure(response) || response.data === undefined || response.data === null) {
    throw new Error(response.message || 'CLI 接口未返回数据');
  }
  return response.data;
}

export const botWorkshopCliService = {
  async searchMarket(keyword: string, page: number) {
    const result = read(await controller.searchMarket(keyword, page));
    return { items: result.items.map(mapCli), hasMore: result.has_more };
  },
  async listMembers(botId: string, setId: string, ownerId?: string) {
    return read(await controller.listMembers(botId, setId, ownerId)).map(mapCli);
  },
  async setMembership(botId: string, setId: string, code: string, present: boolean, ownerId?: string) {
    let response;
    try {
      response = await controller.setMembership(botId, setId, code, present, ownerId);
    } catch (error) {
      throw present ? membershipError(error) : error;
    }
    if (isEnvelopeFailure(response)) {
      const error = membershipError(response);
      throw error instanceof Error ? error : new Error(response.message || 'CLI 能力集更新失败');
    }
  },
  async listStates(botId: string, serviceBot: boolean, ownerId?: string): Promise<BotEditorCliState[]> {
    const response = await controller.listStates(botId, serviceBot, ownerId);
    if (isCliEngineOutdatedError(response)) throw new CliEngineOutdatedError();
    if (isCliEngineUnsupportedError(response)) throw new CliEngineUnsupportedError();
    return read(response).map((item) => ({
      ...mapCli({ cli_code: item.cli_code, name: item.cli_name, description: item.cli_desc, command: item.command }),
      identity: item.identity_mode,
      isDefault: item.default,
      desired: item.desired,
      installed: item.installed,
      legacyRuntime: item.legacy_runtime === true,
      status: item.delivery_status ?? undefined,
      lastError: item.last_error ?? undefined,
      lastOperationId: item.last_operation_id ?? undefined,
    }));
  },
  async retry(botId: string, code: string, serviceBot: boolean, ownerId?: string) {
    const result = await controller.retry(botId, code, serviceBot, ownerId);
    if (isEnvelopeFailure(result)) throw new Error(result.message || 'CLI 重试失败');
  },
  async updateCallType(botId: string, code: string, callType: 'owner' | 'caller', ownerId?: string) {
    return read(await controller.updateCallType(botId, code, callType, ownerId)).call_type;
  },
};
