import { expect, it } from 'vitest';
import { matchesAuditedRetryDagRelease } from '../audited-retry-dag-release.js';

const assignment = { engineId: 'canary-engine', workflowId: 'wf', packId: 'pack-a', workflowVersion: 3,
  deployNumber: 7, tagName: 'deploy/wf/#7', definitionDigest: 'a'.repeat(64) };
const launchPin = { workflowId: 'wf', packId: 'pack-a', workflowVersion: 3, deployNumber: 7, tagName: 'deploy/wf/#7',
  workflowDigest: 'deploy:3:7', source: 'deploy-history', capturedAt: '2026-01-01T00:00:00Z' };
const checkpoint = { workflowId: 'wf', workflowVersion: 3, workflowPin: launchPin };

it.each(['deploy:3:7', `sha256:${assignment.definitionDigest}`, assignment.definitionDigest])
  ('accepts the exact launch identity with %s', workflowDigest => {
    expect(matchesAuditedRetryDagRelease({ ...checkpoint, workflowPin: { ...launchPin, workflowDigest } }, assignment)).toBe(true);
  });

it.each([
  { packId: 'pack-b' }, { packId: undefined }, { packId: 'Pack-a' }, { workflowVersion: 4 },
  { deployNumber: 8 }, { tagName: 'deploy/wf/#6' }, { workflowId: 'other' }, { source: 'workspace-pack' },
  { workflowDigest: 'deploy:3:6' }, { workflowDigest: `sha256:${'b'.repeat(64)}` },
])('rejects a mismatched or missing launch pin field: %j', change => {
  expect(matchesAuditedRetryDagRelease({ ...checkpoint, workflowPin: { ...launchPin, ...change } }, assignment)).toBe(false);
});

it('requires the persisted run version and a complete launch pin', () => {
  expect(matchesAuditedRetryDagRelease({ ...checkpoint, workflowVersion: 2 }, assignment)).toBe(false);
  expect(matchesAuditedRetryDagRelease({ ...checkpoint, workflowPin: { workflowDigest: 'deploy:3:7' } }, assignment)).toBe(false);
});
