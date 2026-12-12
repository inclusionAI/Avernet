/** @jest-environment jsdom */
import { CopyableBotId, compositeBotId } from '@/components/Common/CopyableBotId';
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';

test('compositeBotId 拼全站唯一性展示 id {bot_id}:{entity_id}，原样不归一化', () => {
  // 两值齐备 → 复合串；与 ac_bots 唯一键一致。
  expect(compositeBotId('20260825_mbu0ey8f', '447147')).toBe('20260825_mbu0ey8f:447147');
  expect(compositeBotId('default', '123456')).toBe('default:123456');
  // entity 原样透出：WB 前缀 / 前导零等特殊工号不做补零、去零、转换。
  expect(compositeBotId('wb-bot', 'WB1234')).toBe('wb-bot:WB1234');
  expect(compositeBotId('legacy-bot', '001234')).toBe('legacy-bot:001234');
  // entity 缺失 → 回落裸 botId，不以 owner 充当尾巴。
  expect(compositeBotId('20260825_mbu0ey8f', undefined)).toBe('20260825_mbu0ey8f');
  expect(compositeBotId('20260825_mbu0ey8f', '')).toBe('20260825_mbu0ey8f');
  expect(compositeBotId(undefined, '447147')).toBe('');
});

test('渲染 BotId 文本与复制按钮，点击写剪贴板并短暂回显已复制', async () => {
  const writeText = jest.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
  render(<CopyableBotId text="20260825_mbu0ey8f" textClassName="truncate" />);
  expect(screen.getByText('20260825_mbu0ey8f')).toHaveClass('truncate');
  fireEvent.click(screen.getByRole('button', { name: '复制 BotId：20260825_mbu0ey8f' }));
  expect(writeText).toHaveBeenCalledWith('20260825_mbu0ey8f');
  expect(await screen.findByRole('button', { name: 'BotId 已复制' })).toBeInTheDocument();
});

test('noun 覆盖点位话术（Bot UUID），复制点击中断冒泡不触发外层', async () => {
  const writeText = jest.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
  const onParentClick = jest.fn();
  render(
    <div onClick={onParentClick}>
      <CopyableBotId text="bot-uuid-1" noun="Bot UUID" />
    </div>,
  );
  fireEvent.click(screen.getByRole('button', { name: '复制 Bot UUID：bot-uuid-1' }));
  expect(writeText).toHaveBeenCalledWith('bot-uuid-1');
  expect(await screen.findByRole('button', { name: 'Bot UUID 已复制' })).toBeInTheDocument();
  expect(onParentClick).not.toHaveBeenCalled();
});

test('text 为空时不渲染任何内容', () => {
  const { container } = render(<CopyableBotId text="" />);
  expect(container).toBeEmptyDOMElement();
});
