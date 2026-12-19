import type { BotCliDeliveryStatus } from '@/domain/botEditor';
import { backendRequest } from '../httpClient';
import type { BackendApiEnvelope, BackendUnknownRecord } from '../types';
import { userScopedParams } from './botController';

export interface SetCliDto {
  cli_code: string;
  name?: string | null;
  description?: string | null;
  command?: string | null;
  version?: string | null;
}

export interface BotCliStateDto {
  cli_code: string;
  cli_name: string;
  cli_desc: string;
  command?: string | null;
  identity_mode: 'owner' | 'caller';
  default: boolean;
  desired?: boolean;
  installed?: boolean;
  legacy_runtime?: boolean;
  delivery_status?: BotCliDeliveryStatus | null;
  last_error?: string | null;
  last_operation_id?: string | null;
}

const botPath = (botId: string) => `/openapi/v1/bots/${encodeURIComponent(botId)}`;
const setClis = (botId: string, setId: string) => `${botPath(botId)}/skill-sets/${encodeURIComponent(setId)}/clis`;
const cliPath = (botId: string, code: string) => `${botPath(botId)}/clis/${encodeURIComponent(code)}`;
const request = <T>(
  url: string,
  method: string,
  params: BackendUnknownRecord,
  data?: unknown,
  suppressErrorNotification = true,
) =>
  backendRequest<BackendApiEnvelope<T>>(url, {
    method,
    params: userScopedParams(params),
    data,
    suppressErrorNotification,
  });

export const botWorkshopCliController = {
  searchMarket: (keyword: string, page: number) =>
    request<{ items: SetCliDto[]; total: number; has_more: boolean }>('/openapi/v1/bots/market/clis', 'GET', {
      keyword,
      page_no: page,
      page_size: 20,
    }),
  listMembers: (botId: string, setId: string, ownerId?: string) =>
    request<SetCliDto[]>(setClis(botId, setId), 'GET', { owner_id: ownerId }),
  setMembership: (botId: string, setId: string, code: string, present: boolean, ownerId?: string) =>
    request(
      `${setClis(botId, setId)}/${encodeURIComponent(code)}`,
      present ? 'PUT' : 'DELETE',
      { owner_id: ownerId },
      undefined,
      present,
    ),
  listStates: (botId: string, serviceBot: boolean, ownerId?: string) =>
    request<BotCliStateDto[]>(`${botPath(botId)}/clis`, 'GET', {
      owner_id: ownerId,
      stage: serviceBot ? 'draft' : undefined,
    }),
  retry: (botId: string, code: string, serviceBot: boolean, ownerId?: string) =>
    request(
      `${cliPath(botId, code)}/retry`,
      'POST',
      { owner_id: ownerId, stage: serviceBot ? 'draft' : undefined },
      undefined,
      false,
    ),
  updateCallType: (botId: string, code: string, callType: 'owner' | 'caller', ownerId?: string) =>
    request<{ call_type: 'owner' | 'caller' }>(
      `${cliPath(botId, code)}/call-type`,
      'PATCH',
      { owner_id: ownerId },
      { call_type: callType },
      false,
    ),
};
