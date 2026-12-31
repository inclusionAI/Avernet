import Database from 'better-sqlite3';
import { describe, expect, it } from 'vitest';
import { allMigrations, SqliteDatabase, type IDatabase } from '../db.js';
import { mysqlDialect } from '../db/dialect.js';
import { guardianRsiMigrations } from '../schema-guardian-rsi.js';

const migration = guardianRsiMigrations[0];

describe('Guardian RSI schema migration', () => {
  it('is registered and repairs an existing outcomes table without changing its rows', async () => {
    expect(allMigrations).toContainEqual(expect.objectContaining({ version: migration.version }));
    expect(migration.selfHealing).toBe(true);
    const raw = new Database(':memory:');
    const db = new SqliteDatabase(raw);
    try {
      raw.exec(`CREATE TABLE workflow_healing_outcomes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        outcome_id VARCHAR(64) NOT NULL,
        lesson_id VARCHAR(64),
        workflow_id VARCHAR(190),
        node_id VARCHAR(190),
        action VARCHAR(64) NOT NULL,
        applied INTEGER NOT NULL DEFAULT 0,
        succeeded INTEGER NOT NULL DEFAULT 0,
        verdict VARCHAR(64) NOT NULL DEFAULT 'neutral',
        note TEXT,
        created_by VARCHAR(128),
        gmt_create INTEGER NOT NULL DEFAULT (unixepoch()),
        gmt_modified INTEGER NOT NULL DEFAULT (unixepoch())
      )`);
      raw.prepare(`INSERT INTO workflow_healing_outcomes
        (outcome_id, lesson_id, workflow_id, node_id, action, applied, succeeded, verdict)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)`).run('legacy', 'lesson', 'wf', 'node', 'legacy', 0, 0, 'neutral');

      await migration.migrate!(db);

      const columns = raw.prepare('PRAGMA table_info(workflow_healing_outcomes)').all() as Array<{ name: string }>;
      expect(columns.map(column => column.name)).toEqual(expect.arrayContaining(['event_key', 'evidence_json']));
      expect(raw.prepare('SELECT outcome_id, workflow_id FROM workflow_healing_outcomes').all()).toEqual([
        { outcome_id: 'legacy', workflow_id: 'wf' },
      ]);
      expect(raw.prepare('PRAGMA index_list(workflow_healing_outcomes)').all()).toEqual(
        expect.arrayContaining([expect.objectContaining({ name: 'uk_healing_outcome_event', unique: 1 })]),
      );

      await migration.migrate!(db);

      raw.prepare(`INSERT INTO workflow_healing_outcomes
        (outcome_id, action, event_key) VALUES (?, ?, ?)`).run('episode-1', 'repair_episode', 'episode-1');
      expect(() => raw.prepare(`INSERT INTO workflow_healing_outcomes
        (outcome_id, action, event_key) VALUES (?, ?, ?)`).run('episode-2', 'repair_episode', 'episode-1')).toThrow();
    } finally {
      await db.close();
    }
  });

  it('replaces an index with the reserved name when it does not enforce event_key uniqueness', async () => {
    const raw = new Database(':memory:');
    const db = new SqliteDatabase(raw);
    try {
      raw.exec(`CREATE TABLE workflow_healing_outcomes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        outcome_id VARCHAR(64) NOT NULL,
        action VARCHAR(64) NOT NULL,
        workflow_id VARCHAR(190),
        event_key VARCHAR(128),
        evidence_json TEXT
      )`);
      raw.exec('CREATE INDEX uk_healing_outcome_event ON workflow_healing_outcomes (workflow_id)');

      await migration.migrate!(db);

      expect(raw.prepare('PRAGMA index_list(workflow_healing_outcomes)').all()).toEqual(
        expect.arrayContaining([expect.objectContaining({ name: 'uk_healing_outcome_event', unique: 1 })]),
      );
      expect(raw.prepare("SELECT name FROM pragma_index_info('uk_healing_outcome_event')").all())
        .toEqual([{ name: 'event_key' }]);
    } finally {
      await db.close();
    }
  });

  it('does not block startup when a managed database denies the optional repair DDL', async () => {
    let execCount = 0;
    const db = {
      dbType: 'mysql',
      dialect: mysqlDialect,
      query: async <T>(sql: string): Promise<T[]> => {
        if (sql.includes('information_schema.TABLES')) return [{ TABLE_NAME: 'workflow_healing_outcomes' } as T];
        return [];
      },
      exec: async () => {
        execCount += 1;
        throw new Error('CREATE command denied');
      },
    } as unknown as IDatabase;

    await expect(migration.migrate!(db)).resolves.toBeUndefined();
    expect(execCount).toBe(1);
  });
});
