/** @jest-environment jsdom */
import { BotTeamPage } from '@/pages/Lab/Todos/components/BotTeamPage';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import * as todoService from '@/services/todos/todoService';

jest.mock('@/components/ui/notify', () => ({
  notifySuccess: jest.fn(),
  notifyWarning: jest.fn(),
}));
jest.mock('@/utils/errorToast', () => ({ safeReportError: jest.fn() }));
jest.mock('@/services/todos/todoService', () => ({
  loadBotTeams: jest.fn(),
  loadBotTeam: jest.fn(),
  addBotTeam: jest.fn(),
  saveBotTeam: jest.fn(),
  archiveTodoBotTeam: jest.fn(),
  reportTodoUserActionInBackground: jest.fn(),
}));

Element.prototype.hasPointerCapture ??= () => false;
Element.prototype.setPointerCapture ??= () => undefined;
Element.prototype.releasePointerCapture ??= () => undefined;

const mockedService = jest.mocked(todoService);

describe('BotTeamPage（创建成功跳回列表）', () => {
  it('小队创建成功后自动返回列表并刷新数据', async () => {
    let published = false;
    const createdTeam = {
      botTeamId: 'todo_tpl_new',
      spaceId: 10,
      name: '新建小队',
      description: '',
      status: 'active' as const,
      publishedRevisionId: 'todo_tplv_new',
      createdBy: 'u-1',
      updatedBy: 'u-1',
      createdAt: '2026-12-11T08:00:00Z',
      updatedAt: '2026-12-11T08:00:00Z',
    };

    mockedService.loadBotTeams.mockImplementation(async () => ({
      items: published ? [createdTeam] : [],
      total: published ? 1 : 0,
      page: 1,
      pageSize: 100,
    }) as never);
    mockedService.addBotTeam.mockImplementation(async () => ({
      botTeam: createdTeam,
      revisions: [
        {
          botTeamRevisionId: 'todo_tplv_new',
          revisionNo: 1,
          name: createdTeam.name,
          description: '',
          nodes: [],
        },
      ],
    }) as never);

    const onChanged = jest.fn();
    render(
      <BotTeamPage
        spaceId={10}
        currentUserId="u-1"
        bots={[{ botId: 'bot-1', botName: '写作助手' }]}
        owners={[{ userId: 'u-1', userName: '测试用户' }]}
        onBack={jest.fn()}
        onChanged={onChanged}
      />,
    );

    expect(await screen.findByRole('heading', { name: 'Bot 小队' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '创建小队' }));
    fireEvent.change(screen.getByLabelText('名称'), { target: { value: '新建小队' } });
    fireEvent.click(screen.getByRole('button', { name: '创建' }));

    expect(await screen.findByText('基本信息')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '添加首个节点' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '选择执行 Bot 写作助手' }));
    fireEvent.click(screen.getByRole('button', { name: '创建并发布' }));
    published = true;

    await waitFor(() => expect(mockedService.addBotTeam).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByText('基本信息')).not.toBeInTheDocument());
    expect(await screen.findByText('新建小队')).toBeInTheDocument();
    expect(mockedService.loadBotTeams).toHaveBeenCalledTimes(2);
    expect(onChanged).toHaveBeenCalledTimes(1);
  });
});
