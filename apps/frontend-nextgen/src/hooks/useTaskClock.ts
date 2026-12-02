import type { PublicTask } from '@/domain/collaborationSquare/types';
import { useEffect, useState } from 'react';

const RUNNING_TICK_MS = 1_000;
const IDLE_TICK_MS = 60_000;

/**
 * 任务时间展示的本地时钟（AC-33/34/35）：
 * - 执行中 / 待验收任务每秒刷新执行与验收耗时；
 * - 待认领 / 已完成任务每分钟刷新相对时间；
 * - 定时器只驱动展示文本刷新，不改变列表顺序或触发数据重载。
 */
export function useTaskClock(task: Pick<PublicTask, 'id' | 'status'> | null | undefined): number {
  const [now, setNow] = useState(() => Date.now());
  const running = task?.status === 'claimed' || task?.status === 'reviewing';

  useEffect(() => {
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), running ? RUNNING_TICK_MS : IDLE_TICK_MS);
    return () => clearInterval(timer);
  }, [running, task?.id]);

  return now;
}
