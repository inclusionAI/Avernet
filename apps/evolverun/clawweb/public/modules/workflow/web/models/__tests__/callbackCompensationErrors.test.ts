import { expect, it } from 'vitest';
import {
  callbackCompensationAuthorizationDenied,
  callbackCompensationErrorMessage,
  callbackCompensationReason,
} from '../callbackCompensationErrors';

it('maps only allowlisted service codes to safe Chinese, never exception messages or response bodies', () => {
  expect(
    callbackCompensationErrorMessage({ data: { code: 'EXECUTION_DISABLED', message: 'secret=never' } }, 'fallback'),
  ).toBe('补偿执行尚未启用，当前只能预览。');
  for (const error of [
    new Error('secret=never'),
    { code: 'unknown', message: 'secret=never' },
    { data: { code: 'not-safe-secret', message: 'secret=never' } },
  ])
    expect(callbackCompensationErrorMessage(error, '安全提示')).toBe('安全提示');
  expect(callbackCompensationReason('UNKNOWN_SERVER_CODE')).toBe('服务端尚未确认安全投递条件');
});

it('never displays an unrecognized raw reason string from preview/batch metadata', () => {
  expect(callbackCompensationReason('HTTP error: token=never')).toBe('服务端尚未确认安全投递条件');
});

it.each([
  ['CALLBACK_LOG_EXISTS', '该运行已有终态回调记录'],
  ['NOT_TERMINAL', '运行尚未进入终态'],
  ['TERMINAL_EVENT_NOT_SUBSCRIBED', '配置未订阅该运行对应的终态事件'],
  ['NO_TERMINAL_CALLBACK_LOG', '未找到该运行的终态回调记录，可补偿'],
  ['SUCCESS_EVENT_NOT_SUBSCRIBED', '配置未订阅成功事件'],
  ['NO_SUCCESS_CALLBACK_LOG', '未找到 workflow_succeeded 回调记录，可补偿'],
  ['NOT_SUCCEEDED', '运行尚未成功结束'],
  ['HTTP_RECEIVED_NOT_BUSINESS_CONFIRMATION', 'HTTP 已接收，不代表业务成功'],
])('maps the current log-based reason %s without claiming historical delivery', (code, wording) => {
  expect(callbackCompensationReason(code)).toBe(wording);
});

it.each([
  'DELIVERY_ALREADY_RESERVED',
  'PROTECTION_KEY_MISSING',
  'TRUSTED_EVIDENCE_PROVIDER_MISSING',
  'TRUSTED_EVIDENCE_MISSING',
  'ATTESTATION_MISMATCH',
  'ATTESTATION_EXPIRED',
  'GENERATION_OR_RECEIVER_UNVERIFIED',
  'HISTORICAL_RECEIVER_UNVERIFIED',
  'HISTORICAL_ROUTE_UNVERIFIED',
  'LEGACY_LATE_RETENTION_IDEMPOTENCY_UNVERIFIED',
  'NULL_PHASE_NOT_APPROVED',
  'RECEIVER_ALREADY_DELIVERED',
  'EXISTING_RECEIVER_ATTEMPT',
  'NO_DELIVERY_EVIDENCE_NOT_PROOF_OF_NONDELIVERY',
  'EVIDENCE_DRIFT_OR_EXPIRED',
  'PROTECTED_SNAPSHOT_INVALID',
])('does not resurrect the removed proof or receiver-delivery rule %s', (code) => {
  expect(callbackCompensationReason(code)).toBe('服务端尚未确认安全投递条件');
  expect(callbackCompensationErrorMessage({ data: { code } }, '安全提示')).toBe('安全提示');
});

it('explains a callback-log conflict from execute without exposing the server exception', () => {
  expect(callbackCompensationErrorMessage({ data: { code: 'CALLBACK_LOG_EXISTS', message: 'secret=never' } }, '安全提示'))
    .toBe('该运行已有终态回调记录，请重新预览。');
});

