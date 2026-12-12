import { withRerunMarkers } from "./rerun-markers.js";

/**
 * Resolve the slash command for legacy auto-heal.
 *
 * Three sources, in priority order:
 *
 * 1. Treat the recorded display command (`input_json.command`) as replayable,
 *    for compatibility. Operator recovery uses the stricter resolver below.
 * 2. The workflow's facade binding plus the run's message, as
 *    `/<facade> <message>`. Cron, dashboard and gateway runs record no command,
 *    only a message and params.
 * 3. `/workflow run <workflowId>`, when the run records no message. This is the
 *    Bot's own documented invocation and the only form that runs a workflow
 *    without a task description.
 *
 * The distinction in (2) and (3) matters: a bare slash command is a help query
 * to the Bot, so it replies with the command's usage text and starts nothing.
 */

/** facade_bindings stores the bare name ("ids-log-self-audit"); the Bot expects a slash command. */
export function toSlashCommand(bound: string | null | undefined): string {
  const trimmed = bound?.trim() ?? "";
  if (!trimmed) return "";
  return trimmed.startsWith("/") ? trimmed : `/${trimmed}`;
}

function parseObject(json: string | null): Record<string, unknown> | null {
  if (json == null || json === "") return null;
  try {
    const value: unknown = JSON.parse(json);
    return value !== null && typeof value === "object" && !Array.isArray(value)
      ? value as Record<string, unknown>
      : null;
  } catch {
    return null;
  }
}

/**
 * Build the message body for a re-run.
 *
 * `lookupBoundCommand` is invoked only for a run that records a message but no
 * command, so the other two branches never pay for a binding query.
 */
export async function resolveRerunCommand(input: {
  inputJson: string | null;
  workflowId: string;
  lookupBoundCommand: () => Promise<string | null | undefined>;
  markers?: { env?: string | null; tag?: string | null };
}): Promise<string | null> {
  const mark = (command: string) => input.markers ? withRerunMarkers(command, input.markers) : command;
  const parsed = parseObject(input.inputJson);
  const recorded = typeof parsed?.command === "string" ? parsed.command.trim() : "";
  // Preserve the historical auto-heal replay behavior.
  if (recorded) return mark(recorded);

  // Without a workflow id there is nothing left to address, so the caller can
  // report an actionable error instead of sending a malformed command.
  const workflowId = input.workflowId?.trim() ?? "";
  if (!workflowId) return null;

  const message = typeof parsed?.message === "string" ? parsed.message.trim() : "";
  if (message) {
    const bound = toSlashCommand(await input.lookupBoundCommand());
    // Without a binding the workflow is still addressable by id, and the
    // documented form accepts a trailing task description.
    return mark(bound ? `${bound} ${message}` : `/workflow run ${workflowId} ${message}`);
  }

  return mark(`/workflow run ${workflowId}`);
}
/** Deliberately contains no source text: launch input can contain sensitive data. */
export class InvalidRecoveryLaunchInput extends Error {
  constructor() { super("Recorded launch input cannot be replayed"); }
}

function invalid(): never { throw new InvalidRecoveryLaunchInput(); }

const UNSAFE_COMMAND_TEXT = /[\u0000-\u0008\u000a-\u001f\u007f-\u009f\u2028\u2029]|```|\[消息内容\]/u;
const WORKFLOW_ID = /^[A-Za-z0-9_][A-Za-z0-9_.-]*$/;
const FACADE = /^\/[a-z0-9_][a-z0-9_-]*$/;
const PARAM_KEY = /^[A-Za-z0-9_][A-Za-z0-9_.-]*$/;
const RUN_OPTIONS = new Set(["debug", "file", "chat-inject-level", "chatInjectLevel", "run-env", "run-tag", "__proto__", "_clawmind_state"]);
// TaskGuard treats these at the start of a facade invocation as actions, not launch inputs.
const FACADE_ACTIONS = new Set(["run", "help", "validate", "detail", "cutover-check", "reopen", "confirm", "revise", "reject", "submit"]);

function launchObject(json: string | null | undefined): Record<string, unknown> | null {
  if (json == null) return null;
  return parseObject(json) ?? invalid();
}

function safeCommandText(value: string): boolean {
  return !UNSAFE_COMMAND_TEXT.test(value) && Buffer.from(value, "utf8").toString("utf8") === value;
}

/** TaskGuard's tokenizeCommand: quote groups concatenate, and empty tokens disappear. */
function tokenizeRecoveryCommand(text: string): string[] {
  const parts: string[] = [];
  let current = "";
  let quoted = false;
  let escaped = false;
  for (const char of text) {
    if (escaped) { current += char; escaped = false; }
    else if (quoted && char === "\\") escaped = true;
    else if (char === '"') quoted = !quoted;
    else if (!quoted && /\s/u.test(char)) {
      if (current) parts.push(current);
      current = "";
    } else current += char;
  }
  if (quoted) invalid();
  if (current) parts.push(current);
  return parts;
}

function quoteArgument(value: string): string {
  if (!value || value.startsWith("--") || !safeCommandText(value)) invalid();
  return /[\s"\\]/u.test(value) ? `"${value.replace(/["\\]/g, "\\$&")}"` : value;
}

