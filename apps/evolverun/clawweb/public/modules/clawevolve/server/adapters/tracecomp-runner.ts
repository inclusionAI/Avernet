import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { lstat, mkdtemp, open, realpath, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { isAbsolute, join } from "node:path";
import type { CompressionJob, CompressionResults, CompressionRunner } from "../contracts/compression-job.js";

const ALGORITHMS = new Set(["full", "recency", "priority", "summary", "random", "typed", "typed-compact"]);
const BOOTSTRAP_SAMPLES = 500;
const TIMEOUT_MS = 120_000;
const METRIC_UNITS = new Map([
  ["token_reduction", "ratio"], ["next_action_fidelity", "ratio"], ["tool_argument_accuracy", "ratio"],
  ["json_contract_pass_rate", "ratio"], ["required_field_recall", "ratio"], ["provenance_recall", "ratio"],
  ["trace_fidelity", "ratio"], ["tool_pair_integrity", "rate"], ["recovery_success", "rate"],
  ["unsafe_replay_rate", "rate"], ["false_recovery_rate", "rate"], ["restore_latency_ms", "ms"],
  ["success_adjusted_cost", "tokens"],
]);

type Row = Record<string, unknown>;

function checkedJob({ runId, input }: CompressionJob): CompressionJob {
  const { cases, seed, budgetPercent, algorithms } = input;
  if (typeof runId !== "string" || !/^[A-Za-z0-9_.:-]{1,96}$/.test(runId)
    || !Number.isSafeInteger(cases) || cases < 4 || cases > 200
    || !Number.isSafeInteger(seed) || seed < 1
    || !Number.isSafeInteger(budgetPercent) || budgetPercent < 1 || budgetPercent > 100
    || !Array.isArray(algorithms) || algorithms.length < 2 || algorithms.length > ALGORITHMS.size
    || !algorithms.includes("full") || new Set(algorithms).size !== algorithms.length
    || !Array.from(algorithms).every((id) => ALGORITHMS.has(id))) {
    throw new Error("Invalid TraceComp job");
  }
  return { runId, input: { name: input.name, cases, seed, budgetPercent, algorithms: [...algorithms] } };
}

async function runNode(root: string, dir: string, args: string[], failure: string): Promise<void> {
  // Load tsx directly so the CLI doesn't start a second Node wrapper. No worker
  // environment, user-supplied command text, database options or output capture.
  const grouped = process.platform !== "win32";
  const child = spawn(process.execPath, ["--import", "tsx", ...args], {
    cwd: root, shell: false, stdio: "ignore", detached: grouped, windowsHide: true,
    env: { TRACECOMP_RUN_STATE: "tsx", HOME: dir, TMPDIR: dir, TMP: dir, TEMP: dir },
  });
  await new Promise<void>((resolve, reject) => {
    let timedOut = false;
    const timeout = setTimeout(() => {
      timedOut = true;
      if (child.exitCode !== null || child.signalCode !== null) return;
      if (grouped && child.pid) {
        try { process.kill(-child.pid, "SIGKILL"); return; } catch { /* Fall back to the direct child. */ }
      }
      child.kill("SIGKILL");
    }, TIMEOUT_MS);
    child.once("error", () => { clearTimeout(timeout); reject(new Error(failure)); });
    child.once("close", (code) => {
      clearTimeout(timeout);
      if (timedOut) reject(new Error("TraceComp execution timed out"));
      else if (code !== 0) reject(new Error(failure));
      else resolve();
    });
  });
}

export class TraceCompRunner implements CompressionRunner {
  constructor(private readonly clawMindRoot: string) {}

  async check(): Promise<void> {
    await this.withWorkspace((root, script, dir) =>
      runNode(root, dir, ["--check", script], "TraceComp script or tsx unavailable"));
  }

  async run(job: CompressionJob): Promise<CompressionResults> {
    const request = checkedJob(job);
    const { cases, algorithms, budgetPercent, seed } = request.input;
    return this.withWorkspace(async (root, script, dir) => {
      await runNode(root, dir, [
        script, "--cases", String(cases), "--baselines", algorithms.join(","), "--seed", String(seed),
        "--budget-ratio", String(budgetPercent / 100), "--bootstrap-samples", String(BOOTSTRAP_SAMPLES),
        "--split", "dev", "--output-dir", dir,
      ], "TraceComp execution failed");
      return readResults(dir, request);
    });
  }

  private async withWorkspace<T>(work: (root: string, script: string, dir: string) => Promise<T>): Promise<T> {
    let root: string;
    let script: string;
    let dir: string;
    try {
      if (!isAbsolute(this.clawMindRoot)) throw new Error();
      root = await realpath(this.clawMindRoot);
      script = join(root, "scripts", "tracecomp-bench.mjs");
      if (await realpath(script) !== script || !(await lstat(script)).isFile()) throw new Error();
      dir = await mkdtemp(join(tmpdir(), "tracecomp-"));
    } catch {
      throw new Error("TraceComp script or private workspace unavailable");
    }
    try {
      return await work(root, script, dir);
    } finally {
      await rm(dir, { recursive: true, force: true }).catch(() => { throw new Error("TraceComp cleanup failed"); });
    }
  }
}

function ensure(valid: unknown): asserts valid {
  if (!valid) throw new Error("Invalid TraceComp output");
}

function object(value: unknown): Row {
  ensure(value !== null && typeof value === "object" && !Array.isArray(value));
  return value as Row;
}

function identifier(value: unknown): string {
  ensure(typeof value === "string" && /^[A-Za-z0-9_.:-]{1,96}$/.test(value));
  return value;
}

function label(value: unknown, allowed: string[]): string | null {
  if (value == null) return null;
  ensure(typeof value === "string" && allowed.includes(value));
  return value;
}

function numeric(value: unknown, min = 0, max = Number.MAX_SAFE_INTEGER): number {
  ensure(typeof value === "number" && Number.isFinite(value) && value >= min && value <= max);
  return value;
}

function integer(value: unknown, max = Number.MAX_SAFE_INTEGER): number {
  ensure(Number.isSafeInteger(value));
  return numeric(value, 0, max);
}

async function readRows(dir: string, file: string, expected: number, lineBytes: number,
  consume: (row: Row, index: number) => void): Promise<void> {
  try {
    ensure((await lstat(dir)).isDirectory());
    const handle = await open(join(dir, file), constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    try {
      const stat = await handle.stat();
      ensure(stat.isFile() && stat.nlink === 1 && stat.size > 0 && stat.size <= expected * lineBytes);
      let count = 0;
      for await (const line of handle.readLines({ end: stat.size - 1, autoClose: false })) {
        ensure(count < expected && Buffer.byteLength(line) <= lineBytes && !line.includes("\ufffd"));
        consume(object(JSON.parse(line)), count++);
      }
      ensure(count === expected);
    } finally {
      await handle.close();
    }
  } catch {
    // Never propagate filesystem paths, JSON snippets or messages from the child.
    throw new Error(`Invalid or incomplete TraceComp ${file}`);
  }
}

function caseFields(row: Row) {
  return {
    instance_id: identifier(row.instanceId), flow_id: null, workflow_id: null,
    algorithm_version: identifier(row.algorithmVersion),
    topology: label(row.topology, ["chain", "diamond", "fan-in"]),
    schema_pattern: label(row.schemaPattern, ["flat", "nested-provenance"]),
    tool_argument_shape: label(row.toolArgumentShape, ["flat", "nested-context"]),
    fault_mode: label(row.faultMode, ["none", "lost_response", "timeout", "crash", "duplicate_callback"]),
    retry_count: row.retryCount == null ? null : integer(row.retryCount),
    budget_tokens: row.budgetTokens == null ? null : integer(row.budgetTokens),
    input_tokens: integer(row.inputTokens), output_tokens: integer(row.outputTokens),
    saved_tokens: row.savedTokens == null ? null : integer(row.savedTokens),
    compression_ratio: row.compressionRatio == null ? null : numeric(row.compressionRatio),
    duration_ms: row.durationMs == null ? null : numeric(row.durationMs),
    effective_in_prompt: integer(row.effectiveInPrompt, 1), was_compressed: integer(row.wasCompressed, 1),
    fallback: integer(row.fallback, 1), fallback_reason: null, skip_reason: null,
    task_success: integer(row.taskSuccess, 1), next_action_fidelity: numeric(row.nextActionFidelity, 0, 1),
    tool_argument_accuracy: numeric(row.toolArgumentAccuracy, 0, 1), schema_validity: numeric(row.schemaValidity, 0, 1),
    recovery_success: integer(row.recoverySuccess, 1), unsafe_replay: integer(row.unsafeReplay, 1),
    restore_latency_ms: numeric(row.restoreLatencyMs),
  };
}

async function readResults(dir: string, { runId, input }: CompressionJob): Promise<CompressionResults> {
  const { cases: sampleCount, algorithms, seed, budgetPercent } = input;
  const caseCount = sampleCount * algorithms.length;
  const metricCount = (caseCount + algorithms.length) * METRIC_UNITS.size;
  // Leave room for -m18291 (the largest possible ordinal). Preserve uniqueness
  // with a reserved separator outside the input alphabet for hashed IDs.
  const prefix = runId.length <= 89 ? runId : `${runId.slice(0, 24)}~${createHash("sha256").update(runId).digest("hex")}`;
  const cases: CompressionResults["cases"] = [];
  const metrics: CompressionResults["metrics"] = [];
  let sourceRunId: string;
  await readRows(dir, "bench_runs.jsonl", 1, 16_384, (row) => {
    sourceRunId = identifier(row.benchRunId);
    ensure(row.status === "completed" && row.splitName === "dev" && row.randomSeed === seed);
    ensure(typeof row.algorithmSetJson === "string" && typeof row.runConfigJson === "string");
    const ids: unknown = JSON.parse(row.algorithmSetJson);
    ensure(Array.isArray(ids) && ids.length === algorithms.length && algorithms.every((id) => ids.includes(id)));
    const config = object(JSON.parse(row.runConfigJson));
    ensure(config.budgetRatio === budgetPercent / 100 && config.bootstrapSamples === BOOTSTRAP_SAMPLES);
    const statuses = object(config.caseStatuses);
    ensure(statuses.completed === caseCount && Object.keys(statuses).length === 1);
  });

  function identity(row: Row) {
    const algorithm = identifier(row.algorithmId);
    ensure(row.benchRunId === sourceRunId && row.splitName === "dev" && row.baselineAlgorithmId === "full");
    ensure(algorithms.includes(algorithm));
    return { bench_run_id: runId, algorithm_id: algorithm, baseline_algorithm_id: "full", split_name: "dev" };
  }

  const caseIds = new Map<string, { id: string; algorithm: string }>();
  const indices = new Set<number>();
  const samples = new Map<string, Set<string>>();
  await readRows(dir, "cases.jsonl", caseCount, 4096, (row) => {
    const common = identity(row);
    const fields = caseFields(row);
    const original = identifier(row.caseId);
    const index = integer(row.caseIndex, caseCount - 1);
    ensure(row.status === "completed" && !caseIds.has(original) && !indices.has(index));
    indices.add(index);
    const seen = samples.get(fields.instance_id) ?? new Set<string>();
    ensure(!seen.has(common.algorithm_id));
    seen.add(common.algorithm_id);
    samples.set(fields.instance_id, seen);
    const id = `${prefix}-c${index + 1}`;
    caseIds.set(original, { id, algorithm: common.algorithm_id });
    cases.push({ ...common, ...fields, case_id: id, case_index: index, status: "completed" });
  });
  // The exact row count, unique pairs and bounded algorithm set together
  // require the same complete set of algorithms for every instance.
  ensure(samples.size === sampleCount);

  const metricIds = new Set<string>();
  const coverage = new Set<string>();
  await readRows(dir, "metrics.jsonl", metricCount, 1024, (row, index) => {
    const common = identity(row);
    const original = identifier(row.metricId);
    ensure(!metricIds.has(original));
    metricIds.add(original);
    const name = identifier(row.metricName);
    const unit = METRIC_UNITS.get(name);
    ensure(unit && row.metricUnit === unit);
    const cost = unit === "ms" || unit === "tokens";
    const aggregation = cost ? "sum" : "mean";
    ensure(row.aggregation === aggregation);
    const value = numeric(row.metricValue, name === "token_reduction" ? -Number.MAX_SAFE_INTEGER : 0,
      cost ? Number.MAX_SAFE_INTEGER : 1);
    let caseId: string | null = null;
    let lower: number | null = null;
    let upper: number | null = null;
    const level = row.metricLevel;
    if (level === "case") {
      const linked = caseIds.get(identifier(row.caseId));
      ensure(linked && linked.algorithm === common.algorithm_id);
      ensure(row.sampleCount == null && row.ciLower == null && row.ciUpper == null && row.dimensionKey == null);
      caseId = linked.id;
    } else {
      ensure(level === "run" && row.caseId === null && row.sampleCount === sampleCount);
      ensure(row.dimensionKey === `algorithm=${common.algorithm_id}`);
      lower = numeric(row.ciLower, -Number.MAX_SAFE_INTEGER);
      upper = numeric(row.ciUpper, lower);
    }
    const key = `${level}:${caseId ?? common.algorithm_id}:${name}`;
    ensure(!coverage.has(key));
    coverage.add(key);
    metrics.push({
      ...common, metric_id: `${prefix}-m${index + 1}`, case_id: caseId, metric_level: level,
      metric_name: name, metric_unit: unit, aggregation, metric_value: value,
      sample_count: level === "run" ? sampleCount : null, ci_lower: lower, ci_upper: upper,
      dimension_key: level === "run" ? `algorithm=${common.algorithm_id}` : null,
    });
  });
  return { cases, metrics };
}
