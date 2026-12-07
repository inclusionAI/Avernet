// @vitest-environment node
import { once } from "node:events";
import type { Server } from "node:http";
import Database from "better-sqlite3";
import express from "express";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import { migrations, sqliteTriggers } from "@avernet/clawweb-shared/server/schema";
import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { FacadeBindingRepository } from "../../repositories/facade-binding-repository.js";
import { createFacadesRouter } from "../facades.js";

const first = "workflow-a";
const second = "workflow-b";
const command = "/launch";
const resource = `/${encodeURIComponent(command)}`;
const editor = "editor";
const canEdit = (workflowId: string, actor: string) => actor === "both" || (actor === editor && workflowId === first);
const hasEditPermission = vi.fn(async (workflowId: string, actor: string) => canEdit(workflowId, actor));
let raw: Database.Database;
let db: SqliteDatabase;
let repo: FacadeBindingRepository;
let server: Server;
let baseUrl: string;

beforeEach(async () => {
  hasEditPermission.mockReset().mockImplementation(async (workflowId, actor) => canEdit(workflowId, actor));
  raw = new Database(":memory:");
  db = new SqliteDatabase(raw);
  const schema = migrations.find(migration => migration.version === 11);
  const modifiedTrigger = sqliteTriggers.find(sql => sql.includes("trg_facade_bindings_update"));
  if (!schema || !modifiedTrigger) throw new Error("Facade schema is missing");
  for (const sql of schema.sql) raw.exec(sql);
  raw.exec(modifiedTrigger);
  repo = new FacadeBindingRepository(db);
  const permissions = { hasEditPermission } as unknown as BotWorkflowPermissionRepository;
  const app = express();
  app.use(express.json());
  // Test-only stand-in for the verified identity supplied by host middleware.
  app.use("/api/facades", createFacadesRouter(repo, permissions, req => req.header("X-Test-Verified-Actor")));
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("Facade test server did not bind");
  baseUrl = `http://127.0.0.1:${address.port}/api/facades`;
});

afterEach(async () => {
  vi.restoreAllMocks();
  try {
    if (server?.listening) await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
  } finally {
    if (db) await db.close();
  }
});

function request(
  method: "GET" | "POST" | "PUT" | "DELETE",
  path = "",
  body?: unknown,
  { actor = editor, marker = "1", verifiedActor }: { actor?: string; marker?: string | null; verifiedActor?: string } = {},
) {
  const headers = new Headers();
  if (actor) headers.set("X-User-Id", actor);
  if (verifiedActor) headers.set("X-Test-Verified-Actor", verifiedActor);
  if (marker !== null) headers.set("X-Workflow-Management-CSRF", marker);
  if (body !== undefined) headers.set("Content-Type", "application/json");
  return fetch(`${baseUrl}${path}`, { method, headers, body: JSON.stringify(body) });
}

const removePath = (workflowId: string) => `${resource}?workflowId=${encodeURIComponent(workflowId)}`;
const seed = (workflowId = first) => repo.upsert({ command, workflowId, packId: "existing-pack", remark: "original" });

describe("Facade write admission", () => {
  it("shares a quota across methods and client claims, but not across verified actors or reads", async () => {
    const cmd = await seed();
    const create = vi.spyOn(repo, "createScoped");
    const remove = vi.spyOn(repo, "deleteScoped");
    const edit = vi.spyOn(repo, "updateScopedRemark");
    const tryWrite = (method: "POST" | "PUT" | "DELETE", verifiedActor?: string) => request(
      method, method === "POST" ? "" : method === "PUT" ? resource : removePath(first),
      method === "DELETE" ? undefined : { command, workflowId: first, remark: "changed" },
      { actor: editor, verifiedActor },
    );
    for (let i = 0; i < 30; i++) {
      const response = await request("POST", "", { command, workflowId: first }, { actor: `claim-${i}` });
      expect(response.status).toBe(403);
      await response.text();
    }
    hasEditPermission.mockClear();
    for (const method of ["POST", "PUT", "DELETE"] as const) {
      const response = await tryWrite(method);
      expect(response.status).toBe(429);
      expect(Number(response.headers.get("Retry-After"))).toBeGreaterThan(0);
      expect(response.headers.get("Cache-Control")).toContain("no-store");
      expect(await response.json()).toMatchObject({ error: "Too Many Requests" });
    }
    expect(hasEditPermission).not.toHaveBeenCalled();
    expect(create).not.toHaveBeenCalled();
    expect(remove).not.toHaveBeenCalled();
    expect(edit).not.toHaveBeenCalled();
    expect(await repo.findByCommand(command)).toEqual(cmd);
    expect((await request("GET")).status).toBe(200);

    // Use a fresh actor on the same peer; verified users do not collide with the fallback bucket.
    expect((await tryWrite("PUT", editor)).status).toBe(200);
    expect(await repo.findByCommand(command)).toMatchObject({ remark: "changed" });
    for (let i = 0; i < 29; i++) {
      const response = await tryWrite("POST", editor);
      expect(response.status).toBe(409);
      await response.text();
    }
    expect((await tryWrite("DELETE", editor)).status).toBe(429);
    expect((await tryWrite("DELETE", "second-verified-actor")).status).toBe(200);
  });
});

