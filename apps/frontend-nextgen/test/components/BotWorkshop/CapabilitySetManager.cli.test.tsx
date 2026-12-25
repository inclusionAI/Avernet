/** @jest-environment jsdom */

import {
  CapabilitySetManager,
  type CapabilitySetManagerProps,
} from '@/components/BotWorkshop/Editor/CapabilitySetManager';
import type { BotCliStateDto, SetCliDto } from '@/services/backendApi/bots/botWorkshopCliController';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const marketPath = '/openapi/v1/bots/market/clis';
const botPath = '/openapi/v1/bots/bot-1';
const memberPath = `${botPath}/skill-sets/tools/clis`;
const defaultPath = `${botPath}/skill-sets/default/clis`;
const statusPath = `${botPath}/clis`;
const member: SetCliDto = { cli_code: 'example-cli', name: 'Example CLI', command: 'example' };
const originalFetch = globalThis.fetch;

function response(data: unknown, status = 200, code = status * 1000): Response {
  return {
    ok: status < 400,
    status,
    headers: new Headers({ 'content-type': 'application/json' }),
    json: async () => ({ code, message: status >= 400 ? 'Conflict' : 'OK', data }),
  } as Response;
}

function setup(
  options: {
    members?: SetCliDto[];
    defaults?: SetCliDto[];
    states?: BotCliStateDto[];
    conflict?: number;
    stateResponses?: Array<Response | (() => Response)>;
    deliveryReads?: Array<BotCliStateDto[] | Promise<BotCliStateDto[]>>;
    memberReads?: Array<SetCliDto[] | Promise<SetCliDto[]>>;
    props?: Partial<CapabilitySetManagerProps>;
  } = {},
) {
  let members = options.members ?? [];
  let defaults = options.defaults ?? [];
  let states = options.states ?? [];
  const deliveryReads = [...(options.deliveryReads ?? [])];
  const stateResponses = [...(options.stateResponses ?? [])];
  const memberReads = [...(options.memberReads ?? [])];
  const requests: Array<{ url: URL; method: string; body?: BodyInit | null }> = [];
  globalThis.fetch = jest.fn(async (input, init) => {
    const url = new URL(String(input), window.location.origin);
    const method = init?.method ?? 'GET';
    requests.push({ url, method, body: init?.body });
    if (url.pathname === marketPath && method === 'GET') {
      return response({ items: [member], total: 1, has_more: false });
    }
    if (url.pathname === memberPath && method === 'GET') {
      const read = memberReads.shift();
      if (read) return response(await read);
      return response(members);
    }
    if (url.pathname === defaultPath && method === 'GET') return response(defaults);
    if (url.pathname === statusPath && method === 'GET') {
      const nextResponse = stateResponses.shift();
      if (nextResponse) return typeof nextResponse === 'function' ? nextResponse() : nextResponse;
      states = (await deliveryReads.shift()) ?? states;
      return response(states);
    }
    if (url.pathname === `${memberPath}/${member.cli_code}` && method === 'PUT') {
      if (options.conflict) return response(null, 409, options.conflict);
      members = [member];
      return response({ changed: true });
    }
    if (url.pathname === `${memberPath}/${member.cli_code}` && method === 'DELETE') {
      members = [];
      return response({ changed: true });
    }
    if (url.pathname === `${defaultPath}/${member.cli_code}` && method === 'DELETE') {
      defaults = [];
      return response({ changed: true });
    }
    if (url.pathname === `${statusPath}/${member.cli_code}/retry` && method === 'POST') {
      states = states.map((state) =>
        state.cli_code === member.cli_code ? { ...state, delivery_status: 'pending', last_error: undefined } : state,
      );
      return response({}, 202);
    }
    if (url.pathname === `${statusPath}/${member.cli_code}/call-type` && method === 'PATCH') {
      const body = JSON.parse(String(init?.body));
      states = states.map((state) =>
        state.cli_code === member.cli_code ? { ...state, identity_mode: body.call_type } : state,
      );
      return response({ call_type: body.call_type });
    }
    throw new Error(`Unexpected request: ${method} ${url.pathname}`);
  });
  render(
    <CapabilitySetManager
      botId="bot-1"
      ownerId="owner-1"
      cliOptions={{ serviceBot: false }}
      sets={[
        { id: 'tools', name: '工具能力集', active: true, isDefault: false, skills: [], mcps: [], clis: [] },
        { id: 'default', name: '默认能力集', active: true, isDefault: true, skills: [], mcps: [], clis: [] },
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
      {...options.props}
    />,
  );
  return requests;
}

function managedState(fields: Partial<BotCliStateDto> = {}): BotCliStateDto {
  return {
    cli_code: member.cli_code,
    cli_name: member.name ?? '',
    cli_desc: '',
    default: false,
    desired: true,
    installed: true,
    identity_mode: 'owner',
    ...fields,
  };
}

afterEach(() => {
  globalThis.fetch = originalFetch;
});

test('直接读取已有 CLI 成员并展示添加入口，不探测可见性', async () => {
  const requests = setup({ members: [member], states: [managedState()] });
  expect(await screen.findByRole('button', { name: '移除Example CLI' })).toBeInTheDocument();
  fireEvent.click(screen.getAllByRole('button', { name: '添加' })[0]);
  expect(within(screen.getByRole('dialog')).getByRole('button', { name: 'CLI' })).toBeInTheDocument();
  expect(requests.map(({ url }) => url.pathname)).not.toContain(`${marketPath}/availability`);
});

test('CLI Tab 搜索市场，添加和移除都使用当前能力集路径', async () => {
  const requests = setup();
  fireEvent.click(screen.getAllByRole('button', { name: '添加' })[0]);
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'CLI' }));
  const dialog = screen.getByRole('dialog');
  fireEvent.change(within(dialog).getByRole('textbox', { name: '搜索市场 CLI' }), { target: { value: 'example' } });
  fireEvent.click(await within(dialog).findByRole('button', { name: '添加Example CLI' }));

  await screen.findByRole('button', { name: '移除Example CLI' });
  expect(screen.getByText('example')).toBeInTheDocument();
  const marketRequest = requests.find(({ url }) => url.pathname === marketPath);
  expect(marketRequest?.url.searchParams.get('keyword')).toBe('example');
  expect(marketRequest?.url.searchParams.get('page_no')).toBe('1');

  fireEvent.click(screen.getByRole('button', { name: '移除Example CLI' }));
  fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: '确认移除' }));
  await waitFor(() => expect(screen.queryByText('Example CLI')).not.toBeInTheDocument());

  const writes = requests.filter(({ method }) => method !== 'GET');
  expect(writes.map(({ url, method }) => [method, url.pathname])).toEqual([
    ['PUT', `${memberPath}/example-cli`],
    ['DELETE', `${memberPath}/example-cli`],
  ]);
  expect(writes.every(({ url }) => url.searchParams.get('owner_id') === 'owner-1')).toBe(true);
  expect(screen.queryByRole('button', { name: /直接安装/ })).not.toBeInTheDocument();
});

