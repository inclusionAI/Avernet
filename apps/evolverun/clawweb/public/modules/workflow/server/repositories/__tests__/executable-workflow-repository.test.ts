// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import Database from "better-sqlite3";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import {
  ExecutableWorkflowMetadataRepository,
  ExecutableWorkflowPermissionRepository,
} from "../executable-workflow-repository.js";

let raw: Database.Database | undefined;
afterEach(() => {
  raw?.close();
  raw = undefined;
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

function fixture(collation = false) {
  const suffix = collation ? " COLLATE NOCASE" : "";
  raw = new Database(":memory:");
  raw.exec(`CREATE TABLE bot_workflow_permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id TEXT${suffix},
    bot_owner_id TEXT NOT NULL${suffix},
    workflow_id TEXT${suffix},
    env TEXT${suffix},
    can_view INTEGER DEFAULT 0,
    can_execute INTEGER DEFAULT 0,
    can_edit INTEGER DEFAULT 0,
    gmt_create INTEGER,
    gmt_modified INTEGER
  );
  CREATE TABLE workflow_specs (
    workflow_id TEXT${suffix}, pack_id TEXT, spec_json TEXT, title TEXT, gmt_modified
  );
  CREATE TABLE facade_bindings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    command TEXT, workflow_id TEXT${suffix}, pack_id TEXT, remark TEXT, gmt_create INTEGER, gmt_modified INTEGER
  );`);
  return new SqliteDatabase(raw);
}

function insertPermission(
  db: SqliteDatabase,
  values: {
    botId?: string | null;
    ownerId: string;
    workflowId: string;
    execute?: number;
  },
): Promise<void> {
  return db.exec(
    `INSERT INTO bot_workflow_permissions
      (bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit, gmt_create, gmt_modified)
     VALUES (?, ?, ?, 'dev', 0, ?, 0, 0, 0)`,
    [values.botId ?? null, values.ownerId, values.workflowId, values.execute ?? 1],
  );
}

describe("ExecutableWorkflowPermissionRepository", () => {
  const input = {
    userId: "User",
    target: { botId: "Bot", ownerId: "Owner" },
    accessibleBots: [{ botId: "Collab", ownerId: "CollabOwner" }, { botId: "Bot", ownerId: "Owner" }],
  };

  it("computes independent, exact execute sets on pre-v171 databases", async () => {
    const db = fixture(true);
    const repo = new ExecutableWorkflowPermissionRepository(db);
    await insertPermission(db, { ownerId: "user", workflowId: "case-collision" });
    await insertPermission(db, { botId: "Other", ownerId: "User", workflowId: "user-direct-any-bot" });
    await insertPermission(db, { ownerId: "*", workflowId: "global" });
    await insertPermission(db, { ownerId: "Owner", workflowId: "target-owner-all-bots" });
    await insertPermission(db, { botId: "Bot", ownerId: "Owner", workflowId: "target-exact" });
    await insertPermission(db, { botId: "Bot", ownerId: "*", workflowId: "wildcard-specific-bot" });
    await insertPermission(db, { botId: "Collab", ownerId: "CollabOwner", workflowId: "inherited-exact" });
    await insertPermission(db, { botId: "Other", ownerId: "OtherOwner", workflowId: "not-inherited" });
    await insertPermission(db, { botId: "Bot", ownerId: "Owner", workflowId: "view-only", execute: 0 });
    await insertPermission(db, { botId: "Bot", ownerId: "User", workflowId: "user-zero", execute: 0 });

    const sets = await repo.listExecutableSets(input);
    expect(new Set(sets.userWorkflowIds)).toEqual(new Set([
      "user-direct-any-bot", "global", "wildcard-specific-bot", "inherited-exact", "target-exact",
    ]));
    expect(new Set(sets.targetWorkflowIds)).toEqual(new Set([
      "global", "target-owner-all-bots", "target-exact",
    ]));
    expect(sets.disabledTargetWorkflowIds).toEqual([]);
    expect(sets).not.toHaveProperty("configurationWorkflowIds");
  });

  it("collects only exact current-environment disables, independently of additive execute grants", async () => {
    vi.stubEnv("SERVER_ENV", "prepub");
    const db = fixture(true);
    await db.exec("ALTER TABLE bot_workflow_permissions ADD COLUMN binding_enabled INTEGER DEFAULT NULL");
    await db.exec(`INSERT INTO bot_workflow_permissions
      (bot_id, bot_owner_id, workflow_id, env, can_execute, binding_enabled) VALUES
      ('Bot', 'Owner', 'disabled', 'pre', 1, 0),
      ('Bot', 'Owner', 'disabled', 'prod', 1, 1),
      ('Bot', 'Owner', 'no-execute', 'pre', 0, 0),
      ('Bot', 'Owner', 'enabled', 'pre', 1, 1),
      ('Bot', 'Owner', 'legacy', 'pre', 1, NULL),
      ('Bot', 'Owner', 'other-env', 'prod', 1, 0),
      ('Bot', 'Owner', 'env-case', 'PRE', 0, 0),
      ('bot', 'Owner', 'other-bot', 'pre', 0, 0),
      ('Bot', 'owner', 'other-owner', 'pre', 0, 0),
      ('Collab', 'CollabOwner', 'inherited', 'pre', 1, 0),
      ('*', 'Owner', 'owner-all', 'pre', 1, 0),
      ('Bot', '*', 'owner-star', 'pre', 1, 0),
      (NULL, '*', 'global', 'pre', 1, 0)`);

    const sets = await new ExecutableWorkflowPermissionRepository(db).listExecutableSets(input);
    expect(new Set(sets.disabledTargetWorkflowIds)).toEqual(new Set(["disabled", "no-execute"]));
    expect(new Set(sets.targetWorkflowIds)).toEqual(new Set([
      "disabled", "enabled", "legacy", "other-env", "owner-all", "global",
    ]));
    expect(sets.userWorkflowIds).toContain("inherited");
    expect(sets.userWorkflowIds).not.toContain("no-execute");
  });

  it("requires effective execute and edit for both identities and one exact current executable grant for configuration", async () => {
    vi.stubEnv("SERVER_ENV", "prepub");
    const db = fixture(true);
    await db.exec("ALTER TABLE bot_workflow_permissions ADD COLUMN binding_enabled INTEGER DEFAULT NULL");
    await db.exec(`INSERT INTO bot_workflow_permissions
      (bot_id, bot_owner_id, workflow_id, env, can_execute, can_edit, binding_enabled) VALUES
      ('Bot', 'Owner', 'exact-enabled', 'pre', 1, 1, 1),
      ('Bot', 'Owner', 'exact-enabled', 'prod', 1, 1, 0),
      ('Bot', 'Owner', 'exact-disabled', 'pre', 1, 1, 0),
      ('Bot', 'Owner', 'split-edit', 'pre', 1, 0, 0),
      ('*', 'Owner', 'split-edit', 'prod', 0, 1, NULL),
      ('Collab', '*', 'split-edit', 'prod', 0, 1, NULL),
      ('Bot', 'Owner', 'owner-edit', 'pre', 1, 0, NULL),
      ('', 'Owner', 'owner-edit', 'prod', 0, 1, NULL),
      ('Other', 'User', 'owner-edit', 'prod', 0, 1, NULL),
      ('Bot', 'Owner', 'global-edit', 'pre', 1, 0, NULL),
      (NULL, '*', 'global-edit', 'prod', 0, 1, NULL),
      ('Bot', 'Owner', 'execute-only', 'pre', 1, 0, NULL),
      ('Bot', 'Owner', 'user-only-edit', 'pre', 1, 0, NULL),
      ('Other', 'User', 'user-only-edit', 'prod', 0, 1, NULL),
      ('Bot', 'Owner', 'bot-only-edit', 'pre', 1, 0, NULL),
      (NULL, 'Owner', 'bot-only-edit', 'prod', 0, 1, NULL),
      (NULL, 'CollabOwner', 'bot-only-edit', 'prod', 0, 1, NULL),
      ('Bot', 'Owner', 'sibling-edit', 'pre', 1, 0, NULL),
      ('Other', 'Owner', 'sibling-edit', 'prod', 0, 1, NULL),
      ('Other', 'User', 'sibling-edit', 'prod', 0, 1, NULL),
      ('Bot', 'Owner', 'alias-user-edit', 'pre', 1, 0, NULL),
      ('*', 'Owner', 'alias-user-edit', 'prod', 0, 1, NULL),
      ('Other', 'user', 'alias-user-edit', 'prod', 0, 1, NULL),
      ('collab', 'CollabOwner', 'alias-user-edit', 'prod', 0, 1, NULL),
      ('*', '*', 'global-only', 'pre', 1, 1, NULL),
      ('*', 'Owner', 'owner-only', 'pre', 1, 1, NULL),
      ('Other', 'User', 'owner-only', 'prod', 1, 1, NULL),
      ('Bot', 'Owner', 'other-env', 'prod', 1, 1, 0),
      ('Bot', 'Owner', 'env-case', 'PRE', 1, 1, NULL),
      ('*', '*', 'alias-only', 'pre', 1, 1, NULL),
      ('bot', 'Owner', 'alias-only', 'pre', 1, 1, NULL),
      ('Bot', 'owner', 'alias-only', 'pre', 1, 1, NULL),
      ('*', '*', 'no-exact-execute', 'prod', 1, 1, NULL),
      ('Bot', 'Owner', 'no-exact-execute', 'pre', 0, 1, 0),
      ('Bot', 'Owner', 'duplicate-exact', 'pre', 1, 1, 1),
      ('Bot', 'Owner', 'duplicate-exact', 'pre', 1, 1, 1)`);

    const repo = new ExecutableWorkflowPermissionRepository(db);
    const chat = await repo.listExecutableSets(input);
    const configuration = await repo.listExecutableSets({ ...input, purpose: "configuration" });
    expect(chat).not.toHaveProperty("configurationWorkflowIds");
    expect(new Set(configuration.userWorkflowIds)).toEqual(new Set(chat.userWorkflowIds));
    expect(new Set(configuration.targetWorkflowIds)).toEqual(new Set(chat.targetWorkflowIds));
    expect(new Set(configuration.disabledTargetWorkflowIds)).toEqual(new Set(chat.disabledTargetWorkflowIds));
    expect(new Set(chat.disabledTargetWorkflowIds)).toEqual(new Set([
      "exact-disabled", "split-edit", "no-exact-execute",
    ]));
    // Every ineligible workflow nevertheless appears in the legacy execute
    // intersection, so an execute-only filter cannot satisfy configuration.
    const executeIntersection = chat.userWorkflowIds.filter(id => chat.targetWorkflowIds.includes(id));
    expect(new Set(executeIntersection)).toEqual(new Set([
      "exact-enabled", "exact-disabled", "split-edit", "owner-edit", "global-edit",
      "execute-only", "user-only-edit", "bot-only-edit", "sibling-edit", "alias-user-edit",
      "global-only", "owner-only", "other-env", "env-case", "alias-only", "no-exact-execute", "duplicate-exact",
    ]));
    expect(new Set(configuration.configurationWorkflowIds)).toEqual(new Set([
      "exact-enabled", "exact-disabled", "split-edit", "owner-edit", "global-edit",
    ]));
  });

  it("excludes configuration grants ambiguous under the binding lookup's SQL collation", async () => {
    vi.stubEnv("SERVER_ENV", "prepub");
    const db = fixture(true);
    await db.exec("ALTER TABLE bot_workflow_permissions ADD COLUMN binding_enabled INTEGER DEFAULT NULL");
    await db.exec(`INSERT INTO bot_workflow_permissions
      (bot_id, bot_owner_id, workflow_id, env, can_execute, can_edit, binding_enabled) VALUES
      ('Bot', 'Owner', 'bot-alias', 'pre', 1, 1, 1),
      ('bot', 'Owner', 'bot-alias', 'pre', 1, 0, 1),
      ('Bot', 'Owner', 'owner-alias', 'pre', 1, 1, 1),
      ('Bot', 'owner', 'owner-alias', 'pre', 1, 0, 1),
      ('Bot', 'Owner', 'environment-alias', 'pre', 1, 1, 1),
      ('Bot', 'Owner', 'environment-alias', 'PRE', 1, 0, 1),
      ('Bot', 'Owner', 'workflow-alias', 'pre', 1, 1, 1),
      ('Bot', 'Owner', 'WORKFLOW-ALIAS', 'pre', 1, 1, 1),
      ('Bot', 'Owner', 'unambiguous', 'pre', 1, 1, 1),
      ('bot', 'Owner', 'unambiguous', 'pre', 0, 1, 1),
      ('Bot', 'Owner', 'unambiguous', 'prod', 1, 1, 1)`);

    const repo = new ExecutableWorkflowPermissionRepository(db);
    const chat = await repo.listExecutableSets(input);
    const configuration = await repo.listExecutableSets({ ...input, purpose: "configuration" });
    const executable = new Set([
      "bot-alias", "owner-alias", "environment-alias", "workflow-alias", "WORKFLOW-ALIAS", "unambiguous",
    ]);
    expect(new Set(chat.userWorkflowIds)).toEqual(executable);
    expect(new Set(chat.targetWorkflowIds)).toEqual(executable);
    expect(chat.disabledTargetWorkflowIds).toEqual([]);
    expect(chat).not.toHaveProperty("configurationWorkflowIds");
    expect(new Set(configuration.userWorkflowIds)).toEqual(executable);
    expect(new Set(configuration.targetWorkflowIds)).toEqual(executable);
    // Although each ID has exactly one executable row under JS equality,
    // bindingAccess would see two SQL matches for each colliding identifier.
    // Non-executable aliases and truly different environments do not collide.
    expect(configuration.configurationWorkflowIds).toEqual(["unambiguous"]);
  });

  it("does not retry a failed binding read as an unconfigured database", async () => {
    const db = fixture();
    await insertPermission(db, { ownerId: "*", workflowId: "global" });
    const error = new Error("permission table unavailable");
    const query = vi.spyOn(db, "query").mockRejectedValueOnce(error);
    await expect(new ExecutableWorkflowPermissionRepository(db).listExecutableSets(input)).rejects.toBe(error);
    expect(query).toHaveBeenCalledTimes(1);
  });

  it("does not treat an unreadable exact binding flag as a legacy null", async () => {
    vi.stubEnv("SERVER_ENV", "dev");
    const db = fixture();
    await db.exec("ALTER TABLE bot_workflow_permissions ADD COLUMN binding_enabled INTEGER DEFAULT NULL");
    await insertPermission(db, { botId: "Bot", ownerId: "Owner", workflowId: "invalid" });
    await db.exec("UPDATE bot_workflow_permissions SET binding_enabled = 2");
    await expect(new ExecutableWorkflowPermissionRepository(db).listExecutableSets(input))
      .rejects.toThrow("Invalid workflow binding flag");
  });

  it("batches inherited identities instead of issuing one query per workflow", async () => {
    const db = fixture();
    const repo = new ExecutableWorkflowPermissionRepository(db);
    const accessibleBots = Array.from({ length: 105 }, (_, index) => ({
      botId: `bot-${index}`,
      ownerId: `owner-${index}`,
    }));
    for (const bot of accessibleBots) {
      await insertPermission(db, {
        botId: bot.botId, ownerId: bot.ownerId, workflowId: `flow-${bot.botId}`,
      });
    }
    const spy = vi.spyOn(db, "query");
    const sets = await repo.listExecutableSets({ ...input, accessibleBots });
    expect(sets.userWorkflowIds).toHaveLength(105);
    expect(spy).toHaveBeenCalledTimes(3);
  });
});

describe("ExecutableWorkflowMetadataRepository", () => {
  function specJson(id: string, title?: string, facadeCommand?: string): string {
    return JSON.stringify({
      id,
      version: "1",
      ...(title ? { title } : {}),
      nodes: [],
      ...(facadeCommand ? { facade: { command: facadeCommand } } : {}),
    });
  }

  it("loads exact registered metadata and prefers the newest facade binding", async () => {
    const db = fixture(true);
    await db.exec(`INSERT INTO workflow_specs VALUES
      ('AUTHORIZED', 'other-pack', ?, 'Collided title', 1796601500),
      ('authorized', 'pack', ?, 'Registered', 1796601600)`,
      [specJson("AUTHORIZED"), specJson("authorized", "Registered", "spec-command")]);
    await db.exec(`INSERT INTO facade_bindings (command, workflow_id, gmt_create, gmt_modified) VALUES
      ('old', 'authorized', 0, 10), ('new', 'authorized', 11, 20)`);
    const repo = new ExecutableWorkflowMetadataRepository(db);
    const items = await repo.listMetadata(["authorized"]);
    expect(items).toHaveLength(1);
    expect(items[0]).toEqual({
      workflowId: "authorized",
      title: "Registered",
      packId: "pack",
      updatedAt: 1796601600000,
      facadeBindingCommand: "new",
      specFacadeCommand: "spec-command",
    });
  });

  it("parses the legacy YAML wrapper and excludes bad or renamed specifications", async () => {
    const db = fixture();
    const validWrapper = JSON.stringify({
      content: "id: wrapped\nversion: 1\ntitle: Wrapped\nnodes: []\n",
    });
    await db.exec(`INSERT INTO workflow_specs VALUES
      ('wrapped', null, ?, null, 1),
      ('bad-json', null, '{', null, 2),
      ('renamed', null, ?, null, 3)`,
      [validWrapper, specJson("different")]);
    const repo = new ExecutableWorkflowMetadataRepository(db);
    const items = await repo.listMetadata(["wrapped", "bad-json", "renamed"]);
    expect(items.map(item => item.workflowId)).toEqual(["wrapped"]);
    expect(items[0]).toMatchObject({ title: "Wrapped", updatedAt: 1000, facadeBindingCommand: null });
  });
});
