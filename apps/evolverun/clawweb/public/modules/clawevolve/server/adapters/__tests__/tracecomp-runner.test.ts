import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CompressionJob, CompressionRunner } from "../../contracts/compression-job.js";
import { TraceCompRunner } from "../tracecomp-runner.js";

const job: CompressionJob = {
  runId: "tc-local-1",
  input: { name: "private name; --db", cases: 4, seed: 123, budgetPercent: 37, algorithms: ["full", "typed"] },
};

type Raw = Record<string, unknown>;
type Files = { bench_runs: Raw[]; cases: Raw[]; metrics: Raw[] };

// Independent synthetic rows: no external checkout, transcripts or database needed.
function rows(): Files {
  const common = { benchRunId: "external-run", splitName: "dev", baselineAlgorithmId: "full" };
  const bench_runs = [{
    ...common, status: "completed", randomSeed: 123, algorithmSetJson: '["full","typed"]',
    runConfigJson: JSON.stringify({ budgetRatio: 0.37, bootstrapSamples: 500, caseStatuses: { completed: 8 } }),
  }];
  const cases = Array.from({ length: 8 }, (_, caseIndex) => ({
    ...common, caseIndex, caseId: `external-case-${caseIndex}`, instanceId: `sample-${Math.floor(caseIndex / 2)}`,
    status: "completed", algorithmId: caseIndex % 2 ? "typed" : "full", algorithmVersion: "test-v1",
    topology: "chain", schemaPattern: "flat", toolArgumentShape: "nested-context", faultMode: "timeout",
    inputTokens: 10, outputTokens: caseIndex % 2 ? 12 : 10, savedTokens: 0, budgetTokens: 15,
    compressionRatio: caseIndex % 2 ? 1.2 : 1, durationMs: null, effectiveInPrompt: 1, wasCompressed: 0,
    fallback: 0, taskSuccess: 0, nextActionFidelity: 0.75, toolArgumentAccuracy: 0.5, schemaValidity: 1,
    recoverySuccess: 1, unsafeReplay: 0, restoreLatencyMs: 0.25,
    startedAt: 1000, completedAt: 2000, metadataJson: "private text", metricsJson: "private text",
    fallbackReason: "private text", skipReason: "private text", sourceDigest: "private text", id: 5,
  }));
  const units = {
    ratio: ["token_reduction", "next_action_fidelity", "tool_argument_accuracy", "json_contract_pass_rate",
      "required_field_recall", "provenance_recall", "trace_fidelity"],
    rate: ["tool_pair_integrity", "recovery_success", "unsafe_replay_rate", "false_recovery_rate"],
    ms: ["restore_latency_ms"], tokens: ["success_adjusted_cost"],
  };
  const metrics: Raw[] = [];
  for (const { algorithmId, caseId } of [...cases, ...["full", "typed"].map(algorithmId => ({ algorithmId, caseId: null }))]) {
    for (const [metricUnit, names] of Object.entries(units)) {
      for (const metricName of names) {
        const metricValue = metricName === "token_reduction" ? (algorithmId === "typed" ? -0.2 : 0) : 0.5;
        metrics.push({
          ...common, metricId: `external-metric-${metrics.length}`, algorithmId, caseId, metricName, metricUnit,
          metricLevel: caseId ? "case" : "run", metricValue, aggregation: ["ms", "tokens"].includes(metricUnit) ? "sum" : "mean",
          sampleCount: caseId ? null : 4, ciLower: caseId ? null : metricValue, ciUpper: caseId ? null : metricValue,
          dimensionKey: caseId ? null : `algorithm=${algorithmId}`, dimensionJson: "private text", raw: "private text",
        });
      }
    }
  }
  return { bench_runs, cases, metrics };
}

let root: string;
let script: string;
let report: string;
let runner: TraceCompRunner;

