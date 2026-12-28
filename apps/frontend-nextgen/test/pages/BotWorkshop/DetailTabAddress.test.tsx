/** @jest-environment jsdom */
// useHostingTabs 地址接线:?tab= 深链定位模块(缺省回落「能力集」),?more= 定位更多配置覆盖视图,
// 两者在模块切换时 replace 回写 URL(退出 more 时移除该参数)。
import { useHostingTabs } from '@/pages/BotWorkshop/Detail/useHostingTabs';
import type { MainTab } from '@/pages/BotWorkshop/Detail/detailTabs';
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';

let mockSearch = '';
let mockNavigate: jest.Mock;
jest.mock('@umijs/max', () => ({
  useLocation: () => ({ pathname: '/bot-workshop/detail', search: mockSearch }),
  useNavigate: () => mockNavigate,
}));
// hosting 资格走真实接口,本用例只关心地址接线,统一 mock 为不可用。
jest.mock('@/hooks/useDwsEligibility', () => ({ useDwsEligibility: () => false }));

interface ProbeProps {
  initialTab?: string;
  initialMore?: string;
  additionalTabs?: Array<{ key: MainTab; label: string; icon: null }>;
  moreTabs?: Array<{ key: 'engine' | 'channel'; label: string; icon: null }>;
}

function Probe({ initialTab, initialMore, additionalTabs, moreTabs }: ProbeProps) {
  const { tab, more, setTab, setMore } = useHostingTabs(
    'bot',
    null,
    null,
    true,
    false,
    additionalTabs ?? [],
    '',
    initialTab,
    moreTabs ?? [],
    initialMore,
  );
  return (
    <>
      <span data-testid="tab">{tab}</span>
      <span data-testid="more">{more ?? 'none'}</span>
      <button type="button" data-testid="go-resource" onClick={() => setTab('resource')}>
        去资源
      </button>
      <button type="button" data-testid="go-engine" onClick={() => setMore('engine')}>
        去引擎配置
      </button>
      <button type="button" data-testid="exit-engine" onClick={() => setMore(undefined)}>
        退引擎配置
      </button>
    </>
  );
}

beforeEach(() => {
  mockSearch = '';
  mockNavigate = jest.fn();
});

it('地址缺参默认「能力集」,并把 tab=capability 补写回 URL(replace)', () => {
  mockSearch = '?id=bot&type=edit';
  render(<Probe />);
  expect(screen.getByTestId('tab').textContent).toBe('capability');
  expect(screen.getByTestId('more').textContent).toBe('none');
  expect(mockNavigate).toHaveBeenCalledTimes(1);
  expect(mockNavigate).toHaveBeenCalledWith('/bot-workshop/detail?id=bot&type=edit&tab=capability', {
    replace: true,
  });
});

it('深链 ?tab=resource 直达对应模块,地址已一致时不再回写', () => {
  mockSearch = '?id=bot&type=edit&tab=resource';
  render(<Probe initialTab="resource" />);
  expect(screen.getByTestId('tab').textContent).toBe('resource');
  expect(mockNavigate).not.toHaveBeenCalled();
});

it('未知 tab 值回落「能力集」', () => {
  render(<Probe initialTab="nonsense" />);
  expect(screen.getByTestId('tab').textContent).toBe('capability');
});

it('模块切换 replace 回写 ?tab=,保留既有地址参数', () => {
  mockSearch = '?id=bot&type=edit';
  render(<Probe />);
  jest.clearAllMocks();
  fireEvent.click(screen.getByTestId('go-resource'));
  expect(screen.getByTestId('tab').textContent).toBe('resource');
  expect(mockNavigate).toHaveBeenCalledTimes(1);
  expect(mockNavigate).toHaveBeenCalledWith('/bot-workshop/detail?id=bot&type=edit&tab=resource', {
    replace: true,
  });
});

it('进入更多配置 replace 追加 ?more=,主模块参数保持', () => {
  mockSearch = '?id=bot&tab=resource';
  render(<Probe initialTab="resource" />);
  jest.clearAllMocks();
  fireEvent.click(screen.getByTestId('go-engine'));
  expect(screen.getByTestId('more').textContent).toBe('engine');
  expect(mockNavigate).toHaveBeenCalledTimes(1);
  expect(mockNavigate).toHaveBeenCalledWith('/bot-workshop/detail?id=bot&tab=resource&more=engine', {
    replace: true,
  });
});

it('退出更多配置时从地址移除 ?more=', () => {
  mockSearch = '?id=bot&tab=capability&more=engine';
  render(<Probe initialMore="engine" moreTabs={[{ key: 'engine', label: '引擎配置', icon: null }]} />);
  expect(mockNavigate).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId('exit-engine'));
  expect(mockNavigate).toHaveBeenCalledTimes(1);
  expect(mockNavigate).toHaveBeenCalledWith('/bot-workshop/detail?id=bot&tab=capability', {
    replace: true,
  });
});

it('深链 ?more=engine 按白名单直达;地址已一致时不回写', () => {
  mockSearch = '?id=bot&tab=capability&more=engine';
  render(<Probe initialMore="engine" moreTabs={[{ key: 'engine', label: '引擎配置', icon: null }]} />);
  expect(screen.getByTestId('more').textContent).toBe('engine');
  expect(mockNavigate).not.toHaveBeenCalled();
});

it('白名单外的 more 深链值回落为无覆盖视图,并从地址自愈移除', () => {
  mockSearch = '?id=bot&more=engine';
  render(<Probe initialMore="engine" />);
  expect(screen.getByTestId('more').textContent).toBe('none');
  expect(mockNavigate).toHaveBeenCalledTimes(1);
  expect(mockNavigate).toHaveBeenCalledWith('/bot-workshop/detail?id=bot&tab=capability', {
    replace: true,
  });
});

it('扩展模块(extension:*)在白名单内可被地址定位并回写', () => {
  const additionalTabs: ProbeProps['additionalTabs'] = [{ key: 'extension:report', label: '报表', icon: null }];
  mockSearch = '?id=bot';
  render(<Probe initialTab="extension:report" additionalTabs={additionalTabs} />);
  expect(screen.getByTestId('tab').textContent).toBe('extension:report');
  expect(mockNavigate).toHaveBeenCalledTimes(1);
  expect(mockNavigate).toHaveBeenCalledWith('/bot-workshop/detail?id=bot&tab=extension%3Areport', {
    replace: true,
  });
});
