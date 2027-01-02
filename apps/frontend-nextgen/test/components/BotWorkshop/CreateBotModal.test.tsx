/** @jest-environment jsdom */
import { defaultCapabilities, extendCapabilities } from '@/capabilities';
import CreateBotModal from '@/components/BotWorkshop/CreateBotModal';
import { AgentCodingSection } from '@/components/BotWorkshop/CreateBotModal/agentCoding/AgentCodingSection';
import type { AgentCodingDraft } from '@/domain/botWorkshop';
import React from 'react';
import { BackendRequestError, backendRequest } from '@/services/backendApi/httpClient';
import {
  agentCodingTemplateService,
  type AgentCodingTemplate,
} from '@/services/botWorkshop/agentCodingTemplateService';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { history } from '@umijs/max';

jest.mock('@/services/botWorkshop/agentCodingTemplateService', () => {
  const actual = jest.requireActual('@/services/botWorkshop/agentCodingTemplateService');
  return {
    ...actual,
    agentCodingTemplateService: { ...actual.agentCodingTemplateService, list: jest.fn() },
  };
});

jest.mock('@/services/backendApi/httpClient', () => ({
  ...jest.requireActual('@/services/backendApi/httpClient'),
  backendRequest: jest.fn(),
}));

jest.mock('@umijs/max', () => ({ history: { push: jest.fn() } }));

const templateList = agentCodingTemplateService.list as jest.Mock;

const makeTemplate = (): AgentCodingTemplate => ({
  key: 'architect',
  versionId: 'version-1',
  name: '架构 Bot',
  description: '从仓库理解架构',
  engine: 'claude_code',
  templateType: 'architect',
  source: 'official',
  fields: [],
  config: {},
  raw: {},
  capabilityTags: [],
});

beforeEach(() => {
  Object.defineProperty(globalThis, 'ResizeObserver', {
    configurable: true,
    value: class ResizeObserverMock {
      observe() {}

      unobserve() {}

      disconnect() {}
    },
  });
  HTMLElement.prototype.hasPointerCapture = jest.fn(() => false);
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
  HTMLElement.prototype.scrollIntoView = jest.fn();
  jest.mocked(backendRequest).mockReset();
  templateList.mockReset().mockResolvedValue([]);
});

afterEach(() => {
  jest.useRealTimers();
  // 注入过 overlay 引擎清单的用例退出时还原 Open 默认，避免污染同文件后续用例。
  extendCapabilities({
    getBotEngineOptions: defaultCapabilities.getBotEngineOptions,
    getHumanIdentity: defaultCapabilities.getHumanIdentity,
  });
});

