// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { InvalidReadyPollConfig, parseReadyPollYaml } from '../approval-ready-polling.js';

describe('approvalReadyPolling config_yaml', () => {
  it.each(['true', '# Enable the ready index\n---\ntrue\n', 'True'])('uses the ready index for every poll with %j', raw => {
    const policy = parseReadyPollYaml(raw);
    expect(policy).toEqual({ mode: 'ready' });
  });

  it.each(['false', 'false # Disabled\n', 'FALSE'])('keeps every poll on the legacy path with %j', raw => {
    const policy = parseReadyPollYaml(raw);
    expect(policy).toEqual({ mode: 'off' });
  });

  it.each([
    'mode: ready\nbots: all\nglobal: true', 'mode: shadow', 'mode: off', 'approvalReadyPolling: true',
    'enabled: true', 'unknown: true', '{}', '[true]', '&flag true', '*flag', '!!bool true', '!custom true',
    '', 'null', '1', '0', 'yes', '%YAML 1.1\n---\nyes', 'on', 'off', '"true"', "'false'", '|\n  true',
    '[', '---\ntrue\n---\nfalse',
  ])('rejects invalid input %j with a fixed, non-echoing error', raw => {
    expect(() => parseReadyPollYaml(raw)).toThrow(InvalidReadyPollConfig);
    expect(() => parseReadyPollYaml(raw)).toThrow(expect.objectContaining({
      code: 'INVALID_APPROVAL_READY_POLLING',
      message: 'Expected approvalReadyPolling YAML boolean true or false',
    }));
  });
});
