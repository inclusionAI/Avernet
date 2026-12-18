import { parse } from "unbash";
import { literalShellWord } from "./session-argument-evidence.js";
import type { McpSchemaOrigin } from "./agent-tools/mcp-schema.js";

type Row = Record<string, unknown>;
function row(value: unknown): Row {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Row : {};
}
function path(value: unknown): value is string {
  return typeof value === "string" && value.startsWith("/") && value.length <= 1024
    && !/[\u0000-\u001f\u007f]/u.test(value) && !value.split("/").some(part => part === "." || part === "..");
}

// Interpret a recorded command as data. Compound commands and environment
// overrides do not establish the plain mcporter invocation's context.
function invocation(source: unknown, server: string, tool?: string) {
  if (typeof source !== "string") return;
  // Unsupported shell syntax can disqualify another candidate, but a text
  // match must never establish where a tool actually ran.
  const uncertain = source.includes("mcporter") && source.includes(server)
    && (tool === undefined || source.includes(tool) || source.includes("list")) ? "unresolved" as const : undefined;
  if (source.length > 32_768) return uncertain;
  try {
    const script = parse(source);
    const cmd = script.commands[0]?.command;
    if (script.errors?.length || script.commands.length !== 1 || cmd?.type !== "Command"
      || cmd.name?.value !== "mcporter") return uncertain;
    const args = cmd.suffix.map(arg => arg.type === "Word" ? literalShellWord(arg) : undefined);
    if (args.includes(undefined)) return uncertain;
    const list = args[0] === "list" && args[1] === server && (tool === undefined || args.includes("--json"));
    const positionalTool = tool === undefined
      ? args[1]?.startsWith(server + ".") && /^[A-Za-z0-9_:-]+$/.test(args[1].slice(server.length + 1))
      : args[1] === server + "." + tool;
    const call = args[0] === "call" && (positionalTool
      || args.includes("--server") && args[args.indexOf("--server") + 1] === server
      && args.includes("--tool") && (tool === undefined ? !!args[args.indexOf("--tool") + 1] : args[args.indexOf("--tool") + 1] === tool));
    if (!list && !call) {
      // A literal, unambiguous target for another tool cannot invalidate this one.
      const positional = args[1] && !args[1].startsWith("--");
      const named = ["--server", "--tool"].every(flag => {
        const index = args.indexOf(flag);
        return index >= 0 && index === args.lastIndexOf(flag) && args[index + 1]
          && !args[index + 1]!.startsWith("--");
      });
      if (args[0] === "list" && positional && args[1] !== server
        || args[0] === "call" && (positional && args[1]!.includes(".")
          && !args.includes("--server") && !args.includes("--tool") || !positional && named)) return;
      return uncertain;
    }
    if (cmd.prefix.length || ["--server", "--tool"].some(flag => args.indexOf(flag) !== args.lastIndexOf(flag))) return "unresolved";
    if (call && positionalTool && (args.includes("--server") || args.includes("--tool"))) return "unresolved";
    // Accept only flags that cannot replace the server transport or config context.
    const flags = args.filter(arg => arg?.startsWith("--"));
    if (flags.some(flag => !["--schema", "--json", "--config", "--server", "--tool", "--args", "--output", "--timeout"].includes(flag!))) return "unresolved";
    const configIndex = args.indexOf("--config");
    const explicit = configIndex >= 0 ? args[configIndex + 1] : undefined;
    if (configIndex >= 0 && (!path(explicit) || args.lastIndexOf("--config") !== configIndex)) return "unresolved";
    return { list, explicit };
  } catch { return uncertain; }
}