test('创建云端 Bot（Open Core 形态）卡片化展示 OpenClaw + Claude Code，不渲染内部引擎和引擎下拉', () => {
  render(
    <CreateBotModal
      scenario="cloud"
      spaces={[{ id: '10001', name: '个人空间', ownership: 'personal', canCreate: true }]}
      creating={false}
      onClose={jest.fn()}
      onSubmit={jest.fn()}
    />,
  );

  expect(screen.getByRole('button', { name: 'OpenClaw' })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByRole('button', { name: 'Claude Code' })).toHaveAttribute('aria-pressed', 'false');
  expect(screen.getByText('通用 AI 对话助手，适用于日常工作与知识问答')).toBeInTheDocument();
  expect(screen.getByText('原生 Claude Code 引擎')).toBeInTheDocument();
  expect(screen.queryByText('Claudecode引擎-原生')).not.toBeInTheDocument();

  expect(screen.queryByRole('button', { name: 'AgentCoding' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Hermes' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'TEClaw' })).not.toBeInTheDocument();
  expect(screen.queryByRole('combobox', { name: '引擎类型' })).not.toBeInTheDocument();
  expect(screen.getByText('Bot 头像')).toBeInTheDocument();
  // figma 稿 node 2074:9156:候选行单行 10 候选 + 行尾换一批槽;上传改为「自定义」Tab 内槽位。
  expect(screen.queryByRole('button', { name: '上传图片' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: /换一批/ })).toBeInTheDocument();
  expect(screen.getAllByRole('button', { name: /选择头像/ })).toHaveLength(10);
});

test('创建 Bot 时上传图片会写入提交参数中的 avatarUrl', async () => {
  const imageSpy = jest.spyOn(globalThis, 'Image').mockImplementation(() => {
    const image = {
      naturalWidth: 1,
      naturalHeight: 1,
      onload: null as (() => void) | null,
      set src(_value: string) { this.onload?.(); },
    };
    return image as unknown as HTMLImageElement;
  });
  const onSubmit = jest.fn().mockResolvedValue(undefined);
  render(
    <CreateBotModal
      scenario="cloud"
      spaces={[{ id: '10001', name: '个人空间', ownership: 'personal', canCreate: true }]}
      creating={false}
      onClose={jest.fn()}
      onSubmit={onSubmit}
    />,
  );
  fireEvent.change(screen.getByPlaceholderText('例如：项目知识助手'), { target: { value: '头像 Bot' } });
  const input = screen.getByLabelText('上传 Bot 头像') as HTMLInputElement;
  const png = Uint8Array.from(atob('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/aWQAAAAASUVORK5CYII='), (char) => char.charCodeAt(0));
  const file = new File([png], 'avatar.png', { type: 'image/png' });
  fireEvent.change(input, { target: { files: [file] } });
  // 单图语义:上传后切到「自定义」Tab 可见已上传图(新交互无「当前头像」大缩略图)。
  fireEvent.click(screen.getByRole('tab', { name: '自定义' }));
  await waitFor(() =>
    expect(screen.getByAltText('已上传头像')).toHaveAttribute(
      'src',
      expect.stringMatching(/^data:image\/png;base64,/),
    ),
  );
  fireEvent.click(screen.getByRole('button', { name: '创建云端 Bot' }));

  expect(onSubmit).toHaveBeenCalledWith(
    expect.objectContaining({ name: '头像 Bot', avatarUrl: expect.stringMatching(/^data:image\/png;base64,/) }),
  );
  imageSpy.mockRestore();
});

test('capability 引擎清单为空时显示错误并禁用创建，不回退硬编码引擎', () => {
  extendCapabilities({
    getBotEngineOptions: () => ({ status: 'available', value: [] }),
  });
  render(
    <CreateBotModal
      scenario="cloud"
      spaces={[{ id: '10001', name: '个人空间', ownership: 'personal', canCreate: true }]}
      creating={false}
      onClose={jest.fn()}
      onSubmit={jest.fn()}
    />,
  );

  expect(screen.getByRole('alert')).toHaveTextContent('当前环境未提供可创建引擎');
  expect(screen.queryByRole('button', { name: 'OpenClaw' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '创建云端 Bot' })).toBeDisabled();
});

test('internal overlay 引擎卡片沿用 open-claw 描述，选中 AgentCoding 后才加载并展开模板', async () => {
  extendCapabilities({
    getBotEngineOptions: () => ({
      status: 'available',
      value: [
        { value: 'openclaw', label: 'OpenClaw', description: '通用 AI 对话助手，适用于日常工作与知识问答' },
        {
          value: 'aicoding',
          label: 'AgentCoding',
          description: '适合复杂研发任务，可理解代码仓库、规划方案并自动完成代码修改',
          createPanel: 'agent-coding',
        },
        { value: 'hermes', label: 'Hermes', description: 'Hermes agent，支持skill自进化' },
        {
          value: 'teclaw',
          label: 'TEClaw',
          description: '企业级分布式Agent，支持多租户隔离与高并发，数据持久化且权限可控',
        },
      ],
    }),
  });
  templateList.mockResolvedValue([makeTemplate()]);
  render(
    <CreateBotModal
      scenario="cloud"
      spaces={[{ id: '10001', name: '个人空间', ownership: 'personal', canCreate: true }]}
      creating={false}
      onClose={jest.fn()}
      onSubmit={jest.fn()}
    />,
  );

  for (const option of ['OpenClaw', 'AgentCoding', 'Hermes', 'TEClaw']) {
    expect(screen.getByRole('button', { name: option })).toBeInTheDocument();
  }
  expect(screen.getByText('Hermes agent，支持skill自进化')).toBeInTheDocument();
  expect(screen.getByText('企业级分布式Agent，支持多租户隔离与高并发，数据持久化且权限可控')).toBeInTheDocument();
  expect(screen.queryByTestId('agent-coding-section')).not.toBeInTheDocument();
  expect(templateList).not.toHaveBeenCalled();

  expect(screen.getByRole('dialog')).toHaveClass('max-w-[710px]');
  expect(screen.getByRole('dialog').querySelector('.lucide-cloud')).toBeNull();

  const agentCoding = screen.getByRole('button', { name: 'AgentCoding' });
  fireEvent.click(agentCoding);
  expect(screen.getByTestId('agent-coding-section')).toBeInTheDocument();
  expect(screen.getByRole('dialog')).toHaveClass('max-w-[710px]');
  expect(screen.getByRole('dialog').querySelector('.lucide-cloud')).not.toBeNull();
  await screen.findByText('架构 Bot');
  fireEvent.click(screen.getByRole('button', { name: /架构 Bot/ }));
  expect(screen.getByText('Bot 配置')).toHaveClass('text-xs', 'font-semibold');
  expect(templateList).toHaveBeenCalledTimes(1);

  fireEvent.click(agentCoding);
  expect(screen.getByTestId('agent-coding-section')).toBeInTheDocument();
  expect(templateList).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: 'OpenClaw' }));
  expect(screen.getByRole('dialog')).toHaveClass('max-w-[710px]');
  expect(screen.getByRole('dialog').querySelector('.lucide-cloud')).toBeNull();
  for (const engine of ['Hermes', 'TEClaw', 'AgentCoding', 'OpenClaw']) {
    fireEvent.click(screen.getByRole('button', { name: engine }));
    expect(screen.getByRole('dialog')).toHaveClass('max-w-[710px]');
    expect(screen.getByRole('dialog')).not.toHaveClass('max-w-[680px]');
  }
});