test.each([
  [409203, /已属于其他能力集/],
  [409201, /已单独安装并占用（Direct）/],
])('能力集 CLI 冲突 %s 在选择器内显示并保留弹窗', async (conflict, message) => {
  setup({ conflict });
  fireEvent.click(screen.getByRole('button', { name: '添加 CLI' }));
  const dialog = screen.getByRole('dialog');
  fireEvent.click(await within(dialog).findByRole('button', { name: '添加Example CLI' }));
  expect(await within(dialog).findByRole('alert')).toHaveTextContent(message);
  expect(within(dialog).getByRole('button', { name: '添加Example CLI' })).toBeEnabled();
});

test('默认能力集不提供添加 CLI 入口，但可通过 DELETE 排除已有成员', async () => {
  const requests = setup({ defaults: [member], states: [managedState({ default: true })] });
  const toggle = screen.getByRole('button', { name: /默认能力集/ });
  fireEvent.click(toggle);
  const defaultSet = within(toggle.closest('section')!);
  const remove = await defaultSet.findByRole('button', { name: '排除Example CLI' });
  expect(defaultSet.queryByRole('button', { name: '添加 CLI' })).not.toBeInTheDocument();
  fireEvent.click(remove);
  fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: '确认排除' }));
  await waitFor(() => expect(screen.queryByText('Example CLI')).not.toBeInTheDocument());
  expect(requests.find(({ method }) => method === 'DELETE')?.url.pathname).toBe(`${defaultPath}/example-cli`);
});

