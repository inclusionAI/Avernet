import type { GroupUpdatePatch, GroupView } from '@/domain/collaboration';
import type { DingTalkBindingState, GroupDingTalkConfig } from '@/services/workspace/channelBindingService';
import { channelBindingService } from '@/services/workspace/channelBindingService';
import { groupMemberService } from '@/services/workspace/groupMemberService';
import { groupService } from '@/services/workspace/groupService';
import type { DomainError, DomainResult } from '@/services/workspace/identityService';
import { invitationService } from '@/services/workspace/invitationService';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { useCallback, useEffect, useState } from 'react';
import { toast } from 'sonner';

export interface UseGroupManagementResult {
  updateGroup: (patch: GroupUpdatePatch) => Promise<DomainResult<GroupView> | null>;
  addMember: (actorId: string) => Promise<boolean>;
  removeMember: (actorId: string) => Promise<boolean>;
  leaveGroup: (actorId: string) => Promise<boolean>;
  createShare: (targetGroupId?: string, expiresInSeconds?: number) => Promise<DomainResult<{ invitationUrl: string }>>;
  /** 当前群的钉钉绑定状态：null 未绑定 / view 已绑定 / 'conflict' 多绑定冲突。 */
  dingTalkBinding: DingTalkBindingState;
  dingTalkLoading: boolean;
  /** 保存钉钉配置：已绑定走 PATCH config，未绑定走 POST 创建。appSecret 无论新建/编辑均需填。 */
  saveDingTalk: (config: GroupDingTalkConfig) => Promise<boolean>;
  /** 启停钉钉绑定（PATCH active）。 */
  toggleDingTalkActive: (active: boolean) => Promise<boolean>;
  /** 解绑钉钉机器人（DELETE）。 */
  deleteDingTalk: () => Promise<boolean>;
}

/**
 * 公开群准入失败只按当前群的可见 Bot 名单解释阻断对象：同 groupId 的 participants 中
 * 命中 blockingBotIds 的 Bot 才展示名称；缺详情/无名称回退通用文案，不展示其他 ID，
 * 也不额外发起目录查询。其余错误沿用服务层 friendlyMessage。
 */
function notifyError(
  res: { ok: false; error: DomainError },
  group?: GroupView | null,
  groupId?: string | null,
): void {
  if (res.error.code === 'NON_PUBLIC_PARTICIPANT') {
    const names =
      group && group.groupId === groupId
        ? group.participants
            .filter((p) => p.kind === 'bot' && res.error.blockingBotIds?.includes(p.actorId))
            .map((p) => p.name)
            .filter(Boolean)
        : [];
    const reason = names.length ? `${names.join('、')} 暂不能在公开群中使用` : '有 Bot 暂不能在公开群中使用';
    toast.error(`${reason}，请联系 Bot Owner 检查公开群授权。`);
    return;
  }
  toast.error(res.error.friendlyMessage);
}

/**
 * 群管理写操作的编排 Hook：更新、成员增删/退出、分享链接、钉钉机器人绑定。
 * 组件只调用此 Hook，不直接依赖 groupService/invitationService/channelBindingService。
 */
