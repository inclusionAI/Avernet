// 调试区的响应式外框；请求身份由编辑页明确传入。
import { DebugChatPanel } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import { cn } from '@/utils/cn';
import type { ComponentProps } from 'react';
import { DEFAULT_CHAT_SHARE } from './useDetailChatShare';

type DetailDebugChatProps = ComponentProps<typeof DebugChatPanel> & {
  /** 右列占比(0.5~),由详情页分割线拖拽驱动;全屏时整列撑满,忽略该值。 */
  widthShare?: number;
  /** 分割线拖拽中:关闭 flex-basis 过渡,让宽度跟手。 */
  resizing?: boolean;
};

export function DetailDebugChat(props: DetailDebugChatProps) {
  const { widthShare, resizing, ...panelProps } = props;
  return (
    <div
      className={cn(
        'hidden min-w-0 flex-1 lg:flex',
        !resizing && 'transition-[flex-basis,width] duration-200 ease-out',
        props.fullscreen && 'flex',
      )}
      // toFixed(2) 统一取整百分比字符串:拖拽夹取的浮点占比不再渗出成 57.99999% 这类基线值。
      style={
        props.fullscreen
          ? undefined
          : { flexBasis: `${((widthShare ?? DEFAULT_CHAT_SHARE) * 100).toFixed(2)}%` }
      }
    >
      <DebugChatPanel {...panelProps} />
    </div>
  );
}
