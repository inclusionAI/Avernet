import {
  createLocalBot,
  getLocalDirectory,
  getLocalStartProgress,
  listLocalDevices,
  openLocalFolder,
  pollLocalAuthorization,
  type LocalBotCreateRequest,
} from '@/services/backendApi/bots/localBotController';
import { mapBotDto } from './botMapper';
import type { DesktopBotStartProgressData } from './desktopStartProgress';
import type { BotCreateAuthorizationPollResult, BotCreateInput, BotCreateResult } from './types';

export interface DesktopDevice {
  id: string;
  name: string;
  status: string;
}

export type LocalStartProgressWaitingState = 'waiting_device' | 'waiting_daemon';

/** 后端 start-progress 透传数据；`state` 是 AgentClaw 在「未就绪」时合成的展示语义字段。 */
export type LocalStartProgressData = DesktopBotStartProgressData;

const WAITING_MESSAGES: Record<LocalStartProgressWaitingState, string> = {
  waiting_device: '未启动：等待设备就绪',
  waiting_daemon: '等待中：本地服务尚未就绪',
};

const WAITING_DEVICE_ERROR_CODES = new Set(['NO_DEVICES_FOUND', 'NO_ACTIVE_DEVICES']);
const WAITING_DAEMON_ERROR_CODES = new Set([
  'PROGRESS_FETCH_FAILED',
  'MACHINE_NOT_FOUND',
  'MACHINE_OFFLINE',
  'MACHINE_NOT_CONNECTED',
  'COMMAND_TIMEOUT',
  'DAEMON_NOT_READY',
  'DEVICE_UNAVAILABLE',
]);

function waitingProgress(state: LocalStartProgressWaitingState): LocalStartProgressData {
  return { progress: '0', state, message: WAITING_MESSAGES[state] };
}

function collectErrorCodes(error: unknown): string[] {
  const codes = new Set<string>();
  const visit = (value: unknown, depth: number) => {
    if (!value || typeof value !== 'object' || depth > 2) return;
    const record = value as Record<string, unknown>;
    for (const key of ['error', 'error_code', 'errorCode', 'code']) {
      const candidate = record[key];
      if (typeof candidate === 'string' && candidate.trim()) codes.add(candidate.trim().toUpperCase());
    }
    const nestedError = record.error;
    if (nestedError && typeof nestedError === 'object') {
      const code = (nestedError as Record<string, unknown>).code;
      if (typeof code === 'string' && code.trim()) codes.add(code.trim().toUpperCase());
    }
    visit(record.detail, depth + 1);
    visit(record.data, depth + 1);
  };
  visit((error as Error & { data?: unknown }).data, 0);
  return Array.from(codes);
}

/**
 * 把「尚未启动 / 暂不可用」类查询失败折叠成 0% 等待态，保持轮询；
 * 仅将 404 终态、500、501 非 LOCAL 等不可恢复错误继续抛出。
 */
function startProgressWaitingState(error: unknown): LocalStartProgressData | undefined {
  if (!(error instanceof Error)) return undefined;
  if (error.name === 'AceLoginRedirectError' || error.name === 'AbortError') return undefined;

  const status = (error as Error & { status?: unknown }).status;
  if (typeof status === 'number') {
    const codes = collectErrorCodes(error);
    if (status === 503) return waitingProgress('waiting_device');
    if (status === 504) return waitingProgress('waiting_daemon');
    if (status === 404) {
      return codes.some((code) => WAITING_DEVICE_ERROR_CODES.has(code)) ? waitingProgress('waiting_device') : undefined;
    }
    if (status === 501) {
      return codes.some((code) => WAITING_DAEMON_ERROR_CODES.has(code)) ? waitingProgress('waiting_daemon') : undefined;
    }
    return undefined;
  }

  // fetch 网络层失败没有 HTTP 状态，按暂不可用继续轮询；认证/取消错误已在上面排除。
  return error instanceof TypeError ? waitingProgress('waiting_daemon') : undefined;
}

export function localCreateRequest(input: BotCreateInput): LocalBotCreateRequest {
  if (!['openclaw', 'hermes'].includes(input.engine)) throw new Error('本地 Bot 仅支持 OpenClaw 和 Hermes');
  if (!input.local?.machineId || !input.local.mountPath) throw new Error('请选择设备并等待工作目录就绪');
  return {
    bot_name: input.name.trim(),
    bot_desc: input.description.trim(),
    engine: input.engine,
    machine_id: input.local.machineId,
    mount_path: input.local.mountPath,
  };
}
export const localBotService = {
  async devices(): Promise<DesktopDevice[]> {
    const items: DesktopDevice[] = [];
    for (let page = 1; ; page += 1) {
      const response = await listLocalDevices(page);
      if (!response.data) throw new Error('设备接口未返回数据');
      items.push(
        ...response.data.items.map((d) => ({
          id: d.machine_id,
          name: d.machine_name || d.hostname || d.machine_id,
          status: d.status,
        })),
      );
      if (items.length >= response.data.total) return items;
      if (!response.data.items.length) throw new Error('设备列表分页不完整，请刷新');
    }
  },
  async directory(machineId: string) {
    const response = await getLocalDirectory(machineId);
    if (!response.data?.absolute_path) throw new Error('设备未返回有效工作目录');
    return response.data.absolute_path;
  },
  async create(input: BotCreateInput): Promise<BotCreateResult> {
    const request = localCreateRequest(input);
    const response = await createLocalBot(request);
    const dto = response.data;
    if (!dto) throw new Error('创建接口未返回 Bot 数据');
    if ('iframe_url' in dto || 'redirect_url' in dto) {
      const botId = typeof dto.bot_id === 'string' ? dto.bot_id : '';
      const iframeUrl = typeof dto.iframe_url === 'string' ? dto.iframe_url : '';
      const redirectUrl = typeof dto.redirect_url === 'string' ? dto.redirect_url : '';
      if (!botId || (!iframeUrl && !redirectUrl)) throw new Error('授权信息不完整');
      return { type: 'authorization_required', botId, iframeUrl, redirectUrl, request };
    }
    return { type: 'created', bot: mapBotDto({ ...dto, bot_type: 'desktop' }).item };
  },
  async poll(botId: string, request: LocalBotCreateRequest): Promise<BotCreateAuthorizationPollResult> {
    const response = await pollLocalAuthorization(botId, request);
    const dto = response.data;
    if (!dto?.status) throw new Error('授权接口未返回状态');
    return {
      status: dto.status,
      message: dto.message,
      bot: dto.bot ? mapBotDto({ ...dto.bot, bot_type: 'desktop' }, botId).item : undefined,
    };
  },
  async progress(botId: string): Promise<LocalStartProgressData> {
    try {
      const response = await getLocalStartProgress(botId);
      if (!response.data) return waitingProgress('waiting_daemon');
      return response.data as LocalStartProgressData;
    } catch (error) {
      const waiting = startProgressWaitingState(error);
      if (waiting) return waiting;
      throw error;
    }
  },
  openFolder: openLocalFolder,
};
