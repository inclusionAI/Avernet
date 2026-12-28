import type { BotDomain } from '@/services/botWorkshop';
import { getBotCollaborationMode } from '@/services/botWorkshop';
import {
  botManagementService,
  type BotCollaborator,
  type BotSpaceMember,
  type BotSpaceOption,
} from '@/services/botWorkshop/botManagementService';
import { useCallback, useRef, useState } from 'react';
import { toast } from 'sonner';
import { BackendRequestError } from '@/services/backendApi/httpClient';

interface AccessState {
  mode?: 'space' | 'authorize' | 'request';
  bot?: BotDomain;
  spaces: BotSpaceOption[];
  members: BotSpaceMember[];
  loading: boolean;
  operation?: string;
  autoApproveEditorRequests?: boolean;
  policyError?: string;
  migrationError?: string;
  createdSpace?: BotSpaceOption;
  addedMigrationMemberIds?: string[];
}

export function useBotWorkshopAccess(currentUserId: string | undefined, reload: () => Promise<void>) {
  const [access, setAccess] = useState<AccessState>({ spaces: [], members: [], loading: false });
  const [collaborators, setCollaborators] = useState<BotCollaborator[]>([]);
  const migration = useRef<{ space: BotSpaceOption; added: Set<string> }>();
  const openAccess = useCallback(
    async (mode: AccessState['mode'], bot: BotDomain) => {
      if (!mode) return;
      migration.current = undefined;
      setCollaborators([]);
      setAccess({ mode, bot, spaces: [], members: [], loading: mode !== 'request' });
      try {
        if (mode === 'space' && currentUserId) {
          const [spaces, roster] = await Promise.all([
            botManagementService.listSpaces(currentUserId).catch((error: unknown) => {
              toast.error(error instanceof Error ? error.message : '空间列表加载失败');
              return [];
            }),
            bot.needsSpaceMigration || bot.hasCollaborators || (bot.deployment === 'cloud' && bot.spaceKind === 'team')
              ? botManagementService.listCollaborators(bot.id)
                  .then((items) => ({ items, error: undefined }))
                  .catch((error: unknown) => ({
                    items: [],
                    error: error instanceof Error ? error.message : '历史协作者加载失败',
                  }))
              : Promise.resolve({ items: [], error: undefined }),
          ]);
          setCollaborators(roster.items);
          setAccess({ mode, bot, spaces, members: [], loading: false, migrationError: roster.error });
        } else if (mode === 'authorize') {
          if (!bot.spaceId || !currentUserId) throw new Error('缺少空间或用户身份，无法授权');
          const [editors, members, policy] = await Promise.all([
            botManagementService.listCollaborators(bot.id),
            botManagementService.listSpaceMembers(bot.spaceId, currentUserId),
            botManagementService
              .getEditorRequestPolicy(bot.id)
              .then((autoApprove) => ({ autoApprove }))
              .catch((error: unknown) => ({
                autoApprove: false,
                error: error instanceof Error ? error.message : '编辑权限申请策略加载失败',
              })),
          ]);
          setCollaborators(editors);
          setAccess({
            mode,
            bot,
            spaces: [],
            members,
            loading: false,
            autoApproveEditorRequests: policy.autoApprove,
            policyError: 'error' in policy ? policy.error : undefined,
          });
        }
      } catch (error) {
        toast.error(error instanceof Error ? error.message : '权限信息加载失败');
        setAccess({ mode, bot, spaces: [], members: [], loading: false });
      }
    },
    [currentUserId],
  );
  const isOwner = (bot: BotDomain) => Boolean(currentUserId && bot.ownerId === currentUserId);
  const collaborationModeFor = (bot: BotDomain) => {
    return getBotCollaborationMode(bot, isOwner(bot));
  };

  return {
    access,
    collaborators,
    closeAccess: () => setAccess({ spaces: [], members: [], loading: false }),
    canChangeSpace: isOwner,
    openSpaceChange: (bot: BotDomain) => void openAccess('space', bot),
    collaborationModeFor,
    openAuthorize: (bot: BotDomain) => {
      const mode = collaborationModeFor(bot);
      if (mode) void openAccess(mode, bot);
    },
    changeSpace: async (spaceId: number) => {
      if (!access.bot || !currentUserId) {
        toast.error('缺少当前用户身份');
        return;
      }
      setAccess((value) => ({ ...value, loading: true }));
      try {
        await botManagementService.changeSpace(access.bot, spaceId, currentUserId);
        toast.success('归属空间已变更');
        setAccess({ spaces: [], members: [], loading: false });
        await reload();
      } catch (error) {
        toast.error(error instanceof Error ? error.message : '变更空间失败');
        setAccess((value) => ({ ...value, loading: false }));
      }
    },
    createTeamAndChangeSpace: async (name: string, members: BotSpaceMember[] = []) => {
      if (!access.bot || !currentUserId) {
        toast.error('缺少当前用户身份');
        return;
      }
      if (access.migrationError) {
        toast.error(access.migrationError);
        return;
      }
      setAccess((value) => ({ ...value, loading: true }));
      try {
        if (!migration.current) {
          const space = await botManagementService.createTeamSpace(name, currentUserId);
          migration.current = { space, added: new Set() };
          setAccess((value) => ({ ...value, createdSpace: space }));
        } else {
          // Reconcile a previous write whose response may have been lost.
          const existing = await botManagementService.listSpaceMembers(
            String(migration.current.space.id), currentUserId, true,
          );
          migration.current.added = new Set(existing.map((member) => member.userId));
          setAccess((value) => ({ ...value, addedMigrationMemberIds: existing.map((member) => member.userId) }));
        }
        const { space, added } = migration.current;
        for (const member of members) {
          if (member.userId === currentUserId || added.has(member.userId)) continue;
          await botManagementService.addMigrationMember(space.id, member, currentUserId);
          added.add(member.userId);
          setAccess((value) => ({ ...value, addedMigrationMemberIds: [...added] }));
        }
        await botManagementService.changeSpace(access.bot, space.id, currentUserId);
        migration.current = undefined;
        toast.success(`已创建「${space.name}」并变更 Bot 归属`);
        setAccess({ spaces: [], members: [], loading: false });
        await reload();
      } catch (error) {
        toast.error(error instanceof Error ? error.message : '创建团队并变更空间失败');
        setAccess((value) => ({ ...value, loading: false }));
      }
    },
    addCollaborator: async (userId: string, name: string | undefined, role: BotCollaborator['role']) => {
      if (!access.bot) return false;
      if (!access.members.some((member) => member.userId === userId)) {
        toast.error('只能授权当前空间内的成员');
        return false;
      }
      setAccess((value) => ({ ...value, operation: 'add' }));
      try {
        const added = await botManagementService.addCollaborator(access.bot.id, userId, name, role);
        setCollaborators((items) => [...items, added]);
        toast.success('已添加协作者');
        return true;
      } catch (error) {
        toast.error(error instanceof Error ? error.message : '添加协作者失败');
        return false;
      } finally {
        setAccess((value) => ({ ...value, operation: undefined }));
      }
    },
    updateCollaborator: async (id: number, role: BotCollaborator['role']) => {
      if (!access.bot) return;
      setAccess((value) => ({ ...value, operation: `update:${id}` }));
      try {
        const updated = await botManagementService.updateCollaborator(access.bot.id, id, role);
        setCollaborators((items) => items.map((item) => (item.id === id ? updated : item)));
        toast.success('成员角色已更新');
      } catch (error) {
        toast.error(error instanceof Error ? error.message : '成员角色更新失败');
      } finally {
        setAccess((value) => ({ ...value, operation: undefined }));
      }
    },
    removeCollaborator: async (id: number) => {
      if (!access.bot) return;
      setAccess((value) => ({ ...value, operation: `remove:${id}` }));
      try {
        await botManagementService.removeCollaborator(access.bot.id, id);
        setCollaborators((items) => items.filter((item) => item.id !== id));
        toast.success('已移除协作者');
      } catch (error) {
        toast.error(error instanceof Error ? error.message : '移除协作者失败');
      } finally {
        setAccess((value) => ({ ...value, operation: undefined }));
      }
    },
    updateEditorRequestPolicy: async (autoApprove: boolean) => {
      if (!access.bot || access.mode !== 'authorize') return;
      setAccess((value) => ({ ...value, operation: 'policy' }));
      try {
        const applied = await botManagementService.updateEditorRequestPolicy(access.bot.id, autoApprove);
        setAccess((value) => ({
          ...value,
          operation: undefined,
          autoApproveEditorRequests: applied,
          policyError: undefined,
        }));
        toast.success('编辑权限申请策略已更新');
      } catch (error) {
        toast.error(error instanceof Error ? error.message : '编辑权限申请策略更新失败');
        setAccess((value) => ({ ...value, operation: undefined }));
      }
    },
    requestAccess: async (reason: string) => {
      if (!access.bot) return;
      setAccess((value) => ({ ...value, operation: 'request' }));
      try {
        const result = await botManagementService.requestAccess(access.bot, reason);
        if (result.status === 'approved') {
          toast.success('编辑权限已自动通过，你现在可以编辑该 Bot');
          await reload();
        } else {
          toast.success('操作权限申请已提交，等待 Owner 审批');
        }
        setAccess({ spaces: [], members: [], loading: false });
      } catch (error) {
        if (error instanceof BackendRequestError && error.status === 409
          && typeof error.data === 'object' && error.data !== null
          && 'code' in error.data && error.data.code === 409201) {
          toast.info('你已申请该 Bot 的编辑权限，等待 Owner 审批。可在通知中心「我发起的」查看进度。');
          setAccess({ spaces: [], members: [], loading: false });
          return;
        }
        toast.error(error instanceof Error ? error.message : '操作权限申请失败');
        setAccess((value) => ({ ...value, operation: undefined }));
      }
    },
  };
}
