// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import express, { type Request } from "express";
import { once } from "node:events";
import { createHash } from "node:crypto";
import { request as httpRequest } from "node:http";
import Database from "better-sqlite3";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import { SpaceWorkflowError, type SpaceWorkflowItem, type SpaceWorkflowListResult, type SpaceWorkflowService } from "../../contracts/space-workflows.js";
import { SpaceWorkflowRepository } from "../../repositories/space-workflow-repository.js";
import { createSpaceWorkflowService } from "../../services/space-workflow-service.js";
import { createSpaceAccessibleWorkflowsRouter } from "../workflows-space-accessible.js";

const cleanups: Array<() => Promise<void>> = [];
afterEach(async () => { for (const cleanup of cleanups.splice(0)) await cleanup(); });
const hash = (matching: SpaceWorkflowItem[], spaceId = "97", search = "") =>
  createHash("sha256").update(JSON.stringify(["Verified:Actor", spaceId, search, matching])).digest("hex");
const empty: SpaceWorkflowListResult = { items: [], total: 0, page: 1, pageSize: 100, revision: hash([]) };
const conflict = { error: "Conflict", code: "COLLECTION_CHANGED", message: "Workflow collection changed" };
async function start(options: { service?: SpaceWorkflowService | null; principal?: { actorId: string } | null;
  resolvePrincipal?: (req: Request) => Promise<{ actorId: string } | null>; collapsed?: boolean } = {}) {
  const list = vi.fn(async () => empty);
  const service = options.service === undefined ? { list } : options.service;
  const principal = options.principal === undefined ? { actorId: "Verified:Actor" } : options.principal;
  const resolvePrincipal = vi.fn(options.resolvePrincipal ?? (async () => principal));
  const app = express();
  // Deliberately destroys duplicate evidence and changes types; route must ignore this result.
  if (options.collapsed) app.set("query parser", (raw: string) => Object.fromEntries(new URLSearchParams(raw)));
  app.use("/api/workflows/space-accessible", createSpaceAccessibleWorkflowsRouter({ service, resolvePrincipal }));
  app.get("/api/workflows/:workflowId", (_req, res) => res.status(418).json({ generic: true }));
  const server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("server did not bind");
  cleanups.push(async () => { server.closeAllConnections(); await new Promise<void>(resolve => server.close(() => resolve())); });
  const get = (query = "?spaceId=97", headers: Record<string, string> = {}) =>
    fetch(`http://127.0.0.1:${address.port}/api/workflows/space-accessible${query}`, { headers });
  // Unlike fetch, node:http preserves literal fragments in the HTTP request target.
  const rawGet = (query: string) => new Promise<Response>((resolve, reject) => {
    const req = httpRequest({ hostname: "127.0.0.1", port: address.port, agent: false,
      path: `/api/workflows/space-accessible${query}` }, response => {
      let body = "";
      response.setEncoding("utf8");
      response.on("data", chunk => { body += chunk; });
      response.on("error", reject);
      response.on("end", () => resolve(new Response(body, { status: response.statusCode!,
        headers: { "cache-control": response.headers["cache-control"] ?? "" } })));
    });
    req.on("error", reject);
    req.end();
  });
  return { get, rawGet, list, resolvePrincipal };
}

async function expectStatus(response: Response, status: number) {
  expect(response.status).toBe(status);
  expect(response.headers.get("cache-control")).toBe("no-store");
  return response.json();
}

function liveSqlite(count = 101) {
  const raw = new Database(":memory:");
  cleanups.push(async () => { raw.close(); });
  raw.exec(`CREATE TABLE workflow_specs (
    workflow_id TEXT PRIMARY KEY, title TEXT, pack_id TEXT, owner_id TEXT, gmt_modified
  ); CREATE TABLE bot_workflow_permissions (
    workflow_id TEXT, bot_id TEXT, bot_owner_id TEXT, can_view INTEGER, can_edit INTEGER
  )`);
  const expectedItem = (index: number): SpaceWorkflowItem => ({ workflowId: `wf${index}`, title: `Workflow ${index}`,
    packId: null, updatedAt: 1796601600000 - index, ownerId: null });
  const add = (index: number) => {
    const row = expectedItem(index);
    raw.prepare("INSERT INTO workflow_specs VALUES (?,?,?,?,?)")
      .run(row.workflowId, row.title, row.packId, row.ownerId, row.updatedAt);
    raw.prepare("INSERT INTO bot_workflow_permissions VALUES (?,?,?,?,?)").run(row.workflowId, "Bot:Exact", "Owner:Exact", 1, 0);
  };
  for (let i = 1; i <= count; i++) add(i);
  const space = { id: "97", name: "Team", type: "TEAM" as const, role: "MEMBER" as const };
  const spaces = { listAccessibleSpaces: vi.fn(async () => [space]) };
  const bots = { listAccessibleBots: vi.fn(async () => [{ ownerId: "Owner:Exact", botId: "Bot:Exact" }]) };
  const db = new SqliteDatabase(raw);
  const queries = vi.spyOn(db, "query");
  const service = createSpaceWorkflowService({ spaces, bots, reader: new SpaceWorkflowRepository(db) });
  return { raw, add, expectedItem, spaces, bots, queries, service };
}

