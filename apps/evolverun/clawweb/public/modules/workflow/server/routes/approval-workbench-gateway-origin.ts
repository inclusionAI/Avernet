import type { Request } from 'express'

/**
 * The only opt-in exception to the public approval router's same-origin policy.
 *
 * The request must already carry an exact configured origin and explicit Fetch
 * Metadata identifying a cross-origin browser fetch. The host callback is an
 * additional policy decision; its result is strictly boolean and failures fail
 * closed.
 */
export function isTrustedApprovalGatewayOrigin(
  req: Request,
  trustedOrigins: ReadonlySet<string>,
  allowGatewayCrossOrigin?: (req: Request) => boolean,
): boolean {
  if (!allowGatewayCrossOrigin) return false
  const origin = req.get('origin')
  const fetchSite = req.get('sec-fetch-site')
  if (origin === undefined || !trustedOrigins.has(origin)
    || (fetchSite !== 'same-site' && fetchSite !== 'cross-site')) return false
  try {
    return allowGatewayCrossOrigin(req) === true
  } catch {
    return false
  }
}
