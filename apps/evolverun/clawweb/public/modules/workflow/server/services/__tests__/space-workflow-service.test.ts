// @vitest-environment node
import { createHash } from "node:crypto";
import { describe, expect, it, vi } from "vitest";
import type { AccessibleSpace } from "@avernet/clawweb-shared/server/services/space-directory";
import { SpaceWorkflowError, type SpaceWorkflowItem } from "../../contracts/space-workflows.js";
import { createSpaceWorkflowService } from "../space-workflow-service.js";

const identity = { userId: "user:Exact" };
const team: AccessibleSpace = { id: "0097", name: "Team", type: "TEAM", role: "MEMBER" };
const personal: AccessibleSpace = { id: "personal", name: "Mine", type: "PERSONAL", role: "ADMIN" };
const query = { identity, spaceId: team.id, page: 1, pageSize: 100 };
const item = (workflowId: string, updatedAt = 1, title = workflowId): SpaceWorkflowItem =>
  ({ workflowId, title, updatedAt, packId: null, ownerId: null });

const revisionFor = (matching: SpaceWorkflowItem[], userId = identity.userId, spaceId = team.id, search = "") =>
  createHash("sha256").update(JSON.stringify([userId, spaceId, search, matching])).digest("hex");

function fixture() {
  const spaces = { listAccessibleSpaces: vi.fn(async () => [team, personal]) };
  const candidates = [{ ownerId: "Owner:A", botId: "Bot:1" }];
  const bots = { listAccessibleBots: vi.fn(async () => candidates) };
  const rows = [item("shared")];
  const reader = { listForBots: vi.fn(async () => rows) };
  return { spaces, bots, reader, rows, candidates, service: createSpaceWorkflowService({ spaces, bots, reader }) };
}

