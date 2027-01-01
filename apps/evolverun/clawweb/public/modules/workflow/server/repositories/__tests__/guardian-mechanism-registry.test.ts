import Database from "better-sqlite3";
import { describe, expect, it } from "vitest";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { InMemoryGuardianMechanismRegistry } from "../guardian-mechanism-registry.js";
import { GuardianRsiRepository } from "../guardian-rsi-repository.js";

describe("Guardian mechanism registry", () => {
  it("keeps a deterministic in-memory persistence contract and scopes workflow reads", async () => {
    const store = new InMemoryGuardianMechanismRegistry([]);
    await store.upsertMechanism({
      mechanismId: "guardian-policy", revision: "candidate-2", workflowId: null,
      status: "candidate", policyDigest: "sha256:baseline", operatorCatalogDigest: null,
      provenance: { experimentId: "exp-1" }, createdAt: 10, updatedAt: 10,
    });
    await store.upsertMechanism({
      mechanismId: "guardian-policy", revision: "workflow-a-1", workflowId: "wf-a",
      status: "verified", policyDigest: "sha256:wf-a", operatorCatalogDigest: "ops-2",
      provenance: null, createdAt: 20, updatedAt: 20,
    });

    await expect(store.listMechanisms({ workflowId: "wf-a" })).resolves.toEqual([
      expect.objectContaining({ revision: "workflow-a-1", workflowId: "wf-a", status: "verified" }),
      expect.objectContaining({ revision: "candidate-2", workflowId: null, status: "candidate" }),
    ]);
    await expect(store.listMechanisms({ workflowId: "wf-b" })).resolves.toEqual([
      expect.objectContaining({ revision: "candidate-2", workflowId: null }),
    ]);
  });

  it("persists the baseline and workflow-specific revisions in the database", async () => {
    const raw = new Database(":memory:");
    const db = new SqliteDatabase(raw);
    try {
      await runMigrations(db, "sqlite");
      const repo = new GuardianRsiRepository(db);
      await expect(repo.listMechanisms({ workflowId: "wf-a" })).resolves.toEqual([
        expect.objectContaining({ mechanismId: "guardian-policy", revision: "1", status: "baseline", workflowId: null }),
      ]);
      const saved = await repo.upsertMechanism({
        mechanismId: "guardian-policy", revision: "candidate-3", workflowId: "wf-a",
        status: "candidate", policyDigest: "sha256:candidate", operatorCatalogDigest: "ops-3",
        provenance: { sourceEpisodeIds: ["episode-1"] }, createdAt: 1_700_000_000_000,
        updatedAt: 1_700_000_001_000,
      });
      expect(saved).toMatchObject({ mechanismId: "guardian-policy", revision: "candidate-3", workflowId: "wf-a", status: "candidate" });
      await expect(repo.listMechanisms({ workflowId: "wf-a" })).resolves.toEqual(expect.arrayContaining([
        expect.objectContaining({ revision: "candidate-3", workflowId: "wf-a" }),
        expect.objectContaining({ revision: "1", workflowId: null, status: "baseline" }),
      ]));
      await expect(repo.listMechanisms({ workflowId: "wf-b" })).resolves.toEqual([
        expect.objectContaining({ revision: "1", workflowId: null }),
      ]);
    } finally {
      await db.close();
    }
  });
});
