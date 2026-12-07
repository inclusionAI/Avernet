import { Router, type Request, type Response } from "express";
import { SpaceWorkflowError, type SpaceWorkflowService } from "../contracts/space-workflows.js";

type Query = { spaceId: string; page: number; pageSize: number; search?: string; revision?: string };

/** Mounted by the host at /api/workflows/space-accessible, before /:workflowId. */
export function createSpaceAccessibleWorkflowsRouter(deps: {
  service: SpaceWorkflowService | null;
  resolvePrincipal(req: Request): Promise<{ actorId: string } | null>;
}): Router {
  const router = Router();
  router.use((_req, res, next) => { res.set("Cache-Control", "no-store"); next(); });
  router.get("/", async (req, res) => {
    let principal: { actorId: string } | null;
    try {
      // The host authenticates. Never derive an actor from raw headers or cookies.
      principal = await deps.resolvePrincipal(req);
    } catch {
      // A principal-provider exception cannot establish a space membership decision.
      return failure(res, 503, "DEPENDENCY_UNAVAILABLE", "Workflow dependencies are unavailable");
    }
    try {
      if (!principal || typeof principal.actorId !== "string" || !principal.actorId.trim()) {
        return failure(res, 401, "UNAUTHENTICATED", "Authentication is required");
      }
      const query = parseQuery(req.originalUrl);
      if (!query) return failure(res, 400, "INVALID_PARAMS", "Invalid workflow list parameters");
      if (!deps.service) return failure(res, 503, "DEPENDENCY_UNAVAILABLE", "Workflow dependencies are unavailable");
      const result = await deps.service.list({ identity: { userId: principal.actorId }, ...query });
      return res.json(result);
    } catch (error) {
      if (error instanceof SpaceWorkflowError && error.code === "SPACE_FORBIDDEN") {
        return failure(res, 403, "SPACE_FORBIDDEN", "Space is not accessible");
      }
      if (error instanceof SpaceWorkflowError && error.code === "COLLECTION_CHANGED") {
        return failure(res, 409, "COLLECTION_CHANGED", "Workflow collection changed");
      }
      return failure(res, 503, "DEPENDENCY_UNAVAILABLE", "Workflow dependencies are unavailable");
    }
  });
  return router;
}

function parseQuery(originalUrl: string): Query | null {
  // A literal fragment would be discarded by URL normalization, hiding raw keys.
  if (originalUrl.includes("#")) return null;
  // req.query may be lossy or custom-parsed. Validate every raw key occurrence.
  const params = new URLSearchParams(new URL(originalUrl, "http://localhost").search);
  const allowed = new Set(["spaceId", "page", "pageSize", "search", "revision"]);
  const seen = new Set<string>();
  for (const key of params.keys()) {
    if (!allowed.has(key) || seen.has(key)) return null;
    seen.add(key);
  }
  const spaceId = params.get("spaceId");
  if (spaceId === null || spaceId.length === 0 || spaceId.length > 255 ||
      spaceId.trim() !== spaceId || /[\u0000-\u001f\u007f-\u009f]/.test(spaceId)) return null;
  const page = positiveInteger(params.get("page"), 1);
  const pageSize = positiveInteger(params.get("pageSize"), 100);
  if (page === null || pageSize === null || pageSize > 100) return null;
  const search = params.get("search");
  if (search !== null && search.length > 120) return null;
  const revision = params.get("revision");
  if (revision !== null && (revision.length !== 64 || !/^[0-9a-f]{64}$/.test(revision))) return null;
  return { spaceId, page, pageSize, ...(search === null ? {} : { search }),
    ...(revision === null ? {} : { revision }) };
}

function positiveInteger(raw: string | null, fallback: number): number | null {
  if (raw === null) return fallback;
  if (!/^[1-9]\d*$/.test(raw)) return null;
  const value = Number(raw);
  return Number.isSafeInteger(value) ? value : null;
}

function failure(res: Response, status: number, code: string, message: string) {
  const error = status === 401 ? "Unauthorized" : status === 400 ? "Bad Request" : status === 403 ? "Forbidden" : status === 409 ? "Conflict" : "Service Unavailable";
  return res.status(status).json({ error, code, message });
}