describe("space workflow service", () => {
  it.each([team, personal])("honors the injected %s space policy and calls every plugin in sequence", async space => {
    const f = fixture();
    const order: string[] = [];
    let release!: () => void;
    const pending = new Promise<void>(resolve => { release = resolve; });
    f.spaces.listAccessibleSpaces.mockImplementation(async () => { order.push("spaces"); await pending; return [space]; });
    f.bots.listAccessibleBots.mockImplementation(async () => { order.push("bots"); return f.candidates; });
    f.reader.listForBots.mockImplementation(async () => { order.push("reader"); return f.rows; });
    const result = f.service.list({ ...query, spaceId: space.id });
    expect(order).toEqual(["spaces"]);
    expect(f.bots.listAccessibleBots).not.toHaveBeenCalled();
    release();
    expect((await result).items).toEqual(f.rows);
    expect(order).toEqual(["spaces", "bots", "reader"]);
    expect(f.spaces.listAccessibleSpaces).toHaveBeenCalledWith({ identity });
    expect(f.bots.listAccessibleBots).toHaveBeenCalledWith({ identity, space });
    expect(f.reader.listForBots).toHaveBeenCalledWith(f.candidates);
  });

  it("revalidates live membership, exact space IDs, and Bot access on every call", async () => {
    const f = fixture();
    expect((await f.service.list(query)).total).toBe(1);
    f.bots.listAccessibleBots.mockResolvedValueOnce([]);
    expect(await f.service.list(query)).toEqual({ items: [], total: 0, page: 1, pageSize: 100, revision: revisionFor([]) });
    expect(f.reader.listForBots).toHaveBeenCalledTimes(1);
    f.spaces.listAccessibleSpaces.mockResolvedValueOnce([]);
    await expect(f.service.list(query)).rejects.toMatchObject({ code: "SPACE_FORBIDDEN" });
    await expect(f.service.list({ ...query, spaceId: "97" })).rejects.toMatchObject({ code: "SPACE_FORBIDDEN" });
    expect(f.spaces.listAccessibleSpaces).toHaveBeenCalledTimes(4);
    expect(f.bots.listAccessibleBots).toHaveBeenCalledTimes(2);
    expect(f.reader.listForBots).toHaveBeenCalledTimes(1);
  });

  it("does not use an admin marker or workflow ownership as an authorization fallback", async () => {
    const f = fixture();
    f.spaces.listAccessibleSpaces.mockResolvedValue([]);
    await expect(f.service.list({ ...query, identity: { ...identity, isAdmin: true } } as typeof query))
      .rejects.toMatchObject({ code: "SPACE_FORBIDDEN" });
    expect(f.bots.listAccessibleBots).not.toHaveBeenCalled();
    expect(f.reader.listForBots).not.toHaveBeenCalled();
  });

  it("deduplicates before search/total/page and sorts timestamp ties with binary string order", async () => {
    const f = fixture();
    const a = item("A", 20, "Invoice %_ [x]");
    const lower = item("a", 20, "Other");
    f.rows.splice(0, f.rows.length, lower, item("z", 30), a, { ...a }, item("ä", 20), item("old", 1));
    expect(await f.service.list({ ...query, page: 2, pageSize: 2 }))
      .toEqual({ items: [lower, item("ä", 20)], total: 5, page: 2, pageSize: 2,
        revision: revisionFor([item("z", 30), a, lower, item("ä", 20), item("old", 1)]) });
    expect((await f.service.list({ ...query, search: "%_ [X]" })).items).toEqual([a]);
    expect((await f.service.list({ ...query, search: "a" })).items).toEqual([a, lower]);
    expect((await f.service.list({ ...query, search: " Invoice" })).total).toBe(0);
    expect((await f.service.list({ ...query, search: "Z" })).items).toEqual([item("z", 30)]);
    expect(await f.service.list({ ...query, page: Number.MAX_SAFE_INTEGER, pageSize: 100 }))
      .toEqual({ items: [], total: 5, page: Number.MAX_SAFE_INTEGER, pageSize: 100,
        revision: revisionFor([item("z", 30), a, lower, item("ä", 20), item("old", 1)]) });
    expect(f.rows.map(row => row.workflowId)).toEqual(["a", "z", "A", "A", "ä", "old"]);
  });

  it("hashes the exact whole authorized, deduplicated, searched and sorted array before pagination", async () => {
    const f = fixture();
    const newest = { ...item("A", 30, "Invoice"), packId: "Pack:Exact", ownerId: "Owner:Exact" };
    const second = item("a", 20, "Invoice");
    f.rows.splice(0, f.rows.length, second, item("not-matching", 99), item("A", 1), newest, { ...newest });
    const expected = revisionFor([newest, second], identity.userId, team.id, "INVOICE");
    const first = await f.service.list({ ...query, pageSize: 1, search: "INVOICE" });
    expect(first).toEqual({ items: [newest], total: 2, page: 1, pageSize: 1, revision: expected });
    for (const page of [1, 2, 3]) {
      const result = await f.service.list({ ...query, page, pageSize: 1, search: "INVOICE", revision: first.revision });
      expect(result.revision).toBe(expected);
      expect(result.items).toEqual(page === 1 ? [newest] : page === 2 ? [second] : []);
    }
    expect((await f.service.list({ ...query, search: "INVOICE", revision: first.revision })).revision).toBe(expected);
    expect(f.spaces.listAccessibleSpaces).toHaveBeenCalledTimes(5);
    expect(f.bots.listAccessibleBots).toHaveBeenCalledTimes(5);
    expect(f.reader.listForBots).toHaveBeenCalledTimes(5);
    await expect(f.service.list({ ...query, search: "INVOICE", revision: "0".repeat(64) }))
      .rejects.toMatchObject({ code: "COLLECTION_CHANGED", message: "Workflow collection changed" });
  });

  it.each(["no-bots", "no-grants", "no-matches"])("hashes and validates revisions even for %s", async empty => {
    const f = fixture();
    if (empty === "no-bots") f.bots.listAccessibleBots.mockResolvedValue([]);
    if (empty === "no-grants") f.rows.splice(0);
    const search = empty === "no-matches" ? "absent" : undefined;
    const revision = revisionFor([], identity.userId, team.id, search ?? "");
    const input = { ...query, ...(search === undefined ? {} : { search }) };
    expect(await f.service.list(input)).toEqual({ items: [], total: 0, page: 1, pageSize: 100, revision });
    expect((await f.service.list({ ...input, revision })).revision).toBe(revision);
    await expect(f.service.list({ ...input, revision: "0".repeat(64) })).rejects.toMatchObject({ code: "COLLECTION_CHANGED" });
    expect(f.spaces.listAccessibleSpaces).toHaveBeenCalledTimes(3);
    expect(f.bots.listAccessibleBots).toHaveBeenCalledTimes(3);
    expect(f.reader.listForBots).toHaveBeenCalledTimes(empty === "no-bots" ? 0 : 3);
  });

  it.each(["identity", "space", "search"])("binds the exact %s into the revision even for identical matching rows", async field => {
    const f = fixture();
    f.spaces.listAccessibleSpaces.mockResolvedValue([team, { ...team, id: "97" }]);
    const first = await f.service.list({ ...query, search: "shared" });
    const changed = { ...query, search: "shared" };
    if (field === "identity") changed.identity = { userId: identity.userId.toUpperCase() };
    if (field === "space") changed.spaceId = "97";
    if (field === "search") changed.search = "SHARED";
    const fresh = await f.service.list(changed);
    expect(fresh.items).toEqual(first.items);
    expect(fresh.revision).toBe(revisionFor(f.rows, changed.identity.userId, changed.spaceId, changed.search));
    expect(fresh.revision).not.toBe(first.revision);
    await expect(f.service.list({ ...changed, revision: first.revision })).rejects.toMatchObject({ code: "COLLECTION_CHANGED" });
  });

  it("treats missing and empty search alike but not an explicitly empty revision", async () => {
    const f = fixture();
    const first = await f.service.list(query);
    expect((await f.service.list({ ...query, search: "", revision: first.revision })).revision).toBe(first.revision);
    await expect(f.service.list({ ...query, revision: "" })).rejects.toMatchObject({ code: "COLLECTION_CHANGED" });
  });

  it.each(["title", "pack", "owner", "timestamp", "sort-order", "workflow-id"])("rejects old revisions after a %s change", async field => {
    const f = fixture();
    f.rows.splice(0, f.rows.length, item("first", 20), item("last", 10));
    const first = await f.service.list({ ...query, pageSize: 1 });
    if (field === "title") f.rows[1].title = "Renamed";
    if (field === "pack") f.rows[1].packId = "New:Pack";
    if (field === "owner") f.rows[1].ownerId = "New:Owner";
    if (field === "timestamp") f.rows[1].updatedAt = 11;
    if (field === "sort-order") f.rows[1].updatedAt = 30;
    if (field === "workflow-id") f.rows[1].workflowId = "last-renamed";
    await expect(f.service.list({ ...query, page: 2, pageSize: 1, revision: first.revision }))
      .rejects.toMatchObject({ code: "COLLECTION_CHANGED" });
    expect((await f.service.list(query)).revision).not.toBe(first.revision);
  });

  it("ignores nonmatching/older duplicate changes and source row order, not matched metadata", async () => {
    const f = fixture();
    const matching = item("match", 20, "Invoice");
    f.rows.splice(0, f.rows.length, item("excluded", 100), matching, item("match", 1));
    const first = await f.service.list({ ...query, search: "invoice" });
    f.rows[0].updatedAt = 200;
    f.rows[0].packId = "irrelevant";
    f.rows[2].title = "older duplicate changed";
    f.rows.reverse();
    expect(await f.service.list({ ...query, search: "invoice", revision: first.revision }))
      .toEqual({ items: [matching], total: 1, page: 1, pageSize: 100, revision: revisionFor([matching], identity.userId, team.id, "invoice") });
  });

  it.each(["bots", "grants"])("rejects an old revision when live %s access becomes empty", async source => {
    const f = fixture();
    const first = await f.service.list(query);
    if (source === "bots") f.bots.listAccessibleBots.mockResolvedValue([]);
    else f.rows.splice(0);
    await expect(f.service.list({ ...query, revision: first.revision })).rejects.toMatchObject({ code: "COLLECTION_CHANGED" });
    expect((await f.service.list(query)).revision).toBe(revisionFor([]));
  });

  it("prioritizes live forbidden membership over a stale revision", async () => {
    const f = fixture();
    const first = await f.service.list(query);
    f.spaces.listAccessibleSpaces.mockResolvedValue([]);
    await expect(f.service.list({ ...query, revision: first.revision })).rejects.toMatchObject({ code: "SPACE_FORBIDDEN" });
    expect(f.bots.listAccessibleBots).toHaveBeenCalledTimes(1);
    expect(f.reader.listForBots).toHaveBeenCalledTimes(1);
  });

  it.each(["spaces", "bots", "reader"] as const)("sanitizes actual domain-error instances thrown by the %s provider", async source => {
    const f = fixture();
    const first = await f.service.list(query);
    for (const code of ["SPACE_FORBIDDEN", "COLLECTION_CHANGED"] as const) {
      const failure = new SpaceWorkflowError(code);
      if (source === "spaces") f.spaces.listAccessibleSpaces.mockRejectedValue(failure);
      if (source === "bots") f.bots.listAccessibleBots.mockRejectedValue(failure);
      if (source === "reader") f.reader.listForBots.mockRejectedValue(failure);
      await expect(f.service.list({ ...query, revision: first.revision }))
        .rejects.toMatchObject({ code: "DEPENDENCY_UNAVAILABLE", message: "Workflow dependencies are unavailable" });
    }
  });

  it.each(["spaces", "bots", "reader"] as const)("fails closed on %s plugin failure instead of returning empty success", async source => {
    const f = fixture();
    const failure = new Error("SQL credentials: private internal data");
    if (source === "spaces") f.spaces.listAccessibleSpaces.mockRejectedValue(failure);
    if (source === "bots") f.bots.listAccessibleBots.mockRejectedValue(failure);
    if (source === "reader") f.reader.listForBots.mockRejectedValue(failure);
    await expect(f.service.list(query)).rejects.toMatchObject({ code: "DEPENDENCY_UNAVAILABLE" });
    await expect(f.service.list(query)).rejects.not.toThrow(/credentials|private/);
    if (source === "spaces") expect(f.bots.listAccessibleBots).not.toHaveBeenCalled();
    if (source !== "reader") expect(f.reader.listForBots).not.toHaveBeenCalled();
  });

  it("does not mistake a dependency's SPACE_FORBIDDEN-shaped error for its own membership decision", async () => {
    const f = fixture();
    f.bots.listAccessibleBots.mockRejectedValue(Object.assign(new Error("provider denied"), { code: "SPACE_FORBIDDEN" }));
    await expect(f.service.list(query)).rejects.toMatchObject({ code: "DEPENDENCY_UNAVAILABLE" });
  });
});
