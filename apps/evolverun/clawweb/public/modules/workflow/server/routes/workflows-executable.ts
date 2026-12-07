import { Router, type Request, type Response } from "express";
import {
  EXECUTABLE_WORKFLOWS_SCHEMA_VERSION,
  ExecutableWorkflowError,
  type ExecutableWorkflowBot,
  type ExecutableWorkflowListInput,
  type ExecutableWorkflowPrincipal,
  type ExecutableWorkflowService,
} from "../contracts/executable-workflows.js";

export type ExecutableWorkflowPrincipalResolver = (request: Request) =>
  Promise<ExecutableWorkflowPrincipal | null>;

type ExecutableWorkflowHttpQuery = {
  target: ExecutableWorkflowBot;
  page: number;
  pageSize: number;
  q?: string;
};

export function createExecutableWorkflowsRouter(deps: {
  service: ExecutableWorkflowService | null;
  resolvePrincipal: ExecutableWorkflowPrincipalResolver | null;
}): Router {
  const router = Router();
  router.get("/executable", async (request: Request, response: Response) => {
    // Included on success, empty sets, and this route's every error path.
    response.set("Cache-Control", "private, no-store");
    let principal: ExecutableWorkflowPrincipal | null = null;
    try {
      if (!deps.service || !deps.resolvePrincipal) {
        return failure(response, 503, "EXECUTABLE_WORKFLOWS_UNAVAILABLE", "Executable workflows are unavailable");
      }
      principal = await deps.resolvePrincipal(request);
    } catch {
      return failure(response, 503, "EXECUTABLE_WORKFLOWS_UNAVAILABLE", "Executable workflows are unavailable");
    }

    if (!principal) {
      return failure(response, 401, "AUTHENTICATION_REQUIRED", "A verified user is required");
    }
    if (principal.kind !== "user") {
      return failure(response, 403, "USER_PRINCIPAL_REQUIRED", "A verified user principal is required");
    }
    let query: ExecutableWorkflowHttpQuery;
    try {
      query = parseQuery(request.originalUrl);
    } catch {
      return failure(response, 400, "INVALID_ARGUMENT", "Invalid executable workflow parameters");
    }

    const input: ExecutableWorkflowListInput = {
      principal,
      target: query.target,
      page: query.page,
      pageSize: query.pageSize,
      ...(query.q === undefined ? {} : { q: query.q }),
    };
    try {
      const result = await deps.service.list(input);
      return response.json({
        schemaVersion: EXECUTABLE_WORKFLOWS_SCHEMA_VERSION,
        data: result.data,
        pagination: result.pagination,
      });
    } catch (error) {
      if (error instanceof ExecutableWorkflowError) {
        const status = error.code === "USER_PRINCIPAL_REQUIRED" || error.code === "BOT_ACCESS_DENIED" ? 403 : 503;
        return failure(response, status, error.code, `Executable workflow request failed: ${error.code}`);
      }
      return failure(response, 500, "INTERNAL_ERROR", "An internal error occurred");
    }
  });

  return router;
}

function parseQuery(originalUrl: string): ExecutableWorkflowHttpQuery {
  // Clients and fetch may normalize fragments away; reject a literal one instead
  // of silently accepting a subset of rewritten query parameters.
  if (originalUrl.includes("#")) throw new Error("fragment");
  const params = new URLSearchParams(new URL(originalUrl, "http://localhost").search);
  const allowed = new Set(["botRef", "page", "pageSize", "q"]);
  const seen = new Set<string>();
  for (const key of params.keys()) {
    if (!allowed.has(key) || seen.has(key)) throw new Error("invalid parameter");
    seen.add(key);
  }

  const botRef = params.get("botRef");
  if (botRef === null) throw new Error("missing botRef");
  const separator = botRef.indexOf(":");
  if (separator <= 0 || separator !== botRef.lastIndexOf(":")) throw new Error("invalid botRef");
  const botId = botRef.slice(0, separator);
  const ownerId = botRef.slice(separator + 1);
  if (!isValidIdentity(botId) || !isValidIdentity(ownerId)) throw new Error("invalid botRef identity");

  const page = positiveInteger(params.get("page"), 1, 10000);
  if (page === null) throw new Error("invalid page");
  const pageSize = positiveInteger(params.get("pageSize"), 50, 100);
  if (pageSize === null) throw new Error("invalid pageSize");

  const rawSearch = params.get("q");
  const q = rawSearch === null ? undefined : rawSearch.trim() === "" ? "" : rawSearch;
  if (q !== undefined && [...q].length > 200) throw new Error("invalid search");

  return {
    target: { botId, ownerId },
    page,
    pageSize,
    ...(q === undefined || q === "" ? {} : { q }),
  };
}

function isValidIdentity(value: string): boolean {
  return value.length > 0 && value.length <= 255 &&
    !/[\u0000-\u001f\u007f-\u009f\s*]/u.test(value);
}

function positiveInteger(raw: string | null, fallback: number, max: number): number | null {
  if (raw === null) return fallback;
  if (!/^[1-9]\d*$/.test(raw)) return null;
  const value = Number(raw);
  return Number.isSafeInteger(value) && value <= max ? value : null;
}


function failure(
  response: Response,
  status: number,
  code: string,
  message: string,
): Response {
  const error = status === 400 ? "Bad Request"
    : status === 401 ? "Unauthorized"
    : status === 403 ? "Forbidden"
    : status === 500 ? "Internal Server Error"
    : "Service Unavailable";
  return response.status(status).json({ error, code, message });
}
