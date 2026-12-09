import Database from 'better-sqlite3';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { workflowNotificationDdl } from '@avernet/clawweb-shared/server/schema-workflow-notifications';
import { notificationIdFor, type NotificationSnapshot } from '../../contracts/notifications.js';
import { NotificationRepository } from '../notification-repository.js';

export const snapshot: NotificationSnapshot = { schemaVersion: 1, title: 'Rendered title', summary: '',
  fields: [{ label: 'Reference', value: 'value' }], content: 'body', recipients: [
    { targetType: 'user', targetId: '000123', name: 'User' },
    { targetType: 'group', targetId: 'cidGroup', name: 'Group' },
  ] };
export const input = { notificationId: notificationIdFor('flow-1', 'notify-1'), flowId: 'flow-1', nodeId: 'notify-1', workflowId: 'wf-1', snapshot };
export async function notificationFixture() {
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw);
  raw.exec('CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY, workflow_id TEXT, origin_bot_id TEXT)');
  raw.prepare('INSERT INTO flow_runs VALUES (?, ?, ?)').run('flow-1', 'wf-1', 'bot-1:owner-1');
  for (const ddl of workflowNotificationDdl) await db.exec(db.dialect.renderDdl(ddl));
  const repository = new NotificationRepository(db, () => 1_800_000_000_123);
  return { raw, db, repository };
}
