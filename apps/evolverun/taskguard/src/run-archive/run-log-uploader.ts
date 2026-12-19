/**
 * RunLogUploader — 独立的内存队列上报模块
 *
 * 将"写本地日志文件"和"上报到 run_logs 表"两条链路彻底分离：
 *   - console.log → 本地日志文件（不变）
 *   - enqueueRunLog() → 内存队列 → 每 30 秒批量上报 → run_logs 表
 *
 * 核心设计：
 *   - 固定 30 秒定时批量上报
 *   - 上报后立即清除队列（不管成功失败），防止内存无限增长
 *   - 上报结果写本地日志（console.log / console.warn）
 *   - 上报过程完全不影响工作流执行（异步、非阻塞）
 *   - 如果 apiClient 初始化失败，不创建 RunLogUploader，不积累内存队列
 *   - 每个 flow 的缓冲有上限；溢出时优先淘汰低价值（info）条目，
 *     warn/error 条目尽量保留
 *   - 连续上报失败达到阈值后进入有界降级窗口，避免持续打爆故障数据库
 */

import type { IRunLogRepository, RunLogInsert } from "../db/repositories/types.js";
import { isCriticalRunLogMessage } from "./run-log-policy.js";

const UPLOAD_INTERVAL_MS = 30_000;
const FLUSH_ALL_TIMEOUT_MS = 10_000;
const DEFAULT_MAX_ENTRIES_PER_FLOW = 10_000;
const DEFAULT_MAX_TOTAL_ENTRIES = 50_000;
const DIAG_LOG_INTERVAL_MS = 60_000;
const MAX_CONSECUTIVE_FAILURES = 5;
const DEGRADED_COOLDOWN_MS = 60_000;

/** Sources that are cheap/control-plane and should survive routine-info eviction. */
const CONTROL_SOURCES = new Set(["human", "guardian", "engine", "fire-and-forget"]);

/**
 * Priority used by the bounded buffer. Critical info rows (node succeeded,
 * flow completed/blocked/crashed, failures) must outrank routine progress
 * chatter even though both carry `level=info`. The same classifier drives the
 * drop counters, so a terminal-info eviction is never silently missed.
 */
function entryPriority(entry: Pick<RunLogInsert, "level" | "source" | "message">): number {
  const level = (entry.level ?? "").trim().toLowerCase();
  if (level === "error" || level === "fatal") return 4;
  if (level === "warn") return 3;
  if (level === "info") {
    if (isCriticalRunLogMessage(entry.message)) return 2;
    const source = (entry.source ?? "").trim().toLowerCase();
    if (CONTROL_SOURCES.has(source)) return 2;
    return 1;
  }
  return 0;
}

function isCriticalPriority(priority: number): boolean {
  return priority >= 2;
}

/** Result of the final shutdown upload, exposed for diagnostics and tests. */
export interface RunLogFlushResult {
  /** Entries the shutdown path tried to persist. */
  attempted: number;
  /** Entries the repository confirmed as written. */
  confirmed: number;
  /** attempted - confirmed (also set to attempted when the flush timed out). */
  unwritten: number;
  /** True when flushAll ran while the uploader was in a degraded window. */
  degradedBypassed: boolean;
  /** True when the final flush hit FLUSH_ALL_TIMEOUT_MS. */
  timedOut: boolean;
}

interface UploadLoopResult {
  attempted: number;
  confirmed: number;
  skippedDegraded: boolean;
}

export interface RunLogUploaderOptions {
  /** Maximum entries retained per flow before low-value entries are dropped. */
  maxEntriesPerFlow?: number;
  /** Hard cap for the whole in-memory queue across all flows. */
  maxTotalEntries?: number;
  /** Injectable clock (milliseconds since epoch), used by tests. */
  now?: () => number;
}

export interface RunLogUploaderStats {
  queued: number;
  droppedEntries: number;
  droppedCriticalEntries: number;
  consecutiveFailures: number;
  degraded: boolean;
  uploadCount: number;
  lastFlush: RunLogFlushResult | null;
}