// A clipped tools array can still identify its catalog's source.
function catalogPath(content: unknown, server: string): string | null | undefined {
  const parts = typeof content === "string" ? [content] : Array.isArray(content)
    ? content.filter(part => row(part).type === "text").map(part => row(part).text) : [];
  for (const text of parts) {
    if (typeof text !== "string") continue;
    const tools = /,\s*"tools"\s*:\s*\[/u.exec(text);
    if (!tools) continue;
    try {
      const head = JSON.parse(text.slice(0, tools.index) + "}");
      if (head?.mode === "server" && head.status === "ok" && head.name === server
        && head.source !== undefined) {
        // An observed unsupported source must not become automatic cwd discovery.
        return head.source?.kind === "local" && path(head.source.path) ? head.source.path : null;
      }
    } catch { continue; }
  }
}

// OpenClaw can omit cwd from both the invocation and the failed exec result.
// Only the first physical line of this same audited transcript is a session header.
function sessionDirectory(receipts: readonly unknown[]): string | undefined {
  const directories = new Set<string>();
  for (const receipt of receipts) {
    const { messages, session_id } = row(receipt);
    if (!Array.isArray(messages) || typeof session_id !== "string" || !session_id) continue;
    for (const item of messages) {
      const record = row(row(item).record);
      if (row(item).line_no !== 1 || record.type !== "session" || record.id !== session_id) continue;
      if (!path(record.cwd)) return;
      directories.add(record.cwd);
    }
  }
  return directories.size === 1 ? [...directories][0] : undefined;
}

// Join calls to their own tool results across pages of the same original session.
export function originalMcpOrigin(receipts: readonly unknown[], server: string, tool?: string): McpSchemaOrigin | undefined {
  const messages = receipts.flatMap(receipt => [row(receipt).messages, row(receipt).failure_context])
    .flatMap(items => Array.isArray(items) ? items.map(item => row(row(item).record)) : []);
  const defaultCwd = tool === undefined ? sessionDirectory(receipts) : undefined;
  const calls = new Map<string, { list: boolean; explicit?: string; cwd?: string }>();
  for (const record of messages) {
    const msg = row(record.message);
    if (msg.role !== "assistant" || !Array.isArray(msg.content)) continue;
    for (const part of msg.content) {
      const b = row(part);
      const oc = b.type === "toolCall" && b.name === "exec", cc = b.type === "tool_use" && b.name === "Bash";
      if ((!oc && !cc) || typeof b.id !== "string") continue;
      const args = row(oc ? b.arguments : b.input);
      const command = invocation(args.command, server, tool);
      if (!command) continue;
      if (command === "unresolved" || args.env !== undefined) return;
      const cwd = args.workdir ?? record.cwd ?? (oc ? defaultCwd : undefined);
      if (cwd !== undefined && !path(cwd)) return;
      calls.set(b.id, { ...command, cwd });
    }
  }
  const origins = new Map<string, McpSchemaOrigin>();
  const unbound = new Set(calls.keys());
  let unsupportedSource = false;
  function collect(id: unknown, content: unknown, failed: boolean, resultCwd?: unknown) {
    const call = typeof id === "string" ? calls.get(id) : undefined;
    if (!call) return;
    const source = call.list && !failed ? catalogPath(content, server) : undefined;
    if (source === null) {
      unsupportedSource = true;
      return;
    }
    const cwd = path(resultCwd) ? resultCwd : call.cwd;
    const project = source?.endsWith("/config/mcporter.json") ? source.slice(0, -"/config/mcporter.json".length) || "/" : undefined;
    if (call.explicit && source && source !== call.explicit) return;
    const origin = call.explicit ? (cwd ? { explicit: call.explicit, cwd } : undefined)
      : project && (!cwd || cwd === project) ? { source }
      : cwd ? { cwd, source } : undefined;
    if (origin) {
      unbound.delete(String(id));
      origins.set(JSON.stringify(origin), origin);
    }
  }
  for (const record of messages) {
    const msg = row(record.message);
    if (msg.role === "toolResult" && msg.toolName === "exec") {
      collect(msg.toolCallId, msg.content, msg.isError === true, row(msg.details).cwd);
    } else if (msg.role === "user" && Array.isArray(msg.content)) {
      for (const part of msg.content) if (part?.type === "tool_result") collect(part.tool_use_id, part.content, part.is_error === true);
    }
  }
  if (unsupportedSource || unbound.size) return;
  const candidates = [...origins.values()];
  if (candidates.length === 1) return candidates[0];
  // A failed call may only establish cwd, while its catalog also proves a source.
  const strong = candidates.filter(candidate => candidate.source);
  if (strong.length !== 1) return;
  const [catalog] = strong;
  const cwd = catalog.cwd ?? (catalog.source!.slice(0, -"/config/mcporter.json".length) || "/");
  if (candidates.every(candidate => candidate === catalog || !candidate.explicit && !candidate.source && candidate.cwd === cwd)) return catalog;
}