test('切换到普通引擎时收起 AgentCoding 面板并清理模板提交状态', async () => {
  extendCapabilities({
    getBotEngineOptions: () => ({
      status: 'available',
      value: [
        { value: 'openclaw', label: 'OpenClaw', description: '通用 AI 对话助手，适用于日常工作与知识问答' },
        { value: 'aicoding', label: 'AgentCoding', createPanel: 'agent-coding' },
      ],
    }),
  });
  const onSubmit = jest.fn();
  render(
    <CreateBotModal
      scenario="cloud"
      spaces={[{ id: '10001', name: '个人空间', ownership: 'personal', canCreate: true }]}
      creating={false}
      onClose={jest.fn()}
      onSubmit={onSubmit}
    />,
  );

  fireEvent.change(screen.getByLabelText(/Bot 名称/), { target: { value: '普通引擎 Bot' } });
  fireEvent.click(screen.getByRole('button', { name: 'AgentCoding' }));
  expect(screen.getByTestId('agent-coding-section')).toBeInTheDocument();
  await waitFor(() => expect(templateList).toHaveBeenCalledTimes(1));

  fireEvent.click(screen.getByRole('button', { name: 'OpenClaw' }));
  expect(screen.queryByTestId('agent-coding-section')).not.toBeInTheDocument();
  expect(screen.getByRole('switch', { name: '是否提供服务' })).toHaveProperty('disabled', false);

  fireEvent.click(screen.getByRole('button', { name: '创建云端 Bot' }));
  await Promise.resolve();

  expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ engine: 'openclaw', agentCoding: undefined }));
});

test('AgentCoding 未选择可服务化模板时，创建弹窗仍禁用服务开关', async () => {
  extendCapabilities({
    getBotEngineOptions: () => ({
      status: 'available',
      value: [
        { value: 'openclaw', label: 'OpenClaw' },
        { value: 'aicoding', label: 'AgentCoding', createPanel: 'agent-coding' },
      ],
    }),
  });
  render(
    <CreateBotModal
      scenario="cloud"
      spaces={[{ id: '10001', name: '个人空间', ownership: 'personal', canCreate: true }]}
      creating={false}
      onClose={jest.fn()}
      onSubmit={jest.fn()}
    />,
  );

  fireEvent.click(screen.getByRole('button', { name: 'AgentCoding' }));
  await waitFor(() => expect(templateList).toHaveBeenCalledTimes(1));

  expect(screen.getByRole('switch', { name: '是否提供服务' })).toHaveProperty('disabled', true);
  expect(screen.getByText('当前模板未开启服务 Bot 能力')).toBeInTheDocument();
});