export class RunLogUploader {
  private queue: RunLogInsert[] = [];
  private timer: ReturnType<typeof setInterval> | null = null;
  private repo: IRunLogRepository;
  private seqCounter = 0;
  private uploadCount = 0;
  private lastDiagTime = 0;
  private readonly maxEntriesPerFlow: number;
  private readonly maxTotalEntries: number;
  private readonly now: () => number;
  private readonly flowEntryCounts = new Map<string, number>();
  /** Avoid re-running message regexes on every eviction scan for the same entry. */
  private readonly priorityCache = new WeakMap<RunLogInsert, number>();
  private consecutiveFailures = 0;
  private degradedUntil = 0;
  private droppedEntries = 0;
  private droppedCriticalEntries = 0;
  private lastDropWarningAt = 0;
  private lastFlushResult: RunLogFlushResult | null = null;

  constructor(repo: IRunLogRepository, options?: RunLogUploaderOptions) {
    this.repo = repo;
    this.maxEntriesPerFlow = Math.max(
      1,
      Math.floor(options?.maxEntriesPerFlow ?? DEFAULT_MAX_ENTRIES_PER_FLOW),
    );
    this.maxTotalEntries = Math.max(
      this.maxEntriesPerFlow,
      Math.floor(options?.maxTotalEntries ?? DEFAULT_MAX_TOTAL_ENTRIES),
    );
    this.now = options?.now ?? Date.now;
  }

  /**
   * 追加一条日志到内存队列末尾。
   * 同步操作，不阻塞，不抛异常。
   */
  enqueue(entry: RunLogInsert): void {
    if (entry.seq == null) {
      entry.seq = ++this.seqCounter;
    }

    const flowCount = this.flowEntryCounts.get(entry.flow_id) ?? 0;
    if (flowCount >= this.maxEntriesPerFlow) {
      if (!this.evictFromFlow(entry)) {
        this.recordDrop(entry);
        return;
      }
    } else if (this.queue.length >= this.maxTotalEntries) {
      if (!this.evictAny(entry)) {
        this.recordDrop(entry);
        return;
      }
    }

    this.queue.push(entry);
    this.flowEntryCounts.set(entry.flow_id, (this.flowEntryCounts.get(entry.flow_id) ?? 0) + 1);
  }

  /** Drop a lower-value entry from the same flow to make room for `incoming`. */
  private evictFromFlow(incoming: RunLogInsert): boolean {
    const incomingPriority = this.priorityOf(incoming);
    let victimIndex = -1;
    let victimPriority = incomingPriority;
    for (let index = 0; index < this.queue.length; index += 1) {
      const candidate = this.queue[index];
      if (candidate.flow_id !== incoming.flow_id) continue;
      const priority = this.priorityOf(candidate);
      if (priority < victimPriority) {
        victimPriority = priority;
        victimIndex = index;
      }
    }
    if (victimIndex >= 0) {
      this.removeAt(victimIndex);
      return true;
    }
    // No strictly lower value entry: keep a serious incoming entry by evicting
    // an older entry of equal-or-lower priority from the same flow.
    if (isCriticalPriority(incomingPriority)) {
      for (let index = 0; index < this.queue.length; index += 1) {
        const candidate = this.queue[index];
        if (candidate.flow_id !== incoming.flow_id) continue;
        if (this.priorityOf(candidate) <= incomingPriority) {
          this.removeAt(index);
          return true;
        }
      }
    }
    return false;
  }

  /** Drop a lower-value entry across all flows when the global cap is hit. */
  private evictAny(incoming: RunLogInsert): boolean {
    const incomingPriority = this.priorityOf(incoming);
    let victimIndex = -1;
    let victimPriority = incomingPriority;
    for (let index = 0; index < this.queue.length; index += 1) {
      const priority = this.priorityOf(this.queue[index]);
      if (priority < victimPriority) {
        victimPriority = priority;
        victimIndex = index;
      }
    }
    if (victimIndex >= 0) {
      this.removeAt(victimIndex);
      return true;
    }
    if (isCriticalPriority(incomingPriority)) {
      for (let index = 0; index < this.queue.length; index += 1) {
        if (this.priorityOf(this.queue[index]) <= incomingPriority) {
          this.removeAt(index);
          return true;
        }
      }
    }
    return false;
  }

