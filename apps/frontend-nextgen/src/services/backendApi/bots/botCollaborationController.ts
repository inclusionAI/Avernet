import { backendRequest } from '../httpClient';
import type { BackendApiEnvelope } from '../types';
import { userScopedParams } from './botController';

export interface BotEditorDto {
  id: number;
  user_id: string;
  user_name?: string | null;
  role: 'admin' | 'member';
}

export interface BotEditorRequestPolicyDto {
  auto_approve: boolean;
}

export interface BotEditorRequestCreatedDto {
  work_order_id: number;
  work_order_no: string;
  status: 'PENDING' | 'APPROVED';
}

const path = (botId: string) => `/openapi/v1/bots/${encodeURIComponent(botId)}/editors`;
const editorRequestPolicyPath = (botId: string) =>
  `/openapi/v1/bots/${encodeURIComponent(botId)}/editor-request-policy`;

export const botCollaborationController = {
  list: (botId: string) =>
    backendRequest<BackendApiEnvelope<{ total: number; items: BotEditorDto[] }>>(path(botId), {
      params: userScopedParams(),
    }),
  add: (botId: string, editorUserId: string, userName: string | undefined, role: BotEditorDto['role']) =>
    backendRequest<BackendApiEnvelope<BotEditorDto>>(path(botId), {
      method: 'POST',
      params: userScopedParams(),
      data: { editor_user_id: editorUserId, user_name: userName, role },
    }),
  update: (botId: string, editorId: number, role: BotEditorDto['role']) =>
    backendRequest<BackendApiEnvelope<BotEditorDto>>(`${path(botId)}/${editorId}`, {
      method: 'PATCH',
      params: userScopedParams(),
      data: { role },
    }),
  leave: (botId: string, ownerId: string) =>
    backendRequest<BackendApiEnvelope<{ deleted: boolean }>>(`${path(botId)}/me`, {
      method: 'DELETE',
      params: userScopedParams({ owner_id: ownerId }),
    }),
  remove: (botId: string, editorId: number) =>
    backendRequest(`${path(botId)}/${editorId}`, { method: 'DELETE', params: userScopedParams() }),
  requestAccess: (botId: string, ownerId: string, reason: string) =>
    backendRequest<BackendApiEnvelope<BotEditorRequestCreatedDto>>(
      `/openapi/v1/bots/${encodeURIComponent(botId)}/editor-requests`,
      {
        method: 'POST',
        params: userScopedParams({ owner_id: ownerId }),
        data: { reason },
        operation: 'request-bot-editor-access',
      },
    ),
  getEditorRequestPolicy: (botId: string) =>
    backendRequest<BackendApiEnvelope<BotEditorRequestPolicyDto>>(editorRequestPolicyPath(botId), {
      params: userScopedParams(),
    }),
  updateEditorRequestPolicy: (botId: string, autoApprove: boolean) =>
    backendRequest<BackendApiEnvelope<BotEditorRequestPolicyDto>>(editorRequestPolicyPath(botId), {
      method: 'PATCH',
      params: userScopedParams(),
      data: { auto_approve: autoApprove },
    }),
};
