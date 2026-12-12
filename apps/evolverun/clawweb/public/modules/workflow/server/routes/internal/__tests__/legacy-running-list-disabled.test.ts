// @vitest-environment node
import { once } from "node:events";
import type { Server } from "node:http";
import type { AddressInfo } from "node:net";
import express from "express";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { FlowControlAppConfig } from "@avernet/clawweb-shared/server/db";
import type { FlowRunRepository } from "../../../repositories/flow-run-repository.js";
import { createInternalRunsRouter } from "../runs.js";

vi.mock("../../internal-logger.js", () => ({ apiLog: vi.fn(), apiLogBody: vi.fn() }));

const stateJson = JSON.stringify({ flowId: "owned-run", status: "running", nodeStates: { approval: "waiting" } });
const runningRun = { flow_id: "owned-run", workflow_id: "workflow", status: "running", state_json: stateJson };
const waitingRun = { flow_id: "waiting-run", workflow_id: "workflow", status: "waiting" };
let repo: ReturnType<typeof makeRepository>;
let server: Server | undefined;

function makeRepository() {
  return {
    findRuns: vi.fn().mockResolvedValue([runningRun, waitingRun]),
    findFullByFlowId: vi.fn().mockResolvedValue(runningRun),
    findByFlowId: vi.fn().mockResolvedValue(runningRun),
    getStateJson: vi.fn().mockResolvedValue(stateJson),
  };
}

async function start(repository: typeof repo | null = repo, flowControlConfig?: FlowControlAppConfig) {
  const app = express();
  app.use(express.json());
  app.use("/api/internal/runs", createInternalRunsRouter(repository as unknown as FlowRunRepository | null, null, flowControlConfig));
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  return `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/internal/runs`;
}

function expectNoRepositoryCalls() {
  for (const method of Object.values(repo)) expect(method).not.toHaveBeenCalled();
}

beforeEach(() => { repo = makeRepository(); });
afterEach(async () => {
  if (server?.listening) {
    await new Promise<void>((resolve, reject) => server!.close(error => error ? reject(error) : resolve()));
  }
  server = undefined;
});

const runningQueries = [
  ["status=running", 50, 0],
  ["status=running&workflowId=workflow", 50, 0],
  ["status=running&identityKey=claimed-identity", 50, 0],
  ["status=running&botId=claimed-bot", 50, 0],
  ["status=running&workflowId=workflow&identityKey=claimed-identity&botId=claimed-bot&limit=1&offset=9", 1, 9],
  ["limit=200&offset=10&status=running", 200, 10],
  ["status=running&limit=999&offset=2", 200, 2],
  ["status=running&limit=0&offset=invalid", 50, 0],
  ["status=Running", 50, 0],
  ["status=%20RUNNING%20", 50, 0],
] as const;

const claimedHeaders = {
  "x-bot-id": "claimed-bot",
  "x-origin-bot-id": "claimed-bot:claimed-owner",
  "x-client-version": "999.0.0",
};