  private removeAt(index: number): void {
    const [victim] = this.queue.splice(index, 1);
    if (!victim) return;
    const nextCount = (this.flowEntryCounts.get(victim.flow_id) ?? 1) - 1;
    if (nextCount <= 0) {
      this.flowEntryCounts.delete(victim.flow_id);
    } else {
      this.flowEntryCounts.set(victim.flow_id, nextCount);
    }
    this.recordDrop(victim);
  }

  private priorityOf(entry: RunLogInsert): number {
    const cached = this.priorityCache.get(entry);
    if (cached !== undefined) return cached;
    const priority = entryPriority(entry);
    this.priorityCache.set(entry, priority);
    return priority;
  }

  private recordDrop(entry: RunLogInsert): void {
    this.droppedEntries += 1;
    if (isCriticalPriority(this.priorityOf(entry))) {
      this.droppedCriticalEntries += 1;
    }
    const now = this.now();
    if (now - this.lastDropWarningAt >= DIAG_LOG_INTERVAL_MS) {
      this.lastDropWarningAt = now;
      console.warn(
        `[RunLogUploader] buffer overflow: dropped=${this.droppedEntries}, ` +
        `droppedCritical=${this.droppedCriticalEntries}, queued=${this.queue.length}`,
      );
    }
  }

  /** Snapshot of buffer health, used by tests and diagnostics. */
  stats(): RunLogUploaderStats {
    return {
      queued: this.queue.length,
      droppedEntries: this.droppedEntries,
      droppedCriticalEntries: this.droppedCriticalEntries,
      consecutiveFailures: this.consecutiveFailures,
      degraded: this.now() < this.degradedUntil,
      uploadCount: this.uploadCount,
      lastFlush: this.lastFlushResult,
    };
  }

  /**
   * 启动定时上报。每 30 秒自动将队列中所有条目批量发送后清除。
   */
  start(): void {
    if (this.timer) return;
    this.timer = setInterval(() => {
      this.uploadLoop().catch((err) => {
        const msg = err instanceof Error ? err.message : String(err);
        console.warn(`[RunLogUploader] uploadLoop crash: ${msg}`);
      });
    }, UPLOAD_INTERVAL_MS);
    this.timer.unref?.(); // 不阻止进程退出
    console.log(`[RunLogUploader] started: interval=${UPLOAD_INTERVAL_MS}ms`);
  }

