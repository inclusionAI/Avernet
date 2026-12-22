/** @jest-environment jsdom */

import { CapabilitySetManager } from '@/components/BotWorkshop/Editor/CapabilitySetManager';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, within } from '@testing-library/react';

jest.mock('@/capabilities', () => ({
  getCapabilities: () => ({
    getBotMcpPickerEnabled: () => ({ status: 'available', value: true }),
    // 新增 MCP 弹窗用例渲染完整选择器，插槽桩补齐到弹窗所需面。
    getBotSkillPickerSources: () => ({ value: ['market', 'workshop', 'mine'] }),
    getBotMcpPickerSources: () => ({ value: ['internal', 'open-platform'] }),
  }),
}));

test('能力集以统一成员样式展示聚合接口返回的 CLI', () => {
  render(
    <CapabilitySetManager
      sets={[
        {
          id: '600005',
          name: '默认能力集',
          isDefault: true,
          active: true,
          skills: [],
          mcps: [],
          clis: [{ code: 'claude', name: 'Claude CLI', description: 'AI Coding CLI' }],
        },
      ]}
      mySkills={[]}
      marketSkills={[]}
      skillCenterSkills={[]}
      workshopSkills={[]}
      marketMcps={[]}
      editable
      onCreate={jest.fn()}
      onDelete={jest.fn()}
      onActive={jest.fn()}
      onSkill={jest.fn()}
      onSkillCenterReferences={jest.fn()}
      onMcp={jest.fn()}
      onUploadSkillFolder={jest.fn()}
      onLoadCandidates={jest.fn()}
    />,
  );

  expect(screen.getByText('0 Skill · 0 MCP · 1 CLI')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /默认能力集/ }));
  expect(screen.getByText('CLIs')).toBeInTheDocument();
  expect(screen.getByText('Claude CLI')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '移除Claude CLI' })).not.toBeInTheDocument();
});

test('系统默认能力集隐藏 Skill、MCP 和 CLI 的添加入口', () => {
  render(
    <CapabilitySetManager
      sets={[
        {
          id: '600005',
          name: '默认能力集',
          isDefault: true,
          active: true,
          skills: [{ id: 'skill-1', name: '内置 Skill', active: true }],
          mcps: [{ serverCode: 'mcp.default', name: '内置 MCP', active: true }],
          clis: [{ code: 'claude', name: 'Claude CLI' }],
        },
      ]}
      mySkills={[]}
      marketSkills={[]}
      skillCenterSkills={[]}
      workshopSkills={[]}
      marketMcps={[]}
      editable
      onCreate={jest.fn()}
      onDelete={jest.fn()}
      onActive={jest.fn()}
      onSkill={jest.fn()}
      onSkillCenterReferences={jest.fn()}
      onMcp={jest.fn()}
      onUploadSkillFolder={jest.fn()}
      onLoadCandidates={jest.fn()}
    />,
  );

  fireEvent.click(screen.getByRole('button', { name: /默认能力集/ }));
  expect(screen.getByText('内置 Skill')).toBeInTheDocument();
  expect(screen.getByText('内置 MCP')).toBeInTheDocument();
  expect(screen.getByText('Claude CLI')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '添加' })).not.toBeInTheDocument();
  expect(screen.getByText('默认能力集')).toBeInTheDocument();
  expect(screen.getByTestId('default-capability-set-switch')).toBeInTheDocument();
});

test('默认能力集即使后端仍返回旧名称也统一展示新名称', () => {
  render(
    <CapabilitySetManager
      sets={[
        {
          id: '600005',
          name: '默认技能集',
          isDefault: true,
          active: true,
          skills: [],
          mcps: [],
          clis: [],
        },
      ]}
      mySkills={[]}
      marketSkills={[]}
      skillCenterSkills={[]}
      workshopSkills={[]}
      marketMcps={[]}
      editable
      onCreate={jest.fn()}
      onDelete={jest.fn()}
      onActive={jest.fn()}
      onSkill={jest.fn()}
      onSkillCenterReferences={jest.fn()}
      onMcp={jest.fn()}
      onUploadSkillFolder={jest.fn()}
      onLoadCandidates={jest.fn()}
    />,
  );

  expect(screen.getByText('默认能力集')).toBeInTheDocument();
  expect(screen.queryByText('默认技能集')).not.toBeInTheDocument();
});

test('移除 Skill 前要求二次确认', async () => {
  const onSkill = jest.fn().mockResolvedValue(undefined);
  render(
    <CapabilitySetManager
      sets={[
        {
          id: 'custom-set',
          name: '研发能力集',
          isDefault: false,
          active: true,
          skills: [{ id: 'skill-1', name: '代码审查', active: true }],
          mcps: [],
          clis: [],
        },
      ]}
      mySkills={[]}
      marketSkills={[]}
      skillCenterSkills={[]}
      workshopSkills={[]}
      marketMcps={[]}
      editable
      onCreate={jest.fn()}
      onDelete={jest.fn()}
      onActive={jest.fn()}
      onSkill={onSkill}
      onSkillCenterReferences={jest.fn()}
      onMcp={jest.fn()}
      onUploadSkillFolder={jest.fn()}
      onLoadCandidates={jest.fn()}
    />,
  );

  fireEvent.click(screen.getByRole('button', { name: '移除代码审查' }));
  expect(onSkill).not.toHaveBeenCalled();
  const dialog = await screen.findByRole('alertdialog');
  fireEvent.click(within(dialog).getByRole('button', { name: '确认移除' }));
  expect(onSkill).toHaveBeenCalledWith('custom-set', 'skill-1', false);
});

