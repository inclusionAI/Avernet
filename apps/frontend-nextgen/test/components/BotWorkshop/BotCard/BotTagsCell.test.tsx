/** @jest-environment jsdom */
// BotTagsCell「标签」列：Caller 模式 chip 仅在库存 DTO call_type=caller 时渲染
// （遗留问题：caller Bot 需明确标识）；缺省/非 caller 不渲染、不猜测。
import BotTagsCell from '@/components/BotWorkshop/BotCard/BotTagsCell';
import type { BotDomain } from '@/services/botWorkshop';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { render, screen } from '@testing-library/react';

/** 最小可渲染夹具：BotTagsCell 只消费 runtime/deployment/serviceMode/callType，其余字段占位。 */
const baseBot = {
  id: 'bot-1',
  entityKey: 'k',
  name: '测试 Bot',
  ownership: 'personal',
  spaceKind: 'personal',
  deployment: 'cloud',
  serviceMode: 'service',
  canUpgradeToService: false,
  lifecycle: 'running',
  completeness: {},
  warnings: [],
  actions: [],
  disabledActions: {},
  runtime: { engine: 'OpenClaw', isAgentCodingBot: false },
} as unknown as BotDomain;

function renderCell(bot: Partial<BotDomain>) {
  return render(<BotTagsCell bot={{ ...baseBot, ...bot } as BotDomain} />);
}

describe('BotTagsCell Caller 模式 chip（遗留问题：caller Bot 需明确标识）', () => {
  it('call_type=caller 渲染 Caller chip（大小写不敏感）', () => {
    renderCell({ callType: 'CALLER' });
    expect(screen.getByText('Caller')).toBeInTheDocument();
    expect(screen.getByText('服务化')).toBeInTheDocument();
  });

  it('call_type=owner 或缺省不渲染 Caller chip', () => {
    const { unmount } = renderCell({ callType: 'owner' });
    expect(screen.queryByText('Caller')).not.toBeInTheDocument();
    unmount();
    renderCell({ callType: undefined });
    expect(screen.queryByText('Caller')).not.toBeInTheDocument();
  });
});
