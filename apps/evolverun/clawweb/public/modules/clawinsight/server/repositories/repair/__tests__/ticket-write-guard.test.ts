import Database from "better-sqlite3";
import { afterEach, beforeEach, expect, it } from "vitest";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { DistributedLockRepository } from "@avernet/clawweb-shared/server/repositories/distributed-lock-repository";
import { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import { AgentToolCallRepository } from "../agent-tool-call-repository.js";
import { guardTicketWrite } from "../ticket-write-guard.js";

let db: SqliteDatabase;
const store = (repair=true) => new AgentToolCallRepository(db, repair?"runtime_repair":"session_recovery", guardTicketWrite);
const digest = "a".repeat(64);

beforeEach(async () => {
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
});
afterEach(async () => { await db.close(); });

async function task(taskId: string, ticket = true, fingerprint = "same", environment = "pre") {
  const stepId = "step-" + taskId, executionId = "exec-" + taskId;
  const config = {
    taskId, status: "running", phase: "assess", controlPlaneEnvironment: environment,
    request: {event_id:ticket?"event-"+taskId:taskId,target:{entity_id:"owner",bot_id:"bot",env:"prod"}},
    current: { stepId }, execution: { stepId, executionId }, authorizationScopeDigest: digest,
    runtimeTarget: { version: 1, fingerprint },
  };
  await new EvolveRepository(db).createTask({ taskId, taskName: taskId, taskType: ticket?"runtime_repair":"session_recovery",
    userId: "owner", botId: "bot", configJson: JSON.stringify(config), createdBy: "fixture" });
  return {
    ticket,
    approve: () => db.exec("UPDATE ce_tasks SET status='running', config_json=? WHERE task_id=?",
      [JSON.stringify({ ...config, phase: "apply", plan: { approvedAt: Date.now() } }), taskId]),
    input: { taskId, stepId, executionId, authorizationScopeDigest: digest, callId: "call-" + taskId,
      clientRequestId: "write-" + taskId, isWrite: true, toolName: "apply_action", operation: "file.write", request: {} },
  };
}

it.each([[true, true], [false, true], [true, false]])(
  "prevents an older approval overtaking a newer write (tickets %s and %s)", async (one, two) => {
    const older = await task("older", one), newer = await task("newer", two);
    const left = store(one), right = store(two);
    await newer.approve();
    const first = await right.createToolCall(newer.input);
    await older.approve();
    const blocked = async () => {
      await expect(left.createToolCall(older.input)).rejects.toMatchObject({ status: 409, code: "runtime_write_busy" });
      expect(await left.findToolCall(older.input.callId)).toBeNull();
    };
    await blocked();
    expect((await right.createToolCall(newer.input)).call.callId).toBe(first.call.callId);
    const lease = { ...newer.input, leaseOwner: "worker", now: 100, leaseExpiresAt: 110 };
    expect((await right.claimToolCall(lease))?.status).toBe("executing");
    await blocked();
    await right.completeToolCall({ ...lease, status: "succeeded", result: { ok: true } });
    expect((await left.createToolCall(older.input)).created).toBe(true);
  });

it("admits only one simultaneous writer and releases a canceled reservation", async () => {
  const a = await task("a"), b = await task("b");
  await a.approve(); await b.approve();
  const writes = await Promise.allSettled([store().createToolCall(b.input), store().createToolCall(a.input)]);
  expect(writes.filter(w => w.status === "fulfilled")).toHaveLength(1);
  const [winner, loser] = writes[0].status === "fulfilled" ? [b, a] : [a, b];
  expect((await store().cancelPendingToolCall(winner.input.callId, winner.input.executionId, digest, {}))?.outcome).toBe("completed");
  expect((await store().createToolCall(loser.input)).created).toBe(true);
});

it("isolates instances and control planes and keeps independent self-healing tasks unchanged", async () => {
  for (const row of [await task("self", false), await task("second", false),
    await task("other", true, "different"), await task("prod", true, "same", "prod")]) {
    await row.approve();
    expect((await store(row.ticket).createToolCall(row.input)).created).toBe(true);
  }
});


it("retains unknown writes until the matching receipt has a definitive outcome", async () => {
  const a = await task("a"), b = await task("b");
  await a.approve(); await b.approve();
  const ledger = store();
  const lease = { leaseOwner: "worker", now: 100, leaseExpiresAt: 110 };
  await ledger.createToolCall(a.input);
  await ledger.claimToolCall({ ...a.input, ...lease });
  await ledger.completeToolCall({ ...a.input, ...lease, status: "unknown", result: { dispatched: true } });
  async function reconcile(id: string, sourceToolCallId: string, outcome: string) {
    const input = { ...a.input, callId: id, clientRequestId: id, toolName: "reconcile_write", isWrite: false };
    await ledger.createToolCall(input);
    await ledger.claimToolCall({ ...input, ...lease });
    await ledger.completeToolCall({ ...input, ...lease, status: "succeeded", result: { sourceToolCallId, outcome } });
  }
  const blocked = () => expect(store().createToolCall(b.input)).rejects.toMatchObject({ code: "runtime_write_busy" });
  await blocked();
  await reconcile("other", "call-other", "applied");
  await blocked();
  await reconcile("unclear", a.input.callId, "unknown");
  await blocked();
  await reconcile("checked", a.input.callId, "not_applied");
  expect((await store().createToolCall(b.input)).created).toBe(true);
});

it("rolls back the reservation and ledger together if registration aborts", async () => {
  const a = await task("a"), b = await task("b");
  await a.approve(); await b.approve();
  await expect(db.transaction(async tx => {
    await new AgentToolCallRepository(tx, "runtime_repair", guardTicketWrite).createToolCall(a.input);
    throw new Error("abort registration");
  })).rejects.toThrow("abort registration");
  expect(await store().findToolCall(a.input.callId)).toBeNull();
  expect(await db.query("SELECT lock_id FROM clawweb_distributed_locks WHERE scene = 'recovery_environment_write'")).toEqual([]);
  expect((await store().createToolCall(b.input)).created).toBe(true);
});

it("respects a contended instance lock even before the other ledger insert is visible", async () => {
  const a = await task("a"), b = await task("b", true, "different");
  await a.approve(); await b.approve();
  const locks = new DistributedLockRepository(db);
  const lease = await locks.claim({ environment: "pre", scene: "recovery_environment_write",
    tenantId: "owner", resourceKey: "same", leaseMs: 30000 });
  expect(lease).not.toBeNull();
  await expect(store().createToolCall(a.input)).rejects.toMatchObject({ code: "runtime_write_busy" });
  expect(await store().findToolCall(a.input.callId)).toBeNull();
  expect((await store().createToolCall(b.input)).created).toBe(true);
  expect(await locks.release(lease!)).toBe(true);
  expect((await store().createToolCall(a.input)).created).toBe(true);
});

it("releases a verified non-delivery for a later diagnosis and separates different action targets", async () => {
  const prior = await task("prior"), later = await task("event-prior", false);
  await prior.approve(); await later.approve();
  const ledger = store();
  const lease = { leaseOwner: "worker", now: 100, leaseExpiresAt: 110 };
  const finish = async (toolName: string, status: "unknown" | "succeeded", result: object) => {
    const input = { ...prior.input, toolName, callId: toolName, clientRequestId: toolName,
      isWrite: toolName !== "reconcile_write", request: { approvedScope: { operation: "file.write", target: "/a" } } };
    await ledger.createToolCall(input);
    await ledger.claimToolCall({ ...input, ...lease });
    await ledger.completeToolCall({ ...input, ...lease, status, result });
  };
  await finish("retry_message", "unknown", {});
  await finish("reconcile_write", "succeeded", { sourceToolCallId: "retry_message", outcome: "not_applied" });
  await finish("apply_action", "succeeded", {});
  await db.exec("UPDATE ce_tasks SET status='completed' WHERE task_id='prior'");
  const current = JSON.parse((await db.query<{ config_json: string }>("SELECT config_json FROM ce_tasks WHERE task_id=?", [later.input.taskId]))[0].config_json);
  await guardTicketWrite(db, current, "retry_message",undefined,"session_recovery");
  const scope = (target: string) => JSON.stringify({ approvedScope: { operation: "file.write", target } });
  await expect(guardTicketWrite(db, current, "apply_action", scope("/a"),"session_recovery")).rejects.toMatchObject({ code: "related_repair" });
  await guardTicketWrite(db, current, "apply_action", scope("/b"),"session_recovery");
});