test('DeepSeek Harness 云端卡片透出 Beta 标，服务化开关禁用并重置为非服务化', () => {
  extendCapabilities({
    getBotEngineOptions: () => ({
      status: 'available',
      value: [
        { value: 'openclaw', label: 'OpenClaw' },
        { value: 'deepseek_harness', label: 'DeepSeek Harness', tag: 'beta' },
      ],
    }),
  });
  render(
    <CreateBotModal
      scenario="cloud"
      spaces={[{ id: '10001', name: '个人空间', ownership: 'personal', canCreate: true }]}
      creating={false}
      onClose={jest.fn()}
      onSubmit={jest.fn()}
    />,
  );

  // 先切到服务化，再切到 DSH：引擎切换必须把服务化重置为非服务化并禁用开关。
  fireEvent.click(screen.getByRole('switch', { name: '是否提供服务' }));
  fireEvent.click(screen.getByRole('button', { name: 'DeepSeek Harness' }));

  expect(screen.getByText('Beta')).toBeInTheDocument();
  expect(screen.getByRole('switch', { name: '是否提供服务' })).toHaveProperty('disabled', true);
  expect(screen.getByRole('switch', { name: '是否提供服务' })).toHaveAttribute('aria-checked', 'false');
  expect(screen.getByText('DeepSeek Harness 暂不支持服务化')).toBeInTheDocument();
});

test('归属空间可选择，提供服务沿原引擎能力', () => {
  render(
    <CreateBotModal
      scenario="cloud"
      spaces={[{ id: '10002', name: '当前研发空间', ownership: 'team', canCreate: true }]}
      creating={false}
      onClose={jest.fn()}
      onSubmit={jest.fn()}
    />,
  );

  // 两者并排在同一个 grid 里，避免堆叠撑高弹窗
  const spaceLabel = screen.getByText('归属空间');
  const serviceLabel = screen.getByText('提供服务');
  const baseRow = spaceLabel.closest('.grid');
  expect(baseRow).toHaveClass('grid', 'sm:grid-cols-2');
  expect(serviceLabel.closest('.grid')).toBe(baseRow);

  // 归属空间：使用统一 Select 显示当前值并允许选择。
  expect(screen.getByRole('combobox', { name: '归属空间' })).toHaveTextContent('当前研发空间');
  expect(screen.getByRole('combobox', { name: '归属空间' })).toBeEnabled();

  // 提供服务：开关字段
  expect(screen.getByRole('switch', { name: '是否提供服务' })).toBeInTheDocument();
});

const identityExpert = {
  expert_id: 'product-manager',
  name: '产品经理',
  description: '梳理需求',
  category: '产品',
  tags: [],
  creation_count: 0,
  first_added_at: '2026-10-27',
};

test('详情入口固定专家，202后留弹窗等待原任务，Apply成功后展示完成', async () => {
  const request = jest.mocked(backendRequest);
  request.mockImplementation(async (path) =>
    path === '/openapi/v1/experts/product-manager/bots'
      ? { code: 200000, data: { bot_id: 'expert-bot', iframe_url: '', redirect_url: '' } }
      : {
          code: 200000,
          data: {
            state: 'READY',
            bot_id: 'expert-bot',
            bot: { bot_id: 'expert-bot' },
            iframe_url: '',
            redirect_url: '',
          },
        },
  );
  const onClose = jest.fn();
  const ordinaryCreate = jest.fn();
  render(
    <CreateBotModal
      scenario="cloud"
      expert={identityExpert}
      spaces={[
        { id: '10', name: '个人空间', ownership: 'personal', canCreate: true },
        { id: '20', name: '研发空间', ownership: 'team', canCreate: true },
      ]}
      creating={false}
      onClose={onClose}
      onSubmit={ordinaryCreate}
    />,
  );
  expect(screen.queryByRole('button', { name: '空白创建' })).not.toBeInTheDocument();
  fireEvent.keyDown(screen.getByRole('combobox', { name: '归属空间' }), { key: 'Enter' });
  fireEvent.click(screen.getByRole('option', { name: '研发空间' }));
  fireEvent.click(screen.getByRole('button', { name: '创建云端 Bot' }));
  fireEvent.click(screen.getByRole('button', { name: '创建云端 Bot' }));
  await screen.findByText('Bot 创建及配置已完成');
  expect(request.mock.calls.filter(([path]) => path === '/openapi/v1/experts/product-manager/bots')).toHaveLength(1);
  expect(request).toHaveBeenCalledWith(
    '/openapi/v1/experts/product-manager/bots',
    expect.objectContaining({
      data: {
        bot_name: '我的产品经理',
        bot_desc: '梳理需求',
        engine: 'openclaw',
        cluster_name: 'ACRA',
        bot_type: 'personal',
        space_id: '20',
      },
    }),
  );
  expect(onClose).not.toHaveBeenCalled();
  expect(ordinaryCreate).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '留在当前页面' }));
  expect(onClose).toHaveBeenCalledTimes(1);
});

