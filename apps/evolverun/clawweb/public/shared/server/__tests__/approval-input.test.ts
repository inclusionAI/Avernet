import { describe, expect, it } from 'vitest';
import {
  APPROVAL_INPUT_JSON_MAX_BYTES, APPROVAL_INPUT_JSON_MAX_DEPTH, APPROVAL_INPUT_JSON_MAX_NODES,
  sanitizeApprovalInputJson,
} from '../approval-input.js';

describe('approval input snapshot sanitizer', () => {
  it('drops whole runtime envelopes recursively, masks credentials, preserves launch/business tickets', () => {
    const raw = JSON.stringify({
      ticket_id: 'PERCEPTION-123', businessTicket: 'BIZ-456', ticketId: 'TICKET-789',
      password: 'placeholder', accessToken: 'placeholder', api_key: 'placeholder',
      _clawmind_state: { launchLookingKey: 'runtime-hidden', state: { result: 'never unwrap' } },
      nested: [{ safe: 'launch', _clawmind_state: { safe: 'hidden' },
        authTicket: 'auth-value', ssoTicket: 'sso-value', serviceTicket: 'service-value',
        credentials: { nested: 'credential-value' }, headers: { Authorization: 'bearer-value' },
        'PRIVATE-KEY': 'placeholder', cfuseAuthCode: 'placeholder', model_key: 'placeholder',
      }],
    });
    expect(JSON.parse(sanitizeApprovalInputJson(raw)!)).toEqual({
      ticket_id: 'PERCEPTION-123', businessTicket: 'BIZ-456', ticketId: 'TICKET-789',
      password: '[REDACTED]', accessToken: '[REDACTED]', api_key: '[REDACTED]',
      nested: [{ safe: 'launch', authTicket: '[REDACTED]', ssoTicket: '[REDACTED]', serviceTicket: '[REDACTED]',
        credentials: '[REDACTED]', headers: { Authorization: '[REDACTED]' },
        'PRIVATE-KEY': '[REDACTED]', cfuseAuthCode: '[REDACTED]', model_key: '[REDACTED]',
      }],
    });
  });

  it.each([undefined, null, {}, '', ' ', '{broken', '1e400', '[1e400]'])('rejects unavailable/invalid JSON: %s', raw => {
    expect(sanitizeApprovalInputJson(raw)).toBeNull();
  });

  it.each(['null', 'false', '0', '"hello"', '[]', '{}'])('preserves valid scalar/collection JSON: %s', raw => {
    expect(sanitizeApprovalInputJson(raw)).toBe(raw);
  });

  it('checks the presentation UTF-8 budget before parsing and never truncates JSON', () => {
    expect(APPROVAL_INPUT_JSON_MAX_BYTES).toBe(16_777_215);
    const exact = `"${'x'.repeat(APPROVAL_INPUT_JSON_MAX_BYTES - 2)}"`;
    expect(sanitizeApprovalInputJson(exact)).toBe(exact);
    expect(sanitizeApprovalInputJson(exact + ' ')).toBeNull();
    const unicode = JSON.stringify('界'.repeat(APPROVAL_INPUT_JSON_MAX_BYTES / 3));
    expect(unicode.length).toBeLessThan(APPROVAL_INPUT_JSON_MAX_BYTES);
    expect(sanitizeApprovalInputJson(unicode)).toBeNull();
    // Even a huge envelope that would be discarded is rejected before parsing.
    expect(sanitizeApprovalInputJson(JSON.stringify({ _clawmind_state: exact }))).toBeNull();
    // Many short credentials expand when masked: enforce the bound again afterward.
    const expanding = { payload: 'x'.repeat(APPROVAL_INPUT_JSON_MAX_BYTES - 28), token: '' };
    expect(Buffer.byteLength(JSON.stringify(expanding))).toBeLessThan(APPROVAL_INPUT_JSON_MAX_BYTES);
    expect(sanitizeApprovalInputJson(JSON.stringify(expanding))).toBeNull();
  });

  it('preserves input larger than the old TEXT budget without truncating', () => {
    const value = JSON.stringify({ payload: 'x'.repeat(70_000), token: 'hidden' });
    const actual = sanitizeApprovalInputJson(value)!;
    expect(JSON.parse(actual)).toEqual({ payload: 'x'.repeat(70_000), token: '[REDACTED]' });
  });

  it('counts redacted credential placeholders against the node budget', () => {
    const atLimit = Object.fromEntries(Array.from(
      { length: APPROVAL_INPUT_JSON_MAX_NODES - 1 }, (_, index) => [`token_${index}`, 'hidden'],
    ));
    expect(sanitizeApprovalInputJson(JSON.stringify(atLimit))).not.toBeNull();
    expect(sanitizeApprovalInputJson(JSON.stringify({ ...atLimit, token_extra: 'hidden' }))).toBeNull();
  });

  it.each(['password', '_clawmind_state'])('validates hidden %s subtrees before redaction', key => {
    const depth = APPROVAL_INPUT_JSON_MAX_DEPTH;
    expect(sanitizeApprovalInputJson(`{"${key}":${'['.repeat(depth)}0${']'.repeat(depth)}}`)).toBeNull();
    expect(sanitizeApprovalInputJson(`{"${key}":1e400}`)).toBeNull();
    expect(sanitizeApprovalInputJson(JSON.stringify({ [key]: Array(APPROVAL_INPUT_JSON_MAX_NODES).fill(0) }))).toBeNull();
  });

  it('bounds depth/node work and preserves prototype-shaped data without pollution', () => {
    const depth = APPROVAL_INPUT_JSON_MAX_DEPTH + 1;
    expect(sanitizeApprovalInputJson('['.repeat(depth) + '0' + ']'.repeat(depth))).toBeNull();
    expect(sanitizeApprovalInputJson(JSON.stringify(Array(APPROVAL_INPUT_JSON_MAX_NODES).fill(0)))).toBeNull();
    expect(sanitizeApprovalInputJson('{"__proto__":{"safe":true,"password":"hidden"}}'))
      .toBe('{"__proto__":{"safe":true,"password":"[REDACTED]"}}');
    expect(({} as Record<string, unknown>).safe).toBeUndefined();
  });

});