it.each(['ORIGIN_NOT_ALLOWED', 'CSRF_REJECTED'])('keeps only exact structured %s with numeric 403 separate from identity denial', (code) => {
  expect(callbackCompensationAuthorizationDenied({ status: 403, data: { code } })).toBe(false);
  expect(callbackCompensationAuthorizationDenied({ status: 403, code })).toBe(false);
  for (const status of [401, '401', '403'])
    expect(callbackCompensationAuthorizationDenied({ status, data: { code } })).toBe(true);
  for (const status of [undefined, null, 200, 400, 404, 500])
    expect(callbackCompensationAuthorizationDenied({ status, data: { code } })).toBe(false);
});

it.each([
  undefined, null, '', 'COMPENSATION_ADMIN_REQUIRED', 'UNKNOWN_CODE',
  'origin_not_allowed', 'ORIGIN_NOT_ALLOWED ', ' CSRF_REJECTED',
  'ORIGIN_NOT_ALLOWED_EXTRA', 'CSRF_REJECTED\n', 403, ['ORIGIN_NOT_ALLOWED'], { code: 'CSRF_REJECTED' },
].map((code) => ({ code })))('fails closed for a missing, malformed or non-allowlisted 403 code: $code', ({ code }) => {
  expect(callbackCompensationAuthorizationDenied({ status: 403, data: { code } })).toBe(true);
  expect(callbackCompensationAuthorizationDenied({ status: 401, data: { code } })).toBe(true);
});

it.each([
  { status: 403, message: 'ORIGIN_NOT_ALLOWED', body: '{"code":"CSRF_REJECTED"}' },
  { status: 403, data: '{"code":"ORIGIN_NOT_ALLOWED"}' },
  { status: 403, data: { message: 'CSRF_REJECTED' } },
  { status: 403, data: null, code: 'ORIGIN_NOT_ALLOWED' },
])('does not classify raw messages/body or bypass malformed structured data: %j', (failure) => {
  expect(callbackCompensationAuthorizationDenied(failure)).toBe(true);
  expect(callbackCompensationErrorMessage(failure, '安全提示')).toBe('安全提示');
});

it.each([
  ['ORIGIN_NOT_ALLOWED', '当前页面来源未加入服务端允许列表，请联系管理员核对补偿服务来源配置后重试。'],
  ['CSRF_REJECTED', 'CSRF 请求验证未通过，请联系管理员核对补偿请求安全配置后重试。'],
])('explains %s as request security configuration without raw data or identity revocation', (code, wording) => {
  for (const failure of [
    { status: 403, data: { code, message: 'raw-private-token' }, body: 'raw-private-token' },
    { status: 403, code, message: 'raw-private-token' },
  ]) {
    const message = callbackCompensationErrorMessage(failure, '安全提示');
    expect(message).toBe(wording);
    expect(message).not.toMatch(/raw-private-token|登录|权限已失效|身份|撤销/);
    expect(message).not.toContain(code);
  }
  expect(callbackCompensationReason(code)).toBe(wording);
});

it('does not invent a database schema prerequisite for this no-new-table feature', () => {
  expect(callbackCompensationReason('COMPENSATION_SCHEMA_NOT_READY')).toBe('服务端尚未确认安全投递条件');
  expect(callbackCompensationErrorMessage({ status: 503, body: 'SELECT private_token' }, '安全提示')).toBe('安全提示');
});

it.each(['ITEM_SNAPSHOT_DRIFT', 'INVALID_CURSOR', 'INVALID_PAGE_LIMIT', 'COMPENSATION_AUDIT_FAILED'])(
  'maps actual backend code %s to safe diagnostics without raw details', (code) => {
    const message = callbackCompensationErrorMessage({ status: 409, data: { code, message: 'private-sql' } }, 'fallback');
    expect(message).not.toBe('fallback');
    expect(message).not.toContain('private-sql');
    expect(message).not.toContain(code);
  },
);

it('explains REASON_TOO_LONG as a trimmed maximum, not a required minimum or persisted audit reason', () => {
  const message = callbackCompensationErrorMessage({ status: 400, data: { code: 'REASON_TOO_LONG', message: 'private-input' } }, 'fallback');
  expect(message).toBe('补偿原因最多 500 字。');
  expect(message).not.toMatch(/至少|10|必填|审计|private-input/);
});
