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
    const response = await fetch(`${base}/api/bench/compression/runs`);

    expect(response.status).toBe(403);
  });

  it("returns unavailable instead of a generic 500 before the dedicated tables are deployed", async () => {
    const base = await start({ listRuns: vi.fn(async () => { throw new Error("no such table: cm_context_compression_bench_runs"); }) });
    const response = await fetch(`${base}/api/bench/compression/runs`);

    expect(response.status).toBe(503);
    expect(await response.json()).toMatchObject({ error: "Service Unavailable" });
  });
});
