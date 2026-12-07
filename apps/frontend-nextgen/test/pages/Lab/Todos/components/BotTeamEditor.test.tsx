/** @jest-environment jsdom */
import type { TodoBotOption } from '@/domain/todos/models';
import type { BotTeamEditorState } from '@/pages/Lab/Todos/components/bot-team/botTeamEditorModel';
import { BotTeamEditor } from '@/pages/Lab/Todos/components/bot-team/BotTeamEditor';
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';

const bots: TodoBotOption[] = [
  { botId: 'bot-1', botName: '写作助手' },
  { botId: 'bot-2', botName: '研发助手' },
];

function CreateEditorHarness() {
  const [editor, setEditor] = useState<BotTeamEditorState>({
    mode: 'create',
    name: '新小队',
    description: '',
    nodes: [],
  });
  return (
    <BotTeamEditor
      editor={editor}
      bots={bots}
      userNameById={new Map()}
      loading={false}
      onChange={setEditor}
      onBack={() => undefined}
      onEdit={() => undefined}
      onSave={async () => undefined}
    />
  );
}

describe('BotTeamEditor（创建 Bot 小队）', () => {
  it('新增节点不默认选择 Bot，必须人工勾选后才可创建', () => {
    render(<CreateEditorHarness />);

    fireEvent.click(screen.getByRole('button', { name: '添加首个节点' }));
    expect(screen.getByRole('button', { name: '创建并发布' })).toBeDisabled();
    expect(screen.getByRole('checkbox', { name: '选择执行 Bot 写作助手' })).not.toBeChecked();
    expect(screen.getByRole('checkbox', { name: '选择执行 Bot 研发助手' })).not.toBeChecked();
    expect(screen.getByText('已选择 0 个 Bot；该节点会把全部候选 Bot 写入小队协议。')).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: '门禁未通过时' })).toHaveTextContent(
      '通知人工处理',
    );

    fireEvent.click(screen.getByRole('checkbox', { name: '选择执行 Bot 写作助手' }));
    expect(screen.getByRole('checkbox', { name: '选择执行 Bot 写作助手' })).toBeChecked();
    expect(screen.getByRole('button', { name: '创建并发布' })).toBeEnabled();

    fireEvent.click(screen.getByRole('button', { name: '在 节点 1 后添加节点' }));
    expect(screen.getByRole('checkbox', { name: '选择执行 Bot 写作助手' })).not.toBeChecked();
    expect(screen.getByRole('checkbox', { name: '选择执行 Bot 研发助手' })).not.toBeChecked();
    expect(screen.getByText('已选择 0 个 Bot；该节点会把全部候选 Bot 写入小队协议。')).toBeInTheDocument();
  });

  it('查看详情时将创建人和更新人工号展示为花名', () => {
    const editor: BotTeamEditorState = {
      mode: 'view',
      botTeamId: 'todo_tpl_1',
      name: 'Coding 小队',
      description: '研发交付',
      nodes: [],
      createdBy: '149844',
      updatedBy: '149845',
      createdAt: '2026-11-27T00:00:00Z',
      updatedAt: '2026-11-28T00:00:00Z',
    };

    render(
      <BotTeamEditor
        editor={editor}
        bots={bots}
        userNameById={new Map([
          ['149844', '青山'],
          ['149845', '白鹭'],
        ])}
        loading={false}
        onChange={() => undefined}
        onBack={() => undefined}
        onEdit={() => undefined}
        onSave={async () => undefined}
      />,
    );

    expect(screen.getByText('青山')).toBeInTheDocument();
    expect(screen.getByText('白鹭')).toBeInTheDocument();
    expect(screen.queryByText('149844')).not.toBeInTheDocument();
    expect(screen.queryByText('149845')).not.toBeInTheDocument();
  });

});
