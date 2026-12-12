import type { Request } from 'express'

export type ApprovalOriginOptions = {
  /** Browser-facing base URL. Configure it when HTTPS terminates at ingress. */
  publicBaseUrl?: string
  /** Explicit browser origins; when set, replaces the origin from publicBaseUrl. */
  trustedOrigins?: readonly string[]
}

function isExactHttpOrigin(value: unknown): value is string {
  if (typeof value !== 'string' || value.includes('*')) return false
  try {
    const url = new URL(value)
    return (url.protocol === 'http:' || url.protocol === 'https:') && url.origin === value
  } catch {
    return false
  }
}

export function approvalOrigins({ trustedOrigins, publicBaseUrl }: ApprovalOriginOptions, label = 'approval'): ReadonlySet<string> {
  const origins = new Set<string>()
  if (trustedOrigins !== undefined) {
    if (!Array.isArray(trustedOrigins)) throw new Error(`Invalid ${label} trustedOrigins: expected an array of exact HTTP(S) origins`)
    for (const [index, origin] of trustedOrigins.entries()) {
      if (!isExactHttpOrigin(origin)) throw new Error(`Invalid ${label} trustedOrigins[${index}]: expected an exact HTTP(S) origin without wildcards`)
      origins.add(origin)
    }
  } else if (publicBaseUrl) {
    try {
      const { origin } = new URL(publicBaseUrl)
      if (isExactHttpOrigin(origin)) origins.add(origin)
    } catch { /* fail closed for Origin requests */ }
  }
  return origins
}

/** Approval reads can carry ambient session cookies. Block sibling origins as well as cross-site requests. */
export function isTrustedApprovalRead(req: Request, trustedOrigins: ReadonlySet<string>, directOrigin?: string): boolean {
  const origin = req.get('origin'), fetchSite = req.get('sec-fetch-site')
  return (origin === undefined || trustedOrigins.has(origin) || origin === directOrigin)
    && (fetchSite === undefined || fetchSite === 'same-origin' || fetchSite === 'none')
}
