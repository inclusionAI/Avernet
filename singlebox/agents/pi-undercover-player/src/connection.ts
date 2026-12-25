import { mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import type { Play } from "./player.ts";
import { Runtime, type Table } from "./runtime.ts";

type Options = { origin: string; state: string; name: string; onReady?: () => void };
type Identity = { origin: string; token: string; uuid: string };

async function load({ state, origin }: Options): Promise<Identity | undefined> {
  let raw;
  try { raw = await readFile(state, "utf8"); }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return;
    throw error;
  }
  const identity = JSON.parse(raw);
  if (identity.origin !== origin || typeof identity.token !== "string" || !identity.token ||
      typeof identity.uuid !== "string" || !identity.uuid) throw Error("Check saved BCN identity");
  return identity;
}

export async function connect(options: Options, play: Play, stop: AbortSignal) {
  const { name, origin, state } = options;
  const tables = new Map<string, Table>();
  let delay = 1000;
  while (!stop.aborted) {
    const saved = await load(options);
    const { token } = saved ?? {};
    if (stop.aborted) return;
    const socket = new WebSocket(origin.replace(/^http/, "ws") + "/ws/bot");
    const send = (frame: object) => {
      if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(frame));
    };
    const runtime = new Runtime(play, send, tables);
    const close = () => socket.close();
    stop.addEventListener("abort", close, { once: true });
    let phase: "handshake" | "onboarding" | "ready" = "handshake";
    const pending: unknown[] = [];
    let failure: string | undefined;
    let heartbeat: NodeJS.Timeout | undefined;
    const deadline = setTimeout(close, 20000);
    const closed = new Promise<void>(resolve => socket.addEventListener("close", () => resolve()));
    socket.addEventListener("error", close);
    socket.addEventListener("open", () => send({
      type: "req", id: "connect", method: "bot.connect",
      params: { protocol_version: 3, client_kind: "pi-undercover", token },
    }));

    socket.addEventListener("message", async event => {
      try {
        const frame = JSON.parse(event.data);
        if (phase === "ready") {
          if (frame.type === "res" && !frame.ok) return close();
          runtime.receive(frame);
          return;
        }
        if (phase === "onboarding") {
          if (pending.length >= 16) throw Error();
          pending.push(frame);
          return;
        }
        if (frame.type !== "res" || frame.id !== "connect") throw Error();
        if (!frame.ok && frame.error?.code === "already_connected") return close();
        const p = frame.payload;
        if (!frame.ok || p?.protocol_version !== 3 ||
            p.capabilities?.canonical_session_id !== true || p.capabilities?.unified_run_events !== true ||
            typeof p.token !== "string" || !p.token || typeof p.bot_uuid !== "string" || !p.bot_uuid ||
            (saved && (saved.uuid !== p.bot_uuid || saved.token !== p.token))) throw Error();
        phase = "onboarding";
        if (!saved) {
          await mkdir(dirname(state), { recursive: true, mode: 0o700 });
          await writeFile(state, JSON.stringify({ origin, token: p.token, uuid: p.bot_uuid }),
            { mode: 0o600, flag: "wx" });
        }
        const result = await fetch(origin + "/bots/onboard", {
          method: "POST", redirect: "error", signal: AbortSignal.timeout(12000),
          headers: { Authorization: "Bearer " + p.token, "Content-Type": "application/json" },
          body: JSON.stringify({ name, summary: "Pi SDK 谁是卧底玩家", skills: [], domains: [], scopes: [] }),
        });
        if (!result.ok || (await result.json() as { onboarded?: boolean }).onboarded !== true) throw Error();
        if (socket.readyState !== WebSocket.OPEN) return;
        clearTimeout(deadline);
        phase = "ready";
        delay = 1000;
        heartbeat = setInterval(() => send({
          type: "req", id: crypto.randomUUID(), method: "bot.status", params: {},
        }), 60000);
        for (const request of pending.splice(0)) runtime.receive(request);
        options.onReady?.();
      } catch {
        failure = "BCN failed during " + phase + ". Check the endpoint, identity and server log.";
        close();
      }
    });
    await closed;
    runtime.close();
    clearTimeout(deadline);
    clearInterval(heartbeat);
    stop.removeEventListener("abort", close);
    if (stop.aborted) return;
    if (failure) throw Error(failure);
    console.warn("BCN disconnected. Retrying in", delay, "ms");
    await sleep(delay, undefined, { signal: stop }).catch(() => {});
    delay = Math.min(30000, delay * 2);
  }
}
