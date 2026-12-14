import { expect, it } from "vitest";
import { originalMcpOrigin } from "../session-mcp-source.js";

const command = "mcporter list demo --schema --json";
const source = "/projects/example/config/mcporter.json";
const header = (path: string) => JSON.stringify({ mode: "server", name: "demo", status: "ok",
  source: { kind: "local", path }, tools: [] }).slice(0, -2);
const page = (message: unknown, cwd?: string) => ({ messages: [{ record: { message, cwd } }] });
const call = page({ role: "assistant", content: [{ type: "toolCall", name: "exec", id: "one", arguments: { command } }] });
const result = (path: string, id = "one") => page({ role: "toolResult", toolName: "exec", toolCallId: id,
  content: [{ type: "text", text: header(path) }] });
const resolve = (...reads: unknown[]) => originalMcpOrigin(reads, "demo", "read");

it("joins original calls to clipped catalog headers, including across pages and a final empty read", () => {
  expect(resolve(call, result(source), { messages: [] })).toEqual({ source });
  expect(resolve(call, result(source, "unrelated"))).toBeUndefined();
  expect(resolve(call, result(source), result("/other/config/mcporter.json"))).toBeUndefined();
  expect(resolve(call, result("/home/admin/.mcporter/mcporter.json"))).toBeUndefined();
  expect(resolve(call, page({ role: "assistant", content: header(source) }))).toBeUndefined();
});

it("supports Claude Code's working directory and an explicit config from a failed original call", () => {
  const original = (command: string) => page({ role: "assistant", content: [
    { type: "tool_use", name: "Bash", id: "two", input: { command } }] }, "/project");
  const output = page({ role: "user", content: [{ type: "tool_result", tool_use_id: "two", is_error: true, content: "invalid argument" }] });
  expect(resolve(original("mcporter call demo.read"), output)).toEqual({ cwd: "/project" });
  expect(resolve(original("mcporter call demo.read --config /etc/custom.json"), output)).toEqual({ explicit: "/etc/custom.json" });
  expect(resolve(original("cd /other && mcporter call demo.read"), output)).toBeUndefined();
});

it("combines a matching cwd with the catalog and ignores temporary transports", () => {
  const exec = (command: string) => page({ role: "assistant", content: [{ type: "toolCall", name: "exec",
    id: "business", arguments: { command, workdir: "/projects/example" } }] });
  const failed = page({ role: "toolResult", toolName: "exec", toolCallId: "business", isError: true, content: [] });
  expect(resolve(call, result(source), exec("mcporter call demo.read"), failed)).toEqual({ source });
  expect(resolve(exec("mcporter call --server demo --tool read --http-url http://localhost"), failed)).toBeUndefined();
  for (const command of ["mcporter call --server demo --tool read --http-url http://localhost",
    "cd /other && mcporter call demo.read", "MCPORTER_CONFIG=/other.json mcporter call demo.read"]) {
    expect(resolve(call, result(source), exec(command), failed)).toBeUndefined();
  }
});
