/**
 * useTrialPublishFileCheck — 服务 Bot「提交试运行」发布文件数预检 Hook
 *
 * 经 trialPublishPreflightService 发起预检读（count_mode=effective / stage=draft /
 * path=workspace），结果经 trialPublishPreflight 归一为
 * direct-publish | remind | failed | not-deployed 四结局：
 *  - 行内错误呈现，不 toast（错误文案由弹窗失败态展示）；
 *  - 竞态防护：会话序号判废——retry / reset / 卸载后迟到的响应一律丢弃，
 *    不依赖 abort（服务端扫描有自身截止时间，OPENAPI.md §7）。
 */
import {
  normalizeTrialPublishPreflight,
  type TrialPreflightOutcome,
} from '@/services/botWorkshop/trialPublishPreflight';
import { fetchTrialPublishPreflight } from '@/services/botWorkshop/trialPublishPreflightService';
import { useCallback, useEffect, useRef, useState } from 'react';

export type TrialPublishFileCheckState =
  | { status: 'idle' }
  | { status: 'checking' }
  | { status: 'resolved'; outcome: TrialPreflightOutcome };

export interface UseTrialPublishFileCheckResult {
  state: TrialPublishFileCheckState;
  /** 对目标 Bot 发起/重发预检（重试同入口，序号自增判废旧响应） */
  check: (bot: { id: string; ownerId?: string }) => void;
  /** 作废在途请求并回到 idle（关闭弹窗/切换目标 Bot 时调用） */
  reset: () => void;
}

export function useTrialPublishFileCheck(): UseTrialPublishFileCheckResult {
  const [state, setState] = useState<TrialPublishFileCheckState>({ status: 'idle' });
  const seqRef = useRef(0);
  const mountedRef = useRef(true);

  const check = useCallback((bot: { id: string; ownerId?: string }) => {
    const seq = ++seqRef.current;
    setState({ status: 'checking' });
    void (async () => {
      try {
        const { data, message } = await fetchTrialPublishPreflight(bot);
        // 迟到响应：会话已过期（retry/reset/卸载），丢弃
        if (seq !== seqRef.current || !mountedRef.current) return;
        setState({
          status: 'resolved',
          outcome: normalizeTrialPublishPreflight({ data, message }),
        });
      } catch (error) {
        if (seq !== seqRef.current || !mountedRef.current) return;
        console.error('[TrialPublishFileCheck] precheck request failed:', error);
        setState({ status: 'resolved', outcome: normalizeTrialPublishPreflight({ error }) });
      }
    })();
  }, []);

  const reset = useCallback(() => {
    seqRef.current += 1;
    setState({ status: 'idle' });
  }, []);

  // 卸载作废在途任务，防迟到响应写入 state
  useEffect(
    () => () => {
      mountedRef.current = false;
      seqRef.current += 1;
    },
    [],
  );

  return { state, check, reset };
}
