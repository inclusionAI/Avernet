import { createHmac } from "node:crypto";
import type { EvolveRepository, EvolveStepRow, EvolveTaskRow } from "../../repositories/evolve-repository.js";
import { nativeResult } from "./rsi-result.js";

export type Delegation = { run: string; deadline: number };
const watching = new Set<string>();

export function snapshot(task: EvolveTaskRow, steps: EvolveStepRow[]) {
  const current = steps.at(-1);
  const body = { task_id: task.task_id, stage: current?.step_type ?? "accepted", step_id: current?.step_id };
  if (task.status === "completed") {
    try { return { ...body, ...nativeResult(task, steps), status: "completed" }; }
    catch { return { ...body, status: "failed", stage: "unconfirmed_bench" }; }
  }
  const status = ["canceled", "cancelled"].includes(task.status) ? "cancelled"
    : task.status === "failed" ? "failed" : "running";
  return { ...body, status };
}

export function callbackConfigured() {
  return Boolean(process.env.CLAWWEB_RSI_CALLBACK_BASE && grantKey());
}

function grantKey() {
  return process.env.SERVER_ENV === "dev" && process.env.CLAWWEB_SIMULATOR_SCHEMA_MODE === "baseline"
    ? process.env.CLAWWEB_SIM_RSI_TOKEN : process.env.CLAWWEB_RSI_GRANT_KEY;
}

async function notify(d: Delegation, body: object) {
  const base = process.env.CLAWWEB_RSI_CALLBACK_BASE;
  const key = grantKey();
  if (!base || !key) throw new Error("Missing RSI callback configuration");
  const raw = JSON.stringify(body);
  const signingKey = createHmac("sha256", key).update("rsi-callback-v1").digest();
  const signature = createHmac("sha256", signingKey).update(d.run + "\n" + raw).digest("hex");
  const response = await fetch(new URL("/api/internal/evolution/v1/runs/" + d.run + "/external-events", base), {
    method: "POST", body: raw, redirect: "error", signal: AbortSignal.timeout(5000),
    headers: { "Content-Type": "application/json", "X-RSI-Callback": signature },
  });
  if (!response.ok) throw new Error("RSI callback status " + response.status);
  return (await response.json() as { action: string }).action;
}

export function watchDelegation(repo: EvolveRepository, id: string, d: Delegation,
  stop: (step: EvolveStepRow) => Promise<void>, launch?: () => Promise<void>) {
  if (watching.has(id) || !/^[a-f0-9]{32}$/.test(d.run) || !Number.isSafeInteger(d.deadline)) return;
  watching.add(id);
  function finish() { watching.delete(id); }
  let last = "", version = 0;
  const startBy = Date.now() + 90000;
  async function sync() {
    let delay = launch ? 1500 : 15000;
    try {
      const task = await repo.findTask(id);
      if (!task) return finish();
      const steps = await repo.listSteps(id);
      const data = snapshot(task, steps);
      const raw = JSON.stringify(data);
      if (last !== raw) { version = Math.max(version + 1, Date.now()); last = raw; }
      const expired = Date.now() >= d.deadline * 1000 || (launch && Date.now() >= startBy);
      const action = expired ? "stop" : await notify(d, { ...data, version });
      if (action === "ack") return finish();
      if (action === "stop") {
        const current = steps.at(-1);
        if (data.status === "running" && current && ["created","dispatched","running","waiting_context"].includes(current.status)) {
          await stop(current);
        } else if (data.status === "running" && !current) {
          await repo.updateTaskState({ taskId: id, status: "failed", errorMessage: "RSI authorization ended before dispatch" });
        }
        return finish();
      }
      if (action === "continue" && launch) {
        const start = launch;
        launch = undefined;
        await start();
      }
    } catch (error) {
      console.warn("[rsi] synchronization failed", id, error instanceof Error ? error.message : "unknown");
      if (Date.now() > d.deadline * 1000 + 60000) return finish();
      delay = 5000;
    }
    setTimeout(() => void sync(), delay).unref();
  }
  void sync();
}
