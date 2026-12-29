/**
 * @jest-environment jsdom
 *
 * 调试副屏宽度记忆（openspec debug-chat-task-execution D5）：
 * - 纯函数面:read/persist 的 clamp(320–720)、非法值回落 null、解析容错。
 * - 插槽探针:Root cloneElement 注入(dynamicWidth+containerWidth)→ 落盘链路,
 *   以注入式替身驱动(jsdom 无 ResizeHandle 拖拽,也无法实测 containerWidth——
 *   Root 的 ResizeObserver 在 jsdom 无布局不产宽;SDK 渲染期还会按容器 20%–80%
 *   再 clamp,持久值本身的容器换算在此以纯函数覆盖,即 D6「宽度随 containerWidth
 *   正常换算不越界」的 jsdom 可测部分)。
 * - DisplayName 契约:Root 按 displayName === 'ChatLayout.Panel' 识别插槽,改名即断线。
 * 全树回归(插槽换用后 tab 照常开)由 DebugChatPanel.sidePanel.test 真源闸覆盖。
 */
import {
  DEBUG_PANEL_WIDTH_STORAGE_KEY,
  DebugChatPanelSlot,
  persistDebugPanelWidth,
  readDebugPanelWidthPx,
} from '@/components/BotWorkshop/Editor/DebugChatPanelSlot';
import { chatBridge } from '@/services/workspace/chatBridge';
import { render, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { cloneElement, type ReactElement } from 'react';

// 本文件只测探针接线:真实 ChatLayout.Panel 的全树行为在 sidePanel 套件(真实 SDK)。
jest.mock('@tc-chat/ui/es/ChatLayout', () => ({
  ChatLayout: {
    Panel: () => <div data-testid="panel" />,
  },
}));

beforeEach(() => {
  window.localStorage.clear();
});

describe('readDebugPanelWidthPx', () => {
  it('无记忆/垃圾值一律 null(消费方回落 420 初始宽)', () => {
    expect(readDebugPanelWidthPx()).toBeNull();
    window.localStorage.setItem(DEBUG_PANEL_WIDTH_STORAGE_KEY, 'abc');
    expect(readDebugPanelWidthPx()).toBeNull();
    window.localStorage.setItem(DEBUG_PANEL_WIDTH_STORAGE_KEY, '');
    expect(readDebugPanelWidthPx()).toBeNull();
  });

  it('越界值 clamp 到 320–720 拖拽范围', () => {
    window.localStorage.setItem(DEBUG_PANEL_WIDTH_STORAGE_KEY, '300');
    expect(readDebugPanelWidthPx()).toBe(320);
    window.localStorage.setItem(DEBUG_PANEL_WIDTH_STORAGE_KEY, '999');
    expect(readDebugPanelWidthPx()).toBe(720);
  });
});

describe('persistDebugPanelWidth', () => {
  it('百分比按容器宽换算 px 落盘,窄容器换算越界被 clamp', () => {
    persistDebugPanelWidth('45.2%', 600);
    expect(readDebugPanelWidthPx()).toBe(320); // 271→min 320
    persistDebugPanelWidth('80%', 800);
    expect(readDebugPanelWidthPx()).toBe(640);
    // D6 容器形态变化(全屏整宽):越出拖拽范围上限时落盘值仍被封顶,不越界。
    persistDebugPanelWidth('120%', 1600);
    expect(readDebugPanelWidthPx()).toBe(720);
  });

  it('非法输入忽略、不动既有记忆', () => {
    persistDebugPanelWidth('80%', 800);
    persistDebugPanelWidth(null, 800);
    persistDebugPanelWidth('0%', 800);
    persistDebugPanelWidth('-10%', 800);
    persistDebugPanelWidth('45.2%', null);
    expect(readDebugPanelWidthPx()).toBe(640);
  });
});

describe('DebugChatPanelSlot 探针', () => {
  it('displayName 保持 ChatLayout.Panel(Root 按名识别插槽的契约锁)', () => {
    expect(DebugChatPanelSlot.displayName).toBe('ChatLayout.Panel');
  });

  it('Root 注入的 dynamicWidth+containerWidth 经 effect 落盘(props 原样透传内层 Panel)', async () => {
    // 模拟 ChatLayoutRoot 的 cloneElement 注入(拖拽发生时才出现的宽态)。
    const InjectingRoot = ({ children }: { children: ReactElement }) =>
      cloneElement(children, {
        dynamicWidth: '45.2%', containerWidth: 800, onIsOpenChange: () => {},
      } as Record<string, unknown>);
    const { getByTestId } = render(
      <InjectingRoot>
        <DebugChatPanelSlot bridge={chatBridge} panelWidth={420} />
      </InjectingRoot>,
    );
    // 内层真实(此处替身)Panel 照常渲染,注入面被观测落盘。
    expect(getByTestId('panel')).toBeInTheDocument();
    await waitFor(() => expect(readDebugPanelWidthPx()).toBe(362)); // 45.2%×800=361.6→362
  });
});
