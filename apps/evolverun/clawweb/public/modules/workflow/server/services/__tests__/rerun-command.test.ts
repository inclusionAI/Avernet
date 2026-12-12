// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { InvalidRecoveryLaunchInput, resolveRecoveryRerunCommand, resolveRerunCommand } from "../rerun-command.js";

function resolve(overrides: Partial<Parameters<typeof resolveRecoveryRerunCommand>[0]> = {}) {
  return resolveRecoveryRerunCommand({ workflowId: "workflow-1", inputJson: null, paramsJson: null,
    lookupBoundCommands: async () => ["workflow-alias"], markers: {}, ...overrides });
}

describe("strict run replay command", () => {
  it("emits the TaskGuard wire format without shell escaping, option ambiguity, or data coercion", async () => {
    const params = { identifier: "00001234", enabled: "false", count: "1.2", message: 'hello "中文" \\ a\tb',
      notes: '{"array":[2,true]}', apostrophe: "'literal'", "dash-option": "-one", "schema.name": "text" };
    const message = "first  line --not-a-flag and 'quotes'";
    const lookup = vi.fn(async () => ["workflow-alias"]);
    const command = await resolve({ paramsJson: JSON.stringify(params), inputJson: JSON.stringify({ command: null, message }), lookupBoundCommands: lookup });
    // Paired with the TaskGuard parser contract; do not import across packages.
    expect(command).toBe(String.raw`/workflow run workflow-1 --identifier 00001234 --enabled false --count 1.2 --message "hello \"中文\" \\ a${"\t"}b" --notes "{\"array\":[2,true]}" --apostrophe 'literal' --dash-option -one --schema.name text "first  line --not-a-flag and 'quotes'"`);
    expect(lookup).not.toHaveBeenCalled();
  });

  it("allows a legacy embedded params snapshot if it is the only recorded params object", async () => {
    expect(await resolve({ inputJson: '{"params":{"example":"legacy"}}' })).toBe("/workflow run workflow-1 --example legacy");
    await expect(resolve({ inputJson: '{"params":{"example":"legacy"}}', paramsJson: '{"example":"different"}' }))
      .rejects.toThrow(InvalidRecoveryLaunchInput);
  });

  it("reconstructs a TaskGuard plain-text launch without forwarding the legacy internal checkpoint", async () => {
    const params = { account: "0001" };
    const cmd = await resolve({ inputJson: JSON.stringify({ command: "a sample task", message: "a sample task", params }),
      paramsJson: JSON.stringify({ ...params, _clawmind_state: { private: "checkpoint" } }) });
    expect(cmd).toBe('/workflow run workflow-1 --account 0001 "a sample task"');
    expect(cmd).not.toContain("checkpoint");
  });

  it("recovers named params and the message from TaskGuard's synthetic facade display", async () => {
    const params = { account: "alpha", region: "42", notes: 'folder "quoted" \\ sample' };
    const message = "inspect  this request";
    const command = `/workflow-alias ${Object.values(params).join(" ")}`;
    const inputJson = JSON.stringify({ command, message, digest: "fixture", fileCount: 0, hasMessage: true });
    const lookup = vi.fn(async () => []);
    const result = await resolve({ triggeredBy: "facade:workflow-alias", inputJson, paramsJson: JSON.stringify(params), lookupBoundCommands: lookup });
    expect(result).toBe(String.raw`/workflow run workflow-1 --account alpha --region 42 --notes "folder \"quoted\" \\ sample" "inspect  this request"`);
    expect(lookup).not.toHaveBeenCalled(); // The current alias is not the launch target.
    await expect(resolve({ inputJson, paramsJson: JSON.stringify(params) })).rejects.toThrow(InvalidRecoveryLaunchInput);
  });

  it("uses a bare synthetic facade display only with the structured launch evidence", async () => {
    const result = await resolve({ triggeredBy: "facade:workflow-alias", paramsJson: "{}",
      inputJson: '{"command":"/workflow-alias","message":"check this fixture","fileCount":0,"hasMessage":true}' });
    expect(result).toBe('/workflow run workflow-1 "check this fixture"');
    await expect(resolve({ triggeredBy: "facade:workflow-alias", inputJson: '{"command":"/workflow-alias","message":"check this fixture","fileCount":0}' }))
      .rejects.toThrow(InvalidRecoveryLaunchInput);
  });

  it("does not execute slash text from a TaskGuard workflow display as a control action", async () => {
    const message = "/example payload";
    const inputJson = JSON.stringify({ command: message, message, fileCount: 0, hasMessage: true });
    const result = await resolve({ triggeredBy: "workflow", inputJson, paramsJson: "{}" });
    expect(result).toBe('/workflow run workflow-1 "/example payload"');
    await expect(resolve({ inputJson, paramsJson: "{}" })).rejects.toThrow(InvalidRecoveryLaunchInput);
  });

  it.each([
    [null, null], ["{}", "{}"], ['{"digest":"fixture","fileCount":0}', null], ['{"command":null}', '{}'],
    ['{"message":null,"fileCount":0}', '{"_clawmind_state":{"workflowId":"workflow-1"}}'],
  ])("rejects absent or incidental launching data: %j %j", async (inputJson, paramsJson) => {
    await expect(resolve({ inputJson, paramsJson })).rejects.toThrow(InvalidRecoveryLaunchInput);
  });

  it.each([
    { inputJson: '{"message":null,"params":{},"digest":"fixture","fileCount":0}', paramsJson: "{}" },
    { triggeredBy: "facade:workflow-alias", inputJson: '{"command":"/workflow-alias","message":null,"fileCount":0,"hasMessage":false}', paramsJson: "{}" },
    { inputJson: '{"command":"/workflow run workflow-1"}' },
  ])("allows an explicitly recorded empty launch: %j", async recorded => {
    expect(await resolve(recorded)).toBe("/workflow run workflow-1");
  });

  it.each([
    { paramsJson: '{"account":"different"}' },
    { inputJson: '{"command":"/workflow run workflow-1 --account alpha original","message":"different"}' },
    { inputJson: '{"command":"/workflow run workflow-1 --account alpha original","params":{"account":"different"}}' },
    { inputJson: '{"command":"/workflow run workflow-1 --account alpha original","params":{"account":"alpha"}}', paramsJson: '{}' },
  ])("does not let an explicit command override conflicting launch data: %j", async recorded => {
    await expect(resolve({ inputJson: '{"command":"/workflow run workflow-1 --account alpha original"}', ...recorded }))
      .rejects.toThrow(InvalidRecoveryLaunchInput);
  });

  it("rejects a synthetic command whose structured launch had files that cannot be recovered", async () => {
    await expect(resolve({ triggeredBy: "facade:workflow-alias", paramsJson: '{"account":"alpha"}',
      inputJson: '{"command":"/workflow-alias alpha","message":null,"fileCount":1,"hasMessage":false}' }))
      .rejects.toThrow(InvalidRecoveryLaunchInput);
  });

  it.each([7, true, false, null, [], { nested: "secret" }, "", "--app", "line\nbreak", "\u0000", "\ud800"])(
    "rejects params not faithfully representable in the command grammar: %j", async value => {
      await expect(resolve({ paramsJson: JSON.stringify({ example: value }) })).rejects.toThrow(InvalidRecoveryLaunchInput);
    },
  );

  it.each(["debug", "file", "chat-inject-level", "chatInjectLevel", "run-env", "run-tag", "__proto__", "--flag", "unsafe key", "param=alias"])(
    "does not reinterpret recorded business parameter %s as a launcher option", async key => {
      await expect(resolve({ paramsJson: JSON.stringify({ [key]: "value" }) })).rejects.toThrow(InvalidRecoveryLaunchInput);
    },
  );

  it.each(["unknown", "[]", '{"command":false}', '{"command":""}', '{"command":"not a slash"}',
    '{"message":["noisy"]}', '{"message":"--debug"}', '{"fileCount":1}', '{"command":"/workflow run workflow-1","fileCount":1}',
    '{"command":"/unconfirmed run workflow-1"}', '{"command":"/workflow retry --node n"}', '{"command":"/workflow run wrong"}',
    '{"command":"/workflow-alias run wrong"}', '{"command":"/workflow-alias confirm approval"}', '{"command":"/workflow-alias"}',
    '{"command":"/workflow run workflow-1 --key"}', '{"command":"/workflow run workflow-1 --key \\""}',
  ])("does not silently replace invalid input %j with default invocation", async inputJson => {
    await expect(resolve({ inputJson })).rejects.toThrow(InvalidRecoveryLaunchInput);
  });

  it.each(["", "null", "[\"recorded\"]", "{malformed diagnostic}"])("rejects invalid persisted params object %j", async paramsJson => {
    await expect(resolve({ paramsJson })).rejects.toThrow(InvalidRecoveryLaunchInput);
  });

  it("replays a recorded invocation with the canonical facade binding and release flags intact", async () => {
    const command = '/workflow-alias run workflow-1 --tag release-2 --file "one path" --chat-inject-level=perf --debug';
    const result = await resolve({ inputJson: JSON.stringify({ command, fileCount: 1 }) });
    expect(result).toBe(command);
  });

  it("pins OpenClaw facade launches to the verified workflow without changing the parsed arguments", async () => {
    const command = '/workflow-alias run workflow-1 --tag release-2 --file "one path" --chat-inject-level=perf --debug';
    expect(await resolve({ pinWorkflowId: true, inputJson: JSON.stringify({ command, fileCount: 1 }) }))
      .toBe(command.replace('/workflow-alias', '/workflow'));
    const implicit = '/workflow-alias run --account alpha "an input"';
    expect(await resolve({ pinWorkflowId: true, inputJson: JSON.stringify({ command: implicit, message: 'an input' }) }))
      .toBe('/workflow run workflow-1 --account alpha "an input"');
    await expect(resolve({ pinWorkflowId: true, inputJson: JSON.stringify({ command }), lookupBoundCommands: async () => [] }))
      .rejects.toThrow(InvalidRecoveryLaunchInput);
  });

  it("replays an explicit launch when its parsed input agrees with the structured snapshots", async () => {
    const command = '/workflow run workflow-1 --account alpha "inspect  this fixture"';
    const params = { account: "alpha" };
    expect(await resolve({ inputJson: JSON.stringify({ command, params, message: "inspect  this fixture", fileCount: 0 }),
      paramsJson: JSON.stringify({ ...params, _clawmind_state: { workflowId: "workflow-1" } }) })).toBe(command);
  });

  it("rejects a facade verb when quoting makes its default-workflow rewrite ambiguous", async () => {
    await expect(resolve({ inputJson: JSON.stringify({ command: '/workflow-alias r"un" --account alpha' }) }))
      .rejects.toThrow(InvalidRecoveryLaunchInput);
  });

  it("leaves the existing auto-heal resolver and fallback facade behavior intact", async () => {
    const lookupBoundCommand = vi.fn(async () => "workflow-alias");
    expect(await resolveRerunCommand({ inputJson: JSON.stringify({ message: "a legacy prompt", params: { example: 42 } }),
      workflowId: "workflow-1", lookupBoundCommand })).toBe("/workflow-alias a legacy prompt");
    expect(await resolveRerunCommand({ inputJson: "{legacy bad json", workflowId: "workflow-1", lookupBoundCommand })).toBe("/workflow run workflow-1");
  });
});
