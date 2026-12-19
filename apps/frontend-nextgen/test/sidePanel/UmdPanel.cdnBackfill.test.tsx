/** @jest-environment jsdom */
// 修复回归锁：切会话时历史消息渲染（openBusinessPanel）常快于 render-screens 拉取，
// 引擎 resolveBusinessEntry「CDN 未命中」分支把 cdn 烘焙成 undefined，且 openTab 同 id
// 幂等合并不再重建。UmdPanel 须回查 CDN 映射并订阅其更新——bot render-screens 回填后
// 自动重载，而非永久卡「缺少 CDN 地址」。
import { clearCdnConfig, storeBotCdnConfigs } from '@/services/bcs/libraryCdnInjector';
import { UmdPanel } from '@/services/bcs/UmdPanel';
import { resolveUmdComponent } from '@/services/bcs/resolveUmdModule';
import type { PanelContentProps } from '@tc-chat/ui/es/SidePanelContent/registry';
import { act, render, screen } from '@testing-library/react';

jest.mock('@tc-chat/ui/es/SidePanelContent', () => ({ registerPanelContent: jest.fn() }));
jest.mock('@/services/bcs/resolveUmdModule');

// 引擎 resolveBusinessEntry「CDN 未命中」分支的 finalPayload 烘焙形状（businessUtils 兜底路径：
// cdn: undefined + _libraryName + _componentKey 完整点路径）。
const CDN_BACKFILL_TAB = {
  id: 'llm-workspace-agent-canvas-AGENT_CANVAS_20261104_60957',
  params: {
    cdn: undefined,
    entry: 'YofaAgentCanvas',
    data: { workspaceId: 'AGENT_CANVAS_20261104_60957', scenario: 'AGENT_CANVAS' },
    _libraryName: 'rpp-prod',
    _componentKey: 'rpp-prod.YofaAgentCanvas',
  },
};

describe('UmdPanel：CDN 映射就绪前打开的副屏自愈重载', () => {
  beforeEach(() => {
    clearCdnConfig();
    jest.mocked(resolveUmdComponent).mockReset();
  });

  it('打开时映射未就绪先提示缺少 CDN；bot render-screens 回填后无需重建 tab 即自动加载', async () => {
    jest.mocked(resolveUmdComponent).mockResolvedValue((() => <div>remote-panel</div>) as never);
    render(<UmdPanel {...({ tab: CDN_BACKFILL_TAB } as unknown as PanelContentProps)} />);

    // 映射未就绪：不出网加载，展示「缺少 CDN 地址」（仍订阅中，非终态）。
    expect(jest.mocked(resolveUmdComponent)).not.toHaveBeenCalled();
    expect(screen.getByText('缺少 CDN 地址')).toBeTruthy();

    // render-screens 到达：storeBotCdnConfigs 重建映射并广播，UmdPanel 重查 cid 自动重载。
    act(() => {
      storeBotCdnConfigs('20261125_36zhqkzk', '435979', [
        { name: 'rpp-prod', cdn_url: 'https://renderdev.alipay.com/x/index.umd.js' },
      ]);
    });

    expect(await screen.findByText('remote-panel')).toBeTruthy();
    expect(jest.mocked(resolveUmdComponent)).toHaveBeenCalledWith(
      'https://renderdev.alipay.com/x/index.umd.js',
      'rpp-prod.YofaAgentCanvas',
      'rpp-prod',
    );
  });

  it('params 已烘焙完整 cdn 时不订阅（无库名回查），维持既有直载路径', () => {
    jest.mocked(resolveUmdComponent).mockResolvedValue((() => <div>baked-cdn</div>) as never);
    const tab = { id: 'baked', params: { cdn: 'https://cdn/baked.js', _componentKey: 'bcsPanel.StateMachineRunView', _libraryName: 'bcsPanel' } };
    render(<UmdPanel {...({ tab } as unknown as PanelContentProps)} />);

    // 已烘焙 cdn 的 tab 任何映射广播都不改变行为（无需断言订阅内部状态，仅锁语义不回归）。
    act(() => {
      storeBotCdnConfigs('bot-x', 'o', [{ name: 'other-lib', cdn_url: 'https://cdn/other.js' }]);
    });
    expect(jest.mocked(resolveUmdComponent)).toHaveBeenCalledTimes(1);
    expect(jest.mocked(resolveUmdComponent)).toHaveBeenCalledWith('https://cdn/baked.js', 'bcsPanel.StateMachineRunView', 'bcsPanel');
  });
});
