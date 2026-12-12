// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import Database from "better-sqlite3";
import { SqliteDatabase } from "../../db.js";
import type { BotDirectory, DirectoryBot } from "../../services/bot-directory.js";
import type { RunViewScope } from "../../services/run-view-permissions.js";
import { BotWorkflowPermissionRepository } from "../bot-workflow-permission-repository.js";

describe("BotWorkflowPermissionRepository", () => {
  const databases: Database.Database[] = [];
  afterEach(() => { databases.splice(0).forEach(db => { if (db.open) db.close(); }); });

  function createRepo(
    collation: "BINARY" | "NOCASE" | "RTRIM" = "BINARY",
    directory?: Pick<BotDirectory, "listBots">,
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
        gmt_modified INTEGER NOT NULL
      );
    `);
    const db = new SqliteDatabase(raw);
    return { repo: new BotWorkflowPermissionRepository(db, directory), db, raw };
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
});
