import { createHmac } from "node:crypto";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { EvolveRepository } from "../../../repositories/evolve-repository.js";
import { watchDelegation } from "../rsi-sync.js";

const delegation = () => ({ run: "a".repeat(32), deadline: Math.floor(Date.now() / 1000) + 600 });
const task = { task_id: "one", status: "running" };
const repo = {
  findTask: async () => task,
  listSteps: async () => [{ step_type: "plan", status: "running", step_id: "s" }],
} as unknown as EvolveRepository;

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubEnv("CLAWWEB_RSI_CALLBACK_BASE", "http://localhost");
  vi.stubEnv("SERVER_ENV", "pre");
  vi.stubEnv("CLAWWEB_RSI_GRANT_KEY", "test");
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

it("waits for durable acceptance, starts once and stops on cancellation", async () => {
  const actions = ["wait", "continue", "stop"];
  const send = vi.fn(async () => ({ ok: true, json: async () => ({ action: actions.shift() }) }));
  vi.stubGlobal("fetch", send);
  const start = vi.fn(async () => {});
  const stop = vi.fn(async () => {});
  watchDelegation(repo, "one", delegation(), stop, start);
  await vi.advanceTimersByTimeAsync(1000);
  expect(start).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(30000);
  expect(start).toHaveBeenCalledTimes(1);
  expect(stop).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledTimes(3);
  const request = vi.mocked(fetch).mock.calls[0]![1]!;
  const key = createHmac("sha256", "test").update("rsi-callback-v1").digest();
  const signature = createHmac("sha256", key).update(delegation().run + "\n" + request.body).digest("hex");
  expect(request.headers).toMatchObject({ "X-RSI-Callback": signature });
});

it("releases the watcher after terminal acknowledgement", async () => {
  const send = vi.fn(async () => ({ ok: true, json: async () => ({ action: "ack" }) }));
  vi.stubGlobal("fetch", send);
  const failed = { ...repo, findTask: async () => ({ ...task, status: "failed" }) } as unknown as EvolveRepository;
  for (let n = 0; n < 2; n++) {
    watchDelegation(failed, "finished", delegation(), vi.fn());
    await vi.advanceTimersByTimeAsync(20000);
  }
  expect(send).toHaveBeenCalledTimes(2);
});
