// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { ExecutableWorkflowError } from "../../contracts/executable-workflows.js";
import { createExecutableWorkflowService } from "../executable-workflows-service.js";
import Database from "better-sqlite3";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import { getCurrentEnv } from "@avernet/clawweb-shared/server/env";
import {
  ExecutableWorkflowMetadataRepository,
  ExecutableWorkflowPermissionRepository,
} from "../../repositories/executable-workflow-repository.js";
import type {
  ExecutableWorkflowMetadataItem,
  ExecutableWorkflowPermissionReader,
  ExecutableWorkflowPermissionSets,
  ExecutableWorkflowTargetDirectory,
} from "../../contracts/executable-workflows.js";

const principal = { kind: "user" as const, userId: "Verified:User" };
const target = { botId: "Verified:Bot", ownerId: "Bot:Owner" };
const input = { principal, target, page: 1, pageSize: 10 };

function metadataItem(overrides: Partial<ExecutableWorkflowMetadataItem>): ExecutableWorkflowMetadataItem {
  return {
    workflowId: "flow",
    title: "Flow",
    packId: null,
    updatedAt: 1000,
    facadeBindingCommand: null,
    specFacadeCommand: null,
    ...overrides,
  };
}

function createDeps(options?: {
  accessibleBots?: Array<{ botId: string; ownerId: string }>;
  permissions?: Partial<ExecutableWorkflowPermissionReader>;
  targetDirectory?: Partial<ExecutableWorkflowTargetDirectory>;
}) {
  const target = {
    authorizeTarget: vi.fn(async () => ({
      status: "authorized" as const, configurationVerified: true as const,
      accessibleBots: options?.accessibleBots ?? [{ botId: "Collab", ownerId: "CollabOwner" }],
    })),
    ...options?.targetDirectory,
  };
  const permissions = {
    listExecutableSets: vi.fn(async (): Promise<ExecutableWorkflowPermissionSets> => ({
      userWorkflowIds: ["flow", "older"],
      targetWorkflowIds: ["flow", "older"],
      disabledTargetWorkflowIds: [],
    })),
    ...options?.permissions,
  };
  const metadata = {
    listMetadata: vi.fn(async () => [
      metadataItem({ updatedAt: 1000 }),
      metadataItem({ workflowId: "older", title: "Older", updatedAt: 999 }),
    ]),
  };
  const consoleWarn = vi.spyOn(console, "warn").mockImplementation(() => {});
  return {
    target,
    permissions,
    metadata,
    consoleWarn,
    service: createExecutableWorkflowService({
      target: target as ExecutableWorkflowTargetDirectory,
      permissions: permissions as ExecutableWorkflowPermissionReader,
      metadata,
    }),
  };
}