test.each([
  ['failed', '失败'],
  ['cancelled', '已取消'],
] as const)('交付 %s 时重试单包并刷新状态', async (status, label) => {
  const requests = setup({
    members: [member],
    states: [managedState({ delivery_status: status, last_error: '运行时连接超时', last_operation_id: 'op-1' })],
  });
  await userEvent.hover(await screen.findByText(label));
  expect(await screen.findByRole('tooltip')).toHaveTextContent('操作 ID：op-1');
  expect(screen.getByText('运行时连接超时')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '重试Example CLI' }));
  expect(await screen.findByText('待安装')).toBeInTheDocument();
  expect(screen.queryByText('运行时连接超时')).not.toBeInTheDocument();
  expect(requests.find(({ method }) => method === 'POST')?.url.pathname).toBe(`${statusPath}/example-cli/retry`);
});

test('面板轮询进行中的交付，直至读取到终态', async () => {
  const requests = setup({
    members: [member],
    deliveryReads: [
      [managedState({ installed: false, delivery_status: 'pending' })],
      [managedState({ installed: false, delivery_status: 'running' })],
      [managedState({ delivery_status: 'succeeded' })],
    ],
  });
  expect(await screen.findByText('待安装')).toBeInTheDocument();
  expect(await screen.findByText('安装中', {}, { timeout: 4_000 })).toBeInTheDocument();
  expect(await screen.findByText('已安装', {}, { timeout: 4_000 })).toBeInTheDocument();
  expect(requests.filter(({ url }) => url.pathname === statusPath)).toHaveLength(3);
});

test('成员先刷新时不闪现旧安装状态，迟到的卸载失败仍可重试', async () => {
  let finish!: (states: BotCliStateDto[]) => void;
  const pending = new Promise<BotCliStateDto[]>((resolve) => { finish = resolve; });
  setup({ members: [member], deliveryReads: [[managedState({ delivery_status: 'succeeded' })], pending] });
  await screen.findByText('已安装');
  fireEvent.click(screen.getByRole('button', { name: '移除Example CLI' }));
  fireEvent.click(screen.getByRole('button', { name: '确认移除' }));
  await waitFor(() => expect(screen.queryByText('Example CLI')).not.toBeInTheDocument());
  expect(screen.queryByRole('region', { name: '其他 CLI 交付' })).not.toBeInTheDocument();
  finish([managedState({ desired: false, delivery_status: 'failed' })]);
  expect(await screen.findByRole('button', { name: '重试Example CLI' })).toBeEnabled();
});

test.each(['pending', 'running', 'succeeded'] as const)('移除 CLI 后不为 %s 卸载显示其他交付卡片', async (status) => {
  setup({
    members: [member],
    deliveryReads: [
      [managedState({ delivery_status: 'succeeded' })],
      [managedState({ desired: false, delivery_status: status })],
    ],
  });
  fireEvent.click(await screen.findByRole('button', { name: '移除Example CLI' }));
  fireEvent.click(screen.getByRole('button', { name: '确认移除' }));
  await waitFor(() => expect(screen.queryByText('Example CLI')).not.toBeInTheDocument());
  expect(screen.queryByRole('region', { name: '其他 CLI 交付' })).not.toBeInTheDocument();
});

test.each([
  ['failed', '卸载失败'],
  ['cancelled', '卸载已取消'],
] as const)('卸载 %s 可重试，重试后隐藏其他交付卡片', async (status, label) => {
  const requests = setup({ states: [managedState({ desired: false, delivery_status: status })] });
  expect(await screen.findByText(label)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '重试Example CLI' }));
  await waitFor(() => expect(screen.queryByRole('region', { name: '其他 CLI 交付' })).not.toBeInTheDocument());
  expect(requests.find(({ method }) => method === 'POST')?.url.pathname).toBe(`${statusPath}/example-cli/retry`);
});

test('legacy_runtime 不显示在工坊或其他 CLI 交付中', async () => {
  const requests = setup({
    states: [
      managedState({ legacy_runtime: true, desired: false, delivery_status: 'succeeded' }),
      managedState({ cli_code: 'managed-cli', cli_name: 'Managed CLI', delivery_status: 'succeeded' }),
    ],
    props: { cliOptions: { serviceBot: true }, callerContextEditable: true },
  });
  const region = await screen.findByRole('region', { name: '其他 CLI 交付' });
  expect(within(region).getByText('Managed CLI')).toBeInTheDocument();
  expect(within(region).queryByText('Example CLI')).not.toBeInTheDocument();
  expect(screen.queryByRole('region', { name: '未纳管的运行时 CLI' })).not.toBeInTheDocument();
  expect(screen.queryByText('Example CLI')).not.toBeInTheDocument();
  expect(requests.every(({ method }) => method === 'GET')).toBe(true);
});

