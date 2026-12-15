import express from "express";
import { once } from "node:events";
import { expect, it, vi } from "vitest";
import { createRepairTicketRouter } from "../repair-v2.js";
import { parseTicket, recoveryLogWindow } from "../../services/repair/repair-v2/ticket.js";
import { TicketDelivery } from "../../services/repair/repair-v2/delivery.js";
import { parseRequest } from "../../services/repair/session-recovery/validation.js";
import type { RecoveryStoredTask } from "../../services/repair/session-recovery/task-contracts.js";

const input = { ticketId: "ticket-3", description: "无法查询", source: "feedback", occurredAt: 123,
  target: { bot_id: "bot", entity_id: "owner", env: "prod", engine: "OC" }, sessionKey: "agent:main:demo" };
const taskId = "SR-" + "1".repeat(48);
const task = { taskId, version: 4, phase: "assess", status: "running",
  request: parseTicket(input, "service"), timeline: [] } as unknown as RecoveryStoredTask;

it("keeps missing-session admission private and does not accept execution or callback overrides", () => {
  expect(() => parseRequest(task.request)).toThrow();
  const { ticket: _ticket, ...request } = task.request;
  expect(() => parseRequest({ ...request, session_key: undefined })).toThrow();
  for (const field of ["callbackUrl", "caller", "ticket", "execution_level", "command"]) {
    expect(() => parseTicket({ ...input, [field]: "override" }, "service")).toThrow();
  }
  expect(parseTicket(input, "other").delivery_key).not.toBe(task.request.delivery_key);
});

it("uses the ticket failure interval without changing the rolling diagnosis window", () => {
  const { occurredAt: _at, ...rest } = input;
  const request = parseTicket({ ...rest, timeRange: { from: 42000, to: 90000 } }, "service");
  expect(recoveryLogWindow(request, 100000000)).toEqual({ from: 42, to: 90 });
  expect(recoveryLogWindow({ ...request, ticket: undefined }, 100000000)).toEqual({ from: 13600, to: 100000 });
});

it("authorizes both operations, persists before ACK and returns only the caller's projection", async () => {
  let caller: string | undefined;
  const submit = vi.fn(async () => ({ task_id: taskId }));
  const app = express().use(createRepairTicketRouter({ publicBaseUrl: "https://host.example", caller: () => caller,
    api: { submit, find: async () => task } }));
  const server = app.listen(0, "127.0.0.1");
  try {
    await once(server, "listening");
    const url = "http://127.0.0.1:" + (server.address() as { port: number }).port + "/tickets";
    const post = () => fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(input) });
    expect((await post()).status).toBe(403);
    expect(submit).not.toHaveBeenCalled();
    caller = "service";
    expect((await post()).status).toBe(202);
    expect(submit).toHaveBeenCalledWith(task.request, expect.any(AbortSignal));
    const body = await (await fetch(url + "/" + taskId)).json();
    expect(body).toMatchObject({ taskId, version: 4, outcome: "processing" });
    expect(body).not.toHaveProperty("request");
    caller = "other";
    expect((await fetch(url + "/" + taskId)).status).toBe(404);
  } finally { server.close(); }
});

it("retries only the same committed ticket snapshot", async () => {
  vi.useFakeTimers();
  const callback = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValue(undefined);
  const delivery = new TicketDelivery("https://host.example", callback);
  try {
    delivery.send({ ...task, status: "waiting_owner" });
    await vi.advanceTimersByTimeAsync(60000);
    expect(callback).toHaveBeenCalledTimes(2);
    expect(callback.mock.calls[1]).toEqual(callback.mock.calls[0]);
  } finally { delivery.dispose(); vi.useRealTimers(); }
});
