/** @jest-environment jsdom */
import BotInfoCell from '@/components/BotWorkshop/BotCard/BotInfoCell';
import { mapBotDto } from '@/services/botWorkshop/botMapper';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

test.each(['mine', 'other'] as const)('%s lock stays below the name and does not navigate the row', async (status) => {
  const user = userEvent.setup();
  const bot = {
    ...mapBotDto({
      bot_id: 'team-service-bot',
      bot_name: '团队空间里需要完整查看名称的服务机器人',
      bot_type: 'service',
      engine: 'openclaw',
      display_state: 'service_draft',
    }).item,
    spaceKind: 'team' as const,
    lock: { status, holderName: '协作者' },
  };
  const onRowClick = jest.fn();
  render(
    <div onClick={onRowClick}>
      <BotInfoCell bot={bot} onClaimLock={jest.fn()} onReleaseLock={jest.fn()} />
    </div>,
  );
  const name = screen.getByText(bot.name);
  expect(name).not.toHaveAttribute('title');
  await user.hover(name);
  expect(await screen.findByRole('tooltip')).toHaveTextContent(bot.name);
  await user.unhover(name);
  expect(within(name.parentElement!).queryByRole('button')).not.toBeInTheDocument();
  const entityKey = screen.getByText(bot.id);
  expect(entityKey).not.toHaveAttribute('title');
  const metadataRow = entityKey.parentElement!;
  const lockButton = within(metadataRow).getByRole('button', {
    name: status === 'mine' ? `释放锁：${bot.name}` : `抢占 ${bot.name} 的编辑锁`,
  });
  expect(metadataRow.parentElement).toBe(name.parentElement!.parentElement);
  expect(metadataRow.parentElement).toHaveClass('min-w-0', 'flex-1', 'flex-col');
  fireEvent.click(lockButton);
  expect(screen.getByRole('alertdialog')).toBeInTheDocument();
  expect(onRowClick).not.toHaveBeenCalled();
});

test('置顶行只保留行内标识，操作按钮不再用颜色重复状态', () => {
  const bot = mapBotDto({
    bot_id: 'pinned-bot',
    bot_name: '置顶 Bot',
    bot_type: 'service',
    engine: 'openclaw',
    display_state: 'service_draft',
  }).item;
  render(<BotInfoCell bot={bot} pinned onTogglePin={jest.fn()} />);

  // The row badge is the single state indicator; the action stays neutral and
  // still tells the user it will unpin.
  expect(screen.getByText('置顶')).toBeInTheDocument();
  const unpinButton = screen.getByRole('button', { name: `取消置顶 ${bot.name}` });
  expect(unpinButton).not.toHaveClass('text-warning');
  expect(unpinButton).toHaveClass('text-muted-foreground');
});

test('BotId 旁提供复制按钮，点击写入剪贴板并中断冒泡，不触发行点击', async () => {
  const writeText = jest.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
  const bot = {
    ...mapBotDto({
      bot_id: 'mine-bot',
      bot_name: '我的 Bot',
      bot_type: 'service',
      engine: 'openclaw',
      display_state: 'service_draft',
      entity_id: '447147',
    }).item,
    spaceKind: 'personal' as const,
  };
  const onRowClick = jest.fn();
  render(
    <div onClick={onRowClick}>
      <BotInfoCell bot={bot} />
    </div>,
  );
  // 展示=复制=全站唯一口径 {bot_id}:{entity_id}，card_id（entityKey）退居行键不进文案。
  const expectedId = `mine-bot:447147`;
  const copyButton = screen.getByRole('button', { name: `复制 BotId：${expectedId}` });
  fireEvent.click(copyButton);
  expect(writeText).toHaveBeenCalledWith(expectedId);
  expect(await screen.findByRole('button', { name: 'BotId 已复制' })).toBeInTheDocument();
  expect(onRowClick).not.toHaveBeenCalled();
});

test('default Bot 展示与复制统一为 default:<创建锚点>，避免 per-owner 字面量无法定位', async () => {
  const writeText = jest.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
  const bot = {
    ...mapBotDto({
      bot_id: 'default',
      bot_name: '默认 Bot',
      bot_type: 'personal',
      engine: 'openclaw',
      // 尾巴取创建锚点 entity_id（不可变），不是可能转交的 owner。
      entity_id: '123456',
      owner_entity_id: '999999',
    }).item,
    spaceKind: 'personal' as const,
  };
  render(<BotInfoCell bot={bot} />);
  expect(screen.getByText('default:123456')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '复制 BotId：default:123456' }));
  expect(writeText).toHaveBeenCalledWith('default:123456');
  expect(await screen.findByRole('button', { name: 'BotId 已复制' })).toBeInTheDocument();
});

test.each([['personal', true, true], ['personal', false, false], ['team', true, false]] as const)(
  '迁移提示按空间和历史协作者标记展示 (%s, %s)',
  (kind, needsMigration, expected) => {
    const bot = mapBotDto({
      bot_id: 'migration-bot', bot_name: '历史 Bot', engine: 'openclaw',
      space: { kind }, needs_space_migration: needsMigration,
    }).item;
    render(<BotInfoCell bot={bot} />);
    expect(Boolean(screen.queryByText('待迁移'))).toBe(expected);
  },
);
