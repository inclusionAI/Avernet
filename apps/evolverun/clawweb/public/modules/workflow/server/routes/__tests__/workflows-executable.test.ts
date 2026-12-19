// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import express from "express";
import type { Server } from "node:http";
import { once } from "node:events";
import { ExecutableWorkflowError } from "../../contracts/executable-workflows.js";
import { createExecutableWorkflowsRouter } from "../workflows-executable.js";
import type { ExecutableWorkflowPrincipal, ExecutableWorkflowService } from "../../contracts/executable-workflows.js";

let server: Server | undefined;
afterEach(async () => {
  if (server) {
    server.closeAllConnections();
    await new Promise<void>(resolve => server.close(() => resolve()));
    server = undefined;
  }
  vi.restoreAllMocks();
});

const serviceResult = {
  data: [{ workflowId: "flow", title: "Flow", packId: null, command: "flow", updatedAt: 1000 }],
  pagination: { page: 1, pageSize: 50, total: 1, totalPages: 1 },
};

const expectedSuccess = {
  schemaVersion: "chat-executable-workflows/v1",
  ...serviceResult,
};

async function start(options: {
  service?: ExecutableWorkflowService | null;
  principal?: ExecutableWorkflowPrincipal | null;
  resolvePrincipal?: (request: express.Request) => Promise<ExecutableWorkflowPrincipal | null>;
  collapsed?: boolean;
} = {}) {
  const principal: ExecutableWorkflowPrincipal | null = options.principal === undefined
    ? { kind: "user", userId: "Verified:User" }
    : options.principal;
  const service: ExecutableWorkflowService | null =
    options.service === undefined ? { list: vi.fn(async () => serviceResult) } : options.service;
  const resolvePrincipal = vi.fn(options.resolvePrincipal ?? (async () => principal));
  const app = express();
  if (options.collapsed) app.set("query parser", Object.fromEntries);
  // Create the app as a real host does: the literal route is before the detail route.
  app.use("/api/workflows", createExecutableWorkflowsRouter({ service, resolvePrincipal }));
  app.get("/api/workflows/:workflowId", (_request, response) =>
    response.status(418).json({ generic: true }));
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address() as { port: number };
  return {
    resolvePrincipal,
    serviceList: service?.list,
    get: (path = "/api/workflows/executable?botRef=Bot%3AOwner", headers: Record<string, string> = {}) =>
      fetch(`http://127.0.0.1:${address.port}${path}`, { headers }),
  };
}

async function expectStatus(response: Response, status: number) {
  expect(response.status).toBe(status);
  expect(response.headers.get("cache-control")).toBe("private, no-store");
  return response.json();
}