test('普通创建入口不显示专家模板选项', () => {
  render(<CreateBotModal scenario="cloud" spaces={[]} creating={false} onClose={jest.fn()} onSubmit={jest.fn()} />);
  expect(screen.queryByRole('button', { name: '从专家模板创建' })).not.toBeInTheDocument();
  expect(screen.queryByPlaceholderText('搜索专家名称、描述或标签')).not.toBeInTheDocument();
});

test('首次POST断连且无句柄时不自动重发，并明确提示结果未知', async () => {
  const request = jest.mocked(backendRequest);
  request.mockReset().mockRejectedValue(new Error('网络连接中断'));
  render(
    <CreateBotModal
      scenario="cloud"
      expert={identityExpert}
      spaces={[{ id: '10', name: '个人空间', ownership: 'personal', canCreate: true }]}
      creating={false}
      onClose={jest.fn()}
      onSubmit={jest.fn()}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: '创建云端 Bot' }));
  await screen.findByText('首次提交结果未知，请先到 Bot 列表确认，避免重复创建。');
  expect(request).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole('button', { name: '创建云端 Bot' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '前往 Bot 列表' }));
  expect(history.push).toHaveBeenLastCalledWith('/bot-workshop');
});

test('服务草稿存在但Apply失败时保留真实结果，不显示配置完成或重新创建', async () => {
  const request = jest.mocked(backendRequest);
  request
    .mockResolvedValueOnce({ code: 200000, data: { bot_id: 'service-bot', iframe_url: '', redirect_url: '' } })
    .mockResolvedValue({
      code: 200000,
      data: { state: 'APPLY_FAILED', bot_id: 'service-bot', bot: { bot_id: 'service-bot' }, message: '身份配置失败' },
    });
  render(
    <CreateBotModal
      scenario="cloud"
      expert={identityExpert}
      spaces={[{ id: '10', name: '个人空间', ownership: 'personal', canCreate: true }]}
      creating={false}
      onClose={jest.fn()}
      onSubmit={jest.fn()}
    />,
  );
  fireEvent.click(screen.getByRole('switch', { name: '是否提供服务' }));
  fireEvent.click(screen.getByRole('button', { name: '创建云端 Bot' }));
  await screen.findByText('Bot 已创建，但配置失败');
  expect(screen.getByText(/服务 Bot 草稿已创建，配置进度单独显示/)).toBeInTheDocument();
  expect(screen.getByText('身份配置失败')).toBeInTheDocument();
  expect(screen.queryByText('Bot 创建及配置已完成')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '创建云端 Bot' })).not.toBeInTheDocument();
});

test('同名409保留表单与用户输入，允许修正再提交', async () => {
  const request = jest.mocked(backendRequest);
  request.mockRejectedValue(
    new BackendRequestError('Bot名称已存在', { status: 409, apiPath: '/openapi/v1/experts/product-manager/bots' }),
  );
  render(
    <CreateBotModal
      scenario="cloud"
      expert={identityExpert}
      spaces={[{ id: '10', name: '个人空间', ownership: 'personal', canCreate: true }]}
      creating={false}
      onClose={jest.fn()}
      onSubmit={jest.fn()}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: '创建云端 Bot' }));
  await screen.findByText('Bot名称已存在');
  expect(screen.getByLabelText(/Bot 名称/)).toHaveValue('我的产品经理');
  expect(screen.getByRole('button', { name: '创建云端 Bot' })).toBeEnabled();
});

