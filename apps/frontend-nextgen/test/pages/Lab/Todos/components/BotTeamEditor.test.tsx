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
      loading={false}
      onChange={setEditor}
      onBack={() => undefined}
      onEdit={() => undefined}
      onSave={async () => undefined}
    />
  );
}

describe('BotTeamEditor（创建 Bot 小队）', () => {
  it('查看小队时将创建人和更新人工号展示为花名', () => {
    render(
      <BotTeamEditor
        editor={{
          mode: 'view',
          name: '测试小队',
          description: '',
          nodes: [],
          createdBy: 'u-1',
          updatedBy: 'u-2',
        }}
        bots={bots}
        resolveUserName={(userId) => ({ 'u-1': '测试用户', 'u-2': '其他成员' })[userId || ''] || userId || '—'}
        loading={false}
        onChange={() => undefined}
        onBack={() => undefined}
        onEdit={() => undefined}
        onSave={async () => undefined}
      />,
    );

    expect(screen.getByText('测试用户')).toBeInTheDocument();
    expect(screen.getByText('其他成员')).toBeInTheDocument();
    expect(screen.queryByText('u-1')).not.toBeInTheDocument();
    expect(screen.queryByText('u-2')).not.toBeInTheDocument();
  });

  it('新增节点不默认选择 Bot，必须人工勾选后才可创建', () => {
    render(<CreateEditorHarness />);

    fireEvent.click(screen.getByRole('button', { name: '添加首个节点' }));
    expect(screen.getByRole('button', { name: '创建并发布' })).toBeDisabled();
    expect(screen.getByLabelText('附加指令')).toHaveValue('');

    fireEvent.change(screen.getByLabelText('附加指令'), {
      target: { value: '执行本节点前先确认需求中没有待澄清问题。' },
    });
    expect(screen.getByLabelText('附加指令')).toHaveValue(
      '执行本节点前先确认需求中没有待澄清问题。',
    );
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
});

describe('BotTeamEditor（审核通知 Bot）', () => {
  function ReviewNotifyHarness() {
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
        loading={false}
        onChange={setEditor}
        onBack={() => undefined}
        onEdit={() => undefined}
        onSave={async () => undefined}
      />
    );
  }

  it('开启审批后单选通知 Bot，关闭审批时清空配置，默认不通知', () => {
    render(<ReviewNotifyHarness />);
    fireEvent.click(screen.getByRole('button', { name: '添加首个节点' }));
    const approvalSwitch = screen.getByRole('switch');
    expect(screen.queryByRole('combobox', { name: '审核通知 Bot' })).not.toBeInTheDocument();

    fireEvent.click(approvalSwitch);
    const reviewNotify = screen.getByRole('combobox', { name: '审核通知 Bot' });
    expect(reviewNotify).toHaveTextContent('不通知');

    fireEvent.click(reviewNotify);
    fireEvent.click(screen.getByRole('option', { name: '写作助手' }));
    expect(screen.getByRole('combobox', { name: '审核通知 Bot' })).toHaveTextContent('写作助手');

    fireEvent.click(screen.getAllByRole('switch')[0]);
    expect(screen.queryByRole('combobox', { name: '审核通知 Bot' })).not.toBeInTheDocument();
  });
});