test('非默认能力集仍展示 Skill 和 MCP 的添加入口', () => {
  render(
    <CapabilitySetManager
      sets={[
        {
          id: 'custom-set',
          name: '自定义能力集',
          isDefault: false,
          active: true,
          skills: [],
          mcps: [],
          clis: [],
        },
      ]}
      mySkills={[]}
      marketSkills={[]}
      skillCenterSkills={[]}
      workshopSkills={[]}
      marketMcps={[]}
      editable
      onCreate={jest.fn()}
      onDelete={jest.fn()}
      onActive={jest.fn()}
      onSkill={jest.fn()}
      onSkillCenterReferences={jest.fn()}
      onMcp={jest.fn()}
      onUploadSkillFolder={jest.fn()}
      onLoadCandidates={jest.fn()}
    />,
  );

  expect(screen.getAllByRole('button', { name: '添加' })).toHaveLength(2);
});

test('成员卡片按设计稿展示来源标签与通栏单列样式', () => {
  render(
    <CapabilitySetManager
      sets={[{
        id: 'default-set',
        name: '默认能力集',
        isDefault: true,
        active: true,
        skills: [{ id: 'skill-1', name: '市场 Skill', version: 'V1.0', source: 'teamclaw-market', active: true }],
        mcps: [{ serverCode: 'mcp-1', name: '空间 MCP', source: 'workshop', active: true }],
        clis: [{ code: 'cli-1', name: 'DataPhin' }],
      }]}
      mySkills={[]}
      marketSkills={[]}
      skillCenterSkills={[]}
      workshopSkills={[]}
      marketMcps={[]}
      editable
      onCreate={jest.fn()}
      onDelete={jest.fn()}
      onActive={jest.fn()}
      onSkill={jest.fn()}
      onSkillCenterReferences={jest.fn()}
      onMcp={jest.fn()}
      onUploadSkillFolder={jest.fn()}
      onLoadCandidates={jest.fn()}
    />,
  );

  fireEvent.click(screen.getByRole('button', { name: /默认能力集/ }));
  expect(screen.getByText('市场')).toBeInTheDocument();
  expect(screen.getByText('空间')).toBeInTheDocument();
  expect(screen.getByText('V1.0')).toBeInTheDocument();
  expect(screen.getByText('市场 Skill').parentElement).toHaveClass('h-10');
});


test('默认能力集初始收起，刷新数据及重新进入保持用户选择', () => {
  const set = { id: 'default', name: '默认能力集', isDefault: true, active: true,
    skills: [], mcps: [], clis: [{ code: 'test', name: '内置 CLI' }] };
  localStorage.clear();
  const props = { botId: 'bot-1', authenticatedUserId: 'user-1', sets: [set], mySkills: [], marketSkills: [], skillCenterSkills: [], workshopSkills: [], marketMcps: [], editable: true,
    onCreate: jest.fn(), onDelete: jest.fn(), onActive: jest.fn(), onSkill: jest.fn(), onSkillCenterReferences: jest.fn(), onMcp: jest.fn(), onUploadSkillFolder: jest.fn(), onLoadCandidates: jest.fn() };
  const view = render(<CapabilitySetManager {...props} sets={[]} />);
  view.rerender(<CapabilitySetManager {...props} />);
  expect(screen.queryByText('内置 CLI')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /默认能力集/ }));
  view.rerender(<CapabilitySetManager {...props} sets={[{ ...set }]} />);
  expect(screen.getByText('内置 CLI')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /默认能力集/ }));
  view.rerender(<CapabilitySetManager {...props} sets={[{ ...set }]} />);
  expect(screen.queryByText('内置 CLI')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /默认能力集/ }));
  view.unmount();
  render(<CapabilitySetManager {...props} />);
  expect(screen.getByText('内置 CLI')).toBeInTheDocument();
});

// MCP 候选不跨弹窗会话缓存：打开 MCP 选择器即清空上一会话候选并先行置 loading
// （页面层 resetMcpCandidates 注入；防抖空窗不闪旧列表）。
test('打开 MCP 选择器时清空上一会话候选并先行置 loading', () => {
  const onResetMcpCandidates = jest.fn();
  render(
    <CapabilitySetManager
      sets={[
        { id: 'set-1', name: '个人能力集', isDefault: false, active: true, skills: [], mcps: [], clis: [] },
      ]}
      mySkills={[]}
      marketSkills={[]}
      skillCenterSkills={[]}
      workshopSkills={[]}
      marketMcps={[]}
      editable
      onCreate={jest.fn()}
      onDelete={jest.fn()}
      onActive={jest.fn()}
      onSkill={jest.fn()}
      onSkillCenterReferences={jest.fn()}
      onMcp={jest.fn()}
      onUploadSkillFolder={jest.fn()}
      onLoadCandidates={jest.fn().mockResolvedValue(undefined)}
      onResetMcpCandidates={onResetMcpCandidates}
    />,
  );

  // 集头折叠钮与启用 Switch 同名，按 aria-expanded 精确取折叠钮。
  fireEvent.click(screen.getByRole('button', { name: /个人能力集/, expanded: false }));
  fireEvent.click(screen.getAllByRole('button', { name: '添加' })[1]);
  expect(screen.getByRole('dialog', { name: '添加 MCP' })).toBeInTheDocument();
  expect(onResetMcpCandidates).toHaveBeenCalledTimes(1);
});
