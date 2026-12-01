import { Button, Spin } from '@/components/ui';
import { useEffect, useState } from 'react';

/** 计时只更新此小组件，不重渲染长消息列表；无助手块时也保持可见。 */
export function ChatRunIndicator({ onStop }: { onStop: () => void }) {
  const [startedAt] = useState(() => Date.now());
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - startedAt) / 1000)), 1000);
    return () => clearInterval(timer);
  }, [startedAt]);
  return (
    <div className="flex shrink-0 items-center gap-2 px-4 py-1 text-xs text-muted-foreground" data-chat-run-indicator>
      <span className="inline-flex shrink-0" aria-hidden="true">
        <Spin className="gap-0 py-0 [&>svg]:size-3 [&>svg]:motion-reduce:animate-none" />
      </span>
      <span role="status">正在处理</span>
      <span aria-label="本轮已等待">{seconds} 秒</span>
      <Button variant="ghost" size="sm" className="ml-auto h-7 text-xs" onClick={onStop} aria-label="停止本轮回复">停止</Button>
    </div>
  );
}
