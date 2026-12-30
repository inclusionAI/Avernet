import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import type { BotDomain } from '@/domain/botWorkshop';
import { addSpaceMember, createSpace, listSpaceMembers, listSpaces } from '@/services/backendApi/admin/spaceController';
import { botCollaborationController } from '@/services/backendApi/bots/botCollaborationController';
import { changeBotSpace } from '@/services/backendApi/bots/botController';
import { BackendRequestError } from '@/services/backendApi/httpClient';
import { isEnvelopeFailure } from '@/services/backendApi/types';

/** The applicant already has a pending editor request; no new request was created. */
export class BotEditorRequestPendingError extends Error {}

export interface BotSpaceOption {
  id: number;
  name: string;
  type: string;
}
export interface BotCollaborator {
  id: number;
  userId: string;
  name: string;
  role: 'admin' | 'member';
}
export interface BotSpaceMember {
  userId: string;
  name: string;
}
export interface BotEditorRequestResult {
  status: 'approved' | 'pending';
  workOrderId: number;
  workOrderNo: string;
}

const memberCache = new Map<string, { expires: number; members: BotSpaceMember[] }>();

function mapCollaborator(item: { id: number; user_id: string; user_name?: string | null; role: 'admin' | 'member' }) {
  return { id: item.id, userId: item.user_id, name: item.user_name || item.user_id, role: item.role };
}

