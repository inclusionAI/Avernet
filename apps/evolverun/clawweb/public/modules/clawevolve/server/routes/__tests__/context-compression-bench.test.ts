import express from "express";
import { once } from "node:events";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createContextCompressionBenchRouter } from "../context-compression-bench.js";
import type { ContextCompressionBenchRepository } from "../../repositories/context-compression-bench-repository.js";

let server: ReturnType<express.Application["listen"]> | undefined;

afterEach(async () => {
  if (server) await new Promise<void>((resolve) => server?.close(() => resolve()));
  server = undefined;
});

async function start(repository: Partial<ContextCompressionBenchRepository>, identity: { isAdmin?: boolean; isBenchAdmin?: boolean } = { isAdmin: true }) {
  const app = express();
  app.use((req, _res, next) => {
    req.isAdmin = identity.isAdmin ?? false;
    req.isBenchAdmin = identity.isBenchAdmin ?? false;
    next();
  });
  app.use("/api/bench", createContextCompressionBenchRouter(repository as ContextCompressionBenchRepository));
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("Expected a TCP server");
  return `http://127.0.0.1:${address.port}`;
}

describe("context compression benchmark routes", () => {
  it("reads dedicated benchmark tables for an authorized viewer", async () => {
    const listRuns = vi.fn(async () => ({ runs: [{ bench_run_id: "run-1" }], hasMore: false }));
    const base = await start({ listRuns });
    const response = await fetch(`${base}/api/bench/compression/runs?workflowId=wf-1&from=1700000000`);

    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ runs: [{ bench_run_id: "run-1" }], hasMore: false });
    expect(listRuns).toHaveBeenCalledWith(expect.objectContaining({ workflowId: "wf-1", startedFrom: 1_700_000_000_000 }));
  });

  it("keeps the benchmark surface admin-only", async () => {
    const base = await start({ listRuns: vi.fn() }, { isAdmin: false, isBenchAdmin: false });
    for (const suffix of ["", "/run-1", "/run-1/cases", "/run-1/metrics"]) {
      const response = await fetch(`${base}/api/bench/compression/runs${suffix}`);
      expect(response.status).toBe(403);
    }
  });

  it("supports a bench-only admin without a workflow selection and keeps details private", async () => {
    const getDetail = vi.fn<ContextCompressionBenchRepository["getDetail"]>().mockResolvedValue(null);
    const listRuns = vi.fn(async () => ({ runs: [], hasMore: false }));
    const base = await start({ getDetail, listRuns }, { isBenchAdmin: true });
    const response = await fetch(`${base}/api/bench/compression/runs?limit=20&offset=20`);
    expect(response.status).toBe(200);
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(listRuns).toHaveBeenCalledWith(expect.objectContaining({ workflowId: undefined, limit: 20, offset: 20 }));
    const missing = await fetch(`${base}/api/bench/compression/runs/missing-run`);
    expect(missing.status).toBe(404);
    expect(getDetail.mock.calls[0]?.[0]).toBe("missing-run");
  });

  it("returns unavailable instead of a generic 500 before the dedicated tables are deployed", async () => {
    const base = await start({ listRuns: vi.fn(async () => { throw new Error("no such table: cm_context_compression_bench_runs"); }) });
    const response = await fetch(`${base}/api/bench/compression/runs`);

    expect(response.status).toBe(503);
    expect(await response.json()).toMatchObject({ error: "Service Unavailable" });
  });
});
