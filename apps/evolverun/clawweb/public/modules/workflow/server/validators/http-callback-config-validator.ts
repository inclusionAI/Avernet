import type { HttpCallbackConfigCreate, HttpCallbackConfigUpdate } from "../repositories/http-callback-config-repository.js";

import { isWorkflowNotificationEvent } from "../contracts/workflow-notification-events.js";

// Bounds from the settings UI and persistence schema (signed INT for millisecond values).
const MAX_INT = 2_147_483_647;
const INTEGER_BOUNDS = { timeoutMs: [1000, MAX_INT], maxRetries: [0, 10], retryDelayMs: [100, MAX_INT] } as const;

export function isConfigSecretMask(value: string): boolean {
  // Existing ClawWeb clients may round-trip the four stars and optional suffix.
  return /^(?:\*{4}[\s\S]{0,4}|\*{2,}|•{2,}|REDACTED|\[已隐藏\])$/i.test(value.trim());
}

function callbackUrlError(value: unknown): string | undefined {
  if (typeof value !== "string" || value.length > 1024) return "url must be an HTTP(S) URL of at most 1024 characters";
  // Require an explicit authority and reject values the WHATWG parser would repair.
  // Inspect the authority for empty userinfo as well (URL normalizes it away).
  const authority = /^https?:\/\/([^/?#]+)/i.exec(value)?.[1];
  if (!authority || /[\s\\\u0000-\u001f\u007f]/.test(value)) return "url must be an absolute HTTP(S) URL";
  let url: URL;
  try { url = new URL(value); } catch { return "url must be an absolute HTTP(S) URL"; }
  if (url.username || url.password || authority.includes("@")) return "url must not contain username or password credentials";
  if (value.includes("#")) return "url must not contain a fragment";
}

type Validation<T> = { data: T; error?: never } | { error: string; data?: never };
type NewConfig = Omit<HttpCallbackConfigCreate, "configId" | "workflowId">;

export function validateCallbackConfig(body: unknown, create: true): Validation<NewConfig>;
export function validateCallbackConfig(body: unknown, create: false): Validation<HttpCallbackConfigUpdate>;
export function validateCallbackConfig(body: unknown, create: boolean): Validation<HttpCallbackConfigUpdate> {
  if (!body || typeof body !== "object" || Array.isArray(body)) return { error: "Request body must be an object" };
  const input = body as Record<string, unknown>;
  const { name, url, secret, notifyOn } = input;
  if (create && (!name || !url || !Array.isArray(notifyOn) || notifyOn.length === 0)) {
    return { error: "name, url, and notifyOn (non-empty array) are required" };
  }
  const data: HttpCallbackConfigUpdate = {};
  if (name !== undefined) {
    if (typeof name !== "string" || !name.trim() || name.length > 255) {
      return { error: "name must be a non-blank string of at most 255 characters" };
    }
    data.name = name;
  }
  if (url !== undefined) {
    const error = callbackUrlError(url);
    if (error) return { error };
    data.url = url as string;
  }
  if (notifyOn !== undefined) {
    if (!Array.isArray(notifyOn) || notifyOn.length === 0 || notifyOn.some(event => typeof event !== "string")) {
      return { error: "notifyOn must be a non-empty array of event names" };
    }
    const invalidEvents = notifyOn.filter(event => !isWorkflowNotificationEvent(event));
    if (invalidEvents.length) return { error: `Invalid notifyOn events: ${invalidEvents.join(", ")}` };
    data.notifyOn = notifyOn;
  }
  if (secret !== undefined) {
    if (typeof secret !== "string" || secret.length > 1024) return { error: "secret must be a string of at most 1024 characters" };
    if (!isConfigSecretMask(secret)) data.secret = secret;
    else if (create) return { error: "secret must not be a masked placeholder" };
  }
  if (create) data.secret ??= "";
  for (const key of ["enabled", "includeNodeOutput"] as const) {
    const value = input[key];
    if (value === undefined) continue;
    if (typeof value !== "boolean") return { error: `${key} must be a boolean` };
    data[key] = value;
  }
  for (const key of ["timeoutMs", "maxRetries", "retryDelayMs"] as const) {
    const value = input[key];
    if (value === undefined) continue;
    const [min, max] = INTEGER_BOUNDS[key];
    if (typeof value !== "number" || !Number.isInteger(value) || value < min || value > max) {
      return { error: `${key} must be an integer between ${min} and ${max}` };
    }
    data[key] = value;
  }
  return { data };
}
