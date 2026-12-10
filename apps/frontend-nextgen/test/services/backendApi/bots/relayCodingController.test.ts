/** @jest-environment jsdom */
import { describe, expect, it } from '@jest/globals';
import { deriveRelayConnection } from '@/services/backendApi/bots/relayCodingController';

describe('deriveRelayConnection', () => {
  it('recovers the target and proxypass credential from the published gateway socket', () => {
    expect(deriveRelayConnection({
      engine: 'openclaw',
      expires_at: '',
      sockets: [{
        kind: 'chat',
        url: 'wss://gw.example/openapi/v1/bots/messages/ws/ARCA_X@0:20003/api/openclaw/ws?x-proxypass-token=tk',
      }],
    })).toEqual({ target: 'ARCA_X@0:20003', token: 'tk' });
  });

  it('keeps the published encoded target segment byte-for-byte', () => {
    expect(deriveRelayConnection({
      engine: 'openclaw',
      expires_at: '',
      sockets: [{
        kind: 'chat',
        url: 'wss://gw.example/openapi/v1/bots/messages/ws/ARCA_X%2Fodd@0:20003/api/openclaw/ws?x-proxypass-token=tk',
      }],
    })).toEqual({ target: 'ARCA_X%2Fodd@0:20003', token: 'tk' });
  });

  it('accepts the raw proxypass shape used by local/legacy connections', () => {
    expect(deriveRelayConnection({
      engine: 'openclaw',
      expires_at: '',
      sockets: [{ kind: 'chat', url: 'wss://gw.example/proxypass/ARCA_X@0:20003/api/openclaw/ws?x-proxypass-token=tk' }],
    })).toEqual({ target: 'ARCA_X@0:20003', token: 'tk' });
  });

  it('returns null for desktop-direct sockets that do not cross the proxypass', () => {
    expect(deriveRelayConnection({
      engine: 'openclaw',
      expires_at: '',
      sockets: [{ kind: 'chat', url: 'ws://127.0.0.1:20003/api/openclaw/ws' }],
    })).toBeNull();
  });
});
