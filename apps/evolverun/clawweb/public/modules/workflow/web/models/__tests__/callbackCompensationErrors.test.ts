import { expect, it } from 'vitest';
import {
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

it('explains a callback-log conflict from create without exposing the server exception', () => {
  expect(callbackCompensationErrorMessage({ data: { code: 'CALLBACK_LOG_EXISTS', message: 'secret=never' } }, '安全提示'))
    .toBe('该运行已有终态回调记录，请重新预览。');
});
