import { getBotPolicy, patchBotPolicy } from '@/services/collaborationPrivacy/botPolicy';
import { useCallback, useEffect, useRef, useState } from 'react';

export interface UseBotPolicyResult {
  /** 独立 Policy 资源的布尔值；首次 GET 完成前、读取失败或 403/404 时为 `undefined`（绝不伪造 false）。 */
  value: boolean | undefined;
  /** 读取或写入在途：禁用开关与重试入口，但不阻塞弹窗其他分区。 */
  busy: boolean;
  /** 读取/写入失败：保留重试入口；写入失败时保留最后确认值。 */
  failed: boolean;
  /** 只重新 GET `/policy`，不重跑 mine、引擎、组织或审批查询。 */
  reload: () => void;
  /** PATCH 并展示服务端返回的布尔值；同步请求锁保证同一时刻只有一次提交。 */
  save: (value: boolean) => Promise<void>;
}

/**
 * Owner「允许在公开群中使用」单开关数据源。
 *
 * - 每个目标独立 GET；AbortController + 代次守卫丢弃切换目标/身份后的晚到响应。
 * - 只允许成功响应更新 `value`，不从 visibility、范围或审批状态推断。
 * - 写入失败保留最后确认值；403/404 视为入口失效，清空旧值并只保留重新读取。
 */
export function useBotPolicy(botId: string): UseBotPolicyResult {
  // 值连同其所属目标一起保存：目标切换的首帧就返回 undefined，不闪现上一目标的值。
  const [snapshot, setSnapshot] = useState<{ botId: string; value: boolean }>();
  const [busy, setBusy] = useState(true);
  const [failed, setFailed] = useState(false);
  const generationRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);
  // 每次 save 的独立令牌：finally 只释放自己持有的锁。
  const lockRef = useRef<object | null>(null);

  const load = useCallback(() => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const generation = ++generationRef.current;
    setBusy(true);
    setFailed(false);
    void getBotPolicy(botId, controller.signal)
      .then((next) => {
        if (generation !== generationRef.current) return;
        setSnapshot({ botId, value: next });
      })
      .catch(() => {
        if (generation !== generationRef.current) return;
        // 读取失败（含 403/404）不是 false：旧值失效，仅保留重试入口。
        setSnapshot(undefined);
        setFailed(true);
      })
      .finally(() => {
        if (generation !== generationRef.current) return;
        if (controllerRef.current === controller) controllerRef.current = null;
        setBusy(false);
      });
  }, [botId]);

  useEffect(() => {
    // 目标变化时先丢弃上一目标的展示值，首次 GET 完成前不显示假值。
    setSnapshot(undefined);
    setFailed(false);
    load();
    return () => {
      // 卸载/换目标后任何迟到响应都视为过期。
      generationRef.current += 1;
      controllerRef.current?.abort();
      controllerRef.current = null;
      lockRef.current = null;
    };
  }, [load]);

  const save = useCallback(
    async (next: boolean) => {
      // 同步锁：确认框重复点击或连点不会发出第二次 PATCH。
      if (lockRef.current) return;
      const lock = {};
      lockRef.current = lock;
      const generation = generationRef.current;
      setBusy(true);
      try {
        const committed = await patchBotPolicy(botId, next);
        if (generation !== generationRef.current) return;
        setSnapshot({ botId, value: committed });
        setFailed(false);
      } catch (err) {
        if (generation !== generationRef.current) return;
        const status = (err as { status?: number } | undefined)?.status;
        // 403/404：入口已不可用，废弃旧值；其余失败保留最后确认值，等待重新读取。
        if (status === 403 || status === 404) setSnapshot(undefined);
        setFailed(true);
      } finally {
        if (lockRef.current === lock) {
          lockRef.current = null;
          if (generation === generationRef.current) setBusy(false);
        }
      }
    },
    [botId],
  );

  const value = snapshot?.botId === botId ? snapshot.value : undefined;
  return { value, busy, failed, reload: load, save };
}
