// Bot 详情页「左管理区 | 右调试对话」分栏占比：分割线拖拽的夹取数学 + localStorage 持久化。
// 约定:share 表示右列(调试对话)占主容器宽度的比例。
import { useCallback, useState } from 'react';

/** 默认对半分栏,即引入可拖拽前的基准布局。 */
export const DEFAULT_CHAT_SHARE = 0.5;
/** 右列(调试对话)最小像素宽:标题行截断+输入区仍可用的下限,调试区可被收到半屏以内。 */
export const RIGHT_MIN_PX = 360;
/** 右列持久化占比的保守下限(无容器实测宽度时兜底,如启动读档)。 */
const STORED_MIN_CHAT_SHARE = 0.25;
/** 右列持久化占比的保守上限,防止小窗口下左列长期被挤成细缝。拖拽时上限由容器实测宽度动态决定。 */
const STORED_MAX_CHAT_SHARE = 0.9;
/** 左列(管理区)最小像素宽:导航列 w-12 与面板单列内容的最小可用宽度。 */
export const LEFT_MIN_PX = 420;
/** 键盘方向键每次微调的占比步长。 */
export const KEYBOARD_SHARE_STEP = 0.02;

const STORAGE_KEY = 'botWorkshop.detailChatShare';

/**
 * 夹取右列占比:区间 = [RIGHT_MIN_PX/W, 1 - LEFT_MIN_PX/W]。
 * containerWidth 缺省时(如启动时读持久化值)用保守区间兜底;容器小到放不下两侧下限时退回对半。
 */
export function clampChatShare(share: number, containerWidth?: number) {
  if (!containerWidth || containerWidth <= 0) {
    return Math.min(Math.max(share, STORED_MIN_CHAT_SHARE), STORED_MAX_CHAT_SHARE);
  }
  const min = RIGHT_MIN_PX / containerWidth;
  const max = 1 - LEFT_MIN_PX / containerWidth;
  if (min > max) return DEFAULT_CHAT_SHARE;
  return Math.min(Math.max(share, min), max);
}

/** 由指针横坐标求夹取后的右列占比;pointer 越界天然被 clamp 修正。 */
export function computeChatShareFromPointer(
  pointerClientX: number,
  containerRect: { left: number; width: number },
) {
  return clampChatShare((containerRect.left + containerRect.width - pointerClientX) / containerRect.width, containerRect.width);
}

function readStoredShare() {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    const value = raw === null ? NaN : Number(raw);
    return clampChatShare(Number.isFinite(value) ? value : DEFAULT_CHAT_SHARE);
  } catch {
    return DEFAULT_CHAT_SHARE;
  }
}

/**
 * 返回 [share, update, reset]:update 会先按保守区间夹取再落 state 并持久化
 * (真机窗口宽度的精确夹取由分割线拖拽数学在调用前完成)。存储不可用时静默降级为会话内记忆。
 */
export function useDetailChatShare(): [number, (next: number) => void, () => void] {
  const [share, setShare] = useState(readStoredShare);
  const update = useCallback((next: number) => {
    const clamped = clampChatShare(next);
    setShare(clamped);
    try {
      window.localStorage.setItem(STORAGE_KEY, String(clamped));
    } catch {
      /* 隐私模式等写入失败时仅保留本次会话状态 */
    }
  }, []);
  const reset = useCallback(() => update(DEFAULT_CHAT_SHARE), [update]);
  return [share, update, reset];
}
