import { expect, it, vi } from "vitest";
import type { BotRuntime } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { inspectOutputLimit, increaseOutputLimit, outputOperation, validateOutputChange } from "../teclaw-output-limit.js";
import { validateRecoveryAction } from "../action-scope.js";

const target = { environment: "prod" as const, ownerId: "owner", botId: "test", activeEngine: "teclaw",
  bindingId: "binding", provider: "teclaw", deviceId: "device" };
const original = { selected_model: "m", model_config: { max_output_tokens: 4096, max_input_bytes: 30000 } };
async function setup() {
  const request = vi.fn<BotRuntime["request"]>().mockResolvedValue({ status: 200, body: original });
  const runtime = { request } as unknown as BotRuntime;
  const { configRevision } = await inspectOutputLimit(runtime, target);
  const scope = { operation: outputOperation, target: configRevision, from: 4096, to: 8192 };
  const dispatch = vi.fn(async () => {});
  request.mockClear();
  return { request, scope, dispatch, run: (revalidate = async () => {}) => increaseOutputLimit(runtime, target, scope, revalidate, dispatch) };
}

it.each([0, -2, 4096, 8192.1, "8192", 2 ** 32])("rejects an invalid new limit %s", async to => {
  const { scope } = await setup();
  expect(() => validateOutputChange({ ...scope, to } as typeof scope)).toThrow();
});
it("rejects an alternate command, file write or operation object under the limit scope", async () => {
  const { scope } = await setup();
  for (const override of [{ command: "true" }, { engineOperation: { method: "POST" as const, path: "/api/v1/file/upload" } },
    { operation: { type: "other" } }]) {
    expect(() => validateRecoveryAction({ ...override, operationScope: scope, actionId: "1", summary: "", risk: "",
      verification: "", rollback: null })).toThrow();
  }
});
it.each([null, { data: original }, { selected_model: "changed" }, { model_config: null },
  { model_config: { max_output_tokens: "8192" } }, { channels: { client_secret: "***" } }])(
  "never uploads a changed or unsafe file (%#)", async body => {
    const { run, dispatch, request } = await setup();
    request.mockResolvedValueOnce({ status: 200, body });
    await expect(run()).rejects.toThrow();
    expect(dispatch).not.toHaveBeenCalled();
    expect(request).toHaveBeenCalledTimes(1);
  });
it("does not retry a failed reconcile or claim success on a stale readback", async () => {
  for (const success of [false, true]) {
    const { run, request, dispatch } = await setup();
    request.mockResolvedValueOnce({ status: 200, body: original })
      .mockResolvedValueOnce({ status: 200, body: original })
      .mockResolvedValueOnce({ status: 200, body: { success } });
    expect(await run()).toMatchObject({ status: "unknown" });
    expect(dispatch).toHaveBeenCalledOnce();
    expect(request.mock.calls.filter(([call]) => !!call.upload)).toHaveLength(1);
  }
});

it("stops when an administrator changes the model during the final target check", async () => {
  const { request, run, dispatch } = await setup();
  const changed = { ...original, selected_model: "new-model" };
  await expect(run(async () => {
    request.mockResolvedValue({ status: 200, body: changed });
  })).rejects.toMatchObject({ status: 409 });
  expect(dispatch).not.toHaveBeenCalled();
  expect(request.mock.calls.map(([call]) => call.path)).toEqual(["/api/v1/file/read", "/api/v1/file/read"]);
});
