// @vitest-environment node
import Database from 'better-sqlite3';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { WorkflowDeployHistoryRepository } from '../workflow-deploy-history-repository.js';

let db: SqliteDatabase;

beforeEach(async () => {
  db = new SqliteDatabase(new Database(':memory:'));
  await db.exec(`CREATE TABLE workflow_deploy_history (
    id INTEGER PRIMARY KEY, workflow_id TEXT COLLATE NOCASE, version INTEGER, deploy_number INTEGER,
    tag_name TEXT, action TEXT COLLATE NOCASE, is_active INTEGER, gmt_create INTEGER
  )`);
});

afterEach(async () => {
  await db.close();
});

it('lists only deployed versions and validates a release by exact 64-bit ID outside the list window', async () => {
  await db.exec(`INSERT INTO workflow_deploy_history VALUES
    (9007199254740992, 'wf', 1, 1, NULL, 'deploy', 1, 1),
    (9007199254740993, 'wf', 2, 2, NULL, 'deploy', 0, 2),
    (9007199254740994, 'wf', 3, 3, NULL, 'edit', 0, 3);`);
  const repo = new WorkflowDeployHistoryRepository(db);
  expect(await repo.listPublishedVersions('wf', 1)).toMatchObject([{ release_id: '9007199254740993' }]);
  expect(await repo.isPublishedRelease('wf', '9007199254740992')).toBe(true);
  expect(await repo.isPublishedRelease('wf', '9007199254740993')).toBe(true);
  expect(await repo.isPublishedRelease('wf', '9007199254740994')).toBe(false);
  expect(await repo.isPublishedRelease('WF', '9007199254740993')).toBe(false);
});

it.each([
  { workflowId: 'wf', action: 'Deploy' },
  { workflowId: 'WF', action: 'deploy' },
])('excludes a higher-ranked release with workflow $workflowId and action $action before LIMIT', async ({ workflowId, action }) => {
  await db.exec(`INSERT INTO workflow_deploy_history VALUES
    (1, 'wf', 1, 1, NULL, 'deploy', 1, 1),
    (2, ?, 2, 2, NULL, ?, 0, 2)`, [workflowId, action]);
  const repo = new WorkflowDeployHistoryRepository(db);
  expect(await repo.isPublishedRelease('wf', '2')).toBe(false);
  expect(await repo.listPublishedVersions('wf', 1)).toMatchObject([{ release_id: '1' }]);
});

it('returns an active rollback for the exact workflow despite a higher-ranked case variant', async () => {
  await db.exec(`INSERT INTO workflow_deploy_history VALUES
    (1, 'wf', 1, 2, 'rollback/wf/#2', 'rollback', 1, 2),
    (2, 'wf', 2, 3, NULL, 'deploy', 0, 3),
    (3, 'WF', 3, 4, NULL, 'deploy', 1, 4)`);
  const repo = new WorkflowDeployHistoryRepository(db);
  expect(await repo.findActiveVersionSummary('wf')).toEqual({
    workflow_id: 'wf', version: 1, deploy_number: 2, tag_name: 'rollback/wf/#2',
  });
  expect(await repo.findActiveVersionSummary('Wf')).toBeNull();
});

it('looks up pins in bounded batches, preserving exact IDs and ignoring page order', async () => {
  await db.exec(`INSERT INTO workflow_deploy_history (id, workflow_id, action) VALUES
    (1, 'wf', 'deploy'), (2, 'WF', 'deploy'), (3, 'wf', 'DEPLOY'), (4, 'wf', 'rollback'),
    (9007199254740992, 'wf', 'edit'), (9007199254740993, 'wf', 'deploy'), (9223372036854775807, 'wf', 'deploy')`);
  const repo = new WorkflowDeployHistoryRepository(db);
  const queries = vi.spyOn(db, 'query');
  expect(await repo.findPublishedReleaseIds('wf', [])).toEqual(new Set());
  expect(await repo.findPublishedReleaseIds('wf', ['-1', 'abc', '9223372036854775808'])).toEqual(new Set());
  expect(queries).not.toHaveBeenCalled();
  const ids = Array.from({ length: 1100 }, (_, i) => String(i + 1));
  ids.push('9007199254740992', '9007199254740993', '9223372036854775807');
  expect(await repo.findPublishedReleaseIds('wf', [...ids, ...ids])).toEqual(new Set(['1', '9007199254740993', '9223372036854775807']));
  expect(queries).toHaveBeenCalledTimes(5);
});