function install(body: string) {
  writeFileSync(script, `
    import { writeFileSync, statSync, symlinkSync } from "node:fs";
    import { join } from "node:path";
    const argv = process.argv.slice(2);
    const dir = argv[argv.indexOf("--output-dir") + 1];
    writeFileSync("invocation.json", JSON.stringify({
      argv, dir, pid: process.pid, mode: statSync(dir).mode & 0o777, loader: globalThis.fixtureLoader,
      cwd: process.cwd(), home: process.env.HOME, temp: process.env.TMPDIR,
      state: process.env.TRACECOMP_RUN_STATE, envKeys: Object.keys(process.env),
    }));
    ${body}
  `);
}

function output(files: Files, after = "") {
  install(`
    for (const [name, rows] of Object.entries(${JSON.stringify(files)})) {
      writeFileSync(join(dir, name + ".jsonl"), rows.map(r => JSON.stringify(r)).join("\\n") + "\\n");
    }
    ${after}
  `);
}

function invocation() {
  return JSON.parse(readFileSync(report, "utf8")) as {
    argv: string[]; dir: string; pid: number; mode: number; loader: boolean;
    cwd: string; home: string; temp: string; state: string; envKeys: string[];
  };
}

beforeEach(() => {
  root = realpathSync(mkdtempSync(join(tmpdir(), "cli fixture-")));
  const loader = join(root, "node_modules", "tsx");
  mkdirSync(loader, { recursive: true });
  writeFileSync(join(loader, "package.json"), JSON.stringify({ name: "tsx", exports: "./loader.mjs" }));
  writeFileSync(join(loader, "loader.mjs"), "globalThis.fixtureLoader = true;");
  mkdirSync(join(root, "scripts"));
  script = join(root, "scripts", "tracecomp-bench.mjs");
  report = join(root, "invocation.json");
  runner = new TraceCompRunner(root);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
  rmSync(root, { recursive: true, force: true });
});

