/** @jest-environment jsdom */
import type { GroupView, SessionView } from '@/domain/collaboration';
import { GroupWorkspaceArea } from '@/pages/Workspace/GroupWorkspaceArea';
import type { GroupSidebarProps } from '@/pages/Workspace/components/GroupSidebar';
import type { WorkspaceManagePanelsProps } from '@/pages/Workspace/components/WorkspaceManagePanels';
import { groupService } from '@/services/workspace/groupService';
import { sessionService } from '@/services/workspace/sessionService';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { baseGroup } from './components/GroupSidebar/GroupSidebar.testUtils';
import '../../helpers/registerCollabNullSlots';

jest.mock('@/services/workspace/groupService');
jest.mock('@/pages/Workspace/hooks/useGroupChat', () => ({
  useGroupChat: () => ({ chat: { messages: [] }, panelRef: { current: null } }),
}));
jest.mock('@/pages/Workspace/components/GroupChatPane', () => ({
  GroupChatPane: ({ onTogglePanel }: { onTogglePanel: (panel: 'manage') => void }) => (
    <button type="button" onClick={() => onTogglePanel('manage')}>打开群管理</button>
  ),
}));
jest.mock('@/pages/Workspace/components/GroupSessionSidebars', () => ({ GroupSessionSidebars: () => null }));
jest.mock('@/pages/Workspace/components/Modals/CreateGroupModal', () => ({ CreateGroupModal: () => null }));
jest.mock('@/pages/Workspace/components/GroupWorkspaceSidebar', () => ({
  GroupWorkspaceSidebar: ({ sidebar }: { sidebar: GroupSidebarProps }) => (
    <aside>
      {sidebar.groups.map((group) => (
        <div key={group.groupId}>
          <span>{group.name}</span>
          {sidebar.sessionsByGroupId[group.groupId]?.map((session) => (
            <button key={session.sessionId} type="button" onClick={() => void sidebar.onDeleteSession?.(session.sessionId)}>
              删除 {session.title}
            </button>
          ))}
        </div>
      ))}
    </aside>
  ),
}));
jest.mock('@/pages/Workspace/components/WorkspaceManagePanels', () => ({
  WorkspaceManagePanels: ({ session, onDeleteSession }: WorkspaceManagePanelsProps) => session && (
    <button type="button" onClick={() => void onDeleteSession(session.sessionId)}>从管理面板删除</button>
  ),
}));

const identity = { id: 'bot-delete', kind: 'bot' as const, displayName: 'Bot', online: true };
const target: GroupView = { ...baseGroup, groupId: 'delete-group', name: '待清空的群', sessions: [], membership: 'session_only' };
const other: GroupView = { ...target, groupId: 'another-group', name: '其他协作群' };
const first: SessionView = {
  ...baseGroup.sessions[0], groupId: target.groupId, sessionId: 'delete-first', participantDetailsLoaded: true,
};
const last: SessionView = { ...first, sessionId: 'delete-last', title: '最后一条会话' };
const loadGroups = jest.mocked(groupService.loadGroups);
const deleteSession = jest.spyOn(sessionService, 'deleteSession');

beforeEach(() => {
  jest.resetAllMocks();
  useWorkspaceStore.getState().reset();
  useWorkspaceStore.getState().setIdentities([identity], identity.id);
  useWorkspaceStore.setState({ membership: 'session_only', selectedGroupId: target.groupId });
  jest.mocked(groupService.getVisibleGroups).mockImplementation((groups) => groups);
  jest.mocked(groupService.canManageGroup).mockReturnValue({ allowed: false });
  jest.mocked(groupService.canDissolveGroup).mockReturnValue({ allowed: false });
  jest.mocked(groupService.loadGroupParticipants).mockResolvedValue([]);
  jest.mocked(groupService.loadGroupDetailOrBcs).mockResolvedValue({
    ok: true, data: { ...target, participantDetailsLoaded: true },
  });
  loadGroups.mockResolvedValue({ ok: true, data: [target, other] });
  deleteSession.mockResolvedValue({ ok: true, data: null });
});

