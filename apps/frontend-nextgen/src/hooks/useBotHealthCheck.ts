import type {
  BotHealthCheckSummary,
  BotHealthCheckTarget,
  BotHealthHistoryItem,
} from '@/domain/botHealthCheck';
import { botHealthCheckService } from '@/services/botHealthCheck';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

import { useBotHealthPatchFix } from './useBotHealthPatchFix';

// 对齐老前端 useHarness 的轮询节奏：3s 一次，最长 11 分钟
const POLL_INTERVAL = 3000;
const MAX_POLL_TIME = 11 * 60 * 1000;

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

export function useBotHealthCheck() {
  const [open, setOpen] = useState(false);
  const [target, setTarget] = useState<BotHealthCheckTarget | undefined>();
  const [summary, setSummary] = useState<BotHealthCheckSummary | undefined>();
  const [loading, setLoading] = useState(false);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | undefined>();
  const pollAbortRef = useRef<AbortController | null>(null);

  // 卸载取消轮询，防止泄漏与过期 setState
  useEffect(() => () => pollAbortRef.current?.abort(), []);

  const load = useCallback(
    async (nextTarget: BotHealthCheckTarget = target as BotHealthCheckTarget) => {
      if (!nextTarget) return;
      setLoading(true);
      setError(undefined);
      try {
        const result = await botHealthCheckService.load(nextTarget);
        setSummary(result);
      } catch (err) {
        const message = err instanceof Error ? err.message : '健康检查结果加载失败';
        setError(message);
        toast.error(message);
      } finally {
        setLoading(false);
      }
    },
    [target],
  );

  /** 检测结束（含部分维度失败）时的提示，对齐老前端 pollDimReport 的完成态 toast。 */
  const notifyDiagnoseSettled = useCallback((result: BotHealthCheckSummary) => {
    const failedReasons = result.dimensions
      .filter((dimension) => ['failed', 'error'].includes((dimension.scanStatus ?? '').toLowerCase()))
      .map((dimension) => dimension.failedReason)
      .filter((reason): reason is string => Boolean(reason));
    if (failedReasons.length > 0) {
      toast.error(failedReasons.join('；') || '部分维度检测失败');
    } else {
      toast.success('健康检查完成');
    }
  }, []);

  /**
   * 轮询体检报告直到检测结束。后端在 diagnose 落库时即写入 status='scanning' 的行，
   * 因此每轮都以整体状态判定：仍在 scanning 则继续，完成/失败则停止并提示。
   */
  const pollUntilSettled = useCallback(
    async (nextTarget: BotHealthCheckTarget) => {
      const controller = new AbortController();
      pollAbortRef.current?.abort();
      pollAbortRef.current = controller;
      setChecking(true);
      setError(undefined);
      try {
        const startTime = Date.now();
        while (!controller.signal.aborted && Date.now() - startTime < MAX_POLL_TIME) {
          try {
            const result = await botHealthCheckService.load(nextTarget);
            if (controller.signal.aborted) return;
            setSummary(result);
            if (result.overallStatus !== 'scanning') {
              notifyDiagnoseSettled(result);
              return;
            }
          } catch (err) {
            if (controller.signal.aborted) return;
            const message = err instanceof Error ? err.message : '健康检查结果轮询失败';
            setError(message);
            toast.error(message);
            return;
          }
          await sleep(POLL_INTERVAL);
        }
      } finally {
        if (pollAbortRef.current === controller) {
          pollAbortRef.current = null;
        }
        setChecking(false);
      }
    },
    [notifyDiagnoseSettled],
  );

  const openHealthCheck = useCallback(
    (nextTarget: BotHealthCheckTarget) => {
      setTarget(nextTarget);
      setSummary(undefined);
      setError(undefined);
      setOpen(true);
      // 若进入页面时后端仍在检测（报告呈 scanning），轮询会自动跟进到出结果
      void pollUntilSettled(nextTarget);
    },
    [pollUntilSettled],
  );

  const closeHealthCheck = useCallback(() => {
    setOpen(false);
  }, []);

  const refresh = useCallback(async () => {
    await load();
  }, [load]);

  const viewHistoryItem = useCallback((item: BotHealthHistoryItem) => {
    toast.info(`${item.label} 详情暂未接入`);
  }, []);

  const runDiagnose = useCallback(async () => {
    if (!target) return;
    try {
      const result = await botHealthCheckService.runDiagnose(target);
      toast.success(result.scan_id ? `健康检查已开始（#${result.scan_id}）` : '健康检查已开始');
    } catch (err) {
      const message = err instanceof Error ? err.message : '健康检查启动失败';
      setError(message);
      toast.error(message);
      return;
    }
    await pollUntilSettled(target);
  }, [pollUntilSettled, target]);

  const repair = useBotHealthPatchFix(target, load);

  return {
    open,
    target,
    summary,
    loading,
    checking,
    error,
    capability: botHealthCheckService.getCapability(),
    ...repair,
    openHealthCheck,
    closeHealthCheck,
    refresh,
    runDiagnose,
    viewHistoryItem,
  };
}
