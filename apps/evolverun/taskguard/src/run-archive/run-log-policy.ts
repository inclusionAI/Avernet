/**
 * Run log persistence policy.
 *
 * `run_logs` is a pure-write, high-frequency table. Routine info logs for node
 * start and HTTP callback dispatch are emitted for every node lifecycle event
 * and dominate the INSERT volume while adding little diagnostic value. This
 * module centralizes the sampling decision so every producer that funnels
 * through `controller.enqueueRunLog()` stays consistent.
 *
 * Default (non-verbose) rules:
 *  - `warn` / `error` / `fatal`                  → always persisted
 *  - `human` / `guardian` / `engine` / others    → persisted (low volume or control path)
 *  - `workflow` / `node` / `notification` info   → persisted only for critical
 *    lifecycle/terminal cues (node succeeded, flow completed/blocked/crashed,
 *    failures, manual actions); routine start/callback chatter is dropped.
 *
 * `TASKGUARD_RUN_LOG_VERBOSE=1|true|yes|on` restores the legacy full-volume
 * behavior for diagnosis.
 *
 * The decision is deterministic and side-effect free so it can be unit tested
 * without a database or workflow engine.
 */
import type { RunLogInsert } from "../db/repositories/types.js";

const VERBOSE_ENV_KEYS = ["TASKGUARD_RUN_LOG_VERBOSE", "AVERNET_RUN_LOG_VERBOSE"] as const;

/**
 * Sources whose entries are kept regardless of level. These are either
 * low-volume control paths (`human`, `engine`) or diagnostics that are cheap
 * enough to keep in full (`guardian`, `fire-and-forget`).
 */
const PERSIST_ALL_SOURCES = new Set(["human", "guardian", "engine", "fire-and-forget"]);

/**
 * Info-level messages that must survive sampling. The patterns cover the
 * required retention contract: node failures (also error level), workflow
 * terminal states, manual control actions and failure notifications.
 */
const CRITICAL_INFO_MESSAGE_PATTERNS: readonly RegExp[] = [
  /flow completed/i,
  /flow crashed/i,
  /flow blocked/i,
  /flow (?:manually )?resumed/i,
  /budget exhausted/i,
  /node succeeded/i,
  /sub-workflow succeeded/i,
  /node failed/i,
  /sub-workflow failed/i,
  /sub-workflow crashed/i,
  /(?:dispatch(?:ing)?|http callback).*(?:failure|failed|error|crash)/i,
  /(?:node|workflow)[ _-]?(?:failed|failure)/i,
  /manually retried/i,
  /error|exception|crash(?:ed)?/i,
];

/** Whether the high-volume diagnostic switch is enabled for this process. */
export function isVerboseRunLogEnabled(env: NodeJS.ProcessEnv = process.env): boolean {
  for (const key of VERBOSE_ENV_KEYS) {
    const raw = (env[key] ?? "").trim().toLowerCase();
    if (raw === "1" || raw === "true" || raw === "yes" || raw === "on") return true;
  }
  return false;
}

/** Whether an info-level message carries lifecycle/terminal/failure signal. */
export function isCriticalRunLogMessage(message: string | null | undefined): boolean {
  if (!message) return false;
  return CRITICAL_INFO_MESSAGE_PATTERNS.some((pattern) => pattern.test(message));
}

export type RunLogPersistPolicyInput = Pick<RunLogInsert, "level" | "source" | "message">;

/**
 * Decide whether an entry must be persisted.
 *
 * `verbose` is injectable for tests; production callers use the environment
 * switch by default.
 */
export function shouldPersistRunLog(
  entry: RunLogPersistPolicyInput,
  verbose: boolean = isVerboseRunLogEnabled(),
): boolean {
  if (verbose) return true;

  const level = (entry.level ?? "").trim().toLowerCase();
  if (level === "warn" || level === "error" || level === "fatal") return true;

  const source = (entry.source ?? "").trim().toLowerCase();
  if (!source) return true;
  if (PERSIST_ALL_SOURCES.has(source)) return true;

  if (source === "workflow" || source === "node" || source === "notification") {
    return isCriticalRunLogMessage(entry.message);
  }

  // Unknown producers are kept: dropping them is riskier than the extra rows
  // and they are not the high-volume path this policy targets.
  return true;
}
