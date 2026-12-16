/**
 * usePublishIgnoreRules — 构建排除规则（build-ignore）读写业务 Hook
 *
 * 结构化移植老版同名 Hook（open-claw），按 nextgen 分层改造：I/O 全部经
 * publishExcludeService（TC-G002 不触达 Controller），toast 收敛到组件层。
 * 关键语义（接入文档 §2/§5）：
 *  - GET 首包（内部 ops 路由）：snapshot.paths 即草稿种子；
 *  - 保存 = 与当前快照做差分，**串行**逐条 POST（先 add 后 remove，禁 Promise.all），
 *    每条成功用响应 data.paths 整表替换本地快照（权威集合，不再二次 GET 校准）；
 *  - 幂等：重复 add / remove 不存在的规则 changed=false 仍成功；
 *  - 任一失败中断链：已成功项保留（快照停最后一条成功），失败路径与文案上抛，
 *    不自动重试、不自动补偿写（409 concurrent_update 由用户手动重试）。
 *
 * 竞态防护：会话序号判废（reset / 卸载后迟到的 GET 响应丢弃，不 abort），
 * 与 useTrialPublishFileCheck 同型。
 */
import type { BuildIgnoreSnapshot } from '@/services/botWorkshop/publishExcludeService';
import {
  fetchBuildIgnoreRules,
  postBuildIgnoreOperation,
} from '@/services/botWorkshop/publishExcludeService';
import { diffIgnorePaths } from '@/services/botWorkshop/buildIgnorePaths';
import { useCallback, useEffect, useRef, useState } from 'react';

/** 一次保存链的结果：无差分 / 全链成功（含幂等） / 中断。 */
export type SaveIgnoreRulesResult =
  | { ok: true; changed: false }
  | { ok: true; snapshot: BuildIgnoreSnapshot }
  | { ok: false; failedRuleKey: string; errorText: string };

export interface UsePublishIgnoreRulesResult {
  /** 最新权威快照（null = 未加载 / 加载失败） */
  snapshot: BuildIgnoreSnapshot | null;
  /** GET 首包进行中 */
  isLoading: boolean;
  /** 保存链 in-flight（含整链；单条也置位） */
  isUpdating: boolean;
  /** GET 失败 / 保存未遂的最后一次错误文案（复位由 reset） */
  error: string | null;
  /** GET 首包：成功返回 true，snapshot.paths 即草稿种子 */
  load: (botId: string, entityId: string) => Promise<boolean>;
  /**
   * 差分串行保存：target 为目标规则集合（规则键空间）。
   * 无差分直接返回 changed=false（不发请求）；并发调用被引用闩挡住（防双击）。
   */
  save: (options: {
    botId: string;
    entityId?: string;
    ownerId?: string;
    target: string[];
  }) => Promise<SaveIgnoreRulesResult>;
  /** 清空本地缓存并作废在途 GET（关闭弹窗 / 切换 Bot 时调用） */
  reset: () => void;
}

export function usePublishIgnoreRules(): UsePublishIgnoreRulesResult {
  const [snapshot, setSnapshot] = useState<BuildIgnoreSnapshot | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [isUpdating, setIsUpdating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const seqRef = useRef(0);
  const mountedRef = useRef(true);
  /** 快照引用：保存链 diff 基线取调用时刻最新值，防闭包过期 */
  const snapshotRef = useRef<BuildIgnoreSnapshot | null>(null);
  /** 保存链互斥闩（isUpdating state 异步，防双击来不及） */
  const updatingRef = useRef(false);

  const setSnapshotBoth = useCallback((next: BuildIgnoreSnapshot | null) => {
    snapshotRef.current = next;
    setSnapshot(next);
  }, []);

  const load = useCallback(
    async (botId: string, entityId: string): Promise<boolean> => {
      const seq = ++seqRef.current;
      setIsLoading(true);
      setError(null);
      try {
        const snap = await fetchBuildIgnoreRules(botId, entityId);
        // 迟到响应：会话已过期（reset / 卸载 / 重发 load），丢弃
        if (seq !== seqRef.current || !mountedRef.current) return false;
        setSnapshotBoth(snap);
        return true;
      } catch (cause) {
        if (seq !== seqRef.current || !mountedRef.current) return false;
        console.error('[PublishIgnoreRules] Failed to fetch rules:', cause);
        setError(cause instanceof Error ? cause.message : '查询排除规则失败，请重试');
        return false;
      } finally {
        if (seq === seqRef.current && mountedRef.current) setIsLoading(false);
      }
    },
    [setSnapshotBoth],
  );

  const save = useCallback<UsePublishIgnoreRulesResult['save']>(
    async ({ botId, entityId, ownerId, target }) => {
      if (updatingRef.current) return { ok: false, failedRuleKey: '', errorText: '保存进行中，请稍候' };
      updatingRef.current = true;
      setIsUpdating(true);
      try {
        const baseline = snapshotRef.current?.paths ?? [];
        const { toAdd, toRemove } = diffIgnorePaths(baseline, target);
        if (toAdd.length === 0 && toRemove.length === 0) {
          // 无差分：本地草稿已与后端一致，不发请求
          return { ok: true, changed: false };
        }
        // 串行执行（接入文档 §2 第 5 条：同一 Bot 的写请求串行，禁并发）；
        // 每条 success 用响应 paths 整表替换，失败中断链保留已成功项
        const operations = [
          ...toAdd.map((path) => ({ operation: 'add' as const, path })),
          ...toRemove.map((path) => ({ operation: 'remove' as const, path })),
        ];
        let last: BuildIgnoreSnapshot | null = snapshotRef.current;
        for (const item of operations) {
          try {
            last = await postBuildIgnoreOperation({
              botId,
              entityId,
              ownerId,
              operation: item.operation,
              path: item.path,
            });
            if (!mountedRef.current) return { ok: false, failedRuleKey: item.path, errorText: '页面已关闭' };
            setSnapshotBoth(last);
          } catch (cause) {
            console.error(
              `[PublishIgnoreRules] Failed to ${item.operation} rule ${item.path}:`,
              cause,
            );
            if (!mountedRef.current) return { ok: false, failedRuleKey: item.path, errorText: '页面已关闭' };
            return {
              ok: false,
              failedRuleKey: item.path,
              errorText: cause instanceof Error ? cause.message : '排除规则保存失败，请重试',
            };
          }
        }
        return { ok: true, snapshot: last! };
      } finally {
        updatingRef.current = false;
        setIsUpdating(false);
      }
    },
    [setSnapshotBoth],
  );

  const reset = useCallback(() => {
    // 作废在途 GET（保存链正常由组件守卫串行；reset 后其响应只动快照，无碍）
    seqRef.current += 1;
    setSnapshotBoth(null);
    setError(null);
    setIsLoading(false);
    setIsUpdating(false);
  }, [setSnapshotBoth]);

  // 卸载作废在途 GET，防迟到响应写入 state
  useEffect(
    () => () => {
      mountedRef.current = false;
      seqRef.current += 1;
    },
    [],
  );

  return {
    snapshot,
    isLoading,
    isUpdating,
    error,
    load,
    save,
    reset,
  };
}
