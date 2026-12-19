import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { mkdtemp, mkdir, writeFile, readFile, rm, realpath } from "node:fs/promises";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { expect, it, vi } from "vitest";
import { RecoverySessionReader } from "../../common/session-reader.js";
import { noRecoveryReadFacts, validateNoRecoveryEvidence } from "../no-recovery-evidence.js";
import type { RecoveryStoredTask } from "../task-contracts.js";

it("reads the exact CC SDK file through Shell without using a session API or changing the file", async () => {
  const home = await mkdtemp(join(tmpdir(), "recovery-cc-read-"));
  try {
    const project = join(home, ".claude/projects/project");
    await mkdir(project, { recursive: true });
    const file = join(project, "original.jsonl");
    const original = "source-value", copied = "copied-value";
    const url = (value: string) => {
      const link = new URL("https://example.invalid/report");
      link.searchParams.set("token", value);
      return link.href;
    };
    const contents = [
      { type: "assistant", uuid: "quote", message: { role: "assistant", content: "[会话自愈：send]\n引用" } },
      { type: "user", uuid: "actual", message: { role: "user", content: `[会话自愈：send]\n继续 ${url(original)}` } },
      { type: "assistant", uuid: "reply", message: { role: "assistant", content: "已恢复原动作" } },
      { type: "assistant", uuid: "tool", message: { role: "assistant", content: [{ type: "tool_use", input: { url: url(copied) } }] } },
      { type: "user", uuid: "failed-receipt", timestamp: new Date(160).toISOString(), message: { role: "user",
        content: [{ type: "tool_result", tool_use_id: "failed-tool", content: "original tool failed", is_error: true }] } },
      { type: "user", uuid: "receipt", timestamp: new Date(180).toISOString(), message: { role: "user",
        content: [{ type: "tool_result", tool_use_id: "tool", content: "original tool completed", is_error: false }] } },
    ].map(record => JSON.stringify(record)).join("\n") + "\n";
    await writeFile(file, contents);
    const request = vi.fn();
    const reader = new RecoverySessionReader({ request, executeShell: async input => {
      const output = await promisify(execFile)("/bin/bash", ["-c", input.command], { env: { ...process.env, HOME: home, CLAUDE_CONFIG_DIR: join(home, ".claude") } });
      return { status: "success", exitCode: 0, stdout: output.stdout, stderr: output.stderr, durationMs: 1 };
    } });
    const target = { environment: "prod" as const, ownerId: "owner", botId: "bot", provider: "baas", deviceId: "device", bindingId: "1", activeEngine: "claude_code" };
    const result = await reader.read({ target, sessionKey: "agent:main:session:original:user:owner", deliveryKey: "send" });
    expect(result).toMatchObject({ session_id: "original", source: await realpath(file), delivery_confirmed: true, delivery: { message_id: "actual" } });
    expect(result.url_argument_comparisons).toEqual([{ status: "mismatch", source_line: 2, call_line: 4, call_index: 0 }]);
    const facts = noRecoveryReadFacts([{ callId: "read", toolName: "session_read", isWrite: false, status: "succeeded", request: {},
      result: { ...result, recorded_at_ms: 300 } }]);
    expect(facts.filter(fact => fact.eventEndAtMs === 180)).toMatchObject([
      { sessionId: "original", hasOutput: true, eventStartAtMs: 180, eventEndAtMs: 180 },
    ]);
    expect(facts.filter(fact => fact.failedOutput)).toMatchObject([
      { sessionId: "original", hasOutput: true, failureTimesMs: [160], eventStartAtMs: undefined, eventEndAtMs: undefined },
    ]);
    const task = { request: { target: { engine: "CC" }, session_key: "agent:main:session:original:user:owner",
      session_id: "original", diagnosed_at_ms: 200, fault_at_ms: 160 }, timeline: [], noRecoveryReadFacts: facts } as RecoveryStoredTask;
    expect(() => validateNoRecoveryEvidence(task, "self_recovered", new Set(["read"]), "before_diagnosis")).not.toThrow();
    expect(() => validateNoRecoveryEvidence(task, "self_recovered", new Set(["read"]), "after_diagnosis_before_check"))
      .toThrow("诊断完成时间");
    expect(() => validateNoRecoveryEvidence(task, "diagnosis_unfounded", new Set(["read"]))).toThrow("明确失败");
    expect(JSON.stringify(result)).not.toContain(original);
    expect(JSON.stringify(result)).not.toContain(copied);
    expect(request).not.toHaveBeenCalled();
    expect(await readFile(file, "utf8")).toBe(contents);
    await expect(reader.read({ target, sessionKey: "agent:main:session:original:user:owner", expectedSessionId: "different", deliveryKey: "send" })).rejects.toMatchObject({ code: "original_session_unavailable" });
    await expect(reader.read({ target, sessionKey: "agent:main:session:unmapped:user:owner", deliveryKey: "send" })).rejects.toMatchObject({ code: "original_session_unavailable", message: expect.stringContaining("CC session mapping unavailable or ambiguous") });
  } finally { await rm(home, { recursive: true, force: true }); }
});