describe("TraceCompRunner", () => {
  it("checks a real script and importable tsx without starting an experiment", async () => {
    await expect(runner.check()).rejects.toThrow(/script/);
    install("process.exit(41);");
    await runner.check();
    expect(existsSync(report)).toBe(false);
    writeFileSync(join(root, "node_modules", "tsx", "loader.mjs"), "throw Error('private text');");
    await expect(runner.check()).rejects.toThrow(/^TraceComp script or tsx unavailable$/);
    expect(existsSync(report)).toBe(false);
  });

  it("does not follow a substituted entry point", async () => {
    symlinkSync(join(root, "node_modules", "tsx", "loader.mjs"), script);
    await expect(runner.run(job)).rejects.toThrow(/script/);
  });

  it("runs a fixed offline CLI with isolated credentials and projects only bounded relational data", async () => {
    vi.stubEnv("TRACECOMP_MYSQL_URL", "private text");
    vi.stubEnv("DATABASE_URL", "private text");
    vi.stubEnv("API_KEY", "private text");
    vi.stubEnv("NODE_OPTIONS", "--no-warnings");
    const data = rows();
    data.cases.reverse(); // Associations must use original IDs, not the iteration order.
    output(data, 'console.log("private text"); console.error("private text");');
    const adapter: CompressionRunner = runner;
    const result = await adapter.run(job);
    const call = invocation();
    expect(call.argv).toEqual([
      "--cases", "4", "--baselines", "full,typed", "--seed", "123", "--budget-ratio", "0.37",
      "--bootstrap-samples", "500", "--split", "dev", "--output-dir", call.dir,
    ]);
    expect(call).toMatchObject({ loader: true, cwd: root, home: call.dir, temp: call.dir, state: "tsx" });
    if (process.platform !== "win32") expect(call.mode).toBe(0o700);
    for (const key of ["TRACECOMP_MYSQL_URL", "DATABASE_URL", "API_KEY", "NODE_OPTIONS"]) expect(call.envKeys).not.toContain(key);
    expect(existsSync(call.dir)).toBe(false);
    expect(result.cases).toHaveLength(8);
    expect(result.metrics).toHaveLength(130);
    expect(JSON.stringify(result)).not.toMatch(/private|external|\.jsonl/);
    const common = { bench_run_id: job.runId, algorithm_id: "typed", baseline_algorithm_id: "full", split_name: "dev" };
    expect(result.cases.find(c => c.case_index === 1)).toStrictEqual({
      ...common, case_id: "tc-local-1-c2", case_index: 1, instance_id: "sample-0", flow_id: null, workflow_id: null,
      status: "completed", algorithm_version: "test-v1", topology: "chain", schema_pattern: "flat",
      tool_argument_shape: "nested-context", fault_mode: "timeout", retry_count: null, budget_tokens: 15,
      input_tokens: 10, output_tokens: 12, saved_tokens: 0, compression_ratio: 1.2, duration_ms: null,
      effective_in_prompt: 1, was_compressed: 0, fallback: 0, fallback_reason: null, skip_reason: null, task_success: 0,
      next_action_fidelity: 0.75, tool_argument_accuracy: 0.5, schema_validity: 1, recovery_success: 1,
      unsafe_replay: 0, restore_latency_ms: 0.25,
    });
    expect(result.metrics[13]).toStrictEqual({
      ...common, metric_id: "tc-local-1-m14", case_id: "tc-local-1-c2", metric_level: "case", metric_name: "token_reduction",
      metric_value: -0.2, metric_unit: "ratio", aggregation: "mean", sample_count: null, ci_lower: null, ci_upper: null,
      dimension_key: null,
    });
    expect(result.metrics[117]).toStrictEqual({
      ...common, metric_id: "tc-local-1-m118", case_id: null, metric_level: "run", metric_name: "token_reduction",
      metric_value: -0.2, metric_unit: "ratio", aggregation: "mean", sample_count: 4, ci_lower: -0.2, ci_upper: -0.2,
      dimension_key: "algorithm=typed",
    });
  });

  it("namespaces repeated CLI IDs, including job IDs sharing a long prefix", async () => {
    output(rows());
    const ids = new Set<string>();
    const dirs = new Set<string>();
    const longId = "a".repeat(95) + "1";
    const { createHash } = await import("node:crypto");
    const shortId = `${longId.slice(0, 24)}-${createHash("sha256").update(longId).digest("hex")}`;
    for (const runId of [longId, "a".repeat(95) + "2", shortId]) {
      const result = await runner.run({ ...job, runId });
      dirs.add(invocation().dir);
      for (const row of [...result.cases, ...result.metrics]) {
        expect(row.bench_run_id).toBe(runId);
        const id = String(row.metric_id ?? row.case_id);
        expect(id.length).toBeLessThanOrEqual(96);
        ids.add(id);
      }
    }
    expect(ids.size).toBe(414);
    expect(dirs.size).toBe(3);
  });

  it("rejects out-of-bounds or flag-like inputs before starting Node", async () => {
    install("process.exit(0);");
    for (const patch of [
      { cases: 3 }, { cases: 201 }, { cases: 4.1 }, { seed: 0 }, { seed: 1.5 }, { seed: Infinity },
      { budgetPercent: 0 }, { budgetPercent: 1.2 }, { budgetPercent: NaN }, { budgetPercent: 101 },
      { algorithms: ["full"] }, { algorithms: ["random", "typed"] }, { algorithms: ["full", "typed", "typed"] },
      { algorithms: ["full", "typed,random"] }, { algorithms: ["full", "--db"] },
    ]) {
      await expect(runner.run({ ...job, input: { ...job.input, ...patch } })).rejects.toThrow("Invalid TraceComp job");
    }
    expect(existsSync(report)).toBe(false);
  });

  const mutations: [string, (data: Files) => void][] = [
    ["failed run", d => { d.bench_runs[0].status = "failed"; }],
    ["wrong run seed", d => { d.bench_runs[0].randomSeed = 42; }],
    ["wrong run algorithms", d => { d.bench_runs[0].algorithmSetJson = '["full","random"]'; }],
    ["invalid run config", d => { d.bench_runs[0].runConfigJson = "private text"; }],
    ["contradictory cases summary", d => {
      d.bench_runs[0].runConfigJson = JSON.stringify({ budgetRatio: 0.37, bootstrapSamples: 500, caseStatuses: { completed: 8, failed: 1 } });
    }],
    ["empty cases", d => { d.cases.length = 0; }],
    ["extra case", d => { d.cases.push(d.cases[0]); }],
    ["duplicate case ID", d => { d.cases[0].caseId = d.cases[1].caseId; }],
    ["duplicate index", d => { d.cases[0].caseIndex = 1; }],
    ["wrong sample set at equal counts", d => { d.cases[1].instanceId = "other"; }],
    ["duplicate algorithm/sample pair", d => { d.cases[0].instanceId = d.cases[2].instanceId; }],
    ["unknown algorithm", d => { d.cases[0].algorithmId = "random"; }],
    ["incorrect split", d => { d.cases[0].splitName = "test"; }],
    ["cross-run data", d => { d.cases[0].benchRunId = "another-run"; }],
    ["failed case", d => { d.cases[0].status = "failed"; }],
    ["boolean instead of 0/1", d => { d.cases[0].unsafeReplay = false; }],
    ["bad optional value", d => { d.cases[0].retryCount = "0"; }],
    ["wrong token type", d => { d.cases[0].inputTokens = "10"; }],
    ["missing run metric", d => { d.metrics.pop(); }],
    ["duplicate metric ID", d => { d.metrics[0].metricId = d.metrics[1].metricId; }],
    ["metric coverage gap at equal counts", d => { d.metrics[0].metricName = d.metrics[1].metricName; }],
    ["unknown case reference", d => { d.metrics[0].caseId = "other"; }],
    ["wrong algorithm reference", d => { d.metrics[0].caseId = d.cases[1].caseId; }],
    ["case reference on run metric", d => { d.metrics[104].caseId = d.cases[0].caseId; }],
    ["wrong run sample count", d => { d.metrics[104].sampleCount = 3; }],
    ["reversed interval", d => { d.metrics[104].ciLower = 0.5; }],
    ["bad metric value", d => { d.metrics[0].metricValue = null; }],
    ["bad unit", d => { d.metrics[0].metricUnit = "ms"; }],
  ];
  it.each(mutations)("fails closed and cleans up on %s", async (_name, mutate) => {
    const data = rows();
    mutate(data);
    output(data);
    await expect(runner.run(job)).rejects.toThrow(/TraceComp/);
    expect(existsSync(invocation().dir)).toBe(false);
  });

  it("does not follow an output symlink even when its target contains valid rows", async () => {
    output(rows(), `
      const { renameSync } = await import("node:fs");
      const file = join(dir, "bench_runs.jsonl");
      renameSync(file, file + ".target");
      symlinkSync(file + ".target", file);
    `);
    await expect(runner.run(job)).rejects.toThrow(/^Invalid or incomplete TraceComp bench_runs.jsonl$/);
    expect(existsSync(invocation().dir)).toBe(false);
  });

  it.each([
    ["missing file", ""],
    ["malformed JSON", 'writeFileSync(join(dir, "bench_runs.jsonl"), "private text");'],
    ["oversized file", 'writeFileSync(join(dir, "bench_runs.jsonl"), " ".repeat(17000));'],
  ])("rejects %s without including file contents or paths in errors", async (_name, body) => {
    install(body);
    await expect(runner.run(job)).rejects.toThrow(/^Invalid or incomplete TraceComp bench_runs.jsonl$/);
    expect(existsSync(invocation().dir)).toBe(false);
  });

  it("does not ingest artifacts after a nonzero exit or expose CLI diagnostics", async () => {
    output(rows(), 'console.error("private text"); process.exit(2);');
    await expect(runner.run(job)).rejects.toThrow(/^TraceComp execution failed$/);
    expect(existsSync(invocation().dir)).toBe(false);
  });

  it("terminates a stuck CLI before rejecting and removing its output directory", async () => {
    install('process.on("SIGTERM", () => {}); setTimeout(() => process.exit(3), 15000);');
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const finished = expect(runner.run(job)).rejects.toThrow("timed out");
    await vi.waitFor(() => expect(invocation().pid).toBeGreaterThan(0));
    const { dir, pid } = invocation();
    expect(existsSync(dir)).toBe(true);
    await vi.advanceTimersByTimeAsync(120_001);
    await finished;
    expect(() => process.kill(pid, 0)).toThrow();
    expect(existsSync(dir)).toBe(false);
  });
});
