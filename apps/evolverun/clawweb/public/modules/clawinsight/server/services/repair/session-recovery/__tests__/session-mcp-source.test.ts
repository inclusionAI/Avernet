import { expect, it } from "vitest";
import { originalMcpOrigin } from "../../common/session-mcp-source.js";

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
  expect(resolve(original("mcporter call demo.read --config /etc/custom.json"), output)).toEqual({ explicit: "/etc/custom.json", cwd: "/project" });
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


it.each(["import", "remote"])("does not replace an observed %s source with cwd discovery", kind => {
  const original = page({ role: "assistant", content: [{ type: "toolCall", name: "exec", id: "one",
    arguments: { command, workdir: "/projects/example" } }] });
  const unsupported = page({ role: "toolResult", toolName: "exec", toolCallId: "one", content: [
    { type: "text", text: JSON.stringify({ mode: "server", status: "ok", name: "demo",
      source: { kind, path: source }, tools: [] }) }] });
  expect(resolve(original, unsupported)).toBeUndefined();
  // A repeated page with a usable source cannot erase contradictory evidence.
  expect(resolve(original, result(source), unsupported)).toBeUndefined();
  expect(resolve(original, unsupported, result(source))).toBeUndefined();
});

it("can still use an observed cwd when the catalog omits its source", () => {
  const original = page({ role: "assistant", content: [{ type: "toolCall", name: "exec", id: "one",
    arguments: { command, workdir: "/projects/example" } }] });
  const output = page({ role: "toolResult", toolName: "exec", toolCallId: "one", content: [
    { type: "text", text: JSON.stringify({ mode: "server", status: "ok", name: "demo", tools: [] }) }] });
  expect(resolve(original, output)).toEqual({ cwd: "/projects/example" });
});

it.each([
  "mcporter call demo.read_other",
  "mcporter call --server demo --tool read_other",
  "mcporter call demo_other.read",
  "mcporter list demo_other --schema --json",
])("ignores a parsed command for another target: %s", command => {
  const other = page({ role: "assistant", content: [{ type: "toolCall", name: "exec", id: "other",
    arguments: { command, workdir: "/other" } }] });
  expect(resolve(call, result(source), other)).toEqual({ source });
});

it("requires the original cwd for an explicit config and rejects conflicting directories", () => {
  const command = "mcporter call demo.read --config /etc/custom.json";
  const original = (id: string, workdir?: string) => page({ role: "assistant", content: [
    { type: "toolCall", name: "exec", id, arguments: { command, workdir } }] });
  const output = (id: string) => page({ role: "toolResult", toolName: "exec", toolCallId: id, isError: true, content: [] });
  expect(resolve(original("one"), output("one"))).toBeUndefined();
  expect(resolve(original("one", "/a"), output("one"), original("two", "/b"), output("two"))).toBeUndefined();
});

it("binds listing to the original failed plain list command and matching receipt", () => {
  const original = (command: string) => page({ role: "assistant", content: [
    { type: "toolCall", name: "exec", id: "list", arguments: { command } }] });
  const failure = page({ role: "toolResult", toolName: "exec", toolCallId: "list", isError: true,
    details: { cwd: "/project" }, content: [{ type: "text", text: "Unknown MCP server" }] });
  const from = (command: string) => originalMcpOrigin([original(command), failure], "demo");
  expect(from("mcporter list demo --schema")).toEqual({ cwd: "/project" });
  expect(from("mcporter list demo --config /project/custom.json")).toEqual({ cwd: "/project", explicit: "/project/custom.json" });
  expect(from("mcporter list other --schema")).toBeUndefined();
  expect(from("mcporter list demo --http-url https://example.test")).toBeUndefined();
  expect(from("mcporter list demo --schema && true")).toBeUndefined();
  expect(from("mcporter call demo.search")).toEqual({ cwd: "/project" });
  expect(originalMcpOrigin([original("mcporter list demo --schema")], "demo")).toBeUndefined();
});

it("uses only the original OpenClaw session header for a listing with no per-command cwd", () => {
  const header = (id = "original", cwd = "/workspace", line_no = 1) => ({
    session_id: "original", messages: [{ line_no, record: { type: "session", id, cwd } }],
  });
  const original = page({ role: "assistant", content: [
    { type: "toolCall", name: "exec", id: "list", arguments: { command: "mcporter list demo --schema --json" } }] });
  const failed = page({ role: "toolResult", toolName: "exec", toolCallId: "list", content: "Unknown MCP server" });
  const from = (...headers: unknown[]) => originalMcpOrigin([...headers, original, failed], "demo");
  expect(from(header())).toEqual({ cwd: "/workspace" });
  expect(from(header("other"))).toBeUndefined();
  expect(from(header("original", "/workspace", 2))).toBeUndefined();
  expect(from(header(), header("original", "/other"))).toBeUndefined();
  expect(resolve(header(), original, failed)).toBeUndefined();
});