/** Match TaskGuard's run argument grammar, not shell/getopt syntax. */
function readRecordedArgs(args: string[]) {
  let files = 0;
  const params = new Map<string, string>();
  const message: string[] = [];
  for (let i = 0; i < args.length; i++) {
    const part = args[i];
    if (!part.startsWith("--")) { message.push(part); continue; }
    if (part === "--debug") continue;
    if (/^--(?:chat-inject-level|chatInjectLevel)=(?:perf|simple|full)$/.test(part)) continue;
    const key = part.slice(2);
    const value = args[++i];
    if (!PARAM_KEY.test(key) || key === "__proto__" || key === "_clawmind_state" || !value || value.startsWith("--")) invalid();
    if (key === "file") files++;
    else if (key === "chat-inject-level" || key === "chatInjectLevel") {
      if (!["perf", "simple", "full"].includes(value)) invalid();
    } else params.set(key, value);
  }
  return { params, message: message.join(" ").trim(), files };
}

// The legacy checkpoint is not itself a launch argument or evidence of an empty launch.
function businessEntries(params: Record<string, unknown>): [string, unknown][] {
  return Object.entries(params).filter(([key]) => key !== "_clawmind_state");
}

/** Strict launch replay used only by operator recovery. Auto-heal keeps its existing resolver. */
export async function resolveRecoveryRerunCommand(input: {
  inputJson: string | null;
  paramsJson: string | null;
  workflowId: string;
  triggeredBy?: string | null;
  lookupBoundCommands: () => Promise<readonly string[]>;
  pinWorkflowId?: true;
  markers: { env?: string | null; tag?: string | null };
}): Promise<string> {
  const workflowId = input.workflowId;
  if (!WORKFLOW_ID.test(workflowId)) invalid();
  const recordedInput = launchObject(input.inputJson) ?? {};
  const recordedParams = launchObject(input.paramsJson);
  const { command, message, fileCount, hasMessage, params: embedded } = recordedInput;
  if (command != null && typeof command !== "string") invalid();
  if (message != null && typeof message !== "string") invalid();
  if (fileCount != null && (typeof fileCount !== "number" || !Number.isSafeInteger(fileCount) || fileCount < 0)) invalid();
  if (Object.hasOwn(recordedInput, "hasMessage") && hasMessage !== Boolean(message)) invalid();
  let embeddedParams: Record<string, unknown> | null = null;
  if (embedded != null) {
    if (typeof embedded !== "object" || Array.isArray(embedded)) invalid();
    embeddedParams = embedded as Record<string, unknown>;
  }
  const params = businessEntries(recordedParams ?? embeddedParams ?? {});
  if (recordedParams && embeddedParams) {
    if (businessEntries(embeddedParams).length !== params.length || params.some(([key, value]) => !Object.hasOwn(embeddedParams, key) || embeddedParams[key] !== value)) invalid();
  }
  const messageRecorded = Object.hasOwn(recordedInput, "message");

  const mark = (commandText: string, markers: typeof input.markers) => {
    try {
      const marked = withRerunMarkers(commandText, markers);
      if (!safeCommandText(marked)) invalid();
      return marked;
    } catch { return invalid(); }
  };

  // TaskGuard's launch row stores a display string, not the original slash
  // command. A facade display discards param names and the message; even a
  // bare `/facade` can represent a real launch with no named params. Require
  // matching producer metadata and structured input, not just a slash prefix.
  const facade = input.triggeredBy?.startsWith("facade:") ? `/${input.triggeredBy.slice("facade:".length)}` : null;
  const facadeDisplay = facade !== null && FACADE.test(facade) && messageRecorded && fileCount != null
    && (recordedParams !== null || embeddedParams !== null) && params.every(([, value]) => typeof value === "string")
    && command === `${facade} ${params.map(([, value]) => value).join(" ")}`.trim();
  const workflowDisplay = typeof command === "string" && typeof message === "string" && command === message.trim()
    && (!command.startsWith("/") || (input.triggeredBy === "workflow" && hasMessage === true && fileCount != null));
  if (typeof command === "string" && !facadeDisplay && !workflowDisplay) {
    if (!safeCommandText(command)) invalid();
    const raw = command.trim();
    const head = /^\/[^\s"/\\]+(?=[ \t]|$)/u.exec(raw)?.[0];
    if (!head) invalid();
    // Instance marker options are interpreted by marker-aware ClawMind before the run parser.
    // Validate the remaining launch (not a control action or another workflow).
    const launch = mark(raw, { env: "prod", tag: "" });
    const [slash, action, target, ...rest] = tokenizeRecoveryCommand(launch);
    if (slash !== head) invalid();
    let args: string[];
    if (slash === "/workflow") {
      if (action?.toLowerCase() !== "run" || target !== workflowId) invalid();
      args = rest;
    } else {
      // An unverified facade alias can resolve to a different workflow or an unrelated skill.
      if (!FACADE.test(slash) || !action || (facade !== null && facade !== slash)
        || !(await input.lookupBoundCommands()).some(command => toSlashCommand(command) === slash)) invalid();
      const verb = action.toLowerCase();
      const literalAction = launch.slice(head.length).trimStart().split(/\s/u, 1)[0] === action;
      if (verb === "run") {
        const explicitTarget = target && !target.startsWith("--") && /[a-z]/i.test(target);
        if (explicitTarget ? target !== workflowId : !literalAction) invalid();
        args = explicitTarget ? rest : [target, ...rest].filter((arg): arg is string => arg !== undefined);
      } else {
        if (FACADE_ACTIONS.has(verb)) invalid();
        // With multiple parts this facade heuristic discards the first ASCII word.
        // Match the rewrite only when the original token boundary is unambiguous.
        args = [action, target, ...rest].filter((arg): arg is string => arg !== undefined);
        if (target && /^[A-Za-z0-9_-]+$/.test(action)) {
          if (!literalAction) invalid();
          args.shift();
        }
      }
    }
    const replay = readRecordedArgs(args);
    if (fileCount != null && replay.files !== fileCount) invalid();
    if (messageRecorded && replay.message !== (message ?? "")) invalid();
    if ((recordedParams || embeddedParams) && (replay.params.size !== params.length
      || params.some(([key, value]) => replay.params.get(key) !== value))) invalid();
    if (input.pinWorkflowId && slash !== "/workflow") {
      // A facade alias can move between this read and delivery. The arguments
      // above were decoded and validated as a launch of this exact workflow.
      const named = ["/workflow", "run", workflowId, ...args.map(arg => arg.startsWith("--") ? arg : quoteArgument(arg))];
      return mark(named.join(" "), input.markers);
    }
    return mark(raw, input.markers);
  }

  // With only structured input, a named /workflow run has no facade positional
  // heuristics. Fail closed if a file reference was lost or the record does not
  // establish that an otherwise bare invocation was intentionally empty.
  if (fileCount) invalid();
  if (!params.length && !message && !(messageRecorded && fileCount === 0
    && ((recordedParams && Object.keys(recordedParams).length === 0)
      || (embeddedParams && Object.keys(embeddedParams).length === 0)))) invalid();
  const parts = ["/workflow", "run", workflowId];
  for (const [key, value] of params) {
    if (!PARAM_KEY.test(key) || RUN_OPTIONS.has(key) || typeof value !== "string") invalid();
    parts.push(`--${key}`, quoteArgument(value));
  }
  if (typeof message === "string" && message) {
    if (message.trim() !== message) invalid();
    parts.push(quoteArgument(message));
  }
  return mark(parts.join(" "), input.markers);
}