test('专家创建沿原AgentPass授权显示并继续轮询到Apply完成', async () => {
  jest.useFakeTimers();
  const request = jest.mocked(backendRequest);
  request
    .mockResolvedValueOnce({
      code: 200000,
      data: { bot_id: 'auth-bot', iframe_url: 'https://auth.example.com/consent', redirect_url: '' },
    })
    .mockResolvedValueOnce({
      code: 200000,
      data: {
        state: 'AWAITING_AUTHORIZATION',
        bot_id: 'auth-bot',
        iframe_url: 'https://auth.example.com/consent',
        redirect_url: '',
      },
    })
    .mockResolvedValue({
      code: 200000,
      data: { state: 'READY', bot_id: 'auth-bot', bot: { bot_id: 'auth-bot' }, iframe_url: '', redirect_url: '' },
    });
  const view = render(
    <CreateBotModal
      scenario="cloud"
      expert={identityExpert}
      spaces={[{ id: '10', name: '个人空间', ownership: 'personal', canCreate: true }]}
      creating={false}
      onClose={jest.fn()}
      onSubmit={jest.fn()}
    />,
  );
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '创建云端 Bot' }));
  });
  expect(screen.getByTitle('Bot 授权')).toHaveAttribute('src', 'https://auth.example.com/consent');
  await act(async () => {
    jest.advanceTimersByTime(2000);
  });
  expect(screen.queryByTitle('Bot 授权')).not.toBeInTheDocument();
  expect(screen.getByText('Bot 创建及配置已完成')).toBeInTheDocument();
  view.unmount();
  jest.useRealTimers();
});

test('详情与模板入口自动名称使用我的前缀且总长最多40字符', async () => {
  const props = { spaces: [{ id: '10', name: '个人空间', ownership: 'personal' as const, canCreate: true }], creating: false, onClose: jest.fn(), onSubmit: jest.fn() };
  render(<CreateBotModal {...props} scenario="cloud" expert={{ ...identityExpert, name: '长'.repeat(40) }} />);
  expect(screen.getByLabelText(/Bot 名称/)).toHaveValue('我的' + '长'.repeat(38));
});

test('专家创建的模板初始化失败与 Manifest 完成分开展示', async () => {
  extendCapabilities({ getBotEngineOptions: () => ({ status: 'available', value: [
    { value: 'openclaw', label: 'OpenClaw' },
    { value: 'aicoding', label: 'AgentCoding', createPanel: 'agent-coding' },
  ] }) });
  templateList.mockResolvedValue([{ ...makeTemplate(), config: { architect_name: '业务域' }, raw: { afterCreate: ['architect_name'] } }]);
  jest.mocked(backendRequest).mockImplementation(async (path) => {
    if (path.endsWith('/experts/product-manager/bots')) return { code: 200000, data: { bot_id: 'expert-init', iframe_url: '', redirect_url: '' } };
    if (path.endsWith('/with-manifest/status')) return { code: 200000, data: { bot_id: 'expert-init', state: 'READY', bot: { bot_id: 'expert-init', owner_id: '001', engine: 'claude_code' } } };
    if (path.endsWith('/ext')) throw new Error('架构域写入失败');
    return { code: 200000, data: {} };
  });
  const ordinaryCreate = jest.fn();
  render(<CreateBotModal scenario="cloud" expert={identityExpert} spaces={[
    { id: '10', name: '个人空间', ownership: 'personal', canCreate: true },
  ]} creating={false} onClose={jest.fn()} onSubmit={ordinaryCreate} />);
  fireEvent.click(screen.getByRole('button', { name: 'AgentCoding' }));
  fireEvent.click(await screen.findByRole('button', { name: /架构 Bot/ }));
  fireEvent.click(screen.getByRole('button', { name: '创建云端 Bot' }));
  await screen.findByText('Bot 已创建，但模板初始化未完成：架构域写入失败');
  expect(screen.getByText('Bot 创建及配置已完成')).toBeInTheDocument();
  expect(ordinaryCreate).not.toHaveBeenCalled();
});

