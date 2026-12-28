/** @jest-environment jsdom */
import Page from '@/pages/BotWorkshop/Detail';
import { ChannelConfigPanel } from '@/components/BotWorkshop/Editor/ChannelConfigPanel';
import { useBotAdvancedConfig } from '@/hooks/useBotAdvancedConfig';
import { dwsHostingService } from '@/services/botWorkshop/dwsHostingService';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen } from '@testing-library/react';

let mockDetailOwner = 'u';
let mockDetailEngine = 'openclaw';

// useHostingTabs 现在会以 replace 把 ?tab= 回写地址,补稳定的 useNavigate 桩;
// location 亦需携带 pathname(回写目标)。
const mockNavigate = jest.fn();
jest.mock('@umijs/max', () => ({
  useLocation: () => ({ pathname: '/bot-workshop/detail', search: '?id=b&type=edit' }),
  useNavigate: () => mockNavigate,
}));
jest.mock('@/hooks/useBotWorkshopEditorIdentity', () => ({
  useBotWorkshopEditorIdentity: () => ({ ready: true, userId: 'u' }),
}));
jest.mock('@/hooks/useBotWorkshopDetail', () => ({
  useBotWorkshopDetail: () => ({
    bot: {
      id: 'b',
      ownerId: mockDetailOwner,
      serviceMode: 'non-service',
      deployment: 'cloud',
      runtime: { engine: mockDetailEngine },
    },
  }),
}));
jest.mock('@/hooks/useBotEditor', () => ({
  useBotEditor: () => ({ skills: [], skillSets: [] }),
}));
jest.mock('@/hooks/useBotAdvancedConfig', () => ({ useBotAdvancedConfig: jest.fn(() => ({})) }));
jest.mock('@/hooks/useDesktopFolder', () => ({ useDesktopFolder: () => jest.fn() }));
jest.mock('@/hooks/useSpaceContext', () => ({ useSpaceContext: () => undefined }));
jest.mock('@/services/botWorkshop/dwsHostingService', () => ({
  dwsHostingService: { eligibility: jest.fn(), status: jest.fn() },
}));
jest.mock('@/pages/BotWorkshop/Detail/DetailHeader', () => ({ DetailHeader: () => null }));
jest.mock('@/components/BotWorkshop/TaskEscort', () => ({ __esModule: true, default: () => null }));
jest.mock('@/components/BotWorkshop/Editor/CapabilityPanel', () => ({ CapabilityPanel: () => null }));
jest.mock('@/components/BotWorkshop/Editor/ChannelConfigPanel', () => ({ ChannelConfigPanel: jest.fn(() => null) }));
jest.mock('@/components/BotWorkshop/Editor/DebugChatPanel', () => ({ DebugChatPanel: () => null }));
jest.mock('@/components/BotWorkshop/Editor/IdentityConfigPanel', () => ({ IdentityConfigPanel: () => null }));
jest.mock('@/components/BotWorkshop/Editor/LinkPanel', () => ({ LinkPanel: () => null }));
jest.mock('@/components/BotWorkshop/Editor/MoreConfigPanel', () => ({ MoreConfigPanel: () => null }));
jest.mock('@/components/BotWorkshop/Editor/RenderScreenPanel', () => ({ RenderScreenPanel: () => null }));
jest.mock('@/components/BotWorkshop/Editor/ResourcePanel', () => ({ ResourcePanel: () => null }));
jest.mock('@/components/BotWorkshop/Editor/RoutinePanel', () => ({ RoutinePanel: () => null }));
jest.mock('@/components/BotWorkshop/Editor/DwsHostingPanel', () => ({
  DwsHostingPanel: () => <div>托管设置面板</div>,
}));
const eligibility = jest.mocked(dwsHostingService.eligibility);
beforeEach(() => {
  mockDetailOwner = 'u';
  mockDetailEngine = 'openclaw';
  jest.useFakeTimers();
  eligibility.mockReset();
  jest
    .mocked(dwsHostingService.status)
    .mockReset()
    .mockResolvedValue({
      enabled: false,
      running: false,
      intake_ready: false,
      error: '',
      authorization: 'required',
      challenge: null,
      unknown_executions: 0,
      unknown_deliveries: 0,
    });
});

test('gray user with unavailable engine never sees the entry', async () => {
  eligibility.mockResolvedValue(true);
  jest.mocked(dwsHostingService.status).mockRejectedValue(new Error('unsupported'));
  render(<Page />);
  await act(async () => {
    await Promise.resolve();
  });
  expect(screen.queryByRole('button', { name: '消息托管' })).not.toBeInTheDocument();
});
afterEach(() => jest.useRealTimers());

test('渠道入口将详情中的真实引擎传给渠道面板', async () => {
  mockDetailEngine = 'teclaw';
  eligibility.mockResolvedValue(false);
  render(<Page />);
  await act(async () => { await Promise.resolve(); });
  fireEvent.click(screen.getByRole('button', { name: '渠道' }));
  expect(jest.mocked(ChannelConfigPanel).mock.lastCall?.[0]).toEqual(
    expect.objectContaining({ botId: 'b', engine: 'teclaw' }),
  );
});

test('路由没有 owner_id 时，MD 配置仍使用详情解析出的真实 owner', async () => {
  mockDetailOwner = 'other-owner';
  eligibility.mockResolvedValue(false);
  render(<Page />);
  await act(async () => { await Promise.resolve(); });
  expect(useBotAdvancedConfig).toHaveBeenLastCalledWith('b', true, 'other-owner', true, false, 'draft', true);
  fireEvent.click(screen.getByRole('button', { name: '渠道' }));
  expect(useBotAdvancedConfig).toHaveBeenLastCalledWith('b', true, 'other-owner', true, true, 'draft', true);
});

test('non-gray users never see the entry or mount the hosting panel', async () => {
  eligibility.mockResolvedValue(false);
  render(<Page />);
  await act(async () => {
    await Promise.resolve();
  });
  expect(screen.queryByRole('button', { name: '消息托管' })).not.toBeInTheDocument();
  expect(screen.queryByText('托管设置面板')).not.toBeInTheDocument();
});

test('positive gray grant exposes entry; revocation removes both entry and active panel', async () => {
  eligibility.mockResolvedValue(true);
  render(<Page />);
  expect(screen.queryByRole('button', { name: '消息托管' })).not.toBeInTheDocument();
  await act(async () => {
    await Promise.resolve();
  });
  fireEvent.click(screen.getByRole('button', { name: '消息托管' }));
  expect(screen.getByText('托管设置面板')).toBeInTheDocument();
  eligibility.mockResolvedValue(false);
  await act(async () => {
    jest.advanceTimersByTime(30000);
  });
  expect(screen.queryByRole('button', { name: '消息托管' })).not.toBeInTheDocument();
  expect(screen.queryByText('托管设置面板')).not.toBeInTheDocument();
});