export function useGroupManagement(
  groupId: string | null,
  onMutated: () => Promise<void>,
  loadChannelBindingsEnabled: boolean = true,
  /** 当前选中群：仅用于把公开群准入拒绝映射为可见 Bot 名称，不发起额外查询。 */
  group?: GroupView | null,
): UseGroupManagementResult {
  const [dingTalkBinding, setDingTalkBinding] = useState<DingTalkBindingState>(null);
  const [dingTalkLoading, setDingTalkLoading] = useState(false);

  const reloadDingTalk = useCallback(async () => {
    if (!groupId) {
      setDingTalkBinding(null);
      return;
    }
    setDingTalkLoading(true);
    const res = await channelBindingService.loadGroupDingTalkBinding(groupId);
    setDingTalkLoading(false);
    if (res.ok) setDingTalkBinding(res.data);
    else setDingTalkBinding(null);
  }, [groupId]);

  useEffect(() => {
    if (!loadChannelBindingsEnabled) return;
    void reloadDingTalk();
  }, [loadChannelBindingsEnabled, reloadDingTalk]);

  const updateGroup = useCallback(
    async (patch: Parameters<UseGroupManagementResult['updateGroup']>[0]) => {
      if (!groupId) return null;
      const res = await groupService.updateGroup(groupId, patch);
      if (!res.ok) {
        notifyError(res, group, groupId);
        return null;
      }
      await onMutated();
      toast.success('协作群信息已更新');
      return res;
    },
    [groupId, onMutated, group],
  );

  const addMember = useCallback(
    async (actorId: string) => {
      if (!groupId) return false;
      const res = await groupMemberService.addMember(groupId, actorId);
      if (!res.ok) {
        notifyError(res, group, groupId);
        return false;
      }
      await onMutated();
      return true;
    },
    [groupId, onMutated, group],
  );

  const removeMember = useCallback(
    async (actorId: string) => {
      if (!groupId) return false;
      const res = await groupMemberService.removeMember(groupId, actorId);
      if (!res.ok) {
        notifyError(res, group, groupId);
        return false;
      }
      await onMutated();
      toast.success('已移除群成员');
      return true;
    },
    [groupId, onMutated, group],
  );

  const leaveGroup = useCallback(
    async (actorId: string) => {
      if (!groupId) return false;
      const res = await groupMemberService.leaveGroup(groupId, actorId);
      if (!res.ok) {
        notifyError(res, group, groupId);
        return false;
      }
      toast.success('已退出协作群');
      // 退出后群对当前身份不再可见：选中仍指向它时清空（对齐 dissolveGroup 收尾）。
      // 否则群列表刷新后 useSelectedGroupDetail 会把「选中群不在 direct 列表」误判为
      // 深链临时视角场景，把侧栏筛选错切到「仅参与临时会话」（session_only）。
      if (useWorkspaceStore.getState().selectedGroupId === groupId) {
        useWorkspaceStore.getState().selectGroup(null);
      }
      return true;
    },
    [groupId, group],
  );

  const createShare = useCallback(
    async (targetGroupId?: string, expiresInSeconds?: number) => {
      const shareGroupId = targetGroupId ?? groupId;
      if (!shareGroupId) {
        return {
          ok: false as const,
          error: { code: 'GROUP_MISSING', friendlyMessage: '未选择协作群', canRetry: false },
        };
      }
      const res = await invitationService.createGroupShare(
        shareGroupId,
        expiresInSeconds,
      );
      if (!res.ok) notifyError(res, group, groupId);
      return res;
    },
    [groupId, group],
  );

  const saveDingTalk = useCallback(
    async (config: GroupDingTalkConfig) => {
      if (!groupId) return false;
      // 多绑定冲突态不允许前端写入，需联系管理员。
      if (dingTalkBinding === 'conflict') {
        toast.error('当前群存在多条钉钉绑定，请联系管理员处理后再操作。');
        return false;
      }
      const existing = dingTalkBinding;
      const res = existing
        ? await channelBindingService.updateGroupDingTalkBindingConfig(existing.bindingId, config)
        : await channelBindingService.createGroupDingTalkBinding(groupId, config);
      if (!res.ok) {
        if (res.error.alreadyHandled) return false;
        // 新建失败交给绑定表单展示，保留完整的目标 ID 供用户核对。
        if (!existing) throw new Error(res.error.friendlyMessage);
        notifyError(res, group, groupId);
        return false;
      }
      await reloadDingTalk();
      toast.success(existing ? '钉钉机器人配置已更新' : '钉钉机器人绑定成功');
      return true;
    },
    [groupId, dingTalkBinding, reloadDingTalk, group],
  );

  const toggleDingTalkActive = useCallback(
    async (active: boolean) => {
      const existing = dingTalkBinding;
      if (!existing || existing === 'conflict') return false;
      const res = await channelBindingService.setGroupDingTalkBindingActive(existing.bindingId, active);
      if (!res.ok) {
        notifyError(res, group, groupId);
        return false;
      }
      await reloadDingTalk();
      toast.success(active ? '已启用钉钉机器人' : '已停用钉钉机器人');
      return true;
    },
    [dingTalkBinding, reloadDingTalk, group, groupId],
  );

  const deleteDingTalk = useCallback(async () => {
    const existing = dingTalkBinding;
    if (!existing || existing === 'conflict') return false;
    const res = await channelBindingService.deleteGroupDingTalkBinding(existing.bindingId);
    if (!res.ok) {
      notifyError(res, group, groupId);
      return false;
    }
    await reloadDingTalk();
    toast.success('已解绑钉钉机器人');
    return true;
  }, [dingTalkBinding, reloadDingTalk, group, groupId]);

  return {
    updateGroup,
    addMember,
    removeMember,
    leaveGroup,
    createShare,
    dingTalkBinding,
    dingTalkLoading,
    saveDingTalk,
    toggleDingTalkActive,
    deleteDingTalk,
  };
}