function renderWithSessions(items: SessionView[], total = items.length) {
  jest.mocked(groupService.loadGroupSessionsOrBcs).mockResolvedValue({
    ok: true, data: { items, offset: 0, limit: 10, total, hasMore: total > items.length },
  });
  return render(<GroupWorkspaceArea mobileListOpen={false} onCloseMobileList={jest.fn()} />);
}

it.each(['sidebar', 'manage'] as const)('removes a temporary group from the sidebar after the last deletion via %s', async (entry) => {
  renderWithSessions([first, last]);
  fireEvent.click(await screen.findByRole('button', { name: `删除 ${first.title}` }));
  await waitFor(() => expect(screen.queryByRole('button', { name: `删除 ${first.title}` })).not.toBeInTheDocument());
  expect(screen.getByText(target.name)).toBeInTheDocument();
  expect(useWorkspaceStore.getState().selectedSessionId).toBe(last.sessionId);

  loadGroups.mockResolvedValue({ ok: true, data: [other] });
  fireEvent.click(screen.getByRole('button', { name: entry === 'sidebar' ? `删除 ${last.title}` : '从管理面板删除' }));
  await waitFor(() => expect(screen.queryByText(target.name)).not.toBeInTheDocument());
  expect(screen.getByText(other.name)).toBeInTheDocument();
  expect(deleteSession).toHaveBeenLastCalledWith(last.sessionId);
  expect(loadGroups).toHaveBeenLastCalledWith(identity, { q: undefined, membership: 'session_only' });
  expect(useWorkspaceStore.getState().selectedSessionId).toBeNull();
});

it('keeps the group when more sessions exist beyond the loaded page', async () => {
  renderWithSessions([last], 2);
  fireEvent.click(await screen.findByRole('button', { name: `删除 ${last.title}` }));
  await waitFor(() => expect(loadGroups).toHaveBeenCalledTimes(2));
  expect(screen.getByText(target.name)).toBeInTheDocument();
});

it.each(['failed delete', 'direct membership'] as const)('does not refresh the temporary list after %s', async (scenario) => {
  if (scenario === 'direct membership') useWorkspaceStore.getState().setMembership('direct');
  else deleteSession.mockResolvedValue({
    ok: false, error: { code: 'FAILED', friendlyMessage: '删除失败', canRetry: false },
  });
  renderWithSessions([last]);
  const button = await screen.findByRole('button', { name: `删除 ${last.title}` });
  await act(async () => fireEvent.click(button));
  expect(deleteSession).toHaveBeenCalledWith(last.sessionId);
  expect(loadGroups).toHaveBeenCalledTimes(1);
  expect(screen.getByText(target.name)).toBeInTheDocument();
  expect(button.isConnected).toBe(scenario === 'failed delete');
});

it('does not refresh the previous role’s group list when a deletion finishes after switching roles', async () => {
  let finishDelete!: () => void;
  deleteSession.mockImplementationOnce(() => new Promise((resolve) => {
    finishDelete = () => resolve({ ok: true, data: null });
  }));
  renderWithSessions([last]);
  fireEvent.click(await screen.findByRole('button', { name: `删除 ${last.title}` }));

  const next = { ...identity, id: 'another-bot' };
  loadGroups.mockResolvedValue({ ok: true, data: [other] });
  act(() => {
    useWorkspaceStore.getState().setIdentities([identity, next], next.id);
    useWorkspaceStore.getState().setMembership('session_only');
  });
  await screen.findByText(other.name);
  const requestsBeforeCompletion = loadGroups.mock.calls.length;
  await act(async () => finishDelete());
  expect(loadGroups).toHaveBeenCalledTimes(requestsBeforeCompletion);
  expect(screen.getByText(other.name)).toBeInTheDocument();
});

it('does not put the removed group back into the list while its group management panel is open', async () => {
  renderWithSessions([last]);
  const deleteButton = await screen.findByRole('button', { name: `删除 ${last.title}` });
  await act(async () => fireEvent.click(screen.getByRole('button', { name: '打开群管理' })));
  loadGroups.mockResolvedValue({ ok: true, data: [other] });
  await act(async () => fireEvent.click(deleteButton));
  expect(screen.queryByText(target.name)).not.toBeInTheDocument();
  expect(screen.getByText(other.name)).toBeInTheDocument();
});
