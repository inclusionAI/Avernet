import { Button, Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui';
import { Send, Square } from 'lucide-react';

/** 执行中保留发送键位置，停止操作沿用当前会话的取消回调。 */
export function ChatRunActions({ onStop }: { onStop: () => void }) {
  return (
    <TooltipProvider>
      <div className="flex items-center gap-2">
        <Tooltip>
          <TooltipTrigger asChild>
            <Button variant="secondary" size="icon" className="rounded-full" aria-label="停止本轮回复" onClick={onStop}>
              <Square className="size-3.5" fill="currentColor" strokeWidth={0} aria-hidden="true" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>停止本轮回复</TooltipContent>
        </Tooltip>
        <Tooltip>
          <TooltipTrigger asChild>
            <span className="inline-flex" tabIndex={0}>
              <Button size="icon" aria-label="发送消息" disabled>
                <Send className="size-4" aria-hidden="true" />
              </Button>
            </span>
          </TooltipTrigger>
          <TooltipContent>回复进行中，请先停止或等待完成</TooltipContent>
        </Tooltip>
      </div>
    </TooltipProvider>
  );
}
