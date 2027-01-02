// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import Database from "better-sqlite3";
import { SqliteDatabase } from "../../db.js";
import type { BotDirectory, DirectoryBot, ExactBotMembershipDirectory } from "../../services/bot-directory.js";
import type { RunViewScope } from "../../services/run-view-permissions.js";
import { BotPermissionAlreadyExists, BotWorkflowPermissionRepository, InvalidWorkflowVersionConfiguration } from "../bot-workflow-permission-repository.js";

describe("BotWorkflowPermissionRepository", () => {
  const databases: Database.Database[] = [];
  afterEach(() => { databases.splice(0).forEach(db => { if (db.open) db.close(); }); });

  function createRepo(
    collation: "BINARY" | "NOCASE" | "RTRIM" = "BINARY",
    directory?: Pick<BotDirectory, "listBots">,
    memberships?: ExactBotMembershipDirectory,
  ) {
    const raw = new Database(":memory:");
    databases.push(raw);
    raw.exec(`
      CREATE TABLE bot_workflow_permissions (
        id INTEGER PRIMARY KEY,
        bot_id TEXT COLLATE ${collation},
        bot_owner_id TEXT COLLATE ${collation} NOT NULL,
        workflow_id TEXT COLLATE ${collation} NOT NULL,
        env TEXT NOT NULL,
        can_view INTEGER NOT NULL,
        can_execute INTEGER NOT NULL,
        can_edit INTEGER NOT NULL,
        gmt_create INTEGER NOT NULL,
        gmt_modified INTEGER NOT NULL,
        binding_enabled INTEGER NULL,
        version_mode TEXT NULL,
        primary_release_id BIGINT NULL,
        binding_revision INTEGER NULL
      );
    `);
    const db = new SqliteDatabase(raw);
    return { repo: new BotWorkflowPermissionRepository(db, directory, memberships), db, raw };
  }

  describe("withDatabase", () => {
    it("keeps Bot-directory policy while routing all permission reads through the transaction", async () => {
      const { db } = createRepo();
      const listBots = vi.fn().mockResolvedValue([{ botId: "shared", displayBotId: "shared", ownerId: "owner",
        source: "test", status: "active", accessType: "collaborator" }]);
      const repo = new BotWorkflowPermissionRepository(db, { listBots });
      try {
        await repo.upsert({ bot_id: "shared", bot_owner_id: "owner", workflow_id: "wf", can_view: 1, can_execute: 1, can_edit: 1 });
        const outside = vi.spyOn(db, "query");
        await db.transaction(async tx => {
          const scoped = repo.withDatabase(tx);
          expect(scoped).not.toBe(repo);
          for (const permission of ["hasViewPermission", "hasExecutePermission", "hasEditPermission"] as const) {
            expect(await scoped[permission]("wf", "collaborator")).toBe(true);
          }
          expect(outside).not.toHaveBeenCalled();
          listBots.mockResolvedValue([]);
          expect(await scoped.hasEditPermission("wf", "collaborator")).toBe(false);
          listBots.mockRejectedValue(new Error("Directory unavailable"));
          expect(await scoped.hasEditPermission("wf", "collaborator")).toBe(false);
        });
        expect(await repo.hasEditPermission("wf", "owner")).toBe(true);
        expect(outside).toHaveBeenCalled();
        expect(listBots).toHaveBeenCalledTimes(5);
      } finally { vi.restoreAllMocks(); await db.close(); }
    });

    it("retains direct grants and does not add Bot inheritance to a repository without a directory", async () => {
      const { repo, db } = createRepo();
      try {
        await repo.upsert({ bot_id: "shared", bot_owner_id: "owner", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 1 });
        await db.transaction(async tx => {
          const scoped = repo.withDatabase(tx);
          expect(await scoped.hasEditPermission("wf", "owner")).toBe(true);
          expect(await scoped.hasEditPermission("wf", "collaborator")).toBe(false);
          expect(await scoped.hasExecutePermission("wf", "owner")).toBe(false);
        });
      } finally { await db.close(); }
    });
  });

  describe("version configuration", () => {
    it("stages a service Bot's next fixed release without changing the live binding", async () => {
      const { db } = createRepo();
      await db.exec("INSERT INTO bot_workflow_permissions VALUES (1,'bot','owner','wf','pre',1,1,0,0,0,1,'lock',903,5)");
      const selection = { permissionId: '1', workflowId: 'wf', expectedRevision: '5', primaryReleaseId: '903', targetReleaseId: '904' };
      const stage = vi.fn(async () => true);
      const read = vi.fn(async () => selection);
      const role = { botType: 'service' as const, canManage: true };
      const repo = new BotWorkflowPermissionRepository(db, undefined, undefined, { environment: 'pre',
        resolveTarget: async () => role, serviceBots: async () => [], stageFixedRelease: stage, readFixedReleaseTarget: read });
      const access = await repo.bindingAccess('wf', 'owner', { botId: 'bot', ownerId: 'owner' });
      const changed = await repo.updateVersionConfiguration(1, 'wf', { binding_enabled: 1,
        version_mode: 'lock', primary_release_id: '904', expected_revision: '5' }, async () => true, access!);
      expect(stage).toHaveBeenCalledWith(expect.anything(), access, selection);
      expect(changed).toMatchObject({ primary_release_id: '903', binding_revision: '5', pending_release_id: '904' });
      expect(await repo.listVersionConfigurations('wf')).toMatchObject([{ primary_release_id: '903', binding_revision: '5' }]);
      expect((await repo.bindingAccess('wf', 'owner', { botId: 'bot', ownerId: 'owner' }))?.grant.pending_release_id).toBe('904');
      const cancelled = await repo.updateVersionConfiguration(1, 'wf', { binding_enabled: 1,
        version_mode: 'lock', primary_release_id: '903', expected_revision: '5' }, async () => true, access!);
      expect(stage).toHaveBeenLastCalledWith(expect.anything(), access, { ...selection, targetReleaseId: '903' });
      expect(cancelled).toMatchObject({ primary_release_id: '903', binding_revision: '5', pending_release_id: null });
    });

    it("does not switch the live service Bot when the publication draft port is unavailable", async () => {
      const { db } = createRepo();
      await db.exec("INSERT INTO bot_workflow_permissions VALUES (1,'bot','owner','wf','pre',1,1,0,0,0,1,'lock',903,5)");
      const role = { botType: 'service' as const, canManage: true };
      const repo = new BotWorkflowPermissionRepository(db, undefined, undefined, { environment: 'pre',
        resolveTarget: async () => role, serviceBots: async () => [] });
      const access = await repo.bindingAccess('wf', 'owner', { botId: 'bot', ownerId: 'owner' });
      await expect(repo.updateVersionConfiguration(1, 'wf', { binding_enabled: 1,
        version_mode: 'lock', primary_release_id: '904', expected_revision: '5' }, async () => true, access!))
        .rejects.toBeInstanceOf(InvalidWorkflowVersionConfiguration);
      expect(await repo.listVersionConfigurations('wf')).toMatchObject([{ primary_release_id: '903', binding_revision: '5' }]);
    });
    it("increments binding revision without changing ACL, and ACL saves preserve version fields", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "bot-a", bot_owner_id: "owner-a", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });

      const follow = await repo.updateVersionConfiguration(1, "wf", {
        binding_enabled: 1,
        version_mode: "follow",
        primary_release_id: null,
        expected_revision: null,
      }, async () => true);
      expect(follow).toMatchObject({ binding_enabled: 1, version_mode: "follow", primary_release_id: null, binding_revision: "1" });

      const locked = await repo.updateVersionConfiguration(1, "wf", {
        binding_enabled: 0,
        version_mode: "lock",
        primary_release_id: "50",
        expected_revision: "1",
      }, async (_workflowId, releaseId) => releaseId === "50");
      expect(locked).toMatchObject({ can_view: 1, can_execute: 0, can_edit: 0, binding_enabled: 0, version_mode: "lock", primary_release_id: "50", binding_revision: "2" });

      await repo.upsert({ bot_id: "bot-a", bot_owner_id: "owner-a", workflow_id: "wf", can_view: 0, can_execute: 1, can_edit: 1 });
      let current = await repo.listVersionConfigurations("wf");
      expect(current[0]).toMatchObject({
        can_view: 0, can_execute: 1, can_edit: 1,
        binding_enabled: 0, version_mode: "lock", primary_release_id: "50", binding_revision: "2",
      });

      const saved = await repo.updateVersionConfiguration(1, "wf", {
        binding_enabled: 1,
        version_mode: "follow",
        primary_release_id: null,
        expected_revision: "2",
      }, async () => true);
      expect(saved).toMatchObject({ can_view: 0, can_execute: 1, can_edit: 1, binding_enabled: 1, version_mode: "follow", primary_release_id: null, binding_revision: "3" });
    });
  });

  describe("management create", () => {
    const grant = { bot_id: "bot-a", bot_owner_id: "owner", workflow_id: "wf", can_view: 1, can_edit: 0, can_execute: 1 };
    async function managedRepo() {
      const { repo, db } = createRepo("NOCASE");
      await db.exec(`CREATE TABLE workflow_specs (workflow_id TEXT PRIMARY KEY COLLATE NOCASE);
        INSERT INTO workflow_specs VALUES ('wf');
        CREATE UNIQUE INDEX uk_bot_wf_perm ON bot_workflow_permissions (bot_id, bot_owner_id, workflow_id, env)`);
      return { repo, db };
    }
    it("serializes concurrent creates, including nullable owner-level keys", async () => {
      const { repo } = await managedRepo();
      for (const bot_id of [null, "bot-a"]) {
        const create = (can_edit: number) => repo.createManagedPermission({ ...grant, bot_id, can_edit });
        const results = await Promise.allSettled([create(1), create(0)]);
        const success = results.findIndex(result => result.status === "fulfilled");
        expect(success).not.toBe(-1);
        expect(results[1 - success]).toMatchObject({ status: "rejected", reason: expect.any(BotPermissionAlreadyExists) });
        const rows = (await repo.listVersionConfigurations("wf")).filter(row => row.bot_id === bot_id);
        expect(rows).toHaveLength(1);
        expect(rows[0]).toMatchObject({ can_edit: 1 - success, binding_revision: null });
      }
    });
    it("refuses workflow aliases and never overwrites a grant on a collated unique-key collision", async () => {
      const { repo } = await managedRepo();
      expect(await repo.createManagedPermission({ ...grant, workflow_id: "WF" })).toBeNull();
      await repo.createManagedPermission(grant);
      const rows = await repo.listVersionConfigurations("wf");
      await expect(repo.createManagedPermission({ ...grant, bot_id: "BOT-A", can_edit: 1 })).rejects.toThrow(BotPermissionAlreadyExists);
      expect(await repo.listVersionConfigurations("wf")).toEqual(rows);
    });
  });

  it("updates the displayed ACL row across envs and compares workflow identity exactly", async () => {
    const { repo, db } = createRepo("NOCASE");
    await db.exec(`INSERT INTO bot_workflow_permissions
      (id, bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit, gmt_create, gmt_modified, version_mode, binding_enabled, binding_revision)
      VALUES (1, 'bot-a', 'owner-a', 'wf', 'other-env', 1, 0, 0, 0, 0, 'follow', 1, 3)`);
    const flags = { can_view: 0, can_execute: 1, can_edit: 1 };
    expect(await repo.updateAccessById(1, "WF", flags)).toBe(false);
    expect(await repo.updateAccessById(1, "wf", flags)).toBe(true);
    expect(await repo.listVersionConfigurations("wf")).toMatchObject([
      { id: 1, env: "other-env", ...flags, version_mode: "follow", binding_enabled: 1, binding_revision: "3" },
    ]);
  });

  it("accepts inherited edit grants only for exact Bot, owner and workflow identities", async () => {
    const { repo, db } = createRepo("NOCASE", undefined, {
      listExactMemberships: async () => [{ botId: "team-bot", ownerId: "owner-a" }],
    });
    const add = (botId: string, ownerId: string, workflowId: string) => db.exec(`INSERT INTO bot_workflow_permissions
      (bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit, gmt_create, gmt_modified)
      VALUES (?, ?, ?, 'dev', 1, 1, 1, 0, 0)`, [botId, ownerId, workflowId]);
    await add("Team-Bot", "owner-a", "wf");
    await add("team-bot", "Owner-A", "wf");
    await add("team-bot", "owner-a", "WF");
    expect(await repo.hasBindingManagementEditPermission("wf", "collaborator")).toBe(false);
    await add("team-bot", "owner-a", "wf");
    expect(await repo.hasBindingManagementEditPermission("wf", "collaborator")).toBe(true);
  });

  it("never substitutes the presentation directory for absent exact membership evidence", async () => {
    const listBots = vi.fn(async () => [{ botId: "team-bot", ownerId: "owner" }] as DirectoryBot[]);
    const { repo } = createRepo("NOCASE", { listBots });
    await repo.upsert({ bot_id: "team-bot", bot_owner_id: "owner", workflow_id: "wf", can_view: 1, can_edit: 1, can_execute: 0 });
    expect(await repo.hasBindingManagementEditPermission("wf", "owner")).toBe(true);
    expect(await repo.hasBindingManagementEditPermission("wf", "member")).toBe(false);
    expect(listBots).not.toHaveBeenCalled();
    expect(await repo.hasEditPermission("wf", "member")).toBe(true); // exact directory identity still uses listBots
    expect(await repo.resolveRunViewScope("wf", "member")).toEqual({ bots: [{ botId: "team-bot", ownerId: "owner" }] });
  });

  it("authorizes inherited grants only for exact directory identities, never collation aliases", async () => {
    // A NOCASE table must not let a case-aliased directory Bot adopt another Bot's grant.
    const listBots = vi.fn(async () => [{ botId: "Team-Bot", ownerId: "Owner-A" }] as DirectoryBot[]);
    const { repo } = createRepo("NOCASE", { listBots });
    await repo.upsert({ bot_id: "team-bot", bot_owner_id: "owner-a", workflow_id: "wf", can_view: 1, can_edit: 1, can_execute: 1 });
    // The stored row matches only the lowercase identities; the directory's case-variant
    // pair must not authorize view, edit, execute, or the workflow id sets.
    expect(await repo.hasViewPermission("wf", "member")).toBe(false);
    expect(await repo.hasEditPermission("wf", "member")).toBe(false);
    expect(await repo.hasExecutePermission("wf", "member")).toBe(false);
    expect((await repo.getViewByIdsForOwner("member")).viewableIds.has("wf")).toBe(false);
    expect((await repo.getExecuteIdsForOwner("member")).executableIds.has("wf")).toBe(false);
    // An exact directory identity still inherits the same row.
    listBots.mockImplementation(async () => [{ botId: "team-bot", ownerId: "owner-a" }] as DirectoryBot[]);
    expect(await repo.hasEditPermission("wf", "member")).toBe(true);
    expect((await repo.getViewByIdsForOwner("member")).viewableIds.has("wf")).toBe(true);
  });

  describe("resolveViewScope", () => {
    it("returns 'all' when bot_id='*' and bot_owner_id='*' and can_view=1", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "*", bot_owner_id: "*", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      expect(await repo.resolveViewScope("wf", "anyone")).toBe("all");
    });

    it("returns 'all' when user has bot_id='*' with can_view=1", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "*", bot_owner_id: "272654", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      expect(await repo.resolveViewScope("wf", "272654")).toBe("all");
      expect(await repo.resolveViewScope("wf", "other")).toBe("deny");
    });

    it("returns 'all' when user has NULL bot_id with can_view=1", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: null, bot_owner_id: "272654", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      expect(await repo.resolveViewScope("wf", "272654")).toBe("all");
    });

    it("returns allowed botIds for all-users-specific-bot records", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "botA", bot_owner_id: "*", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      expect(await repo.resolveViewScope("wf", "anyone")).toEqual({ botIds: ["botA"] });
      expect(await repo.resolveRunViewScope("wf", "anyone")).toEqual({ bots: [{ botId: "botA", ownerId: "*" }] });
    });

    it("returns allowed botIds for user-specific-bot records", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "botA", bot_owner_id: "160855", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      expect(await repo.resolveViewScope("wf", "160855")).toEqual({ botIds: ["botA"] });
      expect(await repo.resolveRunViewScope("wf", "160855")).toEqual({ bots: [{ botId: "botA", ownerId: "160855" }] });
      expect(await repo.resolveViewScope("wf", "other")).toBe("deny");
    });

    it("merges multiple specific-bot permissions for the same workflow", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "botA", bot_owner_id: "160855", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      await repo.upsert({ bot_id: "botB", bot_owner_id: "*", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      const scope = await repo.resolveViewScope("wf", "160855");
      expect(scope).toEqual({ botIds: expect.arrayContaining(["botA", "botB"]) });
      expect((scope as { botIds: string[] }).botIds).toHaveLength(2);
    });

    it("returns 'all' when all-bots permission coexists with specific-bot permissions", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "botA", bot_owner_id: "160855", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      await repo.upsert({ bot_id: "*", bot_owner_id: "160855", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      expect(await repo.resolveViewScope("wf", "160855")).toBe("all");
    });

    it("treats direct edit permission as readable", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "botA", bot_owner_id: "160855", workflow_id: "wf", can_view: 0, can_execute: 0, can_edit: 1 });
      expect(await repo.resolveViewScope("wf", "160855")).toEqual({ botIds: ["botA"] });
    });

    it("returns 'deny' when no permission records exist", async () => {
      const { repo } = createRepo();
      expect(await repo.resolveViewScope("wf", "160855")).toBe("deny");
    });
  });

  describe("run view scope with non-binary database collations", () => {
    // NOCASE models ASCII case folding; RTRIM models trailing-space equality.
    // Neither reproduces MySQL/OceanBase utf8mb4_unicode_ci's Unicode rules.
    const variants = [
      { collation: "NOCASE", alias: (id: string) => id.toUpperCase() },
      { collation: "RTRIM", alias: (id: string) => `${id} ` },
    ] as const;
    const directoryBot = (botId: string, ownerId: string): DirectoryBot => ({
      botId, ownerId, displayBotId: botId, status: "active", source: "test",
    });

    it.each(variants)("does not authorize a collation-equivalent actor ($collation)", async ({ collation, alias }) => {
      const { repo, raw } = createRepo(collation);
      await repo.upsert({ bot_id: "*", bot_owner_id: "actor", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      expect(raw.prepare("SELECT bot_owner_id FROM bot_workflow_permissions WHERE bot_owner_id = ?")
        .get(alias("actor"))).toEqual({ bot_owner_id: "actor" });

      expect(await repo.resolveRunViewScope("wf", "actor")).toBe("all");
      expect(await repo.resolveRunViewScope("wf", alias("actor"))).toBe("deny");
      expect(await repo.listRunViewScopes(alias("actor"))).toEqual(new Map());
    });

    it.each(variants)("only inherits the exact directory Bot and owner pair ($collation)", async ({ collation, alias }) => {
      const directory = { listBots: async (actor: string) => {
        if (actor === "exact") return [directoryBot("bot", "owner")];
        if (actor === "bot-mismatch") return [directoryBot(alias("bot"), "owner")];
        if (actor === "owner-mismatch") return [directoryBot("bot", alias("owner"))];
        if (actor === "split-pair") return [directoryBot("bot", "other-owner"), directoryBot("other-bot", "owner")];
        return [];
      } };
      const { repo } = createRepo(collation, directory);
      await repo.upsert({ bot_id: "bot", bot_owner_id: "owner", workflow_id: "wf", can_view: 0, can_execute: 0, can_edit: 1 });

      const scope = { bots: [{ botId: "bot", ownerId: "owner" }] };
      expect(await repo.resolveRunViewScope("wf", "exact")).toEqual(scope);
      expect(await repo.listRunViewScopes("exact")).toEqual(new Map([["wf", scope]]));
      for (const actor of ["bot-mismatch", "owner-mismatch", "split-pair"]) {
        expect(await repo.resolveRunViewScope("wf", actor)).toBe("deny");
        expect(await repo.listRunViewScopes(actor)).toEqual(new Map());
      }
    });

    it.each(variants)("keeps workflow-filtered discovery exact ($collation)", async ({ collation, alias }) => {
      const { repo } = createRepo(collation, { listBots: async () => [directoryBot("bot", "owner")] });
      await repo.upsert({ bot_id: null, bot_owner_id: "actor", workflow_id: "direct", can_view: 1, can_execute: 0, can_edit: 0 });
      await repo.upsert({ bot_id: "bot", bot_owner_id: "owner", workflow_id: "inherited", can_view: 1, can_execute: 0, can_edit: 0 });

      for (const workflowId of ["direct", "inherited"]) {
        expect((await repo.listRunViewScopes("actor", workflowId)).has(workflowId)).toBe(true);
        expect(await repo.listRunViewScopes("actor", alias(workflowId))).toEqual(new Map());
        expect(await repo.resolveRunViewScope(alias(workflowId), "actor")).toBe("deny");
      }
    });

    it("keeps explicit wildcards but never interprets padded owner or Bot IDs as wildcards", async () => {
      const { repo } = createRepo("RTRIM", { listBots: async () => [directoryBot("bot", "owner")] });
      const grant = (workflow_id: string, bot_id: string | null, bot_owner_id: string) =>
        repo.upsert({ workflow_id, bot_id, bot_owner_id, can_view: 1, can_execute: 0, can_edit: 0 });
      await grant("global", "*", "*");
      await grant("any-owner", "bot", "*");
      await grant("legacy-null-bot", null, "*");
      await grant("blank-bot", " ", "*");
      await grant("not-a-global-grant", "*", "* ");
      await grant("not-an-owner-wildcard", "bot", "* ");
      await grant("not-a-bot-wildcard", "* ", "actor");

      expect(await repo.listRunViewScopes("actor")).toEqual(new Map<string, RunViewScope>([
        ["global", "all"],
        ["any-owner", { bots: [{ botId: "bot", ownerId: "*" }] }],
        ["not-a-bot-wildcard", { bots: [{ botId: "* ", ownerId: "actor" }] }],
      ]));
    });

    it("preserves a directory pair containing literal padding when stored verbatim", async () => {
      const { repo } = createRepo("BINARY", { listBots: async () => [directoryBot("bot ", "owner ")] });
      await repo.upsert({ bot_id: "bot ", bot_owner_id: "owner ", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      expect(await repo.resolveRunViewScope("wf", "actor")).toEqual({ bots: [{ botId: "bot ", ownerId: "owner " }] });
    });
  });

  describe("checkPermission", () => {
    it("allows execute for owner-level bot_id='*' record", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "*", bot_owner_id: "390565", workflow_id: "wf", can_view: 1, can_execute: 1, can_edit: 1 });
      expect(await repo.checkPermission("default", "390565", "wf", "execute")).toBe(true);
      expect(await repo.checkPermission("default", "390565", "wf", "edit")).toBe(true);
      expect(await repo.checkPermission("default", "390565", "wf", "view")).toBe(true);
    });

    it("allows execute for owner-level NULL bot_id record", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: null, bot_owner_id: "390565", workflow_id: "wf", can_view: 1, can_execute: 1, can_edit: 0 });
      expect(await repo.checkPermission("default", "390565", "wf", "execute")).toBe(true);
      expect(await repo.checkPermission("default", "390565", "wf", "edit")).toBe(false);
    });

    it("allows execute for global wildcard bot_owner_id='*' bot_id='*' record", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "*", bot_owner_id: "*", workflow_id: "wf", can_view: 1, can_execute: 1, can_edit: 0 });
      expect(await repo.checkPermission("any-bot", "any-owner", "wf", "execute")).toBe(true);
    });

    it("denies when only specific bot is allowed and a different bot requests", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "botA", bot_owner_id: "390565", workflow_id: "wf", can_view: 1, can_execute: 1, can_edit: 0 });
      expect(await repo.checkPermission("botB", "390565", "wf", "execute")).toBe(false);
      expect(await repo.checkPermission("botA", "390565", "wf", "execute")).toBe(true);
    });
  });

  describe("hasEditPermission", () => {
    it("allows edit for owner-level bot_id='*' record", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "*", bot_owner_id: "390565", workflow_id: "wf", can_view: 1, can_execute: 1, can_edit: 1 });
      expect(await repo.hasEditPermission("wf", "390565", "default")).toBe(true);
      expect(await repo.hasEditPermission("wf", "390565")).toBe(true);
    });

    it("allows edit for global wildcard record", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "*", bot_owner_id: "*", workflow_id: "wf", can_view: 1, can_execute: 1, can_edit: 1 });
      expect(await repo.hasEditPermission("wf", "anyone", "default")).toBe(true);
    });

    it("denies edit when only execute is granted", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "*", bot_owner_id: "390565", workflow_id: "wf", can_view: 1, can_execute: 1, can_edit: 0 });
      expect(await repo.hasEditPermission("wf", "390565", "default")).toBe(false);
    });
  });

  describe("getViewByIdsForOwner", () => {
    it("returns null when no permission records exist", async () => {
      const { repo } = createRepo();
      expect(await repo.getViewByIdsForOwner("160855")).toBeNull();
    });

    it("includes workflows with bot_id='*' and bot_owner_id='*' for any owner", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "*", bot_owner_id: "*", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      const result = await repo.getViewByIdsForOwner("anyone");
      expect(result).not.toBeNull();
      expect(result!.restrictedIds.has("wf")).toBe(true);
      expect(result!.viewableIds.has("wf")).toBe(true);
    });

    it("includes workflows with owner-level all-bots permission", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "*", bot_owner_id: "160855", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      const result = await repo.getViewByIdsForOwner("160855");
      expect(result!.viewableIds.has("wf")).toBe(true);
    });

    it("when botId is provided, only matches viewable specific-bot or owner-all-bots records", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "botA", bot_owner_id: "160855", workflow_id: "wf", can_view: 1, can_execute: 0, can_edit: 0 });
      await repo.upsert({ bot_id: "botB", bot_owner_id: "160855", workflow_id: "wf2", can_view: 1, can_execute: 0, can_edit: 0 });
      const withBotA = await repo.getViewByIdsForOwner("160855", "botA");
      expect(withBotA!.viewableIds.has("wf")).toBe(true);
      expect(withBotA!.viewableIds.has("wf2")).toBe(false);

      const withBotB = await repo.getViewByIdsForOwner("160855", "botB");
      expect(withBotB!.viewableIds.has("wf2")).toBe(true);
      expect(withBotB!.viewableIds.has("wf")).toBe(false);
    });
  });

  describe("getViewableWorkflowIdsForBot", () => {
    it("preserves official wildcard grants and exact Bot grants", async () => {
      const { repo } = createRepo();
      await repo.upsert({ bot_id: "bot", bot_owner_id: "owner", workflow_id: "exact", can_view: 1, can_execute: 0, can_edit: 0 });
      await repo.upsert({ bot_id: "*", bot_owner_id: "owner", workflow_id: "owner-all", can_view: 1, can_execute: 0, can_edit: 0 });
      await repo.upsert({ bot_id: "*", bot_owner_id: "*", workflow_id: "global-all", can_view: 1, can_execute: 0, can_edit: 0 });
      await repo.upsert({ bot_id: "bot", bot_owner_id: "*", workflow_id: "global-bot", can_view: 1, can_execute: 0, can_edit: 0 });

      const ids = await repo.getViewableWorkflowIdsForBot("owner", "bot");
      expect([...ids].sort()).toEqual(["exact", "global-all", "global-bot", "owner-all"]);
    });

    it.each([
      ["RTRIM", "padded IDs"],
      ["NOCASE", "case-aliased IDs"],
    ])("does not treat %s collation padding or case folding as wildcard grants", async (collation, _description) => {
      const { repo } = createRepo(collation);
      await repo.upsert({ bot_id: " ", bot_owner_id: "owner", workflow_id: "space-bot", can_view: 1, can_execute: 0, can_edit: 0 });
      await repo.upsert({ bot_id: "* ", bot_owner_id: "owner", workflow_id: "padded-global-bot", can_view: 1, can_execute: 0, can_edit: 0 });
      await repo.upsert({ bot_id: "bot", bot_owner_id: "Owner", workflow_id: "case-aliased-owner", can_view: 1, can_execute: 0, can_edit: 0 });
      await repo.upsert({ bot_id: "BOT", bot_owner_id: "owner", workflow_id: "case-aliased-bot", can_view: 1, can_execute: 0, can_edit: 0 });
      await repo.upsert({ bot_id: "bot", bot_owner_id: "* ", workflow_id: "padded-global-owner", can_view: 1, can_execute: 0, can_edit: 0 });

      const ids = await repo.getViewableWorkflowIdsForBot("owner", "bot");
      expect(ids.size).toBe(0);
    });

    it.each([["RTRIM"], ["NOCASE"]])("keeps padded workflow IDs from authorizing an exact requested workflow with %s collation", async collation => {
      const { repo } = createRepo(collation);
      await repo.upsert({ bot_id: "bot", bot_owner_id: "owner", workflow_id: "wf ", can_view: 1, can_execute: 0, can_edit: 0 });

      const ids = await repo.getViewableWorkflowIdsForBot("owner", "bot", "wf");
      expect(ids.size).toBe(0);
    });
  });
});
