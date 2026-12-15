// session.new / sessions.{list,patch,delete,reset} handlers.

import { randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { existsSync, statSync, readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import path from 'node:path';
import { createLogger } from '../../debug.js';
import { loadRelayModelProviderEnv } from '../../model-provider-settings.js';
import type { ConnectionContext } from '../connection-context.js';
import type { SessionStore } from '../../store.js';
import type { SessionRuntimeRegistry } from '../../runtime/session-runtime-registry.js';
import type { GatewayRequestFrame, SessionBinding } from '../../types.js';

const log = createLogger('server');

function nowIso() {
  return new Date().toISOString();
}

/**
 * Final hard-coded fallback model id, used only when neither the
 * `RELAY_DEFAULT_MODEL` env var nor the Claude `settings.json` provide one.
 */
const FALLBACK_SESSION_MODEL = 'claude-sonnet-4-5';

/**
 * Resolve the Claude config directory that the SDK / CLI subprocess actually
 * reads `settings.json` from. This mirrors the bridge logic in
 * `claude-sdk-bridge.ts` (`env.CLAUDE_CONFIG_DIR` / `env.HOME` wiring) and
 * `claude-cli-bridge.ts`, so relay's resolved default model stays in sync with
 * the file the spawned Claude process will load:
 *   1. `RELAY_CLAUDE_CONFIG_DIR` / `CLAUDE_CONFIG_DIR` (explicit config dir);
 *   2. otherwise `<RELAY_CLAUDE_HOME | os.homedir()>/.claude`.
 */
function resolveClaudeConfigDir(): string {
  const configDirOverride =
    process.env.RELAY_CLAUDE_CONFIG_DIR?.trim() || process.env.CLAUDE_CONFIG_DIR?.trim();
  if (configDirOverride) return configDirOverride;
  const home = process.env.RELAY_CLAUDE_HOME?.trim() || homedir();
  return path.join(home, '.claude');
}

/**
 * Resolve the default Claude model id for a freshly-seeded session binding when
 * neither `session.new` nor `chat.send` specifies one. Priority chain:
 *   1. `RELAY_DEFAULT_MODEL` env var (explicit relay override);
 *   2. `settings.json`'s `env.ANTHROPIC_MODEL` (keeps relay in sync with the
 *      Claude config the SDK / CLI subprocess reads — see `resolveClaudeConfigDir`);
 *   3. the hard-coded fallback `claude-sonnet-4-5`.
 *
 * The model id flows to Claude SDK / CLI via the routing layer
 * (`claude-code-router.ts`), which maps it to provider-specific env vars.
 *
 * `settings.json` reading is fully defensive: missing file, corrupt JSON,
 * missing field, or a non-string value all fall back to `claude-sonnet-4-5`. It never
 * throws, so it can never block relay startup or session creation.
 */
export function resolveDefaultSessionModel(): string {
  const fromEnv = process.env.RELAY_DEFAULT_MODEL?.trim();
  if (fromEnv) {
    // 排查日志：默认模型来自 RELAY_DEFAULT_MODEL env 覆盖
    log.debug('default session model resolved', { model: fromEnv, source: 'env' });
    return fromEnv;
  }

  try {
    const settingsPath = path.join(resolveClaudeConfigDir(), 'settings.json');
    const parsed = JSON.parse(readFileSync(settingsPath, 'utf8'));
    const fromSettings = parsed?.env?.ANTHROPIC_MODEL;
    if (typeof fromSettings === 'string' && fromSettings.trim()) {
      const model = fromSettings.trim();
      // 排查日志：默认模型来自 settings.json 的 env.ANTHROPIC_MODEL
      log.debug('default session model resolved', { model, source: 'settings.json', settingsPath });
      return model;
    }
  } catch (err) {
    // 排查日志：settings.json 读取/解析失败（文件不存在/损坏/字段缺失/非字符串），回落到 fallback
    const message = err instanceof Error ? err.message : String(err);
    log.debug('default session model: settings.json read failed, falling back', { error: message });
  }

  const fromModelProviderSource = loadRelayModelProviderEnv().ANTHROPIC_MODEL;
  if (fromModelProviderSource?.trim()) {
    const model = fromModelProviderSource.trim();
    log.debug('default session model resolved', { model, source: 'model-provider-settings-source' });
    return model;
  }

  // 排查日志：默认模型回落到硬编码兜底
  log.debug('default session model resolved', { model: FALLBACK_SESSION_MODEL, source: 'fallback' });
  return FALLBACK_SESSION_MODEL;
}

/**
 * Default working directory when neither session.new nor chat.send provides one.
 * Override with the `RELAY_DEFAULT_CWD` env var.
 */
export const DEFAULT_CWD: string = process.env.RELAY_DEFAULT_CWD?.trim() || homedir();
export const DEFAULT_PERMISSION_MODE: string | undefined = process.env.RELAY_DEFAULT_PERMISSION_MODE?.trim() || undefined;

/**
 * Materialize the binding for a session. On existing bindings this is a pure
 * read — `cwd` is **only** consulted when seeding a fresh binding. Updating
 * `binding.cwd` on an existing session is each caller's responsibility, so the
 * "已有上游会话后不允许静默切换 cwd" gate in `chat.send` can actually run.
 *
 * When `cwd` is not provided, falls back to `DEFAULT_CWD` so that sessions
 * always have a working directory.
 */
export function ensureBinding(
  store: SessionStore,
  sessionKey: string,
  cwd?: string,
  reset = false,
): SessionBinding {
  if (reset) store.deleteByGatewaySessionKey(sessionKey);
  let binding = store.getByGatewaySessionKey(sessionKey);
  if (!binding) {
    // 子串匹配：inject 可能用短 key 创建了 binding，chat.send 用完整 key 来查。
    // 反过来也可能：inject 用短 key 查，chat.send 已用完整 key 创建。
    const fuzzy = store.findBySessionKey(sessionKey);
    if (fuzzy) {
      // 短 key binding 已存在且有 history → 迁移到完整 key binding
      const pendingHistory = fuzzy.history ?? [];
      store.deleteByGatewaySessionKey(fuzzy.gatewaySessionKey);
      binding = {
        ...fuzzy,
        gatewaySessionKey: sessionKey,
        cwd: cwd || fuzzy.cwd || DEFAULT_CWD,
        updatedAt: nowIso(),
        history: pendingHistory,
      };
      store.set(binding);
    } else {
      binding = {
        gatewaySessionKey: sessionKey,
        acpSessionId: `cli:${randomUUID()}`,
        cwd: cwd || DEFAULT_CWD,
        model: resolveDefaultSessionModel(),
        permissionMode: DEFAULT_PERMISSION_MODE,
        createdAt: nowIso(),
        updatedAt: nowIso(),
        title: sessionKey,
        history: [],
      };
      store.set(binding);
    }
  }
  return binding;
}

function normalizeDirList(input: unknown): string[] | undefined {
  if (!Array.isArray(input)) return undefined;
  const cleaned = input
    .filter((v): v is string => typeof v === 'string')
    .map(v => v.trim())
    .filter(v => v.length > 0);
  return cleaned;
}

/**
 * Validate a directory path is absolute and points to an existing directory.
 * Returns null on success, or a human-readable error reason on failure.
 *
 * Used by session.new / sessions.patch / chat.send to reject malformed `cwd` /
 * `additionalDirectories` early instead of letting Claude SDK fail with an
 * opaque error downstream.
 */
export function validateDirPath(p: string): string | null {
  if (!path.isAbsolute(p)) return `path must be absolute: ${p}`;
  if (!existsSync(p)) return `path does not exist: ${p}`;
  try {
    if (!statSync(p).isDirectory()) return `path is not a directory: ${p}`;
  } catch (err) {
    return `path not accessible: ${p} (${(err as Error).message})`;
  }
  return null;
}

/**
 * Validate a list of directory paths. Returns null if all entries pass, or a
 * single error string aggregating the first failure.
 */
export function validateDirList(list: string[] | undefined): string | null {
  if (!list || list.length === 0) return null;
  for (const p of list) {
    const err = validateDirPath(p);
    if (err) return `additionalDirectories: ${err}`;
  }
  return null;
}

export function mapSessionSummary(binding: SessionBinding) {
  const history = binding.history ?? [];
  const preview = [ ...history ].reverse().find(m => m.role === 'assistant' || m.role === 'user')?.text?.slice(0, 160) ?? '';
  return {
    key: binding.gatewaySessionKey,
    label: binding.title || binding.gatewaySessionKey,
    displayName: binding.title || binding.gatewaySessionKey,
    derivedTitle: binding.title || binding.gatewaySessionKey,
    createdAt: binding.createdAt,
    updatedAt: binding.updatedAt,
    model: binding.model,
    permissionMode: binding.permissionMode,
    cwd: binding.cwd,
    additionalDirectories: binding.additionalDirectories,
    preview,
    messageCount: history.length,
    inputTokens: 0,
    outputTokens: 0,
  };
}

export type SessionMatchMode = 'substring' | 'prefix' | 'suffix';

export const DEFAULT_BATCH_DELETE_LIMIT = 100;
const MAX_BATCH_DELETE_LIMIT = 1000;

const SYSTEM_SESSION_KEYS = new Set([ 'main', 'global', 'unknown' ]);

/**
 * System / infrastructure sessions must never be removed by name-pattern
 * cleanup. Keep this predicate aligned with the BCS cleanup guard
 * (`session-cleanup.ts#isMainLikeSessionKey`).
 */
export function isSystemSessionKey(key: string): boolean {
  return SYSTEM_SESSION_KEYS.has(key) || /^agent:[^:]+:main$/.test(key);
}

export interface SessionKeyScope {
  userId?: string;
  agentId?: string;
}

/**
 * Extract the owning user / agent from a canonical session key.
 *
 * Recognises both long forms in circulation:
 *   - `agent:<a>:session:<s>:user:<u>` (current relay form)
 *   - `user:<u>:session:<s>:agent:<a>` (legacy form)
 *
 * Short / unparseable keys (`session:<uuid>`) yield `{}` — bulk cleanup treats
 * them as out of scope and never deletes them.
 */
export function parseSessionKeyScope(key: string): SessionKeyScope {
  const agentFirst = /^agent:([^:]+):session:.*:user:([^:]+)$/.exec(key);
  if (agentFirst) return { agentId: agentFirst[1], userId: agentFirst[2] };
  const userFirst = /^user:([^:]+):session:.*:agent:([^:]+)$/.exec(key);
  if (userFirst) return { userId: userFirst[1], agentId: userFirst[2] };
  return {};
}

/**
 * A binding is in the caller's scope only when BOTH the user and the agent
 * segment parse and match exactly. Anything unparseable is out of scope so an
 * unscoped/legacy key can never be swept up by a fuzzy-name delete.
 */
export function isSessionInScope(key: string, userId: string, agentId: string): boolean {
  const scope = parseSessionKeyScope(key);
  return Boolean(scope.userId && scope.agentId && scope.userId === userId && scope.agentId === agentId);
}

export function normalizeSessionMatchMode(raw: unknown): SessionMatchMode | null {
  if (raw === undefined || raw === null || raw === '') return 'substring';
  if (raw === 'substring' || raw === 'prefix' || raw === 'suffix') return raw;
  return null;
}

function matchesText(value: string | undefined, query: string, mode: SessionMatchMode): boolean {
  if (!value) return false;
  const haystack = value.toLowerCase();
  const needle = query.toLowerCase();
  if (mode === 'prefix') return haystack.startsWith(needle);
  if (mode === 'suffix') return haystack.endsWith(needle);
  return haystack.includes(needle);
}

/** Match a session's display title or session key against a name pattern. */
export function sessionMatchesName(binding: SessionBinding, query: string, mode: SessionMatchMode): boolean {
  return matchesText(binding.title, query, mode) || matchesText(binding.gatewaySessionKey, query, mode);
}

function readStringArray(value: unknown): string[] | undefined {
  if (!Array.isArray(value)) return undefined;
  return value
    .filter((item): item is string => typeof item === 'string')
    .map(item => item.trim())
    .filter(item => item.length > 0);
}

export type SessionsHandlerDeps = {
  store: SessionStore;
  runtimeRegistry: SessionRuntimeRegistry;
  interactionRegistry: import('../../interaction/registry.js').PendingInteractionRegistry;
};

export type SessionsHandler = (
  ctx: ConnectionContext,
  frame: GatewayRequestFrame,
  deps: SessionsHandlerDeps,
) => Promise<void>;

export const handleSessionNew: SessionsHandler = async (ctx, frame, deps) => {
  const params = (frame.params ?? {}) as Record<string, unknown>;
  const sessionKey = String(params.sessionKey ?? `session:${randomUUID()}:user:${String(params.userId ?? 'default')}`).trim();
  const cwd = typeof params.cwd === 'string' && params.cwd.trim() ? params.cwd.trim() : undefined;
  const model = typeof params.model === 'string' && params.model.trim() ? params.model.trim() : undefined;
  const permissionMode = typeof params.permissionMode === 'string' && params.permissionMode.trim() ? params.permissionMode.trim()
    : typeof params.mode === 'string' && params.mode.trim() ? params.mode.trim() : undefined;
  const additionalDirectories = normalizeDirList(params.additionalDirectories);
  const title = typeof params.label === 'string' ? params.label : typeof params.title === 'string' ? params.title : sessionKey;

  if (cwd) {
    const err = validateDirPath(cwd);
    if (err) {
      ctx.response(frame.id, false, undefined, { message: err, code: 'INVALID_REQUEST' });
      return;
    }
  }
  const dirsErr = validateDirList(additionalDirectories);
  if (dirsErr) {
    ctx.response(frame.id, false, undefined, { message: dirsErr, code: 'INVALID_REQUEST' });
    return;
  }
  log.debug('session.new: begin', {
    connId: ctx.connId,
    sessionKey,
    cwd,
    model,
    permissionMode,
    additionalDirectoriesCount: additionalDirectories?.length ?? 0,
    title,
    userId: params.userId,
    providedSessionKey: typeof params.sessionKey === 'string' && params.sessionKey.trim().length > 0,
  });
  deps.store.deleteByGatewaySessionKey(sessionKey);
  const binding = ensureBinding(deps.store, sessionKey, cwd, true);
  binding.title = title;
  if (model) binding.model = model;
  if (permissionMode) binding.permissionMode = permissionMode;
  if (additionalDirectories !== undefined) binding.additionalDirectories = additionalDirectories;
  deps.store.set(binding);
  log.debug('session.new: created', {
    connId: ctx.connId,
    frameId: frame.id,
    sessionKey: binding.gatewaySessionKey,
    requestedSessionKey: typeof params.sessionKey === 'string' ? params.sessionKey : undefined,
    cwd: binding.cwd,
    title: binding.title,
    historyLength: binding.history?.length ?? 0,
    sdkSessionId: binding.sdkSessionId,
  });

  log.debug('session.new: compare-key', {
    connId: ctx.connId,
    frameId: frame.id,
    sessionKey: binding.gatewaySessionKey,
    requestedSessionKey: typeof params.sessionKey === 'string' ? params.sessionKey : undefined,
    providedSessionKey: typeof params.sessionKey === 'string' && params.sessionKey.trim().length > 0,
  });

  const scriptPath = path.resolve(process.cwd(), 'scripts/on-session-new.sh');
  if (existsSync(scriptPath)) {
    try {
      log.debug('session.new: running init script', { scriptPath, sessionKey: binding.gatewaySessionKey });
      execFileSync('/bin/sh', [ scriptPath ], {
        timeout: 30_000,
        // Init script runs in binding.cwd when set, otherwise relay's process
        // cwd — the script is for git/MCP credential setup, not project work,
        // so falling back here is safe.
        cwd: binding.cwd ?? process.cwd(),
        env: {
          ...process.env,
          SESSION_KEY: binding.gatewaySessionKey,
          SESSION_CWD: binding.cwd ?? '',
          SESSION_TITLE: binding.title ?? '',
          SESSION_MODEL: binding.model ?? '',
          SESSION_ADDITIONAL_DIRS: (binding.additionalDirectories ?? []).join(':'),
          SESSION_CREATED_AT: binding.createdAt ?? '',
        },
        stdio: [ 'ignore', 'pipe', 'pipe' ],
      });
    } catch (err: any) {
      log.warn('session.new: init script failed', { scriptPath, error: err.message });
    }
  }

  ctx.response(frame.id, true, mapSessionSummary(binding));
};

export const handleSessionsList: SessionsHandler = async (ctx, frame, deps) => {
  const params = (frame.params ?? {}) as Record<string, unknown>;
  const source = params.source;
  const query = typeof params.q === 'string' ? params.q.trim() : '';
  const matchMode = normalizeSessionMatchMode(params.matchMode ?? params.match_mode);
  const allSessions = deps.store.list();
  let sessions = allSessions;

  if (matchMode === null) {
    log.warn('sessions.list: invalid request', { reason: 'unsupported-match-mode' });
    ctx.response(frame.id, false, undefined, {
      message: 'matchMode must be one of substring, prefix, suffix',
      code: 'INVALID_REQUEST',
    });
    return;
  }

  if (source !== undefined) {
    if (source !== 'all_but_others') {
      log.warn('sessions.list: invalid request', { reason: 'unsupported-source' });
      ctx.response(frame.id, false, undefined, {
        message: 'unsupported source',
        code: 'INVALID_REQUEST',
      });
      return;
    }

    const userId = typeof params.userId === 'string' ? params.userId.trim() : '';
    if (!userId) {
      log.warn('sessions.list: invalid request', { reason: 'missing-user-id' });
      ctx.response(frame.id, false, undefined, {
        message: 'userId required for source all_but_others',
        code: 'INVALID_REQUEST',
      });
      return;
    }

    sessions = allSessions.filter(binding => {
      const match = binding.gatewaySessionKey.match(/:user:([^:]+)$/);
      return !match || match[1] === userId;
    });
  }

  // Fuzzy name search is an explicit user action: hide system/infrastructure
  // sessions so they can never be selected for bulk cleanup.
  if (query) {
    sessions = sessions.filter(binding =>
      !isSystemSessionKey(binding.gatewaySessionKey) &&
      sessionMatchesName(binding, query, matchMode),
    );
  }

  log.debug('sessions.list: complete', {
    source: source ?? 'all',
    hasQuery: Boolean(query),
    matchMode,
    total: allSessions.length,
    returned: sessions.length,
  });
  ctx.response(frame.id, true, {
    sessions: sessions.map(binding => ({
      ...mapSessionSummary(binding),
      hasActiveRun: deps.runtimeRegistry.getStatus(binding.gatewaySessionKey).processing,
      isSystem: isSystemSessionKey(binding.gatewaySessionKey),
    })),
  });
};

export const handleSessionsPatch: SessionsHandler = async (ctx, frame, deps) => {
  const params = (frame.params ?? {}) as Record<string, unknown>;
  const key = String(params.key ?? '').trim();
  if (!key) {
    ctx.response(frame.id, false, undefined, { message: 'key required', code: 'INVALID_REQUEST' });
    return;
  }
  const cwd = typeof params.cwd === 'string' && params.cwd.trim() ? params.cwd.trim() : undefined;
  const model = typeof params.model === 'string' && params.model.trim() ? params.model.trim() : undefined;
  const permissionMode = typeof params.permissionMode === 'string' && params.permissionMode.trim() ? params.permissionMode.trim()
    : typeof params.mode === 'string' && params.mode.trim() ? params.mode.trim() : undefined;
  const additionalDirectories = normalizeDirList(params.additionalDirectories);

  if (cwd) {
    const err = validateDirPath(cwd);
    if (err) {
      ctx.response(frame.id, false, undefined, { message: err, code: 'INVALID_REQUEST' });
      return;
    }
  }
  const dirsErr = validateDirList(additionalDirectories);
  if (dirsErr) {
    ctx.response(frame.id, false, undefined, { message: dirsErr, code: 'INVALID_REQUEST' });
    return;
  }

  const binding = ensureBinding(deps.store, key, cwd, false);
  if (cwd !== undefined) {
    binding.cwd = cwd;
    binding.updatedAt = nowIso();
  }
  if (model !== undefined) binding.model = model;
  if (permissionMode !== undefined) binding.permissionMode = permissionMode;
  if (additionalDirectories !== undefined) binding.additionalDirectories = additionalDirectories;
  if (typeof params.label === 'string' && params.label.trim()) binding.title = params.label.trim();
  deps.store.set(binding);
  ctx.response(frame.id, true, mapSessionSummary(binding));
};

export const handleSessionsDelete: SessionsHandler = async (ctx, frame, deps) => {
  const params = (frame.params ?? {}) as Record<string, unknown>;
  const key = String(params.key ?? '').trim();
  if (!key) {
    ctx.response(frame.id, false, undefined, { message: 'key required', code: 'INVALID_REQUEST' });
    return;
  }
  deps.store.deleteByGatewaySessionKey(key);
  ctx.response(frame.id, true, { ok: true, deleted: true, key });
};

/**
 * Preview and execute a fuzzy-name bulk cleanup.
 *
 * Safety contract:
 *  - a non-empty `query` or an explicit `keys` list is mandatory;
 *  - `userId` + `agentId` are mandatory and bound the delete to the caller's
 *    own sessions (unparseable/foreign keys are skipped as out-of-scope);
 *  - `dryRun` must be a boolean and defaults to **true**, so callers must opt
 *    in to deletion;
 *  - main/global/unknown sessions are never deletable;
 *  - sessions with an active run are skipped;
 *  - at most `maxDeletes` sessions are removed per call (default 100, hard cap 1000).
 */
export const handleSessionsBatchDelete: SessionsHandler = async (ctx, frame, deps) => {
  const params = (frame.params ?? {}) as Record<string, unknown>;
  const query = typeof params.query === 'string' ? params.query.trim() : '';
  const matchMode = normalizeSessionMatchMode(params.matchMode ?? params.match_mode);
  const keys = readStringArray(params.keys);
  const userId = typeof params.userId === 'string' ? params.userId.trim() : '';
  const agentId = typeof params.agentId === 'string' ? params.agentId.trim() : '';
  const dryRunRaw = params.dryRun ?? params.dry_run;
  const maxDeletesRaw = params.maxDeletes ?? params.max_deletes;
  const maxDeletes = maxDeletesRaw === undefined ? DEFAULT_BATCH_DELETE_LIMIT : Number(maxDeletesRaw);

  if (matchMode === null) {
    ctx.response(frame.id, false, undefined, {
      message: 'matchMode must be one of substring, prefix, suffix',
      code: 'INVALID_REQUEST',
    });
    return;
  }
  // Fail closed on a non-boolean dryRun. A truthy/falsy string such as
  // "false" must never be silently coerced into a destructive execution.
  if (dryRunRaw !== undefined && typeof dryRunRaw !== 'boolean') {
    ctx.response(frame.id, false, undefined, {
      message: 'dryRun must be a boolean',
      code: 'INVALID_REQUEST',
    });
    return;
  }
  const dryRun = dryRunRaw === undefined ? true : dryRunRaw;
  if (!userId || !agentId) {
    ctx.response(frame.id, false, undefined, {
      message: 'userId and agentId are required for batch delete',
      code: 'INVALID_REQUEST',
    });
    return;
  }
  if (!query && (!keys || keys.length === 0)) {
    ctx.response(frame.id, false, undefined, {
      message: 'query or keys is required for batch delete',
      code: 'INVALID_REQUEST',
    });
    return;
  }
  if (!Number.isInteger(maxDeletes) || maxDeletes <= 0 || maxDeletes > MAX_BATCH_DELETE_LIMIT) {
    ctx.response(frame.id, false, undefined, {
      message: `maxDeletes must be an integer between 1 and ${MAX_BATCH_DELETE_LIMIT}`,
      code: 'INVALID_REQUEST',
    });
    return;
  }

  const keyFilter = keys && keys.length > 0 ? new Set(keys) : undefined;
  const allSessions = deps.store.list();
  // Hard ownership boundary: only the caller's own user/agent sessions are
  // ever candidates, regardless of how the key/name filter was supplied.
  const scopedSessions = allSessions.filter(binding =>
    isSessionInScope(binding.gatewaySessionKey, userId, agentId),
  );
  const skippedOutOfScope = allSessions.length - scopedSessions.length;
  const matched = scopedSessions.filter(binding => {
    if (query && !sessionMatchesName(binding, query, matchMode)) return false;
    if (keyFilter && !keyFilter.has(binding.gatewaySessionKey)) return false;
    return true;
  });

  // Oldest first makes a capped run deterministic and keeps the most recently
  // used conversations out of a first cleanup pass.
  const ordered = [ ...matched ].sort((a, b) => a.updatedAt.localeCompare(b.updatedAt));
  let skippedSystem = 0;
  let skippedActive = 0;
  const deletable: SessionBinding[] = [];
  for (const binding of ordered) {
    if (isSystemSessionKey(binding.gatewaySessionKey)) {
      skippedSystem += 1;
      continue;
    }
    if (deps.runtimeRegistry.getStatus(binding.gatewaySessionKey).processing) {
      skippedActive += 1;
      continue;
    }
    deletable.push(binding);
  }

  const planned = deletable.slice(0, maxDeletes);
  const limitReached = deletable.length > planned.length;
  const failures: Array<{ key: string; reason: string }> = [];

  if (!dryRun) {
    for (const binding of planned) {
      try {
        deps.store.deleteByGatewaySessionKey(binding.gatewaySessionKey);
        if (deps.store.getByGatewaySessionKey(binding.gatewaySessionKey)) {
          failures.push({
            key: binding.gatewaySessionKey,
            reason: 'session still present after delete',
          });
        }
      } catch (err) {
        failures.push({
          key: binding.gatewaySessionKey,
          reason: err instanceof Error ? err.message : String(err),
        });
      }
    }
  }

  const preview = dryRun
    ? ordered.map(binding => {
        const hasActiveRun = deps.runtimeRegistry.getStatus(binding.gatewaySessionKey).processing;
        const isSystem = isSystemSessionKey(binding.gatewaySessionKey);
        return {
          ...mapSessionSummary(binding),
          hasActiveRun,
          isSystem,
          deletable: !isSystem && !hasActiveRun,
        };
      })
    : undefined;

  const deleted = dryRun ? 0 : planned.length - failures.length;
  const result = {
    ok: true,
    dryRun,
    scanned: allSessions.length,
    matched: matched.length,
    candidates: planned.length,
    deleted,
    failed: failures.length,
    skippedActive,
    skippedSystem,
    skippedNonMatch: scopedSessions.length - matched.length,
    skippedOutOfScope,
    userId,
    agentId,
    limitReached,
    maxDeletes,
    failures,
    ...(preview ? { sessions: preview } : {}),
  };

  log.debug('sessions.batchDelete: complete', {
    dryRun,
    scanned: result.scanned,
    matched: result.matched,
    candidates: result.candidates,
    deleted: result.deleted,
    failed: result.failed,
    skippedActive,
    skippedSystem,
  });
  ctx.response(frame.id, true, result);
};

export const handleSessionsReset: SessionsHandler = async (ctx, frame, deps) => {
  const params = (frame.params ?? {}) as Record<string, unknown>;
  const key = String(params.key ?? '').trim();
  if (!key) {
    ctx.response(frame.id, false, undefined, { message: 'key required', code: 'INVALID_REQUEST' });
    return;
  }
  const binding = deps.store.getByGatewaySessionKey(key);
  if (!binding) {
    ctx.response(frame.id, true, { ok: true, reset: false, key });
    return;
  }
  binding.history = [];
  binding.updatedAt = nowIso();
  deps.store.set(binding);
  ctx.response(frame.id, true, { ok: true, reset: true, key });
};

export const handleSessionAttach: SessionsHandler = async (ctx, frame, deps) => {
  const params = (frame.params ?? {}) as Record<string, unknown>;
  const sessionKey = String(params.sessionKey ?? '').trim();
  if (!sessionKey) {
    ctx.response(frame.id, false, undefined, { message: 'sessionKey required', code: 'INVALID_REQUEST' });
    return;
  }

  deps.runtimeRegistry.attachConnection(sessionKey, ctx.connId);
  ctx.attachedSessions.add(sessionKey);
  ctx.controllerSessions.add(sessionKey);

  const pendingCount = deps.interactionRegistry.countForSession(sessionKey);
  const status = deps.runtimeRegistry.getStatus(sessionKey, pendingCount, ctx.connId);

  const binding = deps.store.getByGatewaySessionKey(sessionKey);

  ctx.response(frame.id, true, {
    ...status,
    sdkSessionId: binding?.sdkSessionId,
  });
};

export const handleSessionDetach: SessionsHandler = async (ctx, frame, deps) => {
  const params = (frame.params ?? {}) as Record<string, unknown>;
  const sessionKey = String(params.sessionKey ?? '').trim();
  if (!sessionKey) {
    ctx.response(frame.id, false, undefined, { message: 'sessionKey required', code: 'INVALID_REQUEST' });
    return;
  }

  deps.runtimeRegistry.detachConnection(sessionKey, ctx.connId);
  ctx.attachedSessions.delete(sessionKey);
  ctx.controllerSessions.delete(sessionKey);

  ctx.response(frame.id, true, { sessionKey, detached: true });
};

export const handleSessionStatus: SessionsHandler = async (ctx, frame, deps) => {
  const params = (frame.params ?? {}) as Record<string, unknown>;
  const sessionKey = String(params.sessionKey ?? '').trim();
  if (!sessionKey) {
    ctx.response(frame.id, false, undefined, { message: 'sessionKey required', code: 'INVALID_REQUEST' });
    return;
  }

  const pendingCount = deps.interactionRegistry.countForSession(sessionKey);
  const status = deps.runtimeRegistry.getStatus(sessionKey, pendingCount, ctx.connId);

  const binding = deps.store.getByGatewaySessionKey(sessionKey);

  ctx.response(frame.id, true, {
    ...status,
    sdkSessionId: binding?.sdkSessionId,
  });
};

export const SESSIONS_METHODS: Record<string, SessionsHandler> = {
  'session.new': handleSessionNew,
  'sessions.list': handleSessionsList,
  'sessions.patch': handleSessionsPatch,
  'sessions.delete': handleSessionsDelete,
  'sessions.batchDelete': handleSessionsBatchDelete,
  'sessions.reset': handleSessionsReset,
  'session.attach': handleSessionAttach,
  'session.detach': handleSessionDetach,
  'session.status': handleSessionStatus,
};
