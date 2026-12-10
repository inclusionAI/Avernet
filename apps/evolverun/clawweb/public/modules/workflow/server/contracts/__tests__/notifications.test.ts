// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { notificationIdFor, notificationTargetKey, validateNotificationSnapshot, validateNotificationReceipt } from '../notifications.js';
import type { NotificationSnapshot } from '../notifications.js';

const snapshot: NotificationSnapshot = { schemaVersion: 1, title: 'Rendered title', summary: '',
  fields: [{ label: 'Reference', value: 'value' }], content: 'body', recipients: [
    { targetType: 'user', targetId: '000123', name: 'User' },
    { targetType: 'group', targetId: 'cidGroup', name: 'Group' },
  ] };

describe('notification strict cross-runtime contract', () => {
  it('uses NUL-separated SHA256 identities and trim-only opaque destination IDs', () => {
    expect(notificationIdFor('a', 'bc')).not.toBe(notificationIdFor('ab', 'c'));
    expect(notificationTargetKey('user', ' 000123 ')).toBe(notificationTargetKey('user', '000123'));
    expect(notificationTargetKey('user', '000123')).not.toBe(notificationTargetKey('user', '123'));
    expect(notificationTargetKey('group', 'ABC')).not.toBe(notificationTargetKey('group', 'abc'));
  });
  it('canonicalizes key order but preserves optional absence/empty and recipient/field order', () => {
    expect(validateNotificationSnapshot({ ...snapshot, title: '😀'.repeat(255) }).title).toHaveLength(510);
    expect(validateNotificationSnapshot({ recipients: snapshot.recipients, title: snapshot.title, schemaVersion: 1 })).toEqual({ schemaVersion: 1, title: snapshot.title, recipients: snapshot.recipients });
    const empty = validateNotificationSnapshot({ ...snapshot, summary: '', fields: [] });
    expect(empty).toHaveProperty('summary', ''); expect(empty).toHaveProperty('fields', []);
  });
  it('accepts exactly64000 canonical UTF8 bytes and rejects64001', () => {
    const base = { ...snapshot, fields: Array.from({ length: 10 }, () => ({ label: 'x', value: 'x'.repeat(4000) })), content: '' };
    const overhead = Buffer.byteLength(JSON.stringify(validateNotificationSnapshot(base)), 'utf8');
    const exact = { ...base, content: 'x'.repeat(64000 - overhead) };
    expect(Buffer.byteLength(JSON.stringify(validateNotificationSnapshot(exact)), 'utf8')).toBe(64000);
    expect(() => validateNotificationSnapshot({ ...exact, content: exact.content + 'x' })).toThrow('Invalid notification');
  });
  it.each([
    { ...snapshot, extra: 'secret' }, { ...snapshot, schemaVersion: 2 },
    { ...snapshot, title: 'x'.repeat(256) }, { ...snapshot, summary: 'x'.repeat(2001) },
    { ...snapshot, content: 'x'.repeat(32001) }, { ...snapshot, title: '   ' },
    { ...snapshot, fields: Array.from({ length: 51 }, () => ({ label: 'x', value: '' })) },
    { ...snapshot, fields: [{ label: 'x', value: 'x'.repeat(4001) }] },
    { ...snapshot, fields: [{ label: 'x', value: '', raw: 'secret' }] },
    { ...snapshot, recipients: [] }, { ...snapshot, recipients: Array.from({ length: 101 }, (_, i) => ({ targetType: 'user', targetId: String(i), name: 'n' })) },
    { ...snapshot, recipients: [snapshot.recipients[0], snapshot.recipients[0]] },
    { ...snapshot, recipients: [{ ...snapshot.recipients[0], targetId: ' padded ' }] },
    { ...snapshot, recipients: [{ ...snapshot.recipients[0], token: 'secret' }] },
    { ...snapshot, content: 'bad\u0000control' }, { ...snapshot, content: '界'.repeat(22000) },
  ])('rejects unknown keys, unsafe controls, duplicates and all bounds (%#)', value => {
    expect(() => validateNotificationSnapshot(value)).toThrow('Invalid notification');
  });
  it.each(['cancelled_before_send', 'cancelled', 'transport_unconfirmed'])('permits safe runtime error kind %s', errorKind => {
    expect(validateNotificationReceipt({ outcome: 'unknown', attemptId: 'a', errorKind }, 'unknown', 'a')).toEqual({ outcome: 'unknown', attemptId: 'a', errorKind });
  });
  it.each([
    { outcome: 'accepted' }, { outcome: 'accepted', attemptId: 'wrong' },
    { outcome: 'unknown', attemptId: 'a' }, { outcome: 'accepted', attemptId: 'a', rawError: 'secret' },
    { outcome: 'accepted', attemptId: 'a', errorKind: 'arbitrary secret' },
    { outcome: 'accepted', attemptId: 'a', httpStatus: 600 },
    { outcome: 'accepted', attemptId: 'a', processQueryKey: 'raw message with spaces' },
  ])('rejects unsafe or mismatched receipt (%#)', value => {
    expect(() => validateNotificationReceipt(value, 'accepted', 'a')).toThrow('Invalid notification');
  });
});
