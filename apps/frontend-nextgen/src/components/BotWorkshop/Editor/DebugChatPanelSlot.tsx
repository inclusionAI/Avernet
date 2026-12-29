/**
 * DebugChatPanelSlot —— 调试列副屏插槽包装组件（副屏宽度记忆的观测口）。
 *
 * ChatLayoutRoot 以 displayName === 'ChatLayout.Panel' 识别副屏插槽并 cloneElement 注入
 * dynamicWidth（ResizeHandle 拖拽输出百分比）/ containerWidth（Root ResizeObserver 实测）/
 * onIsOpenChange。本包装保留同名 displayName 充当插槽（同 workspace ChatLayoutPanelSlot
 * 手法），把注入的拖宽结果换算 px 持久化到 localStorage，全部 props 原样透传给真实
 * ChatLayout.Panel —— 拖宽联动与 SDK 语义零变化。
 *
 * 宽度记忆用调试列专属键：调试列（RIGHT_MIN_PX=360）与 workspace 主对话容器宽差大，
 * 不共用 workspace panelWidthMemory 的键，避免互相污染拖宽习惯。
 */
import { TASK_PANEL_INITIAL_WIDTH } from '@/services/workspace/panelWidthMemory';
import type { PanelHandle } from '@tc-chat/core';
import { ChatLayout } from '@tc-chat/ui/es/ChatLayout';
import type { ChatLayoutPanelProps } from '@tc-chat/ui/es/ChatLayout/types';
import { forwardRef, useEffect } from 'react';

/** 拖拽范围 clamp：对齐 workspace panelWidthMemory 的 320–720（SDK 渲染期再按容器 20%–80% 收口）。 */
const PANEL_WIDTH_MIN_PX = 320;
const PANEL_WIDTH_MAX_PX = 720;
export const DEBUG_PANEL_WIDTH_STORAGE_KEY = 'botworkshop:debug-panel-width';

const clampRange = (px: number): number =>
  Math.round(Math.min(PANEL_WIDTH_MAX_PX, Math.max(PANEL_WIDTH_MIN_PX, px)));

/** 读取持久化拖宽（px）；无记忆/垃圾值一律 null（消费方回落 420 初始宽）。 */
export function readDebugPanelWidthPx(): number | null {
  if (typeof window === 'undefined') return null;
  const raw = window.localStorage.getItem(DEBUG_PANEL_WIDTH_STORAGE_KEY);
  // getItem 缺失返回 null,而 Number(null)===0 会被误 clamp——先守原始串再 Number。
  if (!raw) return null;
  const px = Number(raw);
  if (!Number.isFinite(px)) return null;
  return clampRange(px);
}

/**
 * 任务 tab 开屏的恢复宽（对齐 workspace resolveTaskPanelDefaultWidth 的语义,读调试键）:
 * 记忆缺失回落 420;已拖窄记忆不压过 420 默认(仅扩宽恢复),经 useTaskExecuteFromCard
 * 注入成 TaskLoopView tab 的 defaultWidth——SDK 解析序里 tab 自带宽优先于容器级值,
 * 不注入则拖宽记忆永远被 420 压住(workspace panelWidthMemory 背景注同款问题)。
 */
export function resolveDebugTaskPanelDefaultWidth(): number {
  const stored = readDebugPanelWidthPx();
  return stored && stored > TASK_PANEL_INITIAL_WIDTH ? stored : TASK_PANEL_INITIAL_WIDTH;
}

/** Root 注入的拖拽百分比按容器宽换算 px 落盘；非法输入忽略、不动既有记忆。 */
export function persistDebugPanelWidth(percent: unknown, containerWidth: unknown): void {
  if (typeof window === 'undefined' || typeof percent !== 'string') return;
  const parsed = Number.parseFloat(percent);
  if (!Number.isFinite(parsed) || parsed <= 0) return;
  const container = Number(containerWidth);
  if (!Number.isFinite(container) || container <= 0) return;
  window.localStorage.setItem(DEBUG_PANEL_WIDTH_STORAGE_KEY, String(clampRange((parsed / 100) * container)));
}

/** Root cloneElement 注入的内部 props（公开类型未声明，运行时存在；同 ChatLayoutPanelSlot 口径）。 */
type ChatLayoutPanelInjectedProps = {
  dynamicWidth?: string | null;
  containerWidth?: number | null;
  onIsOpenChange?: (isOpen: boolean) => void;
};

const ChatLayoutPanelWithInjectedProps = ChatLayout.Panel as unknown as React.ComponentType<
  ChatLayoutPanelProps & ChatLayoutPanelInjectedProps & React.RefAttributes<PanelHandle>
>;

export const DebugChatPanelSlot = forwardRef<PanelHandle, ChatLayoutPanelProps>(function DebugChatPanelSlot(
  props,
  ref,
) {
  const { dynamicWidth, containerWidth } = props as ChatLayoutPanelProps & ChatLayoutPanelInjectedProps;
  // 拖宽记忆：dynamicWidth 只在拖拽发生时变化（初始为 null），观测期即时落盘、
  // 不依赖卸载时序；与 workspace ChatLayoutPanelSlot 的持久化 effect 同源。
  useEffect(() => {
    persistDebugPanelWidth(dynamicWidth, containerWidth);
  }, [dynamicWidth, containerWidth]);
  // 全量 props（含 Root 注入的 dynamicWidth/containerWidth/onIsOpenChange）原样透传，
  // 真实 Panel 的宽度解析与开合镜像语义不变。
  return <ChatLayoutPanelWithInjectedProps {...(props as ChatLayoutPanelProps & ChatLayoutPanelInjectedProps)} ref={ref} />;
});
// Root 按 displayName === 'ChatLayout.Panel' 识别副屏插槽，保留同名才能被 cloneElement 注入
// （同 ChatLayoutPanelSlot.tsx 尾注）。
DebugChatPanelSlot.displayName = 'ChatLayout.Panel';
