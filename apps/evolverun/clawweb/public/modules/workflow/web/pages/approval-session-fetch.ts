export class ApprovalLoginRequiredError extends Error {
  constructor() {
    super('未登录或登录状态已失效')
    this.name = 'ApprovalLoginRequiredError'
  }
}

export class ApprovalHttpError extends Error {
  constructor(readonly status: number, message: string) {
    super(message)
  }
}

export const OPEN_IN_BROWSER = '请用浏览器打开原审批卡片。'

type FetchLike = typeof fetch

type LoginLocation = {
  href: string
  reload: () => void
}

type LoginStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>

type LoginEnvelope = {
  actionType?: string
  buserviceErrorCode?: string
  message?: string
  error?: string
}

const LOGIN_ATTEMPT_KEY = 'clawweb.approval.login-return-url'

function isLoginEnvelope(value: unknown): value is LoginEnvelope {
  if (!value || typeof value !== 'object') return false
  const body = value as LoginEnvelope
  return body.actionType === 'LOGIN' || body.buserviceErrorCode === 'USER_NOT_LOGIN'
}

// A gateway disposition is not a card or vote, even if it also carries `ok`.
// When both fields are present, neither may contradict a login challenge.
function strictGatewayDisposition(body: unknown): 'login' | 'other' | undefined {
  if (!body || typeof body !== 'object') return
  const hasAction = 'actionType' in body, hasCode = 'buserviceErrorCode' in body
  if (!hasAction && !hasCode) return
  return (!hasAction || body.actionType === 'LOGIN') && (!hasCode || body.buserviceErrorCode === 'USER_NOT_LOGIN')
    ? 'login' : 'other'
}

export async function fetchApprovalJson<T>(
  input: RequestInfo | URL,
  init?: RequestInit & { explicitSessionChallengeOnly?: boolean },
  fetchImpl: FetchLike = fetch,
): Promise<T> {
  const { explicitSessionChallengeOnly: strict, ...options } = init ?? {}
  const headers = new Headers(options.headers)
  headers.set('Accept', 'application/json')

  // Only classify the original response; following a 307/308 can also replay a POST.
  const response = await fetchImpl(input, { ...options, ...(strict && { redirect: 'manual' }), headers })
  const mediaType = response.headers?.get?.('content-type')?.split(';')[0].trim().toLowerCase()
  const httpError = (message = `HTTP ${response.status}`) => new ApprovalHttpError(response.status, message)
  if (strict && (response.redirected || response.type === 'opaqueredirect')) throw httpError(OPEN_IN_BROWSER)
  // A strict 401 may carry a step-up/denial envelope. Inspect it before handing off.
  if (!strict && response.status === 401) throw new ApprovalLoginRequiredError()
  if (response.status !== 401 && mediaType === 'text/html') {
    if (!strict) throw new ApprovalLoginRequiredError()
    throw httpError(response.ok ? OPEN_IN_BROWSER : `HTTP ${response.status}。${OPEN_IN_BROWSER}`)
  }

  let body: unknown
  try {
    body = await response.json()
  } catch (error) {
    if (response.status === 401) throw new ApprovalLoginRequiredError()
    if (strict) throw httpError(response.ok ? OPEN_IN_BROWSER : undefined)
    if (response.redirected) throw new ApprovalLoginRequiredError()
    throw error
  }

  if (strict) {
    const disposition = strictGatewayDisposition(body)
    if (disposition === 'other') {
      const { message, error } = body as LoginEnvelope
      const reason = [message, error].find(text => typeof text === 'string' && text.trim())
      throw httpError(reason || `审批服务未允许此操作。${OPEN_IN_BROWSER}`)
    }
    if (response.status === 401) throw new ApprovalLoginRequiredError()
    if (disposition === 'login' && response.ok) {
      if (mediaType === 'application/json' || mediaType?.endsWith('+json')) throw new ApprovalLoginRequiredError()
      throw httpError(OPEN_IN_BROWSER)
    }
  } else if (isLoginEnvelope(body)) {
    throw new ApprovalLoginRequiredError()
  }
  if (!response.ok) {
    const errorBody = body && typeof body === 'object' ? body as LoginEnvelope : {}
    throw httpError(errorBody.message || errorBody.error || `HTTP ${response.status}`)
  }

  return body as T
}

export function beginApprovalLogin(
  location: LoginLocation = window.location,
  storage: LoginStorage = window.sessionStorage,
): boolean {
  if (storage.getItem(LOGIN_ATTEMPT_KEY) === location.href) return false
  storage.setItem(LOGIN_ATTEMPT_KEY, location.href)
  location.reload()
  return true
}

export function clearApprovalLoginAttempt(storage: LoginStorage = window.sessionStorage): void {
  storage.removeItem(LOGIN_ATTEMPT_KEY)
}
