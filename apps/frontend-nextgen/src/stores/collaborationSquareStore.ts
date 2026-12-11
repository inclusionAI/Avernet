import type {
  BotSearchMode,
  PublicBot,
  PublicBotProfile,
  PublicGroup,
  PublicGroupMember,
  PublicGroupMembersDetail,
  PublicTask,
  TaskTimeDisplayMode,
  TaskStatusFilter,
} from '@/domain/collaborationSquare/types';
import { getPublicBotTargetId } from '@/domain/collaborationSquare/types';
import { create } from 'zustand';

export interface CollaborationSquareState {
  bots: PublicBot[];
  groups: PublicGroup[];
  botProfile: PublicBotProfile | null;
  /** 画像拉取失败的原因文案；非空时由弹窗内展示（不再 toast）。随 botProfile 一同复位。 */
  botProfileError: string | null;
  groupMembers: PublicGroupMember[];
  groupOwnerUserName: string | null;
  loading: boolean;
  detailLoading: boolean;
  error: string | null;
  botQuery: string;
  groupQuery: string;
  botSearchMode: BotSearchMode;
  selectedBotId: string | null;
  selectedGroupId: string | null;
  busyKeys: string[];
  tasks: PublicTask[];
  taskQuery: string;
  taskStatusFilter: TaskStatusFilter;
  selectedTaskId: string | null;
  taskDetail: PublicTask | null;
  /** 时间展示偏好：相对时间 / 绝对时间（持久化到 localStorage）。 */
  timeDisplayMode: TaskTimeDisplayMode;
  setBots: (bots: PublicBot[]) => void;
  appendBots: (bots: PublicBot[]) => void;
  setGroups: (groups: PublicGroup[]) => void;
  appendGroups: (groups: PublicGroup[]) => void;
  setBotProfile: (profile: PublicBotProfile | null) => void;
  setBotProfileError: (error: string | null) => void;
  setGroupMembers: (members: PublicGroupMember[]) => void;
  setGroupMembersDetail: (detail: PublicGroupMembersDetail) => void;
  setLoading: (loading: boolean) => void;
  setDetailLoading: (loading: boolean) => void;
  setError: (error: string | null) => void;
  setQuery: (resource: 'bot' | 'group', query: string) => void;
  setBotSearchMode: (mode: BotSearchMode) => void;
  setSelectedBotId: (id: string | null) => void;
  setSelectedGroupId: (id: string | null) => void;
  setBusy: (key: string, busy: boolean) => void;
  /**
   * 更新 Bot 关系状态；可选携带本次申请新建的 pending 单号。
   * applying 时写入/更新 pendingFriendRequestId（未提供则保留既有值，等页面刷新回填兜底）；
   * 其他状态一律清除，防止旧单号残留让「重新申请」重试链第二次起取消错单（连续重试失效根因之一）。
   */
  updateBotRelationship: (targetId: string, status: PublicBot['relationshipStatus'], pendingRequestId?: string) => void;
  removeBot: (id: string) => void;
  removeGroup: (id: string) => void;
  setTasks: (tasks: PublicTask[]) => void;
  appendTasks: (tasks: PublicTask[]) => void;
  setTaskQuery: (query: string) => void;
  setTaskStatusFilter: (filter: TaskStatusFilter) => void;
  setSelectedTaskId: (id: string | null) => void;
  setTaskDetail: (task: PublicTask | null) => void;
  setTimeDisplayMode: (mode: TaskTimeDisplayMode) => void;
  removeTask: (id: string) => void;
  resetTaskFilters: () => void;
  reset: () => void;
}

/** 按 id 去重地把分页结果追加到既有列表（bots/groups/tasks 的 append 复用）。 */
const appendUniqueById = <T extends { id: string }>(list: T[], items: T[]) => {
  const existingIds = new Set(list.map((item) => item.id));
  return [...list, ...items.filter((item) => !existingIds.has(item.id))];
};

const initialState = {
  bots: [],
  groups: [],
  botProfile: null,
  botProfileError: null,
  groupMembers: [],
  groupOwnerUserName: null,
  loading: true,
  detailLoading: false,
  error: null,
  botQuery: '',
  groupQuery: '',
  botSearchMode: 'name' as BotSearchMode,
  selectedBotId: null,
  selectedGroupId: null,
  busyKeys: [],
  tasks: [],
  taskQuery: '',
  taskStatusFilter: 'all' as TaskStatusFilter,
  selectedTaskId: null,
  taskDetail: null,
  timeDisplayMode: 'absolute' as TaskTimeDisplayMode,
};

const TIME_DISPLAY_MODE_STORAGE_KEY = 'teamclaw.collaborationSquare.timeDisplayMode';

function readTimeDisplayMode(): TaskTimeDisplayMode {
  if (typeof window === 'undefined') return 'absolute';
  try {
    return window.localStorage.getItem(TIME_DISPLAY_MODE_STORAGE_KEY) === 'relative' ? 'relative' : 'absolute';
  } catch {
    return 'absolute';
  }
}