describe("GET /api/workflows/executable", () => {
  it("uses the literal route before /:workflowId and returns the safe v1 projection", async () => {
    const f = await start();
    const response = await f.get();
    expect(await expectStatus(response, 200)).toEqual(expectedSuccess);
    expect(response.headers.get("content-type")).toContain("application/json");
  });

  it("does not leak executable no-store caching to the generic workflow route", async () => {
    const f = await start();
    const response = await f.get("/api/workflows/other");
    expect(response.status).toBe(418);
    expect(response.headers.get("cache-control")).toBeNull();
    expect(await response.json()).toEqual({ generic: true });
  });

  it("uses only the host principal despite forged identity request inputs", async () => {
    const f = await start({ resolvePrincipal: undefined });
    const response = await f.get("/api/workflows/executable?botRef=Bot%3AOwner", { Cookie: "staff_id=forged", "X-User-Id": "forged" });
    expect(await expectStatus(response, 200)).toEqual(expectedSuccess);
    expect(f.resolvePrincipal).toHaveBeenCalledTimes(1);
    expect(f.resolvePrincipal.mock.calls[0]).toHaveLength(1);
  });

  it("passes only the configuration purpose, target and filters alongside the verified principal", async () => {
    const f = await start();
    const response = await f.get(
      "/api/workflows/executable?botRef=Bot%3AOwner&purpose=configuration&page=2&pageSize=5&q=Flow",
      { "X-User-Id": "admin", "X-Env": "prod" },
    );
    expect(await expectStatus(response, 200)).toEqual(expectedSuccess);
    expect(f.serviceList).toHaveBeenCalledWith({
      principal: { kind: "user", userId: "Verified:User" },
      target: { botId: "Bot", ownerId: "Owner" },
      purpose: "configuration",
      page: 2,
      pageSize: 5,
      q: "Flow",
    });
  });

  it.each([
    "",
    "?botRef=Only-Owner",
    "?botRef=%3ABot%3AOwner",
    "?botRef=Bot%3A%3AOwner",
    "?botRef=Bot%3AOwner%3AExtra",
    "?botRef=Bot%20%3AOwner",
    "?botRef=Bot%3AOwner%20",
    "?botRef=*%3AOwner",
    "?botRef=Bot%3A*",
    `?botRef=${encodeURIComponent("x".repeat(256))}%3A${encodeURIComponent("owner")}`,
    "?botRef=Bot%3AOwner&page=0",
    "?botRef=Bot%3AOwner&page=10001",
    "?botRef=Bot%3AOwner&page=1.5",
    "?botRef=Bot%3AOwner&page=%2B1",
    "?botRef=Bot%3AOwner&pageSize=0",
    "?botRef=Bot%3AOwner&pageSize=101",
    "?botRef=Bot%3AOwner&pageSize=abc",
    "?botRef=Bot%3AOwner&botRef=Other%3AOwner",
    "?botRef=Bot%3AOwner&page=1&page=2",
    "?botRef=Bot%3AOwner&pageSize=1&pageSize=2",
    "?botRef=Bot%3AOwner&q=a&q=b",
    "?botRef=Bot%3AOwner&purpose=",
    "?botRef=Bot%3AOwner&purpose=chat",
    "?botRef=Bot%3AOwner&purpose=Configuration",
    "?botRef=Bot%3AOwner&purpose=configuration%20",
    "?botRef=Bot%3AOwner&purpose=configuration&purpose=configuration",
    "?botRef=Bot%3AOwner&purpose=configuration&%70urpose=admin",
    "?botRef=Bot%3AOwner&purpose=configuration&env=prod",
    "?botRef=Bot%3AOwner&userId=forged",
    "?botRef=Bot%3AOwner&user_id=forged",
    "?botRef=Bot%3AOwner&botOwnerId=forged",
    "?botRef=Bot%3AOwner&env=prod",
    "?botRef=Bot%3AOwner&tenant=myjf",
    "?botRef=Bot%3AOwner&unknown=x",
    `?botRef=Bot%3AOwner&q=${"x".repeat(201)}`,
  ])("rejects malformed or unknown raw query %j", async query => {
    const f = await start();
    const response = await f.get(`/api/workflows/executable${query}`);
    expect(await expectStatus(response, 400)).toEqual({
      error: "Bad Request",
      code: "INVALID_ARGUMENT",
      message: "Invalid executable workflow parameters",
    });
    expect(f.serviceList).not.toHaveBeenCalled();
  });

  it("accepts maximum page values and counts Unicode search by code point instead of UTF-16 units", async () => {
    const service = { list: vi.fn(async () => serviceResult) };
    const f = await start({ service });
    const q = "😀".repeat(100);
    const response = await f.get(`/api/workflows/executable?botRef=Bot%3AOwner&page=10000&pageSize=100&q=${encodeURIComponent(q)}`);
    expect(await expectStatus(response, 200)).toEqual(expectedSuccess);
    expect(service.list).toHaveBeenCalledWith({
      principal: { kind: "user", userId: "Verified:User" },
      target: { botId: "Bot", ownerId: "Owner" },
      page: 10000,
      pageSize: 100,
      q,
    });
  });

  it("omits blank q and applies defaults while preserving exact identity values", async () => {
    const service = { list: vi.fn(async () => serviceResult) };
    const f = await start({ service });
    await expectStatus(await f.get("/api/workflows/executable?botRef=bot%3Aowner&q=%20", {
      "X-Workflow-Purpose": "configuration", "X-Env": "pre",
    }), 200);
    expect(service.list).toHaveBeenCalledWith({
      principal: { kind: "user", userId: "Verified:User" },
      target: { botId: "bot", ownerId: "owner" },
      page: 1,
      pageSize: 50,
    });
  });

  it.each([null, { kind: "application" }])("rejects principal %j without resource queries", async principal => {
    const service = { list: vi.fn(async () => serviceResult) };
    const f = await start({
      service,
      principal,
      resolvePrincipal: async () => principal as ExecutableWorkflowPrincipal | null,
    });
    const response = await f.get("/api/workflows/executable?botRef=Bot%3AOwner&unknown=forged");
    const body = await expectStatus(response, principal ? 403 : 401);
    expect(body.code).toBe(principal ? "USER_PRINCIPAL_REQUIRED" : "AUTHENTICATION_REQUIRED");
    expect(service.list).not.toHaveBeenCalled();
  });

  it("returns 503 when a dependency provider throws", async () => {
    const f = await start({ resolvePrincipal: async () => { throw new Error("auth provider failed"); } });
    expect(await expectStatus(await f.get(), 503)).toEqual({
      error: "Service Unavailable",
      code: "EXECUTABLE_WORKFLOWS_UNAVAILABLE",
      message: "Executable workflows are unavailable",
    });
  });

  it.each([
    ["BOT_ACCESS_DENIED", 403],
    ["USER_PRINCIPAL_REQUIRED", 403],
    ["EXECUTABLE_WORKFLOWS_UNAVAILABLE", 503],
  ])("maps typed service error %s to %i", async (code, status) => {
    const f = await start({
      service: { list: async () => { throw new ExecutableWorkflowError(code as never); } },
    });
    const body = await expectStatus(await f.get(), status);
    expect(body).toMatchObject({ code, error: status === 403 ? "Forbidden" : "Service Unavailable" });
  });

  it("returns a sanitized generic internal error", async () => {
    const f = await start({ service: { list: async () => { throw new Error("SELECT secret"); } } });
    expect(await expectStatus(await f.get(), 500)).toEqual({
      error: "Internal Server Error",
      code: "INTERNAL_ERROR",
      message: "An internal error occurred",
    });
  });

  it("fails closed with 503 when public Host capabilities are not wired", async () => {
    const f = await start({ service: null, principal: null, resolvePrincipal: null });
    expect(await expectStatus(await f.get(), 503)).toEqual({
      error: "Service Unavailable",
      code: "EXECUTABLE_WORKFLOWS_UNAVAILABLE",
      message: "Executable workflows are unavailable",
    });
    expect(f.resolvePrincipal).not.toHaveBeenCalled();
  });
});

beforeEach(() => {
  vi.spyOn(console, "warn").mockImplementation(() => {});
});
