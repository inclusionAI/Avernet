import { Spin } from '@/components/ui';
import { useEffect, useState } from 'react';

/** 计时只更新此小组件，不重渲染长消息列表；无助手块时也保持可见。 */
export function ChatRunIndicator() {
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
    </div>
  );
}
