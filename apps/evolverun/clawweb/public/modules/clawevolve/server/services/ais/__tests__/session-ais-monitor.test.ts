import { afterEach, describe, expect, it, vi } from "vitest";
import type { EvolveRepository } from "../../../repositories/evolve-repository.js";
import { reconcileSessionAis, startSessionAisMonitor } from "../session-ais-monitor.js";

function captureRecoveryLog() {
  const lines: string[] = [];
  const write = vi.spyOn(console, "error").mockImplementation((line: unknown) => { lines.push(String(line)); });
  return { lines, restore: () => write.mockRestore() };
}

afterEach(() => { vi.useRealTimers(); });

describe("session analysis AIS monitor", () => {
  it("marks a terminated Base job failed through the current Session step", async () => {
    const task = { id: 7, task_id: "SA-1", config_json: JSON.stringify({
      stepId: "SA-1-AIS",
      aisBase: { snapshotId: 17, packageId: "clawevolve-ais-diagnose", deadlineAt: 10_000 },
    }) };
    const apply = vi.fn().mockResolvedValue(true);
    const list = vi.fn().mockResolvedValueOnce([task]).mockResolvedValueOnce([]);
    const repo = {
      listActiveSessionAisTasks: list,
      findStep: vi.fn().mockResolvedValue({ step_id: "SA-1-AIS", status: "running", bot_run_id: "job-1" }),
      applySessionAisStatus: apply,
    } as unknown as EvolveRepository;
    const ais = {
      getJobStatusDetail: vi.fn().mockResolvedValue({
        status: "failed" as const, rawStatus: "failed", errorMessage: null,
      }),
      stopExecution: vi.fn(),
    };
    await reconcileSessionAis(repo, ais, 100);
    expect(list).toHaveBeenCalledWith(0, 100);
    expect(apply).toHaveBeenCalledWith("SA-1", "SA-1-AIS", expect.objectContaining({
      status: "failed", errorCode: "AIS_JOB_FAILED",
    }));
  });

  it("stops an expired analysis under the recorded submitter, including an administrator retry", async () => {
    const task = { id: 9, task_id: "SA-3", user_id: "target-owner", created_by: "original-creator", config_json: JSON.stringify({
      stepId: "SA-3-AIS", aisBase: { snapshotId: 17, packageId: "clawevolve-ais-diagnose", deadlineAt: 100 },
    }) };
    const repo = { listActiveSessionAisTasks: vi.fn().mockResolvedValueOnce([task]).mockResolvedValueOnce([]),
      findStep: vi.fn().mockResolvedValue({ step_id: "SA-3-AIS", status: "running", bot_run_id: "job-3",
        bot_response_json: JSON.stringify({ submittedBy: "retry-admin" }) }), applySessionAisStatus: vi.fn() } as unknown as EvolveRepository;
    const ais = { getJobStatusDetail: vi.fn().mockResolvedValue({ status: "running", rawStatus: "running", errorMessage: null }), stopExecution: vi.fn() };
    await reconcileSessionAis(repo, ais, 200);
    expect(ais.stopExecution).toHaveBeenCalledWith("job-3", "retry-admin");
  });

  it("does not fail a task when the platform status query is temporarily unavailable", async () => {
    const task = { id: 8, task_id: "SA-2", config_json: JSON.stringify({
      stepId: "SA-2-AIS",
      aisBase: { snapshotId: 17, packageId: "clawevolve-ais-diagnose", deadlineAt: 10_000 },
    }) };
    const apply = vi.fn();
    const repo = {
      listActiveSessionAisTasks: vi.fn().mockResolvedValueOnce([task]).mockResolvedValueOnce([]),
      findStep: vi.fn().mockResolvedValue({ step_id: "SA-2-AIS", status: "running", bot_run_id: "job-2" }),
      applySessionAisStatus: apply,
    } as unknown as EvolveRepository;
    await reconcileSessionAis(repo, {
      getJobStatusDetail: vi.fn().mockRejectedValue(new Error("temporary")),
      stopExecution: vi.fn(),
    }, 100);
    expect(apply).not.toHaveBeenCalled();
  });

  it("attributes an aborted pass to the session task whose stored configuration is unreadable", async () => {
    const poisoned = { id: 11, task_id: "SA-9", config_json: "{not-json" };
    const followUp = { id: 12, task_id: "SA-10", config_json: JSON.stringify({ stepId: "SA-10-AIS" }) };
    const repo = { listActiveSessionAisTasks: vi.fn().mockResolvedValueOnce([poisoned, followUp]).mockResolvedValueOnce([]),
      findStep: vi.fn(), applySessionAisStatus: vi.fn() } as unknown as EvolveRepository;
    const ais = { getJobStatusDetail: vi.fn(), stopExecution: vi.fn() };
    const failure = await reconcileSessionAis(repo, ais, 100).then(() => null, (error: Error & { taskId?: string; cause?: unknown }) => error);
    expect(failure).toBeInstanceOf(Error);
    expect(failure?.name).toBe("SessionAisTaskRecoveryError");
    expect(failure?.taskId).toBe("SA-9");
    expect(failure?.cause).toBeInstanceOf(SyntaxError);
    expect(repo.findStep).not.toHaveBeenCalled();
  });

  it("logs the recovery failure cause, then retries on the next tick, for a repository outage", async () => {
    vi.useFakeTimers();
    const log = captureRecoveryLog();
    const repo = { listActiveSessionAisTasks: vi.fn().mockRejectedValue(new Error("connection reset by peer")),
      findStep: vi.fn(), applySessionAisStatus: vi.fn() } as unknown as EvolveRepository;
    const stop = startSessionAisMonitor(repo, { getJobStatusDetail: vi.fn(), stopExecution: vi.fn() });
    try {
      await vi.advanceTimersByTimeAsync(30_000);
      expect(log.lines).toHaveLength(1);
      expect(log.lines[0]).toBe("[session-ais] recovery check failed; will retry cause=Error: connection reset by peer");

      await vi.advanceTimersByTimeAsync(30_000);
      expect(log.lines).toHaveLength(2);
      expect(log.lines[1]).toBe("[session-ais] recovery check failed; will retry cause=Error: connection reset by peer");
    } finally {
      log.restore();
      await stop();
    }
  });

  it("logs the failing session task identity alongside the original error identity", async () => {
    vi.useFakeTimers();
    const log = captureRecoveryLog();
    const task = { id: 13, task_id: "SA-4", config_json: JSON.stringify({
      stepId: "SA-4-AIS",
      aisBase: { snapshotId: 17, packageId: "clawevolve-ais-diagnose", deadlineAt: 10_000 },
    }) };
    const repo = { listActiveSessionAisTasks: vi.fn().mockResolvedValueOnce([task]).mockResolvedValueOnce([]),
      findStep: vi.fn().mockRejectedValue(new Error("store degraded")),
      applySessionAisStatus: vi.fn() } as unknown as EvolveRepository;
    const stop = startSessionAisMonitor(repo, { getJobStatusDetail: vi.fn(), stopExecution: vi.fn() });
    try {
      await vi.advanceTimersByTimeAsync(30_000);
      expect(log.lines).toHaveLength(1);
      expect(log.lines[0]).toBe("[session-ais] recovery check failed; will retry task=SA-4 cause=Error: store degraded");
    } finally {
      log.restore();
      await stop();
    }
  });

  it("attributes a non-Error rejection by stringifying it once", async () => {
    vi.useFakeTimers();
    const log = captureRecoveryLog();
    const repo = { listActiveSessionAisTasks: vi.fn().mockRejectedValue("collector unavailable"),
      findStep: vi.fn(), applySessionAisStatus: vi.fn() } as unknown as EvolveRepository;
    const stop = startSessionAisMonitor(repo, { getJobStatusDetail: vi.fn(), stopExecution: vi.fn() });
    try {
      await vi.advanceTimersByTimeAsync(30_000);
      expect(log.lines).toHaveLength(1);
      expect(log.lines[0]).toBe("[session-ais] recovery check failed; will retry cause=collector unavailable");
    } finally {
      log.restore();
      await stop();
    }
  });

  it("keeps the recovery log single-line when the underlying error message spans lines", async () => {
    vi.useFakeTimers();
    const log = captureRecoveryLog();
    const repo = { listActiveSessionAisTasks: vi.fn().mockRejectedValue(new Error("first line\nsecond line")),
      findStep: vi.fn(), applySessionAisStatus: vi.fn() } as unknown as EvolveRepository;
    const stop = startSessionAisMonitor(repo, { getJobStatusDetail: vi.fn(), stopExecution: vi.fn() });
    try {
      await vi.advanceTimersByTimeAsync(30_000);
      expect(log.lines).toHaveLength(1);
      expect(log.lines[0]).toBe("[session-ais] recovery check failed; will retry cause=Error: first line second line");
    } finally {
      log.restore();
      await stop();
    }
  });
});
