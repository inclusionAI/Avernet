import { createHash } from "node:crypto";
import type { Play, Seat } from "./player.ts";

type Frame = Record<string, unknown>;
type Active = { session: string; digest: string; cancel: AbortController; timer?: NodeJS.Timeout; step?: number };
export type Table = { step: number; seat?: Seat };
class StaleTask extends Error {}
type Receipt = Pick<Active, "session" | "digest">;
function object(value: unknown): value is Frame {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function textOf(message: unknown) {
  if (!object(message)) return "";
  if (typeof message.content === "string") return message.content;
  if (!Array.isArray(message.content)) return "";
  return message.content.flatMap(b =>
    object(b) && b.type === "text" && typeof b.text === "string" ? [b.text] : []
  ).join("\n");
}

export class Runtime {
  private readonly play: Play;
  private readonly send: (frame: Frame) => void;
  private readonly active = new Map<string, Active>();
  private readonly done = new Map<string, Receipt>();
  private readonly tables: Map<string, Table>;

  constructor(play: Play, send: (frame: Frame) => void, tables = new Map<string, Table>()) {
    this.play = play;
    this.send = send;
    this.tables = tables;
  }

  receive(frame: unknown) {
    if (!object(frame) || frame.type !== "req" || typeof frame.id !== "string") return;
    const { id, method, params: p } = frame;
    const ok = (payload: Frame) => this.send({ type: "res", id, ok: true, payload });
    const fail = (code = "invalid_request") => this.send({
      type: "res", id, ok: false, error: { code, message: "Invalid player request", retryable: false },
    });
    if (!object(p) || !id) return fail();
    if (method === "session.delete") {
      const key = p.bcs_session_id;
      if (typeof key !== "string" || !/^\S+:[^:\s]+$/.test(key) ||
          (p.bcs_group_id !== undefined && p.bcs_group_id !== key.slice(0, key.lastIndexOf(":")))) return fail();
      for (const [runId, run] of this.active) {
        if (run.session === key) this.finish(runId, run, "aborted", { stopReason: "aborted" });
      }
      for (const [runId, receipt] of this.done) if (receipt.session === key) this.done.delete(runId);
      this.tables.delete(key);
      return ok({});
    }
    const session = p.session_key;
    if (typeof session !== "string" || !session.trim()) return fail();
    if (method === "chat.history") return ok({ session_key: session, messages: [] });
    if (method === "chat.abort") {
      const runId = p.run_id;
      if (typeof runId !== "string") return fail();
      const run = this.active.get(runId);
      if ((run ?? this.done.get(runId))?.session !== session) return fail("not_found");
      if (run) this.finish(runId, run, "aborted", { stopReason: "aborted" });
      return ok({ aborted: true, aborted_run_ids: run ? [runId] : [] });
    }
    if (method !== "chat.send" && method !== "chat.inject") return fail("unknown_method");
    if (p.bcs_session_id !== session) return fail();
    if (method === "chat.inject") return ok({});
    const text = textOf(p.message);
    const runId = p.idempotency_key ?? id;
    const timeout = p.timeout_ms ?? 90000;
    if (!text || typeof runId !== "string" || !runId || typeof timeout !== "number" ||
        !Number.isFinite(timeout) || timeout <= 0) return fail();
    const digest = createHash("sha256").update(text).digest("hex");
    const prior = this.active.get(runId) ?? this.done.get(runId);
    if (prior) {
      if (prior.session !== session || prior.digest !== digest) return fail();
      return ok({ run_id: runId });
    }
    if (this.active.size >= 16) return fail("unavailable");
    const run: Active = { session, digest, cancel: new AbortController() };
    this.active.set(runId, run);
    ok({ run_id: runId });
    run.timer = setTimeout(() => this.finish(runId, run, "error", {
      errorCode: "TIMEOUT", errorMessage: "Player timed out",
    }), Math.min(timeout, 90000));
    const table = this.tables.get(session) ?? { step: -1 };
    const enter = (step: number) => {
      if (step < table.step) throw new StaleTask();
      run.step = step;
      table.step = step;
      this.remember(session, table);
      // A new stage can arrive before abort for the previous one. Fence both outcomes.
      for (const [key, other] of this.active) {
        if (other.session === session && other.step !== undefined && other.step < step) {
          this.finish(key, other, "aborted", { stopReason: "aborted" });
        }
      }
    };
    void this.play(text, table.seat, run.cancel.signal, enter).then(({ answer, seat }) => {
      if (this.active.get(runId) !== run) return;
      if (seat) {
        table.seat = seat;
        this.remember(session, table);
      }
      this.finish(runId, run, "final", { content: answer, stopReason: "complete" });
    }, error => this.finish(runId, run, "error", error instanceof StaleTask ? {
      errorCode: "STALE_TASK", errorMessage: "Stage already passed",
    } : {
      errorCode: "PLAYER_ERROR", errorMessage: "Invalid task, model error or invalid answer",
    }));
  }

  private remember(session: string, table: Table) {
    this.tables.delete(session);
    this.tables.set(session, table);
    if (this.tables.size > 128) this.tables.delete(this.tables.keys().next().value!);
  }

  // Claim the only terminal transition before invoking any cancellation callbacks.
  private finish(runId: string, run: Active, state: string, fields: Frame) {
    if (this.active.get(runId) !== run) return;
    this.active.delete(runId);
    clearTimeout(run.timer);
    this.done.set(runId, { session: run.session, digest: run.digest });
    if (this.done.size > 512) this.done.delete(this.done.keys().next().value!);
    if (state !== "final") run.cancel.abort();
    this.send({ type: "event", event: "chat", seq: 1,
      payload: { sessionId: run.session, runId, state, seq: 1, ts: Date.now(), ...fields } });
  }

  close() {
    for (const run of this.active.values()) {
      clearTimeout(run.timer);
      run.cancel.abort();
    }
    this.active.clear();
  }
}