export const botManagementService = {
  async listSpaces(userId: string): Promise<BotSpaceOption[]> {
    const response = await listSpaces({ user_id: userId, page_no: 1, page_size: 100, scope: 'accessible' });
    return (response.data?.items ?? []).flatMap((raw) => {
      const id = Number(raw.space_id ?? raw.id);
      if (!Number.isFinite(id)) return [];
      return [{ id, name: String(raw.space_name ?? raw.name ?? `空间 ${id}`), type: String(raw.space_type ?? '') }];
    });
  },
  async changeSpace(bot: BotDomain, spaceId: number, userId: string) {
    const response = await changeBotSpace(bot.id, spaceId, userId);
    if (isEnvelopeFailure(response)) throw new Error(response.message || '变更空间失败');
  },
  async createTeamSpace(name: string, userId: string): Promise<BotSpaceOption> {
    const spaceName = name.trim();
    if (!spaceName) throw new Error('请输入新团队名称');
    const response = await createSpace({ space_name: spaceName }, { user_id: userId });
    if (isEnvelopeFailure(response)) throw new Error(response.message || '创建团队失败');
    const raw = response.data;
    const id = Number(raw?.space_id ?? raw?.id);
    if (!raw || !Number.isFinite(id)) throw new Error('创建团队接口未返回有效空间');
    return { id, name: String(raw.space_name ?? raw.name ?? spaceName), type: String(raw.space_type ?? 'TEAM') };
  },
  async listCollaborators(botId: string) {
    const response = await botCollaborationController.list(botId);
    if (isEnvelopeFailure(response)) throw new Error(response.message || '加载协作者失败');
    return (response.data?.items ?? []).map(mapCollaborator);
  },
  async addMigrationMember(spaceId: number, member: BotSpaceMember, userId: string) {
    memberCache.delete(`${userId}:${spaceId}`);
    const response = await addSpaceMember(spaceId, {
      member_user_id: member.userId,
      member_user_name: member.name,
      role: 'MEMBER',
    }, { user_id: userId });
    if (isEnvelopeFailure(response)) throw new Error(response.message || '添加空间成员失败');
  },
  async listSpaceMembers(spaceId: string, userId: string, refresh = false): Promise<BotSpaceMember[]> {
    const key = `${userId}:${spaceId}`;
    const cached = memberCache.get(key);
    if (!refresh && cached && cached.expires > Date.now()) return cached.members;
    const members: BotSpaceMember[] = [];
    for (let page = 1; ; page += 1) {
      const response = await listSpaceMembers(spaceId, { user_id: userId, page_no: page, page_size: 100 });
      if (isEnvelopeFailure(response)) throw new Error(response.message || '加载空间成员失败');
      const items = response.data?.items ?? [];
      members.push(
        ...items.flatMap((raw) => {
          const id = String(raw.user_id ?? '').trim();
          if (!id) return [];
          return [{ userId: id, name: String(raw.display_name || raw.user_name || id) }];
        }),
      );
      if (items.length < 100 || members.length >= (response.data?.total ?? 0)) break;
    }
    memberCache.set(key, { expires: Date.now() + 60_000, members });
    return members;
  },
  async fillOwnerNames(items: BotDomain[], userId?: string): Promise<BotDomain[]> {
    if (!userId) return items;
    const spaceIds = [
      ...new Set(items.filter((item) => item.spaceKind === 'team' && item.spaceId).map((item) => item.spaceId!)),
    ];
    const groups = await Promise.all(
      spaceIds.map(async (id) => {
        try {
          return [id, await this.listSpaceMembers(id, userId)] as const;
        } catch {
          return [id, [] as BotSpaceMember[]] as const;
        }
      }),
    );
    const membersBySpace = new Map(groups);
    return items.map((item) => ({
      ...item,
      ownerName:
        item.ownerName ??
        membersBySpace.get(item.spaceId ?? '')?.find((member) => member.userId === item.ownerId)?.name,
    }));
  },
  async addCollaborator(botId: string, userId: string, name: string | undefined, role: BotCollaborator['role']) {
    const response = await botCollaborationController.add(botId, userId, name, role);
    if (isEnvelopeFailure(response)) throw new Error(response.message || '添加协作者失败');
    if (!response.data) throw new Error('添加成员接口未返回成员信息');
    return mapCollaborator(response.data);
  },
  async getEditorRequestPolicy(botId: string): Promise<boolean> {
    const response = await botCollaborationController.getEditorRequestPolicy(botId);
    if (isEnvelopeFailure(response)) throw new Error(response.message || '编辑权限申请策略加载失败');
    return Boolean(response.data?.auto_approve);
  },
  async updateEditorRequestPolicy(botId: string, autoApprove: boolean): Promise<boolean> {
    const response = await botCollaborationController.updateEditorRequestPolicy(botId, autoApprove);
    if (isEnvelopeFailure(response)) throw new Error(response.message || '编辑权限申请策略更新失败');
    return response.data?.auto_approve ?? autoApprove;
  },
  async updateCollaborator(botId: string, id: number, role: BotCollaborator['role']) {
    const response = await botCollaborationController.update(botId, id, role);
    if (!response.data) throw new Error('角色更新接口未返回成员信息');
    return mapCollaborator(response.data);
  },
  async leaveCollaboration(bot: BotDomain) {
    if (!bot.ownerId) throw new Error('缺少 Bot Owner 信息');
    const response = await botCollaborationController.leave(bot.id, bot.ownerId);
    if (isEnvelopeFailure(response) || response.data?.deleted !== true) {
      throw new Error(response.message || '退出协作失败');
    }
  },
  removeCollaborator: (botId: string, id: number) => botCollaborationController.remove(botId, id),
  requestAccess: async (bot: BotDomain, reason: string): Promise<BotEditorRequestResult> => {
    if (!bot.ownerId) throw new Error('缺少 Bot Owner 信息，无法提交申请');
    const response = await botCollaborationController.requestAccess(bot.id, bot.ownerId, reason).catch((error: unknown) => {
      if (error instanceof BackendRequestError && error.status === 409
        && typeof error.data === 'object' && error.data !== null
        && 'code' in error.data && error.data.code === 409201) {
        if (error.toastKey) useErrorNotifyStore.getState().cancel(error.toastKey);
        throw new BotEditorRequestPendingError('An editor request is already pending');
      }
      throw error;
    });
    if (isEnvelopeFailure(response)) throw new Error(response.message || '操作权限申请失败');
    if (!response.data || !['APPROVED', 'PENDING'].includes(response.data.status)) {
      throw new Error('申请接口未返回有效处理状态');
    }
    return {
      status: response.data.status === 'APPROVED' ? 'approved' : 'pending',
      workOrderId: response.data.work_order_id,
      workOrderNo: response.data.work_order_no,
    };
  },
};