describe("ExecutableWorkflowService", () => {
  it("returns only workflows in the user and target execute intersection", async () => {
    const deps = createDeps();
    const result = await deps.service.list(input);
    expect(result.data.map(row => row.workflowId)).toEqual(["flow", "older"]);
    expect(result.pagination).toEqual({ page: 1, pageSize: 10, total: 2, totalPages: 1 });
    expect(deps.permissions.listExecutableSets).toHaveBeenCalledWith({
      userId: "Verified:User",
      target,
      accessibleBots: [{ botId: "Collab", ownerId: "CollabOwner" }],
    });
  });

  it("does not let a legacy target directory silently authorize configuration", async () => {
    const deps = createDeps({ targetDirectory: { authorizeTarget: async () => ({ status: "authorized", accessibleBots: [target] }) } });
    await expect(deps.service.list({ ...input, purpose: "configuration" })).rejects.toMatchObject({ code: "BOT_ACCESS_DENIED" });
    expect(deps.permissions.listExecutableSets).not.toHaveBeenCalled();
    expect(deps.metadata.listMetadata).not.toHaveBeenCalled();
  });

  it("only configuration can discover eligible disabled IDs, still restricted to the execute intersection", async () => {
    const deps = createDeps();
    deps.permissions.listExecutableSets.mockResolvedValue({
      userWorkflowIds: ["flow", "older", "only-user"],
      targetWorkflowIds: ["flow", "older", "only-target"],
      disabledTargetWorkflowIds: ["flow", "OLDER", "only-user", "only-target"],
      configurationWorkflowIds: ["flow", "only-user", "only-target", "neither"],
    });
    const chat = await deps.service.list(input);
    expect(deps.metadata.listMetadata).toHaveBeenLastCalledWith(["older"]);
    expect(chat.data.map(row => row.workflowId)).toEqual(["older"]);

    const configuration = await deps.service.list({ ...input, purpose: "configuration" });
    expect(deps.metadata.listMetadata).toHaveBeenLastCalledWith(["flow"]);
    expect(configuration.data.map(row => row.workflowId)).toEqual(["flow"]);
    expect(deps.permissions.listExecutableSets).toHaveBeenNthCalledWith(1, {
      userId: principal.userId, target, accessibleBots: [{ botId: "Collab", ownerId: "CollabOwner" }],
    });
    expect(deps.permissions.listExecutableSets).toHaveBeenNthCalledWith(2, {
      userId: principal.userId, target, accessibleBots: [{ botId: "Collab", ownerId: "CollabOwner" }],
      purpose: "configuration",
    });
    expect(deps.target.authorizeTarget).toHaveBeenCalledTimes(2);
    expect(deps.target.authorizeTarget).toHaveBeenLastCalledWith({ userId: principal.userId, target, purpose: "configuration" });
  });

  it("fails closed for configuration if a legacy permission reader omits the eligibility set", async () => {
    const deps = createDeps();
    await expect(deps.service.list({ ...input, purpose: "configuration" })).rejects.toMatchObject({
      code: "EXECUTABLE_WORKFLOWS_UNAVAILABLE",
    });
    expect(deps.metadata.listMetadata).not.toHaveBeenCalled();
    // Chat requires only the legacy permission sets.
    expect((await deps.service.list(input)).data.map(row => row.workflowId)).toEqual(["flow", "older"]);
  });

  it("returns no configuration entries when the eligibility set is empty", async () => {
    const deps = createDeps();
    deps.permissions.listExecutableSets.mockResolvedValue({
      userWorkflowIds: ["flow"], targetWorkflowIds: ["flow"], disabledTargetWorkflowIds: [], configurationWorkflowIds: [],
    });
    expect(await deps.service.list({ ...input, purpose: "configuration" })).toEqual({
      data: [], pagination: { page: 1, pageSize: 10, total: 0, totalPages: 0 },
    });
    expect(deps.metadata.listMetadata).not.toHaveBeenCalled();
  });

  it("filters configuration eligibility and search before sorting and pagination", async () => {
    const deps = createDeps();
    const ids = ["execute-only", "eligible-new", "eligible-unmatched", "eligible-old"];
    deps.permissions.listExecutableSets.mockResolvedValue({
      userWorkflowIds: ids, targetWorkflowIds: ids, disabledTargetWorkflowIds: ["eligible-new"],
      configurationWorkflowIds: ["eligible-new", "eligible-unmatched", "eligible-old"],
    });
    deps.metadata.listMetadata.mockResolvedValue([
      metadataItem({ workflowId: "execute-only", title: "Invoice", updatedAt: 4000 }),
      metadataItem({ workflowId: "eligible-new", title: "Invoice", updatedAt: 3000 }),
      metadataItem({ workflowId: "eligible-unmatched", title: "Other", updatedAt: 2000 }),
      metadataItem({ workflowId: "eligible-old", title: "Invoice", updatedAt: 1000 }),
    ]);
    const request = { ...input, purpose: "configuration" as const, pageSize: 1, q: "Invoice" };
    const first = await deps.service.list(request);
    expect(deps.metadata.listMetadata).toHaveBeenLastCalledWith(["eligible-new", "eligible-unmatched", "eligible-old"]);
    expect(first.data.map(row => row.workflowId)).toEqual(["eligible-new"]);
    expect(first.pagination).toEqual({ page: 1, pageSize: 1, total: 2, totalPages: 2 });
    const second = await deps.service.list({ ...request, page: 2 });
    expect(second.data.map(row => row.workflowId)).toEqual(["eligible-old"]);
    expect(second.pagination).toEqual({ page: 2, pageSize: 1, total: 2, totalPages: 2 });
  });

  it("fails closed if a legacy permission adapter omits the disabled set", async () => {
    const deps = createDeps();
    deps.permissions.listExecutableSets.mockResolvedValue({
      userWorkflowIds: ["flow"], targetWorkflowIds: ["flow"], disabledTargetWorkflowIds: undefined,
    });
    await expect(deps.service.list(input)).rejects.toMatchObject({ code: "EXECUTABLE_WORKFLOWS_UNAVAILABLE" });
    expect(deps.metadata.listMetadata).not.toHaveBeenCalled();
  });

  it("applies literal search, sorting, deduplication, and filtering before pagination", async () => {
    const deps = createDeps();
    const metadataRows = [
      metadataItem({ workflowId: "z-flow", title: "Invoice", updatedAt: 1000 }),
      metadataItem({ workflowId: "a-flow", title: "Other", updatedAt: 1000 }),
      metadataItem({ workflowId: "old", title: "Invoice", updatedAt: 900 }),
    ];
    deps.metadata.listMetadata.mockImplementation(async () => metadataRows);
    deps.permissions.listExecutableSets.mockResolvedValue({
      userWorkflowIds: ["z-flow", "a-flow", "old", "z-flow"],
      targetWorkflowIds: ["z-flow", "a-flow", "old", "z-flow"],
      disabledTargetWorkflowIds: [],
    });
    const result = await deps.service.list({
      ...input, pageSize: 1, q: "Invoice",
    });
    expect(result).toEqual({
      data: [{ workflowId: "z-flow", title: "Invoice", packId: null, command: "z-flow", updatedAt: 1000 }],
      pagination: { page: 1, pageSize: 1, total: 2, totalPages: 2 },
    });
  });

  it("prefers a valid binding, then spec facade, and excludes unrepresentable commands", async () => {
      const base = { title: "Flow", packId: "pack", updatedAt: 123 };
      const deps = createDeps();
      deps.permissions.listExecutableSets.mockResolvedValue({
        userWorkflowIds: ["with-binding", "with-spec", "bad-command", "bad/id"],
        targetWorkflowIds: ["with-binding", "with-spec", "bad-command", "bad/id"],
        disabledTargetWorkflowIds: [],
      });
      deps.metadata.listMetadata.mockResolvedValue([
        metadataItem({ workflowId: "with-binding", ...base, facadeBindingCommand: "binding" }),
        metadataItem({ workflowId: "with-spec", ...base, specFacadeCommand: "spec-command" }),
        metadataItem({ workflowId: "bad-command", ...base, facadeBindingCommand: "bad command" }),
        metadataItem({ workflowId: "bad/id", ...base }),
      ]);
    const result = await deps.service.list({ ...input, pageSize: 10 });
    expect(result.data.map(row => [row.workflowId, row.command])).toEqual([
      ["bad-command", "bad-command"],
      ["with-binding", "binding"],
      ["with-spec", "spec-command"],
    ]);
    expect(deps.consoleWarn).toHaveBeenCalledTimes(1);
  });

  it.each(["BOT", "PERMISSION", "METADATA"])("turns dependency %s failures into unavailable", async (kind) => {
    const deps = createDeps();
    if (kind === "BOT") deps.target.authorizeTarget.mockRejectedValue(new Error("upstream secret"));
    if (kind === "PERMISSION") deps.permissions.listExecutableSets.mockRejectedValue(new Error("SQL secret"));
    if (kind === "METADATA") deps.metadata.listMetadata.mockRejectedValue(new Error("SQL secret"));
    await expect(deps.service.list(input)).rejects.toMatchObject({
      code: "EXECUTABLE_WORKFLOWS_UNAVAILABLE",
    });
  });

  it("denies an unauthorized target and rejects an application principal without resource reads", async () => {
    const deps = createDeps({ targetDirectory: { authorizeTarget: vi.fn(async () => ({ status: "denied" })) } });
    await expect(deps.service.list(input)).rejects.toMatchObject({ code: "BOT_ACCESS_DENIED" });
    await expect(deps.service.list({ ...input, purpose: "configuration" })).rejects.toMatchObject({ code: "BOT_ACCESS_DENIED" });
    expect(deps.permissions.listExecutableSets).not.toHaveBeenCalled();

    const applicationDeps = createDeps();
    await expect(applicationDeps.service.list({
      ...input, principal: { kind: "application" },
    })).rejects.toMatchObject({ code: "USER_PRINCIPAL_REQUIRED" });
    await expect(applicationDeps.service.list({
      ...input, purpose: "configuration", principal: { kind: "application" },
    })).rejects.toMatchObject({ code: "USER_PRINCIPAL_REQUIRED" });
    expect(applicationDeps.target.authorizeTarget).not.toHaveBeenCalled();
  });

  it("returns an empty filtered result without reading metadata when permissions are empty", async () => {
    const deps = createDeps();
    deps.permissions.listExecutableSets.mockResolvedValue({ userWorkflowIds: [], targetWorkflowIds: [], disabledTargetWorkflowIds: [] });
    expect(await deps.service.list(input)).toEqual({
      data: [],
      pagination: { page: 1, pageSize: 10, total: 0, totalPages: 0 },
    });
    expect(deps.metadata.listMetadata).not.toHaveBeenCalled();
  });

  it("keeps typed domain errors from being collapsed into dependency failures", async () => {
    const deps = createDeps();
    deps.permissions.listExecutableSets.mockRejectedValue(new ExecutableWorkflowError("BOT_ACCESS_DENIED"));
    await expect(deps.service.list(input)).rejects.toMatchObject({ code: "BOT_ACCESS_DENIED" });
  });

  it("applies exact disables before pagination, even over inherited, owner and global grants after v171", async () => {
    vi.stubEnv("SERVER_ENV", "prepub");
    const raw = new Database(":memory:");
    raw.exec(`CREATE TABLE bot_workflow_permissions (
      id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id TEXT, bot_owner_id TEXT NOT NULL,
      workflow_id TEXT, env TEXT, can_view INTEGER, can_execute INTEGER, can_edit INTEGER,
      gmt_create INTEGER, gmt_modified INTEGER
    ); CREATE TABLE workflow_specs (
      workflow_id TEXT, pack_id TEXT, spec_json TEXT, title TEXT, gmt_modified
    ); CREATE TABLE facade_bindings (
      id INTEGER PRIMARY KEY AUTOINCREMENT, command TEXT UNIQUE, workflow_id TEXT,
      pack_id TEXT, remark TEXT, gmt_create INTEGER, gmt_modified INTEGER
    );`);
    const db = new SqliteDatabase(raw);
    const insertPermission = async (botId: string | null, ownerId: string, workflowId: string) =>
      db.exec(`INSERT INTO bot_workflow_permissions
        (bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit, gmt_create, gmt_modified)
       VALUES (?, ?, ?, 'dev', 0, 1, 0, 0, 0)`, [botId, ownerId, workflowId]);
    await insertPermission(target.botId, target.ownerId, "both-exact");
    await insertPermission("Other", principal.userId, "both-user-and-owner-all");
    await insertPermission(null, target.ownerId, "both-user-and-owner-all");
    await insertPermission(null, "*", "global-both");

    await insertPermission("Unrelated", principal.userId, "only-user");
    await insertPermission("Other", principal.userId, "only-user-zero");
    raw.prepare("UPDATE bot_workflow_permissions SET can_execute = 0 WHERE workflow_id = 'only-user-zero'").run();
    await insertPermission(target.botId, target.ownerId, "inherited-target-exact");
    await insertPermission("Collab", "Collab:Owner", "only-inherited-user");

    for (const workflowId of ["both-exact", "both-user-and-owner-all", "global-both",
      "only-user", "inherited-target-exact", "only-inherited-user", "dangling"]) {
      const updatedAt = workflowId === "global-both" ? 3000 : workflowId === "both-exact" ? 2000 : 1000;
      await db.exec(
        "INSERT INTO workflow_specs VALUES (?, NULL, ?, ?, ?)",
        [workflowId, JSON.stringify({ id: workflowId, version: "1", title: workflowId, nodes: [] }), workflowId, updatedAt],
      );
    }

    const service = createExecutableWorkflowService({
      target: {
        authorizeTarget: async () => ({
          status: "authorized" as const, configurationVerified: true as const,
          accessibleBots: [
            { ...target },
            { botId: "Collab", ownerId: "Collab:Owner" },
          ],
        }),
      },
      permissions: new ExecutableWorkflowPermissionRepository(db),
      metadata: new ExecutableWorkflowMetadataRepository(db),
    });
    try {
      const result = await service.list({ principal, target, page: 1, pageSize: 2 });
      expect(result.data.map(row => row.workflowId)).toEqual(["global-both", "both-exact"]);
      expect(result.pagination).toEqual({ page: 1, pageSize: 2, total: 4, totalPages: 2 });
      const second = await service.list({ principal, target, page: 2, pageSize: 2 });
      expect(second.data.map(row => row.workflowId)).toEqual(["both-user-and-owner-all", "inherited-target-exact"]);

      // An already-running service must observe newly saved overrides, including
      // an exact row without its own execute bit alongside an additive grant.
      await db.exec("ALTER TABLE bot_workflow_permissions ADD COLUMN binding_enabled INTEGER DEFAULT NULL");
      const env = getCurrentEnv();
      await db.exec("UPDATE bot_workflow_permissions SET binding_enabled = 0, env = ? WHERE workflow_id = 'both-exact'", [env]);
      await db.exec(`INSERT INTO bot_workflow_permissions
        (bot_id, bot_owner_id, workflow_id, env, can_execute, binding_enabled) VALUES
        (?, ?, 'global-both', ?, 0, 0), (?, ?, 'both-user-and-owner-all', ?, 0, 0),
        (?, ?, 'inherited-target-exact', ?, 0, 0)`, [
        target.botId, target.ownerId, env, target.botId, target.ownerId, env,
        target.botId, target.ownerId, env === "pre" ? "prod" : "pre",
      ]);

      const chat = await service.list({ ...input, pageSize: 2 });
      expect(chat.data.map(row => row.workflowId)).toEqual(["inherited-target-exact"]);
      expect(chat.pagination).toEqual({ page: 1, pageSize: 2, total: 1, totalPages: 1 });
      // All four workflows have effective execute access, but none has edit yet.
      expect((await service.list({ ...input, purpose: "configuration" })).data).toEqual([]);
      await db.exec("UPDATE bot_workflow_permissions SET can_edit = 1");
      // Only both-exact has an executable exact target grant in the current
      // environment. Its disable flag does not prevent configuring/re-enabling it.
      const configuration = await service.list({ ...input, purpose: "configuration", pageSize: 2 });
      expect(configuration.data.map(row => row.workflowId)).toEqual(["both-exact"]);
      expect(configuration.pagination).toEqual({ page: 1, pageSize: 2, total: 1, totalPages: 1 });
      const filtered = await service.list({ ...input, purpose: "configuration", q: "both-user" });
      expect(filtered.data).toEqual([]);

      await db.exec("UPDATE bot_workflow_permissions SET binding_enabled = 1 WHERE env = ? AND binding_enabled = 0", [env]);
      expect(await service.list({ ...input, pageSize: 2 })).toEqual(result);
      expect(await service.list({ ...input, purpose: "configuration", pageSize: 2 })).toEqual(configuration);
    } finally {
      vi.unstubAllEnvs();
      raw.close();
    }
  });

});
