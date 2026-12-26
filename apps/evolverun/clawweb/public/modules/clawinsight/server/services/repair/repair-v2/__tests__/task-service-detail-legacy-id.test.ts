import { expect, it, vi } from "vitest";
import { RepairTaskService } from "../task-service.js";
import { RuntimeTaskError } from "../../common/runtime-error.js";
import type { RuntimeRepairRepository } from "../../../../repositories/repair/runtime-repair-repository.js";
import type { RepairTask } from "../contracts.js";

// Regression shape from the retired full-repair flow: its task ids were
// `REPAIR-${randomUUID()}` and stale ticket links still reach the v2 detail
// endpoint. Those ids must answer with the explicit retired classification
// instead of the generic task-missing 404.
const LEGACY_ID = "REPAIR-1a2b3c4d-5e6f-4a1b-8c2d-3e4f5a6b7c8d";
const actor = { userId: "owner-1", isAdmin: false };

function service(find: (id: string) => Promise<RepairTask | null>) {
  const store = { find: vi.fn(find) } as unknown as RuntimeRepairRepository;
  return new RepairTaskService(
    store,
    undefined as never, // agent — not exercised by detail()
    undefined as never, // notifier
    undefined as never, // targets
    "prod",
    undefined as never, // monitoring
    undefined as never, // lookup
    0,
  );
}

async function rejection(find: (id: string) => Promise<RepairTask | null>, id: string) {
  return service(find).detail(id, actor).catch((error: unknown) => {
    expect(error).toBeInstanceOf(RuntimeTaskError);
    return error as RuntimeTaskError;
  });
}

it("classifies a legacy full-repair uuid as retired (410) without a store lookup", async () => {
  const find = vi.fn(async () => null);
  const error = await rejection(find as never, LEGACY_ID);
  expect(error.status).toBe(410);
  expect(error.code).toBe("repair_legacy_task_gone");
  expect(error.message).toContain("旧修复流程");
  expect(find).not.toHaveBeenCalled();
});

it("keeps ordinary not-found as 404 for well-formed but unknown RR ids", async () => {
  const error = await rejection(async () => null, "RR-" + "a".repeat(48));
  expect(error.status).toBe(404);
  expect(error.code).toBe("repair_not_found");
});

it("keeps 404 for REPAIR-prefixed literals that are not uuids", async () => {
  for (const id of ["REPAIR-OWNER", "REPAIR-example", "REPAIR-1a2b3c4d-5e6f-4a1b-8c2d-3e4f5a6b7c8X"]) {
    const error = await rejection(async () => null, id);
    expect(error.status).toBe(404);
    expect(error.code).toBe("repair_not_found");
  }
});

it("still enforces ownership on tasks the store does return", async () => {
  const task = {
    taskId: "RR-" + "b".repeat(48),
    request: { target: { entity_id: "owner-2", bot_id: "default" } },
  } as unknown as RepairTask;
  const foreign = await rejection(async () => task, task.taskId);
  expect(foreign.status).toBe(403);
  const own = await service(async () => task)
    .detail(task.taskId, { userId: "owner-2", isAdmin: false });
  expect(own.taskId).toBe(task.taskId);
});