describe("TeamClaw facade management writes", () => {
  it("creates a new binding and invalidates the cached collection, without using legacy upsert", async () => {
    expect(await (await request("GET")).json()).toEqual([]);
    const legacyUpsert = vi.spyOn(repo, "upsert");
    const response = await request("POST", "", { command, workflowId: first });
    expect(response.status).toBe(201);
    expect(legacyUpsert).not.toHaveBeenCalled();
    const created = await response.json();
    expect(created).toMatchObject({ command, workflowId: first, remark: null, packId: null });
    expect(await repo.findByCommand(command)).toMatchObject({ id: created.id, workflow_id: first });
    const refreshed = await request("GET");
    expect(refreshed.headers.get("Cache-Control")).toBe("private, no-cache");
    expect(await refreshed.json()).toEqual([created]);
  });

  it.each([first, second])("rejects a duplicate command owned by %s without editing or transferring it", async owner => {
    const original = await seed(owner);
    const response = await request("POST", "", { command, workflowId: first, remark: "replacement" }, { actor: "both" });
    expect(response.status).toBe(409);
    expect(await repo.findByCommand(command)).toEqual(original);
  });

  it("lets only one concurrent workflow claim a command", async () => {
    const responses = await Promise.all([first, second].map(workflowId =>
      request("POST", "", { command, workflowId, remark: workflowId }, { actor: "both" })));
    expect(responses.map(response => response.status).sort()).toEqual([201, 409]);
    const winner = await responses.find(response => response.status === 201)!.json();
    expect(await repo.listAll()).toEqual([expect.objectContaining({ id: winner.id, workflow_id: winner.workflowId, remark: winner.remark })]);
  });

  it("only edits the remark, supports clearing it and reports a successful scoped deletion", async () => {
    const original = await seed();
    expect(await (await request("GET")).json()).toMatchObject([{ remark: "original" }]);
    const edit = await request("PUT", resource, { workflowId: first, remark: "" });
    expect(edit.status).toBe(200);
    const updated = await edit.json();
    expect(updated).toMatchObject({ id: original.id, command, workflowId: first, remark: "", packId: "existing-pack" });
    expect(await (await request("GET")).json()).toEqual([updated]);
    const repeat = await request("PUT", resource, { workflowId: first, remark: "" });
    expect(repeat.status).toBe(200);
    expect(await repeat.json()).toEqual(updated);

    const removed = await request("DELETE", removePath(first));
    expect(removed.status).toBe(200);
    expect(await removed.json()).toEqual({ affected: true });
    expect(await (await request("GET")).json()).toEqual([]);
    expect((await request("DELETE", removePath(first))).status).toBe(409);
    expect((await request("PUT", resource, { workflowId: first, remark: "no resurrection" })).status).toBe(409);
    expect(await repo.findByCommand(command)).toBeNull();
  });

  it.each(["PUT", "DELETE"] as const)("rejects stale %s after ownership changes during the edit ACL check", async method => {
    await seed();
    await request("GET"); // Prime the cache before a write outside the route.
    hasEditPermission.mockImplementationOnce(async workflowId => {
      await seed(second);
      return workflowId === first;
    });
    const response = method === "PUT"
      ? await request("PUT", resource, { workflowId: first, remark: "stale" })
      : await request("DELETE", removePath(first));
    expect(response.status).toBe(409);
    expect(hasEditPermission.mock.calls).toEqual([[first, editor]]);
    expect(await repo.findByCommand(command)).toMatchObject({ workflow_id: second, pack_id: "existing-pack", remark: "original" });
    expect(await (await request("GET")).json()).toMatchObject([{ workflowId: second }]);
  });

  it("requires an exact scope even if storage compares workflow IDs case-insensitively", async () => {
    raw.exec("DROP TABLE facade_bindings");
    const schema = migrations.find(migration => migration.version === 11)!;
    for (const sql of schema.sql) raw.exec(sql.replace("workflow_id VARCHAR(255)", "workflow_id VARCHAR(255) COLLATE NOCASE"));
    const original = await seed(first.toUpperCase());
    expect((await request("PUT", resource, { workflowId: first, remark: "wrong scope" })).status).toBe(409);
    expect((await request("DELETE", removePath(first))).status).toBe(409);
    expect(await repo.findByCommand(command)).toEqual(original);
  });

  it("rejects missing or malformed scope, pack changes and malformed markers instead of falling back to legacy writes", async () => {
    const original = await seed();
    const responses = await Promise.all([
      request("POST", "", { command, workflowId: second }, { actor: "both", marker: "0" }),
      request("POST", "", { command: [command], workflowId: first }),
      request("POST", "", { command, workflowId: first, packId: "other-pack" }),
      request("PUT", resource, { remark: "missing workflowId" }),
      request("PUT", resource, { workflowId: first }),
      request("PUT", resource, { workflowId: first, remark: "new", packId: "other-pack" }),
      request("DELETE", resource),
      request("DELETE", `${removePath(first)}&workflowId=${second}`),
    ]);
    expect(responses.map(response => response.status)).toEqual(Array(responses.length).fill(400));
    expect(await repo.findByCommand(command)).toEqual(original);
  });

  it("does not treat the management marker as an edit grant", async () => {
    const original = await seed(second);
    expect((await request("POST", "", { command: "/login", workflowId: first }, { actor: "" })).status).toBe(401);
    expect((await request("POST", "", { command: "/denied", workflowId: second })).status).toBe(403);
    expect((await request("PUT", resource, { workflowId: second, remark: "unauthorized" })).status).toBe(403);
    expect((await request("DELETE", removePath(second))).status).toBe(403);
    expect(await repo.listAll()).toEqual([original]);
  });

  it("does not return success when the database silently blocks a write", async () => {
    const original = await seed();
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    raw.exec(`CREATE TRIGGER ignore_insert BEFORE INSERT ON facade_bindings BEGIN SELECT RAISE(IGNORE); END;
      CREATE TRIGGER ignore_edit BEFORE UPDATE ON facade_bindings BEGIN SELECT RAISE(IGNORE); END;
      CREATE TRIGGER ignore_delete BEFORE DELETE ON facade_bindings BEGIN SELECT RAISE(IGNORE); END;`);
    expect((await request("POST", "", { command: "/new", workflowId: first })).status).toBe(500);
    expect((await request("PUT", resource, { workflowId: first, remark: "not persisted" })).status).toBe(500);
    expect((await request("DELETE", removePath(first))).status).toBe(500);
    expect(await repo.listAll()).toEqual([original]);
  });

  it("does not let an in-flight collection read refill the invalidated cache with old data", async () => {
    let markReadStarted!: () => void;
    let resumeRead!: () => void;
    const readStarted = new Promise<void>(resolve => { markReadStarted = resolve; });
    const readCanFinish = new Promise<void>(resolve => { resumeRead = resolve; });
    vi.spyOn(repo, "listAll").mockImplementationOnce(async () => {
      markReadStarted();
      await readCanFinish;
      return [];
    });
    const pending = request("GET");
    await readStarted;
    try {
      expect((await request("POST", "", { command, workflowId: first })).status).toBe(201);
    } finally {
      resumeRead();
    }
    expect(await (await pending).json()).toEqual([]);
    expect(await (await request("GET")).json()).toMatchObject([{ command, workflowId: first }]);
  });
});

it("preserves native ClawWeb legacy upsert, update and delete without a marker", async () => {
  const native = { actor: "both", marker: null };
  const original = await seed();
  const post = await request("POST", "", { command, workflowId: second, packId: "native-pack", remark: "native" }, native);
  expect(post.status).toBe(201);
  expect(await post.json()).toMatchObject({ id: original.id, workflowId: second, packId: "native-pack" });
  const edit = await request("PUT", resource, { remark: "native edit" }, native);
  expect(edit.status).toBe(200);
  expect(await edit.json()).toMatchObject({ workflowId: second, packId: "native-pack", remark: "native edit" });
  const removed = await request("DELETE", resource, undefined, native);
  expect(removed.status).toBe(200);
  expect(await removed.json()).toEqual({ affected: true });
});


it("requires edit access to the source before a native POST may claim an occupied command", async () => {
  const original = await seed(second);
  const result = await request("POST", "", { command, workflowId: first }, { marker: null });
  expect(result.status).toBe(403);
  expect(await repo.findByCommand(command)).toEqual(original);
});
