/** @jest-environment jsdom */

import { CliMarketPicker } from '@/components/BotWorkshop/Editor/CliMarketPicker';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

// 详情外部链接经 getBotCliPickerDetailUrl 插槽注入（`mock` 前缀供 jest.mock 工厂引用；
// Open Core 默认 null 不渲染外链，internal overlay 注入后渲染）。
let mockCliDetailUrl: string | null = null;

jest.mock('@/capabilities', () => ({
  getCapabilities: () => ({
    getBotCliPickerDetailUrl: () => ({ status: 'available', value: mockCliDetailUrl }),
  }),
}));

// 滚动加载市场分页：第 1 页 dataphin(has_more=true)，第 2 页 dima-cli(has_more=false)。
// 工厂内联 jest.fn()（外置 const 会被 hoisting 抢跑成 undefined），实现经 requireMock 注入。
jest.mock('@/services/botWorkshop/botWorkshopCliService', () => ({
  botWorkshopCliService: { searchMarket: jest.fn() },
}));

const {
  botWorkshopCliService: { searchMarket: mockSearchMarket },
} = jest.requireMock('@/services/botWorkshop/botWorkshopCliService') as {
  botWorkshopCliService: { searchMarket: jest.Mock };
};

const renderPicker = () =>
  render(
    <CliMarketPicker
      open
      editable
      existingIds={[]}
      onOpenChange={jest.fn()}
      onAdd={jest.fn().mockResolvedValue(undefined)}
    />,
  );

beforeEach(() => {
  mockCliDetailUrl = null;
  mockSearchMarket.mockReset().mockImplementation(async (keyword: string, page: number) => {
    if (page === 1) {
      return {
        items: [
          { code: 'dataphin', name: 'dataphin', command: 'dataphin', description: '数据开发 CLI', version: 'v0.27' },
        ],
        hasMore: true,
      };
    }
    return {
      items: [{ code: 'dima-cli', name: 'dima-cli', command: '', description: 'dimaCLI 工具', version: '0.27.89' }],
      hasMore: false,
    };
  });
});

test('未注入详情链接时卡片不渲染外链（Open Core 默认）', async () => {
  renderPicker();

  await screen.findByRole('button', { name: '添加dataphin' });
  expect(screen.queryByRole('button', { name: '查看dataphin CLI 详情' })).not.toBeInTheDocument();
});

test('注入详情链接后点击新开外部市场页', async () => {
  mockCliDetailUrl = 'https://antcli.example/marketplace/?name=dataphin&tab=all&from=atc';
  const open = jest.spyOn(window, 'open').mockImplementation(() => null);
  renderPicker();

  const link = await screen.findByRole('button', { name: '查看dataphin CLI 详情' });
  fireEvent.click(link);
  expect(open).toHaveBeenCalledWith(
    'https://antcli.example/marketplace/?name=dataphin&tab=all&from=atc',
    '_blank',
    'noopener,noreferrer',
  );
  open.mockRestore();
});

test('卡片渲染描述与版本徽标', async () => {
  renderPicker();

  await screen.findByRole('button', { name: '添加dataphin' });
  expect(screen.getByText('数据开发 CLI')).toBeInTheDocument();
  expect(screen.getByText('v0.27')).toBeInTheDocument();
});

// 替换原「上一页/下一页」分页：滚动加载点「加载更多」续读第 2 页并追加，页脚只留关闭。
test('滚动加载续读下一页，翻页按钮不再渲染', async () => {
  renderPicker();

  await screen.findByRole('button', { name: '添加dataphin' });
  expect(screen.queryByRole('button', { name: '上一页' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '下一页' })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: '加载更多' }));
  await screen.findByRole('button', { name: '添加dima-cli' });
  // has_more=false 后哨兵消失，已加载列表保底不丢。
  expect(screen.queryByRole('button', { name: '加载更多' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '添加dataphin' })).toBeInTheDocument();
  expect(mockSearchMarket).toHaveBeenLastCalledWith('', 2);
});

test('搜索框换词回到第 1 页整表替换，已续读页不残留', async () => {
  renderPicker();

  await screen.findByRole('button', { name: '添加dataphin' });
  fireEvent.click(screen.getByRole('button', { name: '加载更多' }));
  await screen.findByRole('button', { name: '添加dima-cli' });

  fireEvent.change(screen.getByPlaceholderText('搜索市场 CLI'), { target: { value: 'dima' } });
  await waitFor(() => expect(mockSearchMarket).toHaveBeenLastCalledWith('dima', 1));
  await waitFor(() => expect(screen.queryByRole('button', { name: '添加dima-cli' })).not.toBeInTheDocument());
  expect(screen.getByRole('button', { name: '添加dataphin' })).toBeInTheDocument();
});

test('续读失败保留已加载列表并可从断点页重试', async () => {
  renderPicker();

  await screen.findByRole('button', { name: '添加dataphin' });
  mockSearchMarket.mockRejectedValueOnce(new Error('网络抖动'));
  fireEvent.click(screen.getByRole('button', { name: '加载更多' }));

  await screen.findByRole('alert');
  // 已加载列表不因续读失败清空。
  expect(screen.getByRole('button', { name: '添加dataphin' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '重新加载' }));
  // waitFor 内用 queryByRole：getByRole 未命中会直接 throw，吞掉断言语义。
  await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  expect(mockSearchMarket).toHaveBeenLastCalledWith('', 2);
});

// 添加 loading：提交期间点击的那张卡片按钮转 spinner，其它卡片同步禁用防重复提交。
test('卡片添加期间按钮转 loading，其它卡片禁用', async () => {
  let resolveAdd: (() => void) | undefined;
  const onAdd = jest.fn(
    () =>
      new Promise<void>((resolve) => {
        resolveAdd = resolve;
      }),
  );
  render(
    <CliMarketPicker
      open
      editable
      existingIds={[]}
      onOpenChange={jest.fn()}
      onAdd={onAdd}
    />,
  );

  fireEvent.click(await screen.findByRole('button', { name: '加载更多' }));
  await screen.findByRole('button', { name: '添加dima-cli' });

  fireEvent.click(screen.getByRole('button', { name: '添加dataphin' }));
  const pending = screen.getByRole('button', { name: '添加dataphin' });
  expect(pending).toBeDisabled();
  expect(pending.querySelector('.animate-spin')).toBeInTheDocument();
  // 其它卡片同窗禁用但不转 spinner。
  const other = screen.getByRole('button', { name: '添加dima-cli' });
  expect(other).toBeDisabled();
  expect(other.querySelector('.animate-spin')).not.toBeInTheDocument();

  resolveAdd?.();
  await waitFor(() => expect(onAdd).toHaveBeenCalledWith(expect.objectContaining({ code: 'dataphin' })));
});
