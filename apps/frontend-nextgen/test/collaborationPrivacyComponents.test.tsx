/** @jest-environment jsdom */
import { existsSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { TextDecoder, TextEncoder } from 'node:util';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { FriendApprovalEditor } from '../src/components/CollaborationPrivacy/FriendApprovalEditor';
import { IdentityCard } from '../src/components/CollaborationPrivacy/IdentityCard';
import {
  buildOrganizationColumns,
  toggleOrganizationPath,
} from '../src/components/CollaborationPrivacy/OrganizationPathSelector/model';
import { PermissionCard } from '../src/components/CollaborationPrivacy/PermissionCard';
import { PublicationEditor } from '../src/components/CollaborationPrivacy/PublicationEditor';
import { RelationCard } from '../src/components/CollaborationPrivacy/RelationCard';
import { RequestList } from '../src/components/CollaborationPrivacy/RequestList';
import { ScopeViewer } from '../src/components/CollaborationPrivacy/ScopeViewer';
import { ConfirmDialog } from '../src/components/ui/ConfirmDialog';
import { Switch } from '../src/components/ui/Switch';
import type { CollaborationBot } from '../src/domain/collaborationPrivacy/types';
import { directSettingLabel } from '../src/hooks/collaborationPrivacyHelpers';

jest.mock('@umijs/max', () => ({ history: { push: jest.fn() } }));

Object.assign(globalThis, { TextDecoder, TextEncoder });
(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const { renderToStaticMarkup } = require('react-dom/server') as typeof import('react-dom/server');

const bot: CollaborationBot = {
  id: '20260825_mbu0ey8f:900004',
  name: '产品协作助手',
  engine: 'OpenClaw',
  joinedBcn: true,
  collaborationStatus: 'online',
  profilePublic: true,
  taskClaimingEnabled: true,
  dreamModelEnabled: false,
  publication: { user: { scope: 'all', organizationPaths: [] }, bot: { scope: 'none', organizationPaths: [] } },
  pendingPublications: {},
  friendApproval: { mode: 'all', exemptOrganizationPaths: [] },
};

test('Dream Mode 开关使用正确提示文案', () => {
  expect(directSettingLabel('dreamModelEnabled', true)).toBe('已开启 Dream Mode');
  expect(directSettingLabel('dreamModelEnabled', false)).toBe('已关闭 Dream Mode');
});

function renderWithPortals(element: React.ReactElement) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  act(() => root.render(element));
  const html = document.body.innerHTML;
  act(() => root.unmount());
  container.remove();
  return html;
}

describe('collaboration privacy accessible UI', () => {
  test('操作结果使用全局 Toast，不在弹窗内容区插入状态提示条', () => {
    const dialogSource = readFileSync(
      path.join(process.cwd(), 'src/components/CollaborationPrivacy/BotGeneralConfigDialog/index.tsx'),
      'utf8',
    );
    const hookSource = readFileSync(path.join(process.cwd(), 'src/hooks/useCollaborationPrivacy.ts'), 'utf8');
    // 动作编排拆至子 Hook 后,notify/文案契约由主 Hook + 子 Hook 共同履行。
    const actionsSource = readFileSync(path.join(process.cwd(), 'src/hooks/useCollaborationPrivacyActions.ts'), 'utf8');
    const userRiskSource = readFileSync(path.join(process.cwd(), 'src/hooks/useCollaborationPrivacyUserRisk.ts'), 'utf8');
    const privacySources = `${hookSource}\n${actionsSource}\n${userRiskSource}`;
    const helperSource = readFileSync(path.join(process.cwd(), 'src/hooks/collaborationPrivacyHelpers.ts'), 'utf8');

    expect(dialogSource).not.toContain('PageMessage');
    // 错误/成功经统一 notify 入口（全局上方居中、错误 6s、可关），页面 Hook 不单独设置位置。
    expect(privacySources).not.toContain("position: 'top-center'");
    expect(privacySources).toContain("from '@/components/ui/notify'");
    expect(privacySources).toContain('notifyError');
    expect(privacySources).toContain('notifySuccess');
    expect(hookSource).toContain('publicationSuccessMessage(config)');
    expect(helperSource).toContain('Bot 可见性已更新为不可见，当前立即生效');
    expect(helperSource).toContain('可见性变更申请已提交，当前可见性保持不变');
    expect(actionsSource).toContain('好友审批策略已更新为“无需审批”');
    expect(actionsSource).toContain('好友审批策略已更新为“全部审批”');
    expect(helperSource).toContain("config.scope === 'none'");
    expect(hookSource).not.toContain('setFeedback');
    expect(hookSource).not.toContain('Mock 审批');
    expect(hookSource).not.toContain('（Mock）');
  });

  test('通用配置弹窗不包含开发验证文案，Mock 列表不展示 BCN 例外样例', () => {
    const dialogSource = readFileSync(
      path.join(process.cwd(), 'src/components/CollaborationPrivacy/BotGeneralConfigDialog/index.tsx'),
      'utf8',
    );
    const mockPath = path.join(process.cwd(), 'mock/collaborationPrivacy.ts');
    // Open Core intentionally excludes the development mock tree.
    const mockSource = existsSync(mockPath) ? readFileSync(mockPath, 'utf8') : '';

    expect(dialogSource).not.toContain('协作治理');
    expect(dialogSource).not.toContain('Mock 验证');
    expect(dialogSource).not.toContain('sample-only Mock 数据');
    expect(mockSource).not.toContain('待接入助手');
    expect(mockSource).not.toContain('joined_bcn: false');
  });

  test('Switch 暴露标准 switch 语义和动态名称', () => {
    const html = renderToStaticMarkup(<Switch checked aria-label="开启任务认领" onCheckedChange={jest.fn()} />);
    expect(html).toContain('role="switch"');
    expect(html).toContain('aria-checked="true"');
    expect(html).toContain('aria-label="开启任务认领"');
  });

  test('ConfirmDialog 使用项目 Button 且提供 alertdialog 语义', () => {
    const html = renderWithPortals(
      <ConfirmDialog
        open
        title="确认隐藏 Bot"
        description="隐藏后将不再参与协作群。"
        onCancel={jest.fn()}
        onConfirm={jest.fn()}
      />,
    );
    expect(html).toContain('role="alertdialog"');
    expect(html).toContain('取消');
    expect(html).toContain('确认');
    expect(html).not.toContain('<dialog');
  });

  test('Bot 卡片不展示 Mock、BCN 或群聊状态标签', () => {
    const html = renderToStaticMarkup(
      <PermissionCard
        bot={bot}
        busyAction={null}
        onCopyId={jest.fn()}
        onRefresh={jest.fn()}
        onToggleDirect={jest.fn()}
        onEditPublication={jest.fn()}
        onEditFriendApproval={jest.fn()}
        onViewScope={jest.fn()}
        onViewFriendApprovalScope={jest.fn()}
      />,
    );
    expect(html).not.toContain('示例数据');
    expect(html).not.toContain('已加入 BCN');
    expect(html).not.toContain('未加入 BCN');
    expect(html).not.toContain('群聊在线');
    expect(html).not.toContain('群聊隐身');
    expect(html).toContain('OpenClaw');
    expect(html).not.toContain('bg-gray-');
    expect(html).not.toContain('animate-pulse');
    expect(html).toContain('>Bot UUID<');
    // unify-tooltip-antd：截断 UUID 的完整值由统一 Tooltip 承载（个 hover 打开），
    // 原生 title= 已按 spec 治理规则迁移移除；关闭态不渲染 Portal 内气泡属预期。
    expect(html).not.toContain('title="20260825_mbu0ey8f:900004"');
    expect(html).toContain('>20260825_mbu0ey8f:900004</code>');
    expect(html).not.toContain('Bot ID：20260825_mbu0ey8f:900004');
    expect(html).toContain('aria-label="复制 产品协作助手 的 Bot UUID"');
    expect(html).toContain('参与协作群聊');
    expect(html).toContain('控制当前 Bot 是否可参与群聊。关闭后无法加入新协作群，已加入的协作群也不再回复。');
    expect(html).toContain('允许其他用户在群聊中通过「融合模式」查看公开画像并进行跨 Bot 增量洞察。');
    expect(html).toContain('公开 Bot 画像');
    expect(html).toContain('开启后，Bot 将每天自动扫描任务广场并认领可执行的任务。');
    expect(html).toContain('开启后，Bot 将每天基于用户数据（语雀、会议纪要等）挖掘潜在任务并推送。');
    expect(html).not.toContain('协作群可见');
    expect(html).not.toContain('在协作群中隐身');
    expect(html).toContain('text-xs font-semibold tracking-wide text-muted-foreground');
    expect(html).toContain('mb-3 flex items-center');
    expect(html).not.toContain('border-b border-border pb-2');
    expect(html).toContain('divide-y divide-divider');

    const collaborationPrivacyHelpersSource = readFileSync(
      path.join(process.cwd(), 'src/hooks/collaborationPrivacyHelpers.ts'),
      'utf8',
    );
    expect(collaborationPrivacyHelpersSource).toContain(
      '开启后可加入新协作群，并在已加入的协作群会话中回复消息。好友单聊不受影响。',
    );
    expect(collaborationPrivacyHelpersSource).toContain(
      '关闭后无法加入新协作群，并停止在已加入的协作群会话中回复消息。好友单聊不受影响。',
    );
  });

  test('身份卡展示 user_id 工号和原始 dept_name，部门同步入口保持紧凑', () => {
    const html = renderToStaticMarkup(
      <IdentityCard
        identity={{
          displayName: '示例管理员',
          employeeNumber: '900004',
          departmentPath: ['示例集团-产品部'],
          lastSyncedAt: '2026-08-18T08:00:00.000Z',
        }}
        avatarUrl="https://avatar.example/admin.png"
        syncing={false}
        onSync={jest.fn()}
      />,
    );

    expect(html).toContain('aria-label="同步用户部门信息"');
    expect(html).toContain('src="https://avatar.example/admin.png"');
    expect(html).toContain('alt="示例管理员"');
    expect(html).not.toContain('UserRound');
    expect(html).not.toContain('title="同步用户部门信息"');
    expect(html).toContain('h-5 w-5 shrink-0 rounded-md p-0');
    expect(html).toContain('text-base font-semibold text-foreground');
    expect(html).toContain('text-xs text-muted-foreground');
    expect(html).toContain('text-xs leading-5 text-muted-foreground');
    expect(html).not.toContain('text-sm leading-6 text-[var(--color-muted)]');
    expect(html).toContain('工号 900004');
    expect(html).toContain('示例集团-产品部');
    expect(html).not.toContain('示例集团 / 产品部');
    expect(html).not.toContain('同步部门');
    expect(html).not.toContain('最近同步');
  });

  test('Open Core 身份卡使用认证 User 名称并隐藏部门信息', () => {
    const html = renderToStaticMarkup(
      <IdentityCard
        identity={{
          displayName: '组织接口名称',
          employeeNumber: 'internal-900004',
          departmentPath: ['内部集团-产品部'],
          lastSyncedAt: '2026-08-18T08:00:00.000Z',
        }}
        authenticatedIdentity={{ userId: 'external-user-1', displayName: '开源用户', online: true }}
        showDepartment={false}
        syncing={false}
        onSync={jest.fn()}
      />,
    );

    expect(html).toContain('开源用户');
    expect(html).toContain('工号 external-user-1');
    expect(html).not.toContain('组织接口名称');
    expect(html).not.toContain('internal-900004');
    expect(html).not.toContain('内部集团-产品部');
    expect(html).not.toContain('同步用户部门信息');
  });

  test('待审批可见性只透出审批进度入口', () => {
    const html = renderToStaticMarkup(
      <RelationCard
        audience="user"
        config={{ scope: 'restricted', organizationPaths: [['示例集团', '产品部']] }}
        pending={{
          id: 'MOCK-WO-24081801',
          audience: 'user',
          target: { scope: 'all', organizationPaths: [] },
          submittedAt: '2026-08-18T09:30:00.000Z',
          approvalUrl: 'https://approval.example.com/ticket/MOCK-WO-24081801',
        }}
        onEdit={jest.fn()}
        onViewScope={jest.fn()}
      />,
    );

    expect(html).toContain('查看审批进度');
    expect(html).toContain('<a');
    expect(html).toContain('href="https://approval.example.com/ticket/MOCK-WO-24081801"');
    expect(html).toContain('target="_blank"');
    expect(html).toContain('rel="noopener noreferrer"');
    expect(html).not.toContain('Mock 工单');
    expect(html).not.toContain('目标配置尚未生效');
    expect(html).not.toContain('>MOCK-WO-24081801<');
  });

  test('待审批响应没有安全审批地址时不渲染伪造入口', () => {
    const html = renderToStaticMarkup(
      <RelationCard
        audience="bot"
        config={{ scope: 'all', organizationPaths: [] }}
        pending={{
          id: 'PENDING-bot',
          audience: 'bot',
          target: { scope: 'restricted', organizationPaths: [['示例集团']] },
          submittedAt: '2026-08-18T09:30:00.000Z',
        }}
        onEdit={jest.fn()}
        onViewScope={jest.fn()}
      />,
    );

    expect(html).toContain('待审批');
    expect(html).not.toContain('查看审批进度');
    expect(html).not.toContain('/admin/work-orders');
  });

  test('审批中在途行提供刷新状态入口，未提供回调时不渲染', () => {
    const approvingStatus = {
      kind: 'approving' as const,
      detailUrl: null,
      onViewApprovalProgress: jest.fn(),
    };
    const html = renderToStaticMarkup(
      <RelationCard
        audience="user"
        config={{ scope: 'all', organizationPaths: [] }}
        riskStatus={{ ...approvingStatus, onRefreshStatus: jest.fn(), refreshingStatus: false }}
        onEdit={jest.fn()}
        onViewScope={jest.fn()}
      />,
    );
    expect(html).toContain('审批中');
    expect(html).toContain('查看审批进度');
    expect(html).toContain('刷新状态');

    // 未提供刷新回调（宿主未接 hook）时不渲染。
    const withoutCallback = renderToStaticMarkup(
      <RelationCard
        audience="user"
        config={{ scope: 'all', organizationPaths: [] }}
        riskStatus={approvingStatus}
        onEdit={jest.fn()}
        onViewScope={jest.fn()}
      />,
    );
    expect(withoutCallback).toContain('审批中');
    expect(withoutCallback).not.toContain('刷新状态');

    // 风险动线审批期后端把同一申请投影进 BCS friend_ext（pendingPublications），
    // 刷新入口不因 pending 隐藏——角标/外链仍按 pending 优先，避免双徽标。
    const withPending = renderToStaticMarkup(
      <RelationCard
        audience="user"
        config={{ scope: 'all', organizationPaths: [] }}
        pending={{
          id: 'MOCK-WO-24081802',
          audience: 'user',
          target: { scope: 'all', organizationPaths: [] },
          submittedAt: '2026-08-18T09:30:00.000Z',
        }}
        riskStatus={{ ...approvingStatus, onRefreshStatus: jest.fn() }}
        onEdit={jest.fn()}
        onViewScope={jest.fn()}
      />,
    );
    expect(withPending).toContain('待审批');
    expect(withPending).toContain('刷新状态');
  });

  test('组织级联支持可变层级且父级和中间层级均可选择', () => {
    const options = [
      ['示例集团', '平台事业群'],
      ['示例集团', '企业服务事业群', '协作平台部', '体验团队', '增长小组'],
      ['另一家公司'],
    ];

    expect(buildOrganizationColumns(options, [])).toHaveLength(1);
    expect(buildOrganizationColumns(options, ['示例集团', '企业服务事业群', '协作平台部', '体验团队'])).toHaveLength(5);
    expect(toggleOrganizationPath([], ['示例集团'])).toEqual([['示例集团']]);
    expect(toggleOrganizationPath([['示例集团']], ['示例集团'])).toEqual([]);

    const selectorSource = readFileSync(
      path.join(process.cwd(), 'src/components/CollaborationPrivacy/OrganizationPathSelector/index.tsx'),
      'utf8',
    );
    expect(selectorSource).toContain('overflow-x-auto');
    expect(selectorSource).toContain('w-56 shrink-0');
    expect(selectorSource).not.toContain('lg:grid-cols-4');
    expect(selectorSource).not.toContain('truncate');
    expect(selectorSource).not.toContain('已选团队范围');
    expect(selectorSource).not.toContain('团队节点');
  });

  test('好友审批摘要统一使用组织范围口径', () => {
    const onViewScope = jest.fn();
    const html = renderToStaticMarkup(
      <RequestList
        config={{ mode: 'partial_exempt', exemptOrganizationPaths: [['示例集团'], ['示例集团', '技术部']] }}
        disabled={false}
        onEdit={jest.fn()}
        onViewScope={onViewScope}
      />,
    );
    expect(html).toContain('部分组织免审批');
    expect(html).toContain('2 个免审批范围');
    expect(html).not.toContain('>查看<');
    expect(html).not.toContain('部分团队免审批');
  });

  test('好友审批免审批范围可独立查看具体组织路径', () => {
    const html = renderWithPortals(
      <ScopeViewer
        open
        kind="friendApproval"
        config={{
          mode: 'partial_exempt',
          exemptOrganizationPaths: [
            ['示例集团', '技术部'],
            ['示例集团', '产品部'],
          ],
        }}
        onClose={jest.fn()}
      />,
    );

    expect(html).toContain('好友申请免审批范围');
    expect(html).toContain('示例集团 / 技术部');
    expect(html).toContain('示例集团 / 产品部');
  });

  test('好友审批范围未解析出名称时不再把部门编码当作展示名称', () => {
    const html = renderWithPortals(
      <ScopeViewer
        open
        kind="friendApproval"
        config={{ mode: 'partial_exempt', exemptOrganizationPaths: [], exemptDepartmentNos: ['A4195', 'A4196'] }}
        onClose={jest.fn()}
      />,
    );

    expect(html).toContain('范围数量：2');
    expect(html).toContain('部门名称暂未加载');
    expect(html).not.toContain('部门编码：');
    expect(html).not.toContain('A4195');
    expect(html).not.toContain('A4196');
  });

  test('Bot 可见性编辑器按对象使用易理解的发现与好友申请文案', () => {
    const userHtml = renderWithPortals(
      <PublicationEditor
        open
        audience="user"
        initialConfig={{ scope: 'all', organizationPaths: [] }}
        onSearch={jest.fn()}
        onClose={jest.fn()}
        onSubmit={jest.fn()}
      />,
    );
    expect(userHtml).toContain('其他用户无法发现该 Bot');
    expect(userHtml).toContain('其他用户可见，也可申请好友');
    expect(userHtml).not.toContain('仅选中组织范围内的用户可申请好友');
    expect(userHtml).not.toContain('该受众');
    expect(userHtml).not.toContain('所有主体');

    const botHtml = renderWithPortals(
      <PublicationEditor
        open
        audience="bot"
        initialConfig={{ scope: 'all', organizationPaths: [] }}
        onSearch={jest.fn()}
        onClose={jest.fn()}
        onSubmit={jest.fn()}
      />,
    );
    expect(botHtml).toContain('其他 Bot 无法发现该 Bot');
    expect(botHtml).toContain('其他 Bot 可见，也可申请好友');
    expect(botHtml).not.toContain('其他用户可见');
  });

  test('Open Core 读取存量限制范围时 fail closed 且不展示组织选择', () => {
    const html = renderWithPortals(
      <PublicationEditor
        open
        audience="user"
        initialConfig={{ scope: 'restricted', organizationPaths: [['示例集团', '事业部', '部门', '团队']] }}
        onSearch={jest.fn()}
        onClose={jest.fn()}
        onSubmit={jest.fn()}
      />,
    );
    expect(html).toContain('不可见');
    expect(html).toContain('“限定组织可申请”已下线，请重新选择“不可见”或“全部可见”。');
    expect(html).not.toContain('选择组织范围');
    expect(html).not.toContain('已选组织范围（1）');
    expect(html).not.toContain('示例集团 / 事业部 / 部门 / 团队');
    expect(html).not.toContain('配置未发生变化，无需提交审批');
    expect(html).not.toContain('Mock');
  });

  test('协作权限页内常态与动态说明 Tooltip 统一使用 200ms 延迟', () => {
    const tooltipSource = readFileSync(
      path.join(process.cwd(), 'src/components/CollaborationPrivacy/HelpTooltip/index.tsx'),
      'utf8',
    );
    const relationSource = readFileSync(
      path.join(process.cwd(), 'src/components/CollaborationPrivacy/RelationCard/index.tsx'),
      'utf8',
    );
    const requestSource = readFileSync(
      path.join(process.cwd(), 'src/components/CollaborationPrivacy/RequestList/index.tsx'),
      'utf8',
    );

    expect(tooltipSource).toContain('collaborationPrivacyTooltipDelayMs');
    expect(tooltipSource).toContain('LabelHelpTooltip');
    expect(tooltipSource).toContain('ControlStateTooltip');
    expect(relationSource).not.toContain('Tooltip');
    expect(requestSource).not.toContain('Tooltip');
  });

  test('检测失败提示条提供手动刷新入口且与旧记录同步提示一致', () => {
    const failedRecord = {
      risk_check_id: 'rk-1',
      phase: 'CHECKING',
      security_status: 'REJECT',
      detail_url: 'https://example.test/risk/rk-1',
      auto_poll_paused: true,
      auto_poll_until: null,
      next_action_at: null,
      target: { public_scope: 'user', visibility: 'PUBLIC', view_depts: [] },
      error_reason: null,
      invalidation_reason: null,
      approval_puid: null,
    };
    const html = renderWithPortals(
      <PublicationEditor
        open
        audience="user"
        initialConfig={{ scope: 'all', organizationPaths: [] }}
        risk={{
          uiState: { kind: 'failed', record: failedRecord },
          record: failedRecord,
          isCreating: false,
          refreshCurrent: jest.fn(),
          isRefreshing: false,
          retryCurrent: jest.fn(),
        }}
        onSearch={jest.fn()}
        onClose={jest.fn()}
        onSubmit={jest.fn()}
      />,
    );

    expect(html).toContain('Bot 公开风险前置检测未通过');
    expect(html).toContain('刷新状态');
    expect(html).toContain('重新申请');
    expect(html).toContain('查看检测工单');
  });

  test('审批同意后配置变更，提示发布被拦并仅提供重新申请', () => {
    const record = {
      risk_check_id: 'rk-blocked',
      phase: 'NEEDS_ATTENTION',
      security_status: 'PASS',
      detail_url: null,
      auto_poll_paused: false,
      auto_poll_until: null,
      next_action_at: null,
      target: { public_scope: 'user', visibility: 'public', view_depts: [] },
      error_reason: 'CONFIG_CHANGED',
      invalidation_reason: null,
      approval_puid: 'approval-id',
      approval_decision: 'AGREE',
    };
    const html = renderWithPortals(
      <PublicationEditor
        open
        audience="user"
        initialConfig={{ scope: 'none', organizationPaths: [] }}
        risk={{
          uiState: { kind: 'attention', record },
          record,
          isCreating: false,
          refreshCurrent: jest.fn(),
          retryCurrent: jest.fn(),
        }}
        onSearch={jest.fn()}
        onClose={jest.fn()}
        onSubmit={jest.fn()}
      />,
    );

    expect(html).toContain('配置已变更，本次公开未生效');
    expect(html).toContain('审批已通过');
    expect(html).toContain('重新申请');
    expect(html).not.toContain('刷新状态');
  });

  test('未提供刷新回调时失败提示条不渲染刷新按钮', () => {
    const failedRecord = {
      risk_check_id: 'rk-1',
      phase: 'CHECKING',
      security_status: 'REJECT',
      detail_url: null,
      auto_poll_paused: true,
      auto_poll_until: null,
      next_action_at: null,
      target: { public_scope: 'user', visibility: 'PUBLIC', view_depts: [] },
      error_reason: null,
      invalidation_reason: null,
      approval_puid: null,
    };
    const html = renderWithPortals(
      <PublicationEditor
        open
        audience="user"
        initialConfig={{ scope: 'all', organizationPaths: [] }}
        risk={{ uiState: { kind: 'failed', record: failedRecord }, record: failedRecord, isCreating: false }}
        onSearch={jest.fn()}
        onClose={jest.fn()}
        onSubmit={jest.fn()}
      />,
    );

    expect(html).toContain('Bot 公开风险前置检测未通过');
    expect(html).not.toContain('刷新状态');
  });

  test('检测进行中提示条提供手动刷新入口（可穿透后端暂停轮询态）', () => {
    // 检测超时（5 分钟）后端仅暂停自动轮询、状态停留「检测中」无终态：
    // 提示条须提供「刷新状态」入口，让用户主动同步最新结论。
    const checkingRecord = {
      risk_check_id: 'rk-9',
      phase: 'CHECKING',
      security_status: 'DETECTING',
      detail_url: 'https://example.test/risk/rk-9',
      auto_poll_paused: true,
      auto_poll_until: null,
      next_action_at: null,
      target: { public_scope: 'user', visibility: 'PUBLIC', view_depts: [] },
      error_reason: null,
      invalidation_reason: null,
      approval_puid: null,
    };
    const html = renderWithPortals(
      <PublicationEditor
        open
        audience="user"
        initialConfig={{ scope: 'all', organizationPaths: [] }}
        risk={{
          uiState: { kind: 'checking', record: checkingRecord },
          record: checkingRecord,
          isCreating: false,
          refreshCurrent: jest.fn(),
          isRefreshing: false,
        }}
        onSearch={jest.fn()}
        onClose={jest.fn()}
        onSubmit={jest.fn()}
      />,
    );

    expect(html).toContain('Bot公开风险前置检测进行中');
    expect(html).toContain('查看检测工单');
    expect(html).toContain('刷新状态');
    expect(html).toContain('若长时间停留在检测中，可手动刷新同步最新结论。');
  });

  test('在途提示条未提供刷新回调时不渲染刷新按钮', () => {
    const checkingRecord = {
      risk_check_id: 'rk-10',
      phase: 'CHECKING',
      security_status: 'DETECTING',
      detail_url: null,
      auto_poll_paused: true,
      auto_poll_until: null,
      next_action_at: null,
      target: { public_scope: 'user', visibility: 'PUBLIC', view_depts: [] },
      error_reason: null,
      invalidation_reason: null,
      approval_puid: null,
    };
    const html = renderWithPortals(
      <PublicationEditor
        open
        audience="user"
        initialConfig={{ scope: 'all', organizationPaths: [] }}
        risk={{ uiState: { kind: 'checking', record: checkingRecord }, record: checkingRecord, isCreating: false }}
        onSearch={jest.fn()}
        onClose={jest.fn()}
        onSubmit={jest.fn()}
      />,
    );

    expect(html).toContain('Bot公开风险前置检测进行中');
    expect(html).toContain('检测工单号：rk-10');
    expect(html).not.toContain('刷新状态');
  });

  test('审批中在途卡入口为审批进度而非检测工单', () => {
    // 检测通过进入 APPROVING 后，检测单已完成使命：入口须切换为「查看审批进度」，
    // 与行级（RelationCard）共用同一审批工单外链（friend_ext 投影），不再透出检测工单链接。
    const approvingRecord = {
      risk_check_id: 'rk-20',
      phase: 'APPROVING',
      security_status: 'PASS',
      detail_url: 'https://example.test/risk/rk-20',
      auto_poll_paused: false,
      auto_poll_until: '2026-11-26T09:36:28',
      next_action_at: null,
      target: { public_scope: 'user', visibility: 'public', view_depts: [] },
      error_reason: null,
      invalidation_reason: null,
      approval_puid: 'antprocess-agentclaw_botpublic_risk-rk-20',
    };
    const renderApproving = (approvalUrl?: string | null) =>
      renderWithPortals(
        <PublicationEditor
          open
          audience="user"
          initialConfig={{ scope: 'all', organizationPaths: [] }}
          risk={{
            uiState: { kind: 'approving', record: approvingRecord },
            record: approvingRecord,
            approvalUrl,
            isCreating: false,
            refreshCurrent: jest.fn(),
            isRefreshing: false,
          }}
          onSearch={jest.fn()}
          onClose={jest.fn()}
          onSubmit={jest.fn()}
        />,
      );

    const withUrl = renderApproving('https://approval.example.com/order/rk-20');
    expect(withUrl).toContain('公开工单审批进行中');
    expect(withUrl).toContain('查看审批进度');
    expect(withUrl).toContain('<a');
    expect(withUrl).toContain('href="https://approval.example.com/order/rk-20"');
    expect(withUrl).toContain('target="_blank"');
    expect(withUrl).toContain('rel="noopener noreferrer"');
    expect(withUrl).not.toContain('查看检测工单');
    expect(withUrl).not.toContain('https://example.test/risk/rk-20');

    // 无 friend_ext 投影外链时回退工单中心入口，与行级 fallback 语义一致。
    const withoutUrl = renderApproving(null);
    expect(withoutUrl).toContain('查看审批进度');
    expect(withoutUrl).not.toContain('查看检测工单');
  });

  test('Bot 可见性和好友审批编辑器使用单选组语义', () => {
    const publicationHtml = renderWithPortals(
      <PublicationEditor
        open
        audience="user"
        initialConfig={{ scope: 'all', organizationPaths: [] }}
        onSearch={jest.fn()}
        onClose={jest.fn()}
        onSubmit={jest.fn()}
      />,
    );
    expect(publicationHtml).toContain('role="radiogroup"');
    expect(publicationHtml).toContain('aria-label="Bot 可见性"');
    expect(publicationHtml).toContain('role="radio"');
    expect(publicationHtml).toContain('aria-checked="true"');

    const friendApprovalHtml = renderWithPortals(
      <FriendApprovalEditor
        open
        initialConfig={{ mode: 'all', exemptOrganizationPaths: [] }}
        onSearch={jest.fn()}
        onClose={jest.fn()}
        onSubmit={jest.fn()}
      />,
    );
    expect(friendApprovalHtml).toContain('role="radiogroup"');
    expect(friendApprovalHtml).toContain('aria-label="好友审批策略"');
    expect(friendApprovalHtml).toContain('role="radio"');
    expect(friendApprovalHtml).toContain('aria-checked="true"');
  });
});
