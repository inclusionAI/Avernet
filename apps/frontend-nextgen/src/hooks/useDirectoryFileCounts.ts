/**
 * useDirectoryFileCounts — 文件树行级目录文件计数 Hook（发布排除弹窗专用）
 *
 * 为排除树的每个目录行提供 raw 递归文件数量标记（结构化移植老版同名 Hook）：
 *  - 接口的 path 只接受目录，文件行不发起统计；
 *  - 交互为行内「统计文件数」按钮主动触发：用户点击的目录行才发起统计，
 *    打开弹窗 / 展开目录不自动扫描；FIFO 队列 + 限并发 2
 *    （引擎侧单进程最多 2 个扫描，满载返回 busy 不排队，前端不撒并发）；
 *  - 不自动轮询；失败行由用户点击「未知」标记主动重试（不判 failed 为终态）。
 *
 * 竞态防护：会话序号判废（reset / 卸载后迟到的响应一律丢弃），不依赖 abort——
 * 服务端扫描有自身截止时间，前端作废即可满足「迟到响应不得覆盖最新结果」。
 * I/O 一律经 publishExcludeService.fetchDirectoryRawFileCount（TC-G002 不触达 Controller）。
 */
import type { RawDirectoryCountInstance } from '@/services/botWorkshop/publishExcludeService';
import { fetchDirectoryRawFileCount } from '@/services/botWorkshop/publishExcludeService';
import { useCallback, useEffect, useRef, useState } from 'react';

/** 同时挂起的统计请求数（对齐后端每请求最多 2 实例的扫描能力，老版同值）。 */
const MAX_CONCURRENT_COUNTS = 2;

/** 每个目录（规则键）的行级状态；无该 key 表示未统计过（显示「统计文件数」按钮）。 */
export type DirectoryCountState =
  | { status: 'loading' }
  /** 至少一个实例可判读；count=null 的实例为失败（行内显示「未知」可重试） */
  | { status: 'counts'; instances: RawDirectoryCountInstance[]; requestId?: string }
  /** 前置失败（信封失败 / 无实例可判读 / 传输异常） */
  | { status: 'failed'; errorText: string; httpStatus?: number };

/** 需要统计的目录任务 */
interface CountTask {
  /** 会话序号（reset / 卸载后判废） */
  seq: number;
  botId: string;
  ownerId?: string;
  /** 目录规则键（workspace/ 前缀形态） */
  path: string;
}

interface CountQueueDeps {
  /** 该任务所属会话是否仍有效（未 reset / 未卸载） */
  isSessionActive: (seq: number) => boolean;
  /** hook 宿主是否仍挂载 */
  isAlive: () => boolean;
  /** 行级状态写回 */
  onResult: (path: string, state: DirectoryCountState) => void;
}

/**
 * FIFO + 限并发的统计队列（以类承载避免 useCallback 循环引用）。
 * 会话判废只丢弃写回与补位：在途请求自然完成后不影响新会话。
 */
class DirectoryFileCountQueue {
  private queue: CountTask[] = [];
  private active = 0;

  constructor(private readonly deps: CountQueueDeps) {}

  /** 入队并即刻尝试补位发车 */
  enqueue(task: CountTask): void {
    this.queue.push(task);
    this.pump();
  }

  /** 只清空待执行任务；在途任务由会话序号判废，active 由各自 finally 归还 */
  clear(): void {
    this.queue.length = 0;
  }

  /** 补位发起下一批，保持同时在途请求数 <= 并发上限 */
  private pump(): void {
    while (
      this.deps.isAlive() &&
      this.active < MAX_CONCURRENT_COUNTS &&
      this.queue.length > 0
    ) {
      void this.launch(this.queue.shift()!);
    }
  }

  private async launch(task: CountTask): Promise<void> {
    this.active += 1;
    try {
      const result = await fetchDirectoryRawFileCount({
        botId: task.botId,
        ownerId: task.ownerId,
        rulePath: task.path,
      });
      // 迟到响应：会话已过期（reset / 卸载），丢弃
      if (!this.deps.isSessionActive(task.seq) || !this.deps.isAlive()) return;
      if (result.kind === 'counts') {
        this.deps.onResult(task.path, {
          status: 'counts',
          instances: result.instances,
          requestId: result.requestId,
        });
      } else {
        this.deps.onResult(task.path, {
          status: 'failed',
          errorText: result.errorText,
          httpStatus: result.httpStatus,
        });
      }
    } catch (error) {
      // service 层已收纳传输/归一错误；此处兜底防未预期异常打断队列
      if (!this.deps.isSessionActive(task.seq) || !this.deps.isAlive()) return;
      console.error('[DirectoryFileCounts] Failed to count files:', error);
      this.deps.onResult(task.path, { status: 'failed', errorText: '目录文件数统计失败，请重试' });
    } finally {
      this.active -= 1;
      this.pump();
    }
  }
}

export interface UseDirectoryFileCountsResult {
  /** 规则键 → 行级状态；未统计过则无该 key */
  counts: Record<string, DirectoryCountState>;
  /**
   * 幂等登记一个待统计目录：已有非 failed 状态（含在途）时跳过；
   * failed 状态允许重新入队（作为用户手动重试入口）
   */
  ensureCount: (botId: string, ownerId: string | undefined, path: string) => void;
  /** 清空全部计数并作废在途请求（关闭弹窗 / 切换 Bot 时调用） */
  reset: () => void;
}

export function useDirectoryFileCounts(): UseDirectoryFileCountsResult {
  const [counts, setCounts] = useState<Record<string, DirectoryCountState>>({});
  /** 行级状态权威快照（幂等去重判断用） */
  const stateRef = useRef<Record<string, DirectoryCountState>>({});
  const seqRef = useRef(0);
  const mountedRef = useRef(true);
  const queueRef = useRef<DirectoryFileCountQueue>();

  // 队列为 hook 全生命周期单例；deps 仅引用 refs，无需重建
  if (queueRef.current === undefined) {
    queueRef.current = new DirectoryFileCountQueue({
      isSessionActive: (seq) => seq === seqRef.current && mountedRef.current,
      isAlive: () => mountedRef.current,
      onResult: (path, state) => {
        stateRef.current = { ...stateRef.current, [path]: state };
        setCounts(stateRef.current);
      },
    });
  }

  const ensureCount = useCallback(
    (botId: string, ownerId: string | undefined, path: string): void => {
      if (!path || !botId) return;
      // 非 failed 状态（含 loading / counts）不重复统计
      const existing = stateRef.current[path];
      if (existing && existing.status !== 'failed') return;
      const nextState: DirectoryCountState = { status: 'loading' };
      stateRef.current = { ...stateRef.current, [path]: nextState };
      setCounts(stateRef.current);
      queueRef.current!.enqueue({
        seq: seqRef.current,
        botId,
        ownerId,
        path,
      });
    },
    [],
  );

  const reset = useCallback((): void => {
    // 作废全部在途任务：迟到响应因会话序号不匹配被丢弃
    seqRef.current += 1;
    queueRef.current!.clear();
    stateRef.current = {};
    setCounts({});
  }, []);

  // 卸载时作废在途任务，防迟到响应写入 state
  useEffect(() => {
    return () => {
      mountedRef.current = false;
      seqRef.current += 1;
      queueRef.current?.clear();
    };
  }, []);

  return { counts, ensureCount, reset };
}