describe("space accessible workflow HTTP adapter", () => {
  it("uses only the verified principal and preserves exact string IDs, page values, and untrimmed search", async () => {
    const f = await start();
    expect(await expectStatus(await f.get("?spaceId=009007199254740993&page=2&pageSize=7&search=%20INVOICE%25_%20", {
      Cookie: "staff_id=forged; user_id=forged", Authorization: "Bearer forged", "X-User-Id": "forged", "X-Is-Admin": "true",
    }), 200)).toEqual(empty);
    expect(f.list).toHaveBeenCalledExactlyOnceWith({ identity: { userId: "Verified:Actor" },
      spaceId: "009007199254740993", page: 2, pageSize: 7, search: " INVOICE%_ " });
    expect(f.resolvePrincipal).toHaveBeenCalledTimes(1);
    await expectStatus(await f.get(), 200);
    expect(f.list).toHaveBeenLastCalledWith({ identity: { userId: "Verified:Actor" }, spaceId: "97", page: 1, pageSize: 100 });
  });

  it.each(["x".repeat(255), "😀".repeat(127) + "x"])("accepts an exact 255-UTF16-unit space ID", async spaceId => {
    expect(spaceId.length).toBe(255);
    const f = await start();
    await expectStatus(await f.get(`?spaceId=${encodeURIComponent(spaceId)}`), 200);
    expect(f.list).toHaveBeenCalledExactlyOnceWith({ identity: { userId: "Verified:Actor" }, spaceId, page: 1, pageSize: 100 });
  });

  it.each(["x".repeat(256), "😀".repeat(128), " 0097", "0097 ", "\t0097", "0097\n", "\u00a00097", "0097\u3000"])
    ("rejects overlong and padded decoded space IDs before the service: %j", async spaceId => {
      const f = await start();
      await expectStatus(await f.get(`?spaceId=${encodeURIComponent(spaceId)}`), 400);
      expect(f.list).not.toHaveBeenCalled();
    });

  it("rejects every ASCII and C1 control even in the middle of an otherwise nonempty space ID", async () => {
    const f = await start();
    const controls = [...Array.from({ length: 32 }, (_, i) => i), ...Array.from({ length: 33 }, (_, i) => 127 + i)];
    for (const code of controls) {
      const response = await f.get(`?spaceId=${encodeURIComponent(`00${String.fromCharCode(code)}97`)}`);
      expect(response.status, `U+${code.toString(16)}`).toBe(400);
      expect(response.headers.get("cache-control")).toBe("no-store");
    }
    expect(f.list).not.toHaveBeenCalled();
  });

  it.each(["?spaceId=0097#suffix", "?spaceId=0097#ignored&userId=forged", "?spaceId=0097#ignored&spaceId=forged",
    `?spaceId=0097&revision=${"a".repeat(64)}#ignored&revision=${"b".repeat(64)}`])
    ("rejects literal fragments via node:http without URL/fetch stripping: %s", async target => {
      const f = await start({ collapsed: true });
      expect(await expectStatus(await f.rawGet(target), 400))
        .toEqual({ error: "Bad Request", code: "INVALID_PARAMS", message: "Invalid workflow list parameters" });
      expect(f.list).not.toHaveBeenCalled();
    });

  it("keeps an encoded fragment marker as part of the exact live member space ID", async () => {
    const space = { id: "00#97", name: "Team", type: "TEAM" as const, role: "MEMBER" as const };
    const spaces = { listAccessibleSpaces: vi.fn(async () => [space]) };
    const bots = { listAccessibleBots: vi.fn(async () => []) };
    const reader = { listForBots: vi.fn(async () => []) };
    const f = await start({ service: createSpaceWorkflowService({ spaces, bots, reader }) });
    expect(await expectStatus(await f.rawGet("?spaceId=00%2397"), 200))
      .toEqual({ ...empty, revision: hash([], space.id) });
    expect(bots.listAccessibleBots).toHaveBeenCalledExactlyOnceWith({ identity: { userId: "Verified:Actor" }, space });
    await expectStatus(await f.rawGet("?spaceId=0097"), 403);
  });

  it("passes a valid lowercase revision unchanged only when provided, including page one", async () => {
    const f = await start({ collapsed: true });
    const revision = "0123456789abcdef".repeat(4);
    await expectStatus(await f.get(`?spaceId=0097&revision=${revision}`), 200);
    expect(f.list).toHaveBeenLastCalledWith({ identity: { userId: "Verified:Actor" }, spaceId: "0097", page: 1, pageSize: 100, revision });
    await expectStatus(await f.get("?spaceId=0097"), 200);
    expect(f.list).toHaveBeenLastCalledWith({ identity: { userId: "Verified:Actor" }, spaceId: "0097", page: 1, pageSize: 100 });
  });

  it.each(["", "A".repeat(64), "a".repeat(63), "a".repeat(65), "g".repeat(64), "a".repeat(63) + "-",
    "%20" + "a".repeat(64), "a".repeat(64) + "%0A", `${"a".repeat(64)}&revision=${"a".repeat(64)}`,
    `${"a".repeat(64)}&%72evision=${"b".repeat(64)}`, `${"a".repeat(64)}&revision[]=${"b".repeat(64)}`])
    ("rejects invalid or duplicate revisions from raw query: %s", async revision => {
      const f = await start({ collapsed: true });
      await expectStatus(await f.get(`?spaceId=97&revision=${revision}`), 400);
      expect(f.list).not.toHaveBeenCalled();
    });

  it.each(["revision[]", "revision[0]", "revision[value]", "revision%5B%5D", "revision%5Bvalue%5D"])
    ("rejects revision array/object key %s", async key => {
      const f = await start({ collapsed: true });
      await expectStatus(await f.get(`?spaceId=97&${key}=${"a".repeat(64)}`), 400);
      expect(f.list).not.toHaveBeenCalled();
    });

  it("maps collection errors to a fixed sanitized 409 without returning partial data or original details", async () => {
    const error = new SpaceWorkflowError("COLLECTION_CHANGED");
    error.message = "SELECT secret FROM private credentials";
    const f = await start({ service: { list: async () => { throw error; } } });
    expect(await expectStatus(await f.get(), 409)).toEqual(conflict);
  });

  it("rejects same-total 101-workflow grant drift between pages using the real service and SQLite", async () => {
    const db = liveSqlite();
    const f = await start({ service: db.service });
    const first = await expectStatus(await f.get(), 200);
    const all = Array.from({ length: 101 }, (_, i) => db.expectedItem(i + 1));
    expect(first).toEqual({ items: all.slice(0, 100), total: 101, page: 1, pageSize: 100, revision: hash(all) });
    expect(await expectStatus(await f.get(`?spaceId=97&page=2&revision=${first.revision}`), 200))
      .toEqual({ items: [all[100]], total: 101, page: 2, pageSize: 100, revision: first.revision });
    db.raw.prepare("DELETE FROM bot_workflow_permissions WHERE workflow_id = ?").run("wf1");
    db.add(102);
    const rejected = await expectStatus(await f.get(`?spaceId=97&page=2&revision=${first.revision}`), 409);
    expect(rejected).toEqual(conflict);
    expect(rejected).not.toHaveProperty("items");
    expect(rejected).not.toHaveProperty("total");
    const fresh = await expectStatus(await f.get(), 200);
    const current = Array.from({ length: 101 }, (_, i) => db.expectedItem(i + 2));
    expect(fresh).toEqual({ items: current.slice(0, 100), total: 101, page: 1, pageSize: 100, revision: hash(current) });
    expect(fresh.revision).not.toBe(first.revision);
    expect(await expectStatus(await f.get(`?spaceId=97&page=2&revision=${fresh.revision}`), 200))
      .toEqual({ items: [db.expectedItem(102)], total: 101, page: 2, pageSize: 100, revision: fresh.revision });
    expect(db.spaces.listAccessibleSpaces).toHaveBeenCalledTimes(5);
    expect(db.bots.listAccessibleBots).toHaveBeenCalledTimes(5);
    expect(db.queries).toHaveBeenCalledTimes(5);
    db.spaces.listAccessibleSpaces.mockResolvedValue([]);
    await expectStatus(await f.get(`?spaceId=97&page=2&revision=${fresh.revision}`), 403);
    expect(db.queries).toHaveBeenCalledTimes(5);
  });

  it.each(["rename", "update", "sort-order"])("rejects a stale whole-collection revision on a later-page %s", async change => {
    const db = liveSqlite();
    const f = await start({ service: db.service });
    const first = await expectStatus(await f.get(), 200);
    if (change === "rename") db.raw.prepare("UPDATE workflow_specs SET title = ? WHERE workflow_id = ?").run("Renamed", "wf101");
    if (change === "update") db.raw.prepare("UPDATE workflow_specs SET gmt_modified = gmt_modified - 1 WHERE workflow_id = ?").run("wf101");
    if (change === "sort-order") db.raw.prepare("UPDATE workflow_specs SET gmt_modified = ? WHERE workflow_id = ?").run(1796601700000, "wf101");
    expect(await expectStatus(await f.get(`?spaceId=97&page=2&revision=${first.revision}`), 409)).toEqual(conflict);
    const fresh = await expectStatus(await f.get(), 200);
    expect(fresh.total).toBe(101);
    expect(fresh.revision).not.toBe(first.revision);
    if (change === "sort-order") expect(fresh.items[0].workflowId).toBe("wf101");
  });

  it("ignores unauthorized and search-excluded database changes when validating a matching-only revision", async () => {
    const db = liveSqlite(2);
    db.raw.prepare("UPDATE workflow_specs SET title = ? WHERE workflow_id = ?").run("Invoice", "wf1");
    const f = await start({ service: db.service });
    const first = await expectStatus(await f.get("?spaceId=97&search=invoice"), 200);
    expect(first.total).toBe(1);
    expect(first.revision).toBe(hash([{ ...db.expectedItem(1), title: "Invoice" }], "97", "invoice"));
    db.raw.prepare("UPDATE workflow_specs SET title = ?, gmt_modified = ? WHERE workflow_id = ?").run("Still excluded", 1796601700000, "wf2");
    db.add(3);
    db.raw.prepare("UPDATE workflow_specs SET title = ? WHERE workflow_id = ?").run("Invoice secret", "wf3");
    db.raw.prepare("UPDATE bot_workflow_permissions SET bot_owner_id = ? WHERE workflow_id = ?").run("Other:Owner", "wf3");
    expect(await expectStatus(await f.get(`?spaceId=97&search=invoice&revision=${first.revision}`), 200)).toEqual(first);
    expect(db.queries).toHaveBeenCalledTimes(2);
  });

  it.each([null, { actorId: "" }, { actorId: "   " }])("returns 401 without verified identity, not cookie/header/admin fallbacks: %s", async principal => {
    const f = await start({ principal });
    await expectStatus(await f.get("?spaceId=97", { Cookie: "staff_id=someone", Authorization: "Bearer not-verified", "X-User-Id": "admin" }), 401);
    expect(f.list).not.toHaveBeenCalled();
  });

  it.each([
    "", "?page=1", "?spaceId=", "?spaceId=%20%09", "?spaceId=97&page=0", "?spaceId=97&page=-1",
    "?spaceId=97&page=1.5", "?spaceId=97&page=1e2", "?spaceId=97&page=%2B1", "?spaceId=97&page=9007199254740992",
    "?spaceId=97&pageSize=0", "?spaceId=97&pageSize=101", "?spaceId=97&pageSize=", "?spaceId=97&pageSize=Infinity",
    "?spaceId=97&spaceId=97", "?spaceId=97&page=1&page=2", "?spaceId=97&pageSize=2&pageSize=3",
    "?spaceId=97&search=x&search=y", "?spaceId=97&%73paceId=97", "?spaceId[]=97", "?spaceId[x]=97",
    "?spaceId=97&page[]=1", "?spaceId=97&pageSize[x]=1", "?spaceId=97&search[]=foo",
    "?spaceId=97&userId=admin", "?spaceId=97&user_id=admin", "?spaceId=97&botOwnerId=owner",
    "?spaceId=97&botId=bot", "?spaceId=97&botIds=bot", "?spaceId=97&isAdmin=true", "?spaceId=97&unknown=1",
    `?spaceId=97&search=${"x".repeat(121)}`,
  ])("rejects malformed/identity/unknown/repeated parameters from raw query: %s", async query => {
    const f = await start({ collapsed: true });
    await expectStatus(await f.get(query), 400);
    expect(f.list).not.toHaveBeenCalled();
  });

  it("allows maximum safe page, pageSize 100, empty search, and 120 literal search characters", async () => {
    const f = await start({ collapsed: true });
    await expectStatus(await f.get(`?spaceId=00097&page=${Number.MAX_SAFE_INTEGER}&pageSize=100&search=${"x".repeat(120)}`), 200);
    expect(f.list).toHaveBeenLastCalledWith({ identity: { userId: "Verified:Actor" }, spaceId: "00097", page: Number.MAX_SAFE_INTEGER, pageSize: 100, search: "x".repeat(120) });
    await expectStatus(await f.get("?spaceId=97&search="), 200);
    expect(f.list).toHaveBeenLastCalledWith({ identity: { userId: "Verified:Actor" }, spaceId: "97", page: 1, pageSize: 100, search: "" });
  });

  it("maps the domain membership decision to 403 without exposing error data", async () => {
    const f = await start({ service: { list: async () => { throw new SpaceWorkflowError("SPACE_FORBIDDEN"); } } });
    const body = await expectStatus(await f.get(), 403);
    expect(body.code).toBe("SPACE_FORBIDDEN");
  });

  it.each(["missing", "service", "identity"])("returns sanitized 503 and no-store for %s dependency failure", async source => {
    const sensitive = "SELECT secret FROM ac_space; private credentials";
    const f = await start(source === "missing" ? { service: null } : source === "service"
      ? { service: { list: async () => { throw new Error(sensitive); } } }
      : { resolvePrincipal: async () => { throw new Error(sensitive); } });
    const body = await expectStatus(await f.get(), 503);
    expect(body.code).toBe("DEPENDENCY_UNAVAILABLE");
    expect(JSON.stringify(body)).not.toMatch(/SELECT|secret|ac_space|private|credentials/);
  });

  it.each(["SPACE_FORBIDDEN", "COLLECTION_CHANGED"] as const)("treats principal provider %s as dependency failure, not a domain decision", async code => {
    const f = await start({ resolvePrincipal: async () => { throw new SpaceWorkflowError(code); } });
    const body = await expectStatus(await f.get(), 503);
    expect(body.code).toBe("DEPENDENCY_UNAVAILABLE");
    expect(f.list).not.toHaveBeenCalled();
  });

  it.each(["spaces", "bots", "reader"] as const)("maps real-service %s dependency errors to 503 without exposing provider details", async source => {
    const space = { id: "97", name: "Team", type: "TEAM" as const, role: "MEMBER" as const };
    const spaces = { listAccessibleSpaces: vi.fn(async () => [space]) };
    const bots = { listAccessibleBots: vi.fn(async () => [{ ownerId: "owner", botId: "bot" }]) };
    const reader = { listForBots: vi.fn(async () => []) };
    const failure = Object.assign(new Error("SELECT secrets FROM enterprise_credentials"), { code: "SPACE_FORBIDDEN" });
    if (source === "spaces") spaces.listAccessibleSpaces.mockRejectedValue(failure);
    if (source === "bots") bots.listAccessibleBots.mockRejectedValue(failure);
    if (source === "reader") reader.listForBots.mockRejectedValue(failure);
    const f = await start({ service: createSpaceWorkflowService({ spaces, bots, reader }) });
    const body = await expectStatus(await f.get(), 503);
    expect(body.code).toBe("DEPENDENCY_UNAVAILABLE");
    expect(JSON.stringify(body)).not.toMatch(/SELECT|secrets|enterprise|credentials/);
  });

  it("serializes the real service's authorized, deduplicated search/total/page results and live revocation", async () => {
    const space = { id: "97", name: "Team", type: "TEAM" as const, role: "ADMIN" as const };
    const spaces = { listAccessibleSpaces: vi.fn(async () => [space]) };
    const bots = { listAccessibleBots: vi.fn(async () => [{ ownerId: "owner", botId: "bot" }]) };
    const row = { workflowId: "A", title: "Invoice %_", updatedAt: 20, packId: null, ownerId: null };
    const reader = { listForBots: vi.fn(async () => [row, { ...row }, { ...row, workflowId: "a" }, { ...row, workflowId: "older", updatedAt: 1 }]) };
    const f = await start({ service: createSpaceWorkflowService({ spaces, bots, reader }) });
    expect(await expectStatus(await f.get("?spaceId=97&page=2&pageSize=1&search=%25_"), 200))
      .toEqual({ items: [{ ...row, workflowId: "a" }], total: 3, page: 2, pageSize: 1,
        revision: hash([row, { ...row, workflowId: "a" }, { ...row, workflowId: "older", updatedAt: 1 }], "97", "%_") });
    spaces.listAccessibleSpaces.mockResolvedValue([]);
    await expectStatus(await f.get(), 403);
    expect(bots.listAccessibleBots).toHaveBeenCalledTimes(1);
    expect(reader.listForBots).toHaveBeenCalledTimes(1);
    expect(spaces.listAccessibleSpaces).toHaveBeenCalledTimes(2);
  });
});