describe("legacy internal running-list retirement", () => {
  it.each(runningQueries)("returns an empty envelope without repository access for %s", async (query, limit, offset) => {
    const base = await start();
    const response = await fetch(`${base}?${query}`);
    expect(response.status).toBe(200);
    expect(response.headers.get("content-type")).toContain("application/json");
    expect(await response.json()).toEqual({ success: true, data: [], total: 0, limit, offset });
    expectNoRepositoryCalls();
  });

  it.each(runningQueries)("does not let claimed Bot/version headers bypass %s", async (query, limit, offset) => {
    const base = await start();
    const response = await fetch(`${base}?${query}`, { headers: claimedHeaders });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: [], total: 0, limit, offset });
    expectNoRepositoryCalls();
  });

  it.each(runningQueries)("returns the same empty envelope without a configured database for %s", async (query, limit, offset) => {
    const base = await start(null);
    const response = await fetch(`${base}?${query}`, { headers: claimedHeaders });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: [], total: 0, limit, offset });
    expectNoRepositoryCalls();
  });

  it("keeps by-ID detail available with its actual running state", async () => {
    const base = await start();
    const response = await fetch(`${base}/owned-run?status=running`, { headers: claimedHeaders });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: runningRun });
    expect(repo.findFullByFlowId).toHaveBeenCalledExactlyOnceWith("owned-run");
    expect(repo.findRuns).not.toHaveBeenCalled();
  });

  it("keeps by-ID state available with the exact mirrored JSON", async () => {
    const base = await start();
    const response = await fetch(`${base}/owned-run/state?status=running`, { headers: claimedHeaders });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: { state_json: stateJson } });
    expect(repo.findByFlowId).toHaveBeenCalledExactlyOnceWith("owned-run");
    expect(repo.getStateJson).toHaveBeenCalledExactlyOnceWith("owned-run");
    expect(repo.findRuns).not.toHaveBeenCalled();
  });

  it.each(["waiting", "blocked", "succeeded", "failed", "cancelled"])("preserves the %s list query", async status => {
    const rows = [{ flow_id: `${status}-run`, status }];
    repo.findRuns.mockResolvedValue(rows);
    const base = await start();
    const response = await fetch(`${base}?status=${status}&workflowId=workflow&limit=7&offset=2`);
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: rows, total: 1, limit: 7, offset: 2 });
    expect(repo.findRuns).toHaveBeenCalledExactlyOnceWith({ status, workflowId: "workflow", limit: 7, offset: 2 });
  });

  it.each(["", "workflowId=workflow&limit=1&offset=3"])("preserves status-absent listing, including running records (%s)", async query => {
    const base = await start();
    const response = await fetch(`${base}?${query}`);
    const limit = query ? 1 : 50;
    const offset = query ? 3 : 0;
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: [runningRun, waitingRun], total: 2, limit, offset });
    expect(repo.findRuns).toHaveBeenCalledExactlyOnceWith({ status: undefined, workflowId: query ? "workflow" : undefined, limit, offset });
  });

  it.each(["status=", "status=running%2Cwaiting", "status=running&status=waiting"])("does not reinterpret empty or mixed-status query shapes (%s)", async query => {
    const base = await start();
    const response = await fetch(`${base}?${query}`);
    const status = query === "status=" ? "" : query.includes("%2C") ? "running,waiting" : ["running", "waiting"];
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: [runningRun, waitingRun], total: 2, limit: 50, offset: 0 });
    expect(repo.findRuns).toHaveBeenCalledExactlyOnceWith({ status, workflowId: undefined, limit: 50, offset: 0 });
  });

  it.each(["", "status=waiting", "status=blocked", "status=failed"])("preserves database-unavailable errors for non-retired list queries (%s)", async query => {
    const base = await start(null);
    const response = await fetch(`${base}?${query}`);
    expect(response.status).toBe(503);
    expect(await response.json()).toEqual({ success: false, error: "Service Unavailable", message: "Database not configured" });
  });

  it.each(["status=running", "status=blocked", "status=waiting&limit=6"])("keeps empty shortcuts ahead of missing-database errors with flow control disabled (%s)", async query => {
    const base = await start(null, { enabled: false } as FlowControlAppConfig);
    const response = await fetch(`${base}?${query}`);
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: [], total: 0, limit: query.includes("limit=6") ? 6 : 50, offset: 0 });
    expectNoRepositoryCalls();
  });

  it.each([1, 5])("preserves approval waiting queries at limit %i when flow control is disabled", async limit => {
    repo.findRuns.mockResolvedValue([waitingRun]);
    const base = await start(repo, { enabled: false } as FlowControlAppConfig);
    const response = await fetch(`${base}?status=waiting&limit=${limit}`);
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: [waitingRun], total: 1, limit, offset: 0 });
    expect(repo.findRuns).toHaveBeenCalledExactlyOnceWith({ status: "waiting", workflowId: undefined, limit, offset: 0 });
  });
});