  /**
   * 停止定时器。
   */
  shutdown(): void {
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = null;
      console.log("[RunLogUploader] shutdown: timer stopped");
    }
  }

  /**
   * 立即触发上报，等待完成（最多 10 秒超时）。
   * 在 SIGINT/SIGTERM 信号处理中调用。
   *
   * Shutdown must not be skipped just because the uploader is inside a
   * degraded cooldown window: the process is about to exit, so this is the
   * last chance to persist buffered warn/error rows.
   */
  async flushAll(): Promise<void> {
    if (this.queue.length === 0) {
      this.lastFlushResult = {
        attempted: 0,
        confirmed: 0,
        unwritten: 0,
        degradedBypassed: false,
        timedOut: false,
      };
      console.log("[RunLogUploader] flushAll: no pending entries");
      return;
    }

    const pending = this.queue.length;
    const degradedBypassed = this.now() < this.degradedUntil;
    console.log(
      `[RunLogUploader] flushAll: flushing ${pending} pending entries ` +
      `(degradedBypassed=${degradedBypassed})...`,
    );

    let timeout: ReturnType<typeof setTimeout> | undefined;
    try {
      const outcome = await Promise.race([
        this.uploadLoop(true),
        new Promise<"timeout">((resolve) => {
          timeout = setTimeout(() => {
            resolve("timeout");
          }, FLUSH_ALL_TIMEOUT_MS);
        }),
      ]);
      if (outcome === "timeout") {
        this.lastFlushResult = {
          attempted: pending,
          confirmed: 0,
          unwritten: pending,
          degradedBypassed,
          timedOut: true,
        };
        console.warn(
          `[RunLogUploader] flushAll timed out after ${FLUSH_ALL_TIMEOUT_MS}ms: ` +
          `attempted=${pending}, confirmed=0, unwritten=${pending}`,
        );
        this.queue = [];
        this.flowEntryCounts.clear();
        return;
      }
      const unwritten = Math.max(0, outcome.attempted - outcome.confirmed);
      this.lastFlushResult = {
        attempted: outcome.attempted,
        confirmed: outcome.confirmed,
        unwritten,
        degradedBypassed,
        timedOut: false,
      };
      const message =
        `[RunLogUploader] flushAll: attempted=${outcome.attempted}, ` +
        `confirmed=${outcome.confirmed}, unwritten=${unwritten}`;
      if (unwritten > 0) {
        console.warn(message);
      } else {
        console.log(message);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      this.lastFlushResult = {
        attempted: pending,
        confirmed: 0,
        unwritten: pending,
        degradedBypassed,
        timedOut: false,
      };
      console.warn(
        `[RunLogUploader] flushAll error: ${msg}; ` +
        `attempted=${pending}, confirmed=0, unwritten=${pending}`,
      );
      this.queue = [];
      this.flowEntryCounts.clear();
    } finally {
      if (timeout) clearTimeout(timeout);
    }
  }

  /**
   * 核心上报循环：取队列全部条目，调用 repo.insertBatch()，
   * 不管成功失败都清除队列，防止内存无限增长。
   * 连续失败达到阈值后进入降级窗口，窗口内不再尝试数据库。
   *
   * `force` is only used by flushAll/SIGINT/SIGTERM: it bypasses the degraded
   * cooldown for one bounded final attempt.
   */
  private async uploadLoop(force = false): Promise<UploadLoopResult> {
    if (this.queue.length === 0) {
      return { attempted: 0, confirmed: 0, skippedDegraded: false }; // 无数据，跳过
    }
    if (!force && this.now() < this.degradedUntil) {
      // 降级窗口：保留缓冲，等待数据库恢复（关停路径以 force=true 绕过）
      return { attempted: 0, confirmed: 0, skippedDegraded: true };
    }

    // ── Diagnostic heartbeat: log queue state every 5 minutes ──
    const now = this.now();
    if (now - this.lastDiagTime > 300_000) {
      this.lastDiagTime = now;
      console.log(
        `[RunLogUploader] diag: queueSize=${this.queue.length} ` +
        `uploadCount=${this.uploadCount}`,
      );
    }

    // 取出当前队列全部条目，清空队列
    const batch = this.queue;
    this.queue = [];
    this.flowEntryCounts.clear();
    const sent = batch.length;

    try {
      const count = await this.repo.insertBatch(batch);
      if (count >= sent) {
        this.consecutiveFailures = 0;
        this.uploadCount += sent;
        console.log(`[RunLogUploader] upload: sent=${sent}, ok=true`);
        return { attempted: sent, confirmed: sent, skippedDegraded: false };
      } else if (count > 0) {
        this.consecutiveFailures = 0;
        this.uploadCount += count;
        this.droppedEntries += sent - count;
        console.warn(
          `[RunLogUploader] upload: sent=${sent}, ok=partial, ` +
          `confirmed=${count}, dropped=${sent - count}`,
        );
        return { attempted: sent, confirmed: count, skippedDegraded: false };
      } else {
        this.noteUploadFailure(sent, `insertBatch returned ${count}`);
        return { attempted: sent, confirmed: 0, skippedDegraded: false };
      }
    } catch (err) {
      const errMsg = err instanceof Error ? err.message : String(err);
      this.noteUploadFailure(sent, errMsg);
      return { attempted: sent, confirmed: 0, skippedDegraded: false };
    }
  }

  private noteUploadFailure(sent: number, reason: string): void {
    this.consecutiveFailures += 1;
    if (this.consecutiveFailures >= MAX_CONSECUTIVE_FAILURES) {
      this.degradedUntil = this.now() + DEGRADED_COOLDOWN_MS;
      this.consecutiveFailures = 0;
      this.droppedEntries += sent;
      console.warn(
        `[RunLogUploader] upload failed (${reason}); entering degraded mode for ` +
        `${DEGRADED_COOLDOWN_MS}ms after ${MAX_CONSECUTIVE_FAILURES} consecutive failures, ` +
        `dropped=${sent}`,
      );
      return;
    }
    this.droppedEntries += sent;
    console.warn(
      `[RunLogUploader] upload: sent=${sent}, ok=false, error=${reason}, ` +
      `all ${sent} entries dropped; consecutiveFailures=${this.consecutiveFailures}`,
    );
  }
}
