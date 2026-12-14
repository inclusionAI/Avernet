import {
  deriveDesktopStartProgress,
  type DesktopStartProgressState,
} from '@/services/botWorkshop/desktopStartProgress';
import { localBotService } from '@/services/botWorkshop/localBotService';
import { useEffect, useState } from 'react';
export function useDesktopStartProgress(botId: string) {
  const [state, setState] = useState<DesktopStartProgressState>({ stepIndex: 0, outcome: 'running' });
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    let step = 0;
    setState({ stepIndex: 0, outcome: 'running' });
    setError('');
    const poll = async () => {
      let terminal = false;
      try {
        const data = await localBotService.progress(botId);
        if (!active) return;
        const next = deriveDesktopStartProgress(data, step);
        step = Math.max(step, next.stepIndex);
        setState((previous) => ({
          ...previous,
          ...next,
          stepIndex: step,
          percent: next.percent ?? previous.percent,
          detail: next.detail ?? previous.detail,
          // 显式覆盖：等待态进入下载等正常态时必须清除，否则标题/进度条标签会残留「等待中/未启动」。
          waitingState: next.waitingState,
        }));
        setError('');
        terminal = next.outcome !== 'running';
      } catch (e) {
        // 未启动/暂不可用已由 localBotService 折叠为 0% 等待态并继续轮询；
        // 能抛到这里的是 404 终态、500、501 非 LOCAL 等不可恢复错误，停止轮询。
        if (active) {
          setError(e instanceof Error ? e.message : '启动进度查询失败');
          terminal = true;
        }
      }
      if (active && !terminal) timer = setTimeout(poll, 3000);
    };
    void poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [botId, revision]);
  return { state, error, retry: () => setRevision((n) => n + 1) };
}
