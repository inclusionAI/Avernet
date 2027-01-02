/** Login/permission read denials (401/403) persist until the user re-authenticates
 * or their permission changes, so a scheduled refetch can only repeat the same
 * rejection — for the evolving workflow workspace that meant one 403 per query
 * per minute even though the deny is legitimate (e.g. repair batches require
 * whole-workflow run view permission while the viewer only Bot-inherited it).
 * The read-error helpers keep surfacing the denial; these predicates only stop
 * the automatic refresh so the rejection stops while permitted content is kept. */

type PermissionErrorLike = { status?: unknown };
type QueryLike = { state: { error: unknown } };

function errorStatus(error: unknown): unknown {
  return error && typeof error === 'object' ? (error as PermissionErrorLike).status : undefined;
}

/** True for ApiError denials (401 login, 403 permission) raised by fetchJson. */
export function isPermissionReadError(error: unknown): boolean {
  const status = errorStatus(error);
  return status === 401 || status === 403;
}

/** refetchInterval callback: keep the given interval, but stop (false) once the
 * query's latest error is a permission denial. Manual refetches still work. */
export function refetchIntervalUntilPermissionError(interval: number | false): (query: QueryLike) => number | false {
  return query => (isPermissionReadError(query.state.error) ? false : interval);
}