test.each(['members', 'defaults'] as const)('个人 Bot 的 %s CLI 无交付状态时也只显示固定 Owner 图标', async (source) => {
  const requests = setup({ [source]: [member], props: { callerContextEditable: true } });
  if (source === 'defaults') fireEvent.click(screen.getByRole('button', { name: /默认能力集/ }));
  const icon = await screen.findByRole('button', { name: 'Example CLI访问方式不可切换' });
  expect(icon).toBeDisabled();
  expect(screen.queryByText('Owner')).not.toBeInTheDocument();
  await userEvent.hover(screen.getByTestId('cli-identity-disabled-example-cli'));
  expect(await screen.findByRole('tooltip')).toHaveTextContent('个人 Bot 固定使用 Owner 模式，不支持切换 CLI 访问方式');
  fireEvent.click(icon);
  expect(screen.queryByText('Caller 模式')).not.toBeInTheDocument();
  expect(requests.every(({ method }) => method === 'GET')).toBe(true);
});

test('服务 Bot 无交付状态的 CLI 不展示身份入口', async () => {
  setup({ members: [member], props: { cliOptions: { serviceBot: true }, callerContextEditable: true } });
  expect(await screen.findByText('Example CLI')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /Example CLI(访问方式不可切换|调用身份)/ })).not.toBeInTheDocument();
});

test('服务 Bot 有效 CLI 可通过草稿接口切换身份，Owner 与 Caller 都可读回', async () => {
  const requests = setup({
    members: [member],
    states: [managedState({ installed: false, delivery_status: 'pending' })],
    props: { cliOptions: { serviceBot: true }, callerContextEditable: true },
  });
  expect(await screen.findByText('Owner')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '修改Example CLI调用身份' }));
  fireEvent.click(screen.getByRole('button', { name: /Caller 模式/ }));
  expect(await screen.findByText('Caller')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '修改Example CLI调用身份' }));
  fireEvent.click(screen.getByRole('button', { name: /Owner 模式/ }));
  expect(await screen.findByText('Owner')).toBeInTheDocument();
  const patch = requests.filter(({ method }) => method === 'PATCH');
  expect(patch.map(({ url, body }) => [url.pathname, JSON.parse(String(body))])).toEqual([
    [`${statusPath}/example-cli/call-type`, { call_type: 'caller' }],
    [`${statusPath}/example-cli/call-type`, { call_type: 'owner' }],
  ]);
  expect(requests.find(({ url }) => url.pathname === statusPath)?.url.searchParams.get('stage')).toBe('draft');
});

test.each([
  { editable: false, callerContextEditable: true },
  { editable: true, callerContextEditable: false },
])('编辑区或 caller-context 禁止编辑时禁用有效 CLI 身份切换', async (permissions) => {
  setup({
    members: [member],
    states: [managedState()],
    props: { ...permissions, cliOptions: { serviceBot: true } },
  });
  expect(await screen.findByRole('button', { name: 'Example CLI访问方式不可切换' })).toBeDisabled();
});

test('从市场添加 CLI 后、成员回读完成前不闪现「其他 CLI 交付」区块', async () => {
  let releaseMembers!: (items: SetCliDto[]) => void;
  const deferredMembers = new Promise<SetCliDto[]>((resolve) => {
    releaseMembers = resolve;
  });
  const requests = setup({
    memberReads: [Promise.resolve([] as SetCliDto[]), deferredMembers],
    deliveryReads: [
      [] as BotCliStateDto[],
      [managedState({ installed: false, delivery_status: 'pending' })],
    ],
  });
  fireEvent.click(screen.getByRole('button', { name: '添加 CLI' }));
  const dialog = screen.getByRole('dialog');
  fireEvent.click(await within(dialog).findByRole('button', { name: '添加Example CLI' }));

  // 写入已成功且新的交付状态已读回（pending），但成员回读仍被挂起——
  // 该窗口内不应把「待分组」的新 CLI 渲染成「其他 CLI 交付」。
  await waitFor(() =>
    expect(requests.filter(({ url, method }) => url.pathname === statusPath && method === 'GET')).toHaveLength(2),
  );
  await waitFor(() =>
    expect(requests.some(({ url, method }) => url.pathname === `${memberPath}/${member.cli_code}` && method === 'PUT')).toBe(true),
  );
  expect(screen.queryByRole('region', { name: '其他 CLI 交付' })).not.toBeInTheDocument();

  releaseMembers([member]);
  expect(await screen.findByRole('button', { name: '移除Example CLI' })).toBeInTheDocument();
  expect(await screen.findByText('待安装')).toBeInTheDocument();
  expect(screen.queryByRole('region', { name: '其他 CLI 交付' })).not.toBeInTheDocument();
});