function persistTimeDisplayMode(mode: TaskTimeDisplayMode): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(TIME_DISPLAY_MODE_STORAGE_KEY, mode);
  } catch {
    // localStorage 不可用（隐私模式/配额）时仅影响持久化，不阻断切换。
  }
}

export const useCollaborationSquareStore = create<CollaborationSquareState>((set) => ({
  ...initialState,
  timeDisplayMode: readTimeDisplayMode(),
  setBots: (bots) => set({ bots }),
  appendBots: (bots) => set((state) => ({ bots: appendUniqueById(state.bots, bots) })),
  setGroups: (groups) => set({ groups }),
  appendGroups: (groups) => set((state) => ({ groups: appendUniqueById(state.groups, groups) })),
  setBotProfile: (botProfile) => set({ botProfile, botProfileError: null }),
  setBotProfileError: (botProfileError) => set({ botProfileError }),
  setGroupMembers: (groupMembers) => set({ groupMembers }),
  setGroupMembersDetail: ({ members, ownerUserName }) =>
    set({ groupMembers: members, groupOwnerUserName: ownerUserName }),
  setLoading: (loading) => set({ loading }),
  setDetailLoading: (detailLoading) => set({ detailLoading }),
  setError: (error) => set({ error }),
  setQuery: (resource, query) => set(resource === 'bot' ? { botQuery: query } : { groupQuery: query }),
  setBotSearchMode: (botSearchMode) =>
    set((state) => (state.botSearchMode === botSearchMode ? { botSearchMode } : { botSearchMode, botQuery: '' })),
  setSelectedBotId: (selectedBotId) => set({ selectedBotId, botProfile: null, botProfileError: null }),
  setSelectedGroupId: (selectedGroupId) => set({ selectedGroupId, groupMembers: [], groupOwnerUserName: null }),
  setBusy: (key, busy) =>
    set((state) => ({
      busyKeys: busy ? [...new Set([...state.busyKeys, key])] : state.busyKeys.filter((item) => item !== key),
    })),
  updateBotRelationship: (targetId, relationshipStatus, pendingRequestId) =>
    set((state) => ({
      bots: state.bots.map((bot) => {
        if (getPublicBotTargetId(bot) !== targetId) return bot;
        // 先剥离旧单号再按状态决定写回：applying 且有新单号→写入/更新；applying 无新单号→
        // 保留旧值（老后端无 request_ids 字段时的兜底，等刷新回填）；非 applying→彻底清除。
        const { pendingFriendRequestId: _previousRequestId, ...rest } = bot;
        return relationshipStatus === 'applying'
          ? {
              ...rest,
              relationshipStatus,
              ...(pendingRequestId !== undefined
                ? { pendingFriendRequestId: pendingRequestId }
                : _previousRequestId !== undefined
                ? { pendingFriendRequestId: _previousRequestId }
                : {}),
            }
          : { ...rest, relationshipStatus };
      }),
    })),
  removeBot: (id) =>
    set((state) => ({
      bots: state.bots.filter((bot) => bot.id !== id),
      selectedBotId: state.selectedBotId === id ? null : state.selectedBotId,
      botProfile: state.botProfile?.id === id ? null : state.botProfile,
      botProfileError: state.selectedBotId === id ? null : state.botProfileError,
    })),
  removeGroup: (id) =>
    set((state) => ({
      groups: state.groups.filter((group) => group.id !== id),
      selectedGroupId: state.selectedGroupId === id ? null : state.selectedGroupId,
      groupMembers: state.selectedGroupId === id ? [] : state.groupMembers,
      groupOwnerUserName: state.selectedGroupId === id ? null : state.groupOwnerUserName,
    })),
  setTasks: (tasks) => set({ tasks }),
  appendTasks: (tasks) => set((state) => ({ tasks: appendUniqueById(state.tasks, tasks) })),
  setTaskQuery: (taskQuery) => set({ taskQuery }),
  setTaskStatusFilter: (taskStatusFilter) => set({ taskStatusFilter }),
  setSelectedTaskId: (selectedTaskId) => set({ selectedTaskId, taskDetail: null }),
  setTaskDetail: (taskDetail) => set({ taskDetail }),
  setTimeDisplayMode: (timeDisplayMode) => {
    persistTimeDisplayMode(timeDisplayMode);
    set({ timeDisplayMode });
  },
  removeTask: (id) =>
    set((state) => ({
      tasks: state.tasks.filter((task) => task.id !== id),
      selectedTaskId: state.selectedTaskId === id ? null : state.selectedTaskId,
      taskDetail: state.taskDetail?.id === id ? null : state.taskDetail,
    })),
  resetTaskFilters: () => set({ taskQuery: '', taskStatusFilter: 'all' }),
  reset: () => set(initialState),
}));
