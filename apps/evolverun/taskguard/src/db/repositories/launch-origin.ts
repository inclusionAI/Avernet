import type { FlowRunInsert } from "./flow-run-repository.js";

// ClawWeb v163 consumes this narrow snapshot. Keep the token and alias checks
// aligned with ClawWeb's recovery provenance reader; do not copy checkpoints.
const BOT_ID = /^[A-Za-z0-9_.~-]+:[A-Za-z0-9_.~-]+$/;
const SESSION_ID = /^[A-Za-z0-9_][A-Za-z0-9_.:~-]{0,254}$/;
const MANAGED_SESSION_KEY = /^agent:main:(?:session|default):([a-fA-F0-9]{8}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}):user:[A-Za-z0-9_.~-]+$/;

function usableSession(value: string | null | undefined): value is string {
  return typeof value === "string" && SESSION_ID.test(value)
    && !/^agent:[^:]+:(?:dashboard|cron|workflow-trial):/i.test(value);
}

/** Direct engine insert is the initial registration; later routing data is mutable. */
export function captureDirectLaunchOrigin(run: FlowRunInsert): string | null {
  if (run.status !== "running" || (run.triggeredBy !== "workflow" && !/^facade:[a-z0-9_][a-z0-9_-]*$/.test(run.triggeredBy ?? ""))) return null;
  const { originBotId: botId, originSessionId: sessionId, originSessionKey: sessionKey } = run;
  if (!botId || botId.length > 255 || !BOT_ID.test(botId) || !usableSession(sessionId) || !usableSession(sessionKey)) return null;
  if (sessionId !== sessionKey && MANAGED_SESSION_KEY.exec(sessionKey)?.[1] !== sessionId) return null;
  return JSON.stringify({ botId, sessionId, sessionKey });
}

/** Only a failed INSERT for this exact column can use the legacy write shape. */
export function isMissingLaunchOriginColumn(error: unknown): boolean {
  if (!(error instanceof Error)) return false;
  const { code, errno } = error as Error & { code?: string; errno?: number };
  if (code === "ERR_SQLITE_ERROR") return /\bhas no column named launch_origin_json$/i.test(error.message);
  return (code === "ER_BAD_FIELD_ERROR" || errno === 1054) && /Unknown column 'launch_origin_json' in 'field list'/i.test(error.message);
}