test('移除 CLI 必须经过二次确认弹框，未确认前不发 DELETE', async () => {
  const requests = setup({ members: [member], states: [managedState()] });
  fireEvent.click(await screen.findByRole('button', { name: '移除Example CLI' }));
  const confirmDialog = await screen.findByRole('alertdialog');
  expect(within(confirmDialog).getByRole('button', { name: '确认移除' })).toBeInTheDocument();
  expect(requests.some(({ method }) => method === 'DELETE')).toBe(false);

  fireEvent.click(within(confirmDialog).getByRole('button', { name: '取消' }));
  await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
  expect(requests.some(({ method }) => method === 'DELETE')).toBe(false);
  expect(screen.getByRole('button', { name: '移除Example CLI' })).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: '移除Example CLI' }));
  fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: '确认移除' }));
  await waitFor(() =>
    expect(requests.some(({ method, url }) => method === 'DELETE' && url.pathname === `${memberPath}/${member.cli_code}`)).toBe(true),
  );
  await waitFor(() => expect(screen.queryByText('Example CLI')).not.toBeInTheDocument());
});

test('未传 cliOptions 或 hideCli 时不请求 GET /clis，也不渲染 CLI 区域和错误横幅', () => {
  const requests = setup({
    props: {
      cliOptions: undefined,
      hideCli: true,
    },
  });
  expect(requests).toHaveLength(0);
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(screen.queryByText('CLIs')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '添加 CLI' })).not.toBeInTheDocument();
  expect(screen.getAllByText('0 Skill · 0 MCP')).toHaveLength(2);
});

test('云端 Bot 收到 409000 + engine_outdated 时提示引擎版本过旧，并支持重新加载恢复', async () => {
  const requests = setup({
    members: [member],
    stateResponses: [
      response({ code: 'engine_outdated', reason: 'old build' }, 409, 409000),
      response([managedState({ delivery_status: 'succeeded' })], 200, 200000),
    ],
  });
  expect(await screen.findByRole('alert')).toHaveTextContent(
    '当前 Bot 引擎版本过旧，暂不支持 CLI 管理，请重启或升级引擎后重试。',
  );
  expect(screen.queryByText('CLI 装机状态加载失败。')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '重新加载 CLI' }));
  await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  expect(await screen.findByText('已安装')).toBeInTheDocument();
  expect(requests.filter(({ url }) => url.pathname === statusPath)).toHaveLength(2);
});

test('云端 Bot 收到普通错误时仍展示「CLI 装机状态加载失败。」', async () => {
  setup({
    members: [member],
    stateResponses: [response(null, 500, 500000)],
  });
  expect(await screen.findByRole('alert')).toHaveTextContent('CLI 装机状态加载失败。');
  expect(screen.getByRole('button', { name: '重新加载 CLI' })).toBeInTheDocument();
});

test('云端 Bot 收到 501001 + engine_unsupported 时提示引擎不支持 CLI 管理，且不给重载按钮', async () => {
  setup({
    members: [member],
    stateResponses: [response(null, 501, 501001)],
  });
  expect(await screen.findByRole('alert')).toHaveTextContent('当前 Bot 引擎不支持 CLI 管理。');
  // 引擎类型不会因重载改变：不得误导用户重试，也不得误报为可恢复的加载失败。
  expect(screen.queryByRole('button', { name: '重新加载 CLI' })).not.toBeInTheDocument();
  expect(screen.queryByText('CLI 装机状态加载失败。')).not.toBeInTheDocument();
});

test('云端 Bot 收到其他 501（501000 市场未配置）仍展示「CLI 装机状态加载失败。」并保留重载', async () => {
  setup({
    members: [member],
    stateResponses: [response(null, 501, 501000)],
  });
  expect(await screen.findByRole('alert')).toHaveTextContent('CLI 装机状态加载失败。');
  expect(screen.queryByText('当前 Bot 引擎不支持 CLI 管理。')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '重新加载 CLI' })).toBeInTheDocument();
});