test('已受理的模板初始化完成前禁止退出，失败结果可见后才允许离开', async () => {
  jest.useFakeTimers();
  let ready = false;
  let failInitialization!: (error: Error) => void;
  const initialization = new Promise<never>((_, reject) => { failInitialization = reject; });
  extendCapabilities({ getBotEngineOptions: () => ({ status: 'available', value: [
    { value: 'openclaw', label: 'OpenClaw' }, { value: 'aicoding', label: 'AgentCoding', createPanel: 'agent-coding' },
  ] }) });
  templateList.mockResolvedValue([{ ...makeTemplate(), config: { architect_name: '业务域' }, raw: { afterCreate: ['architect_name'] } }]);
  jest.mocked(backendRequest).mockImplementation(async (path) => {
    if (path.endsWith('/experts/product-manager/bots')) return { code: 200000, data: { bot_id: 'pending-init' } };
    if (path.endsWith('/with-manifest/status')) return { code: 200000, data: {
      bot_id: 'pending-init', state: ready ? 'READY' : 'CREATING',
      ...(ready ? { bot: { bot_id: 'pending-init', owner_id: '001' } } : {}),
    } };
    if (path.endsWith('/ext')) return initialization;
    return { code: 200000, data: {} };
  });
  const onClose = jest.fn();
  render(<CreateBotModal scenario="cloud" expert={identityExpert} spaces={[
    { id: '10', name: '个人空间', ownership: 'personal', canCreate: true },
  ]} creating={false} onClose={onClose} onSubmit={jest.fn()} />);
  fireEvent.click(screen.getByRole('button', { name: 'AgentCoding' }));
  fireEvent.click(await screen.findByRole('button', { name: /架构 Bot/ }));
  fireEvent.click(screen.getByRole('button', { name: '创建云端 Bot' }));
  await screen.findByText('正在创建 Bot');
  expect(screen.getByRole('button', { name: '留在当前页面' })).toBeDisabled();
  expect(screen.getByRole('button', { name: '前往 Bot 列表' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: '关闭弹窗' })).not.toBeInTheDocument();
  fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
  expect(onClose).not.toHaveBeenCalled();
  ready = true;
  await act(async () => { jest.advanceTimersByTime(2000); });
  await screen.findByText('Bot 已创建，正在执行模板初始化…');
  expect(screen.getByRole('button', { name: '前往 Bot 列表' })).toBeDisabled();
  await act(async () => { failInitialization(new Error('初始化依赖不可用')); });
  await screen.findByText('Bot 已创建，但模板初始化未完成：初始化依赖不可用');
  expect(screen.getByRole('button', { name: '前往 Bot 列表' })).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: '留在当前页面' }));
  expect(onClose).toHaveBeenCalledTimes(1);
  jest.useRealTimers();
});


test.each([false, true])('AgentCoding 切换模板重置模型状态，不回写旧选择（相同 key 不同版本：%s）', (sameKey) => {
  extendCapabilities({ getHumanIdentity: () => ({
    status: 'available',
    value: { userId: '12345', displayName: '测试用户', avatarUrl: '', online: true },
  }) });
  const first = {
    ...makeTemplate(),
    fields: [{ field_key: 'default_model', field_name: '默认模型', field_type: 'string' }],
    config: { support_engines: ['claude-code'] },
  };
  const second = {
    ...first,
    key: sameKey ? first.key : 'second-template',
    versionId: 'version-2',
    name: '第二模板',
    config: { support_engines: ['claude-code', 'codex'] },
  };
  const changes: AgentCodingDraft[] = [];
  function Harness() {
    const [draft, setDraft] = React.useState<AgentCodingDraft>();
    return <AgentCodingSection templates={[first, second]} value={draft} onChange={(next) => {
      // 有界捕获旧值回写循环，避免回归时测试进程无限渲染。
      if (changes.length > 50) throw new Error('模板模型状态反复回写');
      if (next) changes.push(next);
      setDraft(next);
    }} />;
  }
  render(<Harness />);
  fireEvent.click(screen.getByRole('button', { name: '请选择默认模型' }));
  fireEvent.click(screen.getByRole('button', { name: 'GLM-5.2 Theta' }));
  expect(changes[changes.length - 1]?.values.default_model).toMatchObject({ model: 'GLM-5.2' });
  const beforeSwitch = changes.length;
  fireEvent.click(screen.getByRole('button', { name: /第二模板/ }));
  expect(screen.getByRole('button', { name: '请选择默认模型' })).toBeInTheDocument();
  expect(screen.queryByText('GLM-5.2')).not.toBeInTheDocument();
  expect(changes.slice(beforeSwitch).every((draft) =>
    !(draft.values.default_model as { model?: string })?.model,
  )).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: '请选择默认模型' }));
  fireEvent.click(screen.getByRole('button', { name: 'GLM-5.3[1m] Theta' }));
  expect(changes[changes.length - 1]?.values.default_model).toMatchObject({ model: 'GLM-5.3[1m]' });
  fireEvent.click(screen.getByRole('button', { name: /架构 Bot/ }));
  expect(screen.getByRole('button', { name: '请选择默认模型' })).toBeInTheDocument();
});
